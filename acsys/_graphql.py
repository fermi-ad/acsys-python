"""Opt-in read-only DPM subscription adapter."""
import asyncio
import json
import re
from collections import deque
from dataclasses import dataclass
from math import isfinite, modf


_PROTOCOL = 'graphql-transport-ws'
_OPERATION_ID = '1'  # One operation per socket.


@dataclass(frozen=True)
class SubscriptionConnection:
    endpoint: str


QUERY = '''subscription Read($drfs: [String!]!) {
  acceleratorData(drfs: $drfs) {
    refId data { timestamp result {
      __typename
      ... on Scalar { scalarValue }
      ... on ScalarArray { scalarArrayValue }
      ... on Text { textValue }
      ... on TextArray { textArrayValue }
      ... on Raw { rawValue }
      ... on StatusReply { status }
    } }
  }
}'''


# ACNET device names from AcnetRequest.java, with the property/range/field/event
# order from DataRequest.java. This only recognizes block reads; it is not a
# general DRF validator (in particular, other device syntaxes pass through).
_ACNET_DRF = re.compile(
    r'[A-Z0#](?P<qualifier>[:?_|&@$~^#!])[A-Z0-9_:-]{1,62}'
    r'(?:\.(?P<property>\w+))?(?P<range>\[[\d:]*\]|\{[\d:]*\})?'
    r'(?:\.(?P<field>\w+))?(?:@[^\r\n]+)?',
    re.IGNORECASE | re.ASCII,
)
_BLOCK_PROPERTIES = {
    'STATUS', 'BASIC_STATUS', 'STS', 'PRBSTS',
    'ANALOG', 'ANALOG_ALARM', 'AA', 'PRANAB',
    'DIGITAL', 'DIGITAL_ALARM', 'DA', 'PRDABL',
}


def _requests_structured_block(drf):
    # Match the trailing-whitespace trim in extapi's strip_source.
    match = _ACNET_DRF.fullmatch(drf.rstrip())
    if match is None:
        return False
    qualifier, prop, range_spec, field = match.groups()
    prop = prop.upper() if prop else None
    # AcnetRequest.java treats a lone .ALL without a range as a field.
    if prop == 'ALL' and range_spec is None and field is None:
        prop, field = None, prop
    is_block_property = prop in _BLOCK_PROPERTIES or (prop is None and qualifier in '|@$')
    # Field.java defaults these properties to ALL.
    return is_block_property and (field is None or field.upper() == 'ALL')


def _finite_float(value, field):
    # async-graphql serializes NaN and both infinities as the same JSON null.
    if value is None:
        raise ValueError(f'GraphQL {field} is null; the original non-finite value cannot be recovered')
    if type(value) not in (int, float):
        raise ValueError(f'GraphQL {field} must be a number')
    value = float(value)
    if not isfinite(value):
        raise ValueError(f'GraphQL {field} is non-finite')
    return value


def decode(reply, tags):
    """Decode a complete batch before making any of its readings available."""
    from .dpm import ItemData, ItemStatus
    index = reply['refId']
    samples = reply['data']
    # extapi uses -1 for an upstream stream error, not a DRF position.
    if type(index) is int and index == -1 and len(samples) == 1:
        result = samples[0]['result']
        if result['__typename'] == 'StatusReply':
            raise RuntimeError(f"GraphQL stream failed with ACNET status {result['status']}")
    if type(index) is not int or not 0 <= index < len(tags):
        raise RuntimeError('Invalid subscription reference index')
    tag = tags[index]
    batch = []
    for sample in samples:
        result = sample['result']
        kind = result['__typename']
        if kind == 'StatusReply':
            batch.append(ItemStatus(tag, result['status']))
            continue
        if kind not in ('Scalar', 'ScalarArray', 'Text', 'TextArray', 'Raw'):
            raise NotImplementedError(f'Unsupported reading: {kind}')
        field = kind[0].lower() + kind[1:] + 'Value'
        value = result[field]
        if kind == 'Raw':
            value = bytes(value)
        elif kind == 'Scalar':
            value = _finite_float(value, field)
        elif kind == 'ScalarArray':
            if not isinstance(value, list):
                raise ValueError(f'GraphQL {field} must be an array of numbers')
            value = [_finite_float(element, f'{field}[{i}]') for i, element in enumerate(value)]
        # Round the fractional seconds before scaling the epoch-sized value
        # to milliseconds for ItemData, whose stamp has microsecond resolution.
        fraction, seconds = modf(sample['timestamp'])
        micros = int(seconds) * 1_000_000 + round(fraction * 1_000_000)
        batch.append(ItemData(tag, micros / 1000, value))
    return batch


async def receive(ws):
    while True:
        message = json.loads(await ws.recv())
        if message['type'] == 'ping':
            pong = {'type': 'pong'}
            if 'payload' in message:
                pong['payload'] = message['payload']
            await ws.send(json.dumps(pong))
        elif message['type'] != 'pong':
            return message


class SubscriptionList:
    can_set = False

    def __init__(self, con):
        self.con = con
        self.entries = {}
        self.pending = deque()
        self.ws = None
        self.tags = ()
        self._lifecycle = asyncio.Lock()

    async def _restore_state(self):
        pass  # No server-side list until start().

    async def add_entry(self, tag, drf):
        await self.add_entries([(tag, drf)])

    async def add_entries(self, entries):
        entries = list(entries)
        for tag, drf in entries:
            if not isinstance(tag, int) or not isinstance(drf, str):
                raise ValueError('Expected integer tag and string DRF')
            # extapi's live_data strips everything from the first '<'.
            if '<' in drf:
                raise NotImplementedError('GraphQL live reads do not support DRF source designations')
            if _requests_structured_block(drf):
                raise NotImplementedError(
                    f'GraphQL live reads do not support structured basic-status or alarm '
                    f'blocks (ALL): {drf!r}'
                )
        self.entries.update(entries)
        return []

    def get_entry(self, tag):
        return self.entries.get(tag)

    async def remove_entry(self, tag):
        if not isinstance(tag, int):
            raise ValueError('tag must be an integer')
        self.entries.pop(tag, None)

    async def clear_list(self):
        self.entries.clear()

    async def enable_settings(self, role=None):
        raise NotImplementedError('GraphQL DPM is read-only')

    async def apply_settings(self, input_array):
        raise NotImplementedError('GraphQL DPM is read-only')

    async def start(self, model=None):
        if model is not None:
            raise NotImplementedError('GraphQL does not select a model')
        try:
            from websockets.asyncio.client import connect
        except ImportError as exc:
            raise ImportError('GraphQL DPM requires the acsys[graphql] extra') from exc

        async with self._lifecycle:
            if not self.entries:
                raise ValueError('No devices registered')
            # Edits are local; a running operation retains its original tag map.
            tags = tuple(self.entries)
            variables = {'drfs': list(self.entries.values())}
            await self._close(send_complete=True)
            ws = await connect(self.con.endpoint, subprotocols=[_PROTOCOL])
            try:
                if ws.subprotocol != _PROTOCOL:
                    raise RuntimeError('GraphQL WebSocket protocol not negotiated')
                await ws.send(json.dumps({'type': 'connection_init'}))
                ack = await asyncio.wait_for(receive(ws), 10)
                if ack['type'] != 'connection_ack':
                    raise RuntimeError('GraphQL connection not acknowledged')
                await ws.send(json.dumps({
                    'id': _OPERATION_ID, 'type': 'subscribe',
                    'payload': {'query': QUERY, 'variables': variables}}))
            except BaseException:
                await ws.close()
                raise
            self.ws, self.tags = ws, tags

    def __aiter__(self):
        return self

    async def __anext__(self):
        ws = self.ws
        while ws is not None and ws is self.ws:
            if self.pending:
                return self.pending.popleft()
            try:
                msg = await receive(ws)
                if ws is not self.ws:  # Stopped or replaced while receiving.
                    break
                if msg.get('id') != _OPERATION_ID:
                    raise RuntimeError('Unexpected subscription ID')
                if msg['type'] == 'complete':
                    await self._finish(ws)
                    break
                if msg['type'] != 'next' or msg['payload'].get('errors'):
                    raise RuntimeError(f"GraphQL subscription failed: {msg.get('payload')}")
                reply = msg['payload']['data']['acceleratorData']
                self.pending.extend(decode(reply, self.tags))
            except Exception:
                # A reply timeout cancels recv, not the subscription. On a
                # terminal error close only the socket this reader observed.
                if ws is self.ws and await self._finish(ws):
                    raise
                break
        raise StopAsyncIteration

    async def _finish(self, ws):
        async with self._lifecycle:
            if ws is not self.ws:
                return False
            await self._close(send_complete=False)
            return True

    async def replies(self, tmo=None):
        while True:
            try:
                item = await asyncio.wait_for(self.__anext__(), tmo)
            except StopAsyncIteration:
                return
            yield item

    async def _close(self, *, send_complete):
        # Called under the lifecycle lock. Detach before yielding so an old
        # reader cannot deliver stale samples or close a replacement socket.
        ws, self.ws = self.ws, None
        self.tags = ()
        self.pending.clear()
        if ws is not None:
            from websockets.exceptions import ConnectionClosed
            try:
                if send_complete:
                    await ws.send(json.dumps({'type': 'complete', 'id': _OPERATION_ID}))
            except ConnectionClosed:
                pass
            finally:
                await ws.close()

    async def stop(self):
        async with self._lifecycle:
            await self._close(send_complete=True)

    _shutdown = stop
