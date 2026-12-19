"""Opt-in, read-only archive check for one scalar DRF; see docs/history.md."""

import argparse
import asyncio
import json
import os
import sys
from math import isfinite
from threading import Timer
from time import time

from acsys._graphql import _OPERATION_ID, _PROTOCOL, receive
from acsys._probe import _ProbeError, _WIRE_LOG, _connector, _validate_endpoint


DRF = 'M:OUTTMP@p,30000'
READ_TIMEOUT = 10
HARD_TIMEOUT = 15
MAX_SAMPLES = 16
QUERY = '''subscription History($drfs: [String!]!, $startTime: Float!, $endTime: Float!) {
  acceleratorData(drfs: $drfs, startTime: $startTime, endTime: $endTime) {
    refId data { timestamp result {
      __typename
      ... on Scalar { scalarValue }
      ... on StatusReply { status }
    } }
  }
}'''


class HistoryError(RuntimeError):
    pass


def finite_number(value, field):
    if type(value) not in (int, float):
        raise HistoryError(f'Expected a finite numeric {field}.')
    try:
        if isfinite(value):
            return value
    except OverflowError:
        pass
    raise HistoryError(f'Expected a finite numeric {field}.')


async def _subscribe(ws, start, end):
    if ws.subprotocol != _PROTOCOL:
        raise HistoryError('The server did not negotiate graphql-transport-ws.')
    await ws.send(json.dumps({'type': 'connection_init'}))
    if (await receive(ws))['type'] != 'connection_ack':
        raise HistoryError('The server did not acknowledge the GraphQL connection.')
    await ws.send(json.dumps({
        'id': _OPERATION_ID, 'type': 'subscribe',
        'payload': {'query': QUERY, 'variables': {
            'drfs': [DRF], 'startTime': start, 'endTime': end,
        }},
    }))

    samples = []
    while True:
        message = await receive(ws)
        if message.get('id') != _OPERATION_ID:
            raise HistoryError('Unexpected subscription ID.')
        if message['type'] == 'complete':
            return samples
        if message['type'] == 'error':
            raise HistoryError('The subscription returned a GraphQL error.')
        if message['type'] != 'next':
            raise HistoryError('Unexpected GraphQL message type.')
        payload = message['payload']
        if payload.get('errors'):
            raise HistoryError('The subscription returned a GraphQL error.')
        reply = payload['data']['acceleratorData']
        batch = reply['data']
        ref_id = reply['refId']
        if not isinstance(batch, list) or type(ref_id) is not int or ref_id not in (0, -1):
            raise HistoryError('Invalid history reply.')
        if len(samples) + len(batch) > MAX_SAMPLES:
            raise HistoryError(f'History sample limit exceeded ({MAX_SAMPLES}).')
        for sample in batch:
            result = sample['result']
            if result['__typename'] == 'StatusReply':
                status = result['status']
                if type(status) is not int:
                    raise HistoryError('Invalid ACNET status.')
                raise HistoryError(f'History returned ACNET status {status}.')
            if ref_id != 0 or result['__typename'] != 'Scalar':
                raise HistoryError('Expected a scalar history sample for the requested DRF.')
            stamp = finite_number(sample['timestamp'], 'timestamp')
            if not start <= stamp <= end:
                raise HistoryError('History timestamp is outside the requested interval.')
            if samples and stamp <= samples[-1][0]:
                raise HistoryError('History timestamps are not strictly increasing.')
            samples.append((stamp, finite_number(result['scalarValue'], 'scalar value')))
        if ref_id != 0:
            raise HistoryError('Invalid history reference index.')


async def read_history(endpoint):
    """Return validated (epoch seconds, scalar) pairs only after server completion."""
    dial_options = _validate_endpoint(endpoint)
    connect = _connector()  # Explicit endpoint only; reject redirects and bypass proxies.
    end = int(time()) - 300
    start = end - 120

    async def run():
        async with connect(
            endpoint, subprotocols=[_PROTOCOL], proxy=None, logger=_WIRE_LOG,
            open_timeout=READ_TIMEOUT, close_timeout=1, ping_interval=None,
            max_size=64 * 1024, **dial_options,
        ) as ws:
            try:
                return await _subscribe(ws, start, end)
            except (AttributeError, KeyError, TypeError, ValueError):
                raise HistoryError('Malformed GraphQL history response.') from None

    return await asyncio.wait_for(run(), READ_TIMEOUT)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--endpoint', required=True, help='Full GraphQL subscription WebSocket URL')
    args = parser.parse_args(argv)
    try:
        _validate_endpoint(args.endpoint)
    except ValueError:
        parser.error('Use a wss URL (ws only on loopback), without userinfo, query or fragment.')

    # A DNS lookup or transport cleanup can outlast asyncio cancellation.
    watchdog = Timer(HARD_TIMEOUT, os._exit, args=(124,))
    watchdog.daemon = True
    watchdog.start()
    try:
        samples = asyncio.run(read_history(args.endpoint))
    except asyncio.TimeoutError:
        print('History check timed out before completion.', file=sys.stderr)
        return 124
    except KeyboardInterrupt:
        return 130
    except (HistoryError, _ProbeError) as exc:
        print(f'History check failed: {exc}', file=sys.stderr)
        return 1
    except Exception as exc:
        # Don't echo the endpoint or raw server frames on transport failure.
        print(f'History check failed before completion ({type(exc).__name__}).', file=sys.stderr)
        return 1
    finally:
        watchdog.cancel()

    for stamp, value in samples:
        print(f'{DRF} timestamp={stamp} value={value}')
    if not samples:
        print('History complete: empty interval (0 samples).')
    else:
        print(f'History complete: {len(samples)} sample(s).')
    return 0


if __name__ == '__main__':
    sys.exit(main())
