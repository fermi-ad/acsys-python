import asyncio
import json
import subprocess
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import pytest

import acsys
from acsys._graphql import SubscriptionConnection, decode
from acsys.dpm import DPM, DPMContext, ItemData, ItemStatus, dpm_protocol


PROTOCOL = 'graphql-transport-ws'


def decode_sample(result, *, timestamp=1700000000.125):
    reply = {'refId': 1, 'data': [{'timestamp': timestamp, 'result': result}]}
    item, = decode(reply, (42, -7))
    return item


def legacy_item(msg):
    # Supply an already-decoded protocol reply, as the legacy translator expects.
    dpm = DPM.__new__(DPM)
    dpm.meta = {}
    msg.ref_id = -7
    msg.timestamp = 1700000000125  # Legacy wire timestamps are milliseconds.
    return dpm._xlat_reply(msg)


@pytest.mark.parametrize('kind,field,wire,legacy_value', [
    ('Scalar', 'scalarValue', 42, 42.0),
    ('ScalarArray', 'scalarArrayValue', [3, -1.25, 3, 0], [3.0, -1.25, 3.0, 0.0]),
    ('ScalarArray', 'scalarArrayValue', [], []),
    ('Raw', 'rawValue', [0, 128, 255, 0], b'\x00\x80\xff\x00'),
    ('Raw', 'rawValue', [], b''),
    ('Text', 'textValue', '  µ雪\x00\n', '  µ雪\x00\n'),
    ('Text', 'textValue', '', ''),
    ('TextArray', 'textArrayValue', ['雪', '', '雪', '  µ '], ['雪', '', '雪', '  µ ']),
    ('TextArray', 'textArrayValue', [], []),
])
def test_reading_matches_legacy(kind, field, wire, legacy_value):
    msg = getattr(dpm_protocol, f'{kind}_reply')()
    msg.data = legacy_value
    legacy = legacy_item(msg)
    reading = decode_sample({'__typename': kind, field: wire})

    assert type(reading) is ItemData
    assert reading.is_reading_for(-7) and not reading.is_status
    assert (reading.tag, reading.stamp) == (legacy.tag, legacy.stamp)
    assert reading.stamp.tzinfo is timezone.utc
    assert type(reading.data) is type(legacy.data)
    assert reading.data == legacy.data
    if isinstance(legacy.data, list):
        assert [type(value) for value in reading.data] == [type(value) for value in legacy.data]
    assert reading.meta == legacy.meta == {}
    assert reading.micros is legacy.micros is None


@pytest.mark.parametrize('timestamp,expected', [
    (1700000000.0000255, datetime(2023, 11, 14, 22, 13, 20, 26, tzinfo=timezone.utc)),
    (-0.000001, datetime(1969, 12, 31, 23, 59, 59, 999999, tzinfo=timezone.utc)),
])
def test_reading_timestamp_preserves_available_microseconds(timestamp, expected):
    reading = decode_sample({'__typename': 'Scalar', 'scalarValue': 1.0}, timestamp=timestamp)
    assert reading.stamp == expected
    assert reading.stamp.tzinfo is timezone.utc


@pytest.mark.parametrize('facility,code', [(1, -1), (255, -1), (1, 0), (1, 2)])
def test_device_status_matches_legacy(facility, code):
    msg = dpm_protocol.Status_reply()
    msg.status = facility + code * 256  # extapi's device status packing.
    legacy = legacy_item(msg)
    item = decode_sample({'__typename': 'StatusReply', 'status': msg.status})

    assert type(item) is ItemStatus
    assert item.is_status_for(-7) and not item.is_reading
    assert (item.tag, item.status) == (legacy.tag, legacy.status)
    assert (item.status.facility, item.status.err_code) == (facility, code)


@pytest.mark.parametrize('result,field', [
    ({'__typename': 'Scalar', 'scalarValue': None}, 'scalarValue'),
    ({'__typename': 'ScalarArray', 'scalarArrayValue': [1.0, None, 2.0]},
     r'scalarArrayValue\[1\]'),
    ({'__typename': 'Scalar', 'scalarValue': float('nan')}, 'scalarValue'),
    ({'__typename': 'Scalar', 'scalarValue': float('inf')}, 'scalarValue'),
    ({'__typename': 'Scalar', 'scalarValue': float('-inf')}, 'scalarValue'),
])
def test_unsupported_floats_fail_clearly(result, field):
    with pytest.raises(ValueError, match=rf'{field}.*non-finite'):
        decode_sample(result)


def test_decode_rejects_entire_batch_if_a_later_sample_is_unsupported():
    reply = {'refId': 0, 'data': [
        {'timestamp': 1, 'result': {'__typename': 'Scalar', 'scalarValue': 42}},
        {'timestamp': 2, 'result': {'__typename': 'Scalar', 'scalarValue': None}},
    ]}
    with pytest.raises(ValueError, match='scalarValue.*non-finite'):
        decode(reply, (7,))


def test_structured_reading_has_no_legacy_mapping():
    # StructData is in the union, but extapi does not translate legacy
    # basic-status blocks and the subscription only selects __typename here.
    with pytest.raises(NotImplementedError, match='Unsupported reading: StructData'):
        decode_sample({'__typename': 'StructData'})


@asynccontextmanager
async def local_server(monkeypatch, handler, protocols=(PROTOCOL,)):
    serve = pytest.importorskip('websockets.asyncio.server').serve

    async def no_legacy_connection(*args, **kwargs):
        pytest.fail('GraphQL opt-in must not open an ACNET connection')

    monkeypatch.setattr(acsys.Connection, 'create', no_legacy_connection)
    monkeypatch.setenv('no_proxy', '127.0.0.1')
    async with serve(handler, '127.0.0.1', 0, subprotocols=protocols) as server:
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setenv('ACSYS_GRAPHQL_URL', f'ws://127.0.0.1:{port}/acsys/s')
        yield


async def run_client(main, **kwargs):
    async def bounded(con, **kwargs):
        return await asyncio.wait_for(main(con, **kwargs), 3)

    if sys.version_info >= (3, 14):
        return await acsys.run_client_async(bounded, **kwargs)
    return acsys.run_client(bounded, **kwargs)


async def subscribe(ws, drfs):
    assert ws.request.path == '/acsys/s'
    assert ws.subprotocol == PROTOCOL
    assert json.loads(await ws.recv()) == {'type': 'connection_init'}
    await ws.send('{"type":"connection_ack"}')
    op = json.loads(await ws.recv())
    assert op['type'] == 'subscribe'
    query = op['payload']['query']
    assert query.startswith('subscription ')
    assert 'acceleratorData(drfs: $drfs)' in query
    assert op['payload']['variables'] == {'drfs': drfs}
    return op['id']


async def send_readings(ws, op_id, index, *results):
    data = [{'timestamp': 1.234567, 'result': {'__typename': kind, field: value}}
            for kind, field, value in results]
    await ws.send(json.dumps({'id': op_id, 'type': 'next', 'payload': {
        'data': {'acceleratorData': {'refId': index, 'data': data}}}}))


@pytest.mark.asyncio
async def test_subscription(monkeypatch):
    event_drf = 'M:OUTTMP[0]@p,1000'

    async def handler(ws):
        op = await subscribe(ws, [event_drf, 'B', event_drf])
        await ws.send('{"type":"ping","payload":{"heartbeat":1}}')
        assert json.loads(await ws.recv()) == {'type': 'pong', 'payload': {'heartbeat': 1}}
        await send_readings(ws, op, 2, ('Scalar', 'scalarValue', 42),
                            ('ScalarArray', 'scalarArrayValue', [1.5, 2.5]),
                            ('Text', 'textValue', 'ABC'),
                            ('TextArray', 'textArrayValue', ['A', 'B']),
                            ('Raw', 'rawValue', [0, 128, 255]))
        await send_readings(ws, op, 1, ('StatusReply', 'status', -255))
        await ws.send(json.dumps({'type': 'complete', 'id': op}))
        await ws.wait_closed()

    async def main(con, *, tag):
        async with DPMContext(con) as dpm:
            assert await dpm.add_entries([(7, event_drf), (19, 'B'), (tag, event_drf)]) == []
            await dpm.start()
            items = [item async for item in dpm.replies(tmo=1)]
            *readings, status = items
            assert all(isinstance(r, ItemData) and r.is_reading_for(tag) for r in readings)
            assert [r.data for r in readings] == [42, [1.5, 2.5], 'ABC', ['A', 'B'], b'\x00\x80\xff']
            assert all(r.stamp.timestamp() == 1.234567 and r.meta == {} and r.micros is None
                       for r in readings)
            assert isinstance(status, ItemStatus) and status.is_status_for(19)
            assert status.status.value == -255
            assert dpm.get_entry(tag) == event_drf
            return 'callback result'

    async with local_server(monkeypatch, handler):
        assert await run_client(main, tag=-7) == 'callback result'


@pytest.mark.asyncio
async def test_edit_restart_stop_and_context_close(monkeypatch):
    seen = []
    expected = [['A', 'B'], ['C'], ['C']]
    completed = asyncio.Queue()

    async def handler(ws):
        index = len(seen)
        seen.append(index)
        op = await subscribe(ws, expected[index])
        await send_readings(ws, op, 0, ('Scalar', 'scalarValue', index),
                            ('Scalar', 'scalarValue', index + 10))
        message = json.loads(await ws.recv())
        await ws.wait_closed()
        completed.put_nowait(message == {'type': 'complete', 'id': op})

    async def main(con):
        async with DPMContext(con) as dpm:
            await dpm.add_entries([(7, 'A'), (19, 'B')])
            await dpm.start()
            await dpm.remove_entry(19)
            await dpm.add_entry(7, 'new')
            assert dpm.get_entry(7) == 'new'
            await dpm.clear_list()
            assert dpm.get_entry(7) is None
            await dpm.add_entry(51, 'C')
            first = await dpm.__anext__()
            assert (first.tag, first.data) == (7, 0)
            await dpm.start()  # Drops the unread sample from the previous batch.
            assert await completed.get()
            second = await dpm.__anext__()
            assert (second.tag, second.data) == (51, 1)
            await dpm.stop()
            assert await completed.get()
            await dpm.stop()
            with pytest.raises(StopAsyncIteration):
                await dpm.__anext__()
            await dpm.start()
            third = await dpm.__anext__()
            assert (third.tag, third.data) == (51, 2)
        assert await completed.get()

    async with local_server(monkeypatch, handler):
        await run_client(main)
    assert seen == [0, 1, 2]


@pytest.mark.asyncio
@pytest.mark.parametrize('message,error,match', [
    ({'type': 'next', 'payload': {'data': {'acceleratorData': {'refId': -1, 'data': [
        {'timestamp': 2, 'result': {'__typename': 'StatusReply', 'status': -1}}
    ]}}}}, RuntimeError, 'stream.*status.*-1'),
    ({'type': 'next', 'payload': {'data': {'acceleratorData': {'refId': 0, 'data': [
        {'timestamp': 1, 'result': {'__typename': 'Scalar', 'scalarValue': 42}},
        {'timestamp': 2, 'result': {'__typename': 'ScalarArray', 'scalarArrayValue': [1, None]}},
    ]}}}}, ValueError, r'scalarArrayValue\[1\].*non-finite'),
    ({'type': 'error', 'payload': [{'message': 'resolver failed'}]}, RuntimeError, 'resolver failed'),
    ({'type': 'next', 'payload': {'errors': [{'message': 'upstream unavailable'}],
                                  'data': None}}, RuntimeError, 'upstream unavailable'),
    ({'type': 'next', 'payload': {'data': {'acceleratorData': {'refId': 1, 'data': []}}}},
     RuntimeError, 'reference index'),
])
async def test_terminal_failure_closes_before_context_exit(monkeypatch, message, error, match):
    closed = asyncio.Event()

    async def handler(ws):
        op = await subscribe(ws, ['A'])
        await ws.send(json.dumps({'id': op, **message}))
        await ws.wait_closed()
        closed.set()

    async def main(con):
        async with DPMContext(con) as dpm:
            await dpm.add_entry(7, 'A')
            await dpm.start()
            with pytest.raises(error, match=match):
                await dpm.__anext__()
            await asyncio.wait_for(closed.wait(), 1)
            with pytest.raises(StopAsyncIteration):
                await dpm.__anext__()

    async with local_server(monkeypatch, handler):
        await run_client(main)


@pytest.mark.asyncio
async def test_reply_timeout_keeps_subscription_usable(monkeypatch):
    ready = asyncio.Event()

    async def handler(ws):
        op = await subscribe(ws, ['A'])
        await ready.wait()
        await send_readings(ws, op, 0, ('Scalar', 'scalarValue', 42))
        await ws.wait_closed()

    async def main(con):
        async with DPMContext(con) as dpm:
            await dpm.add_entry(7, 'A')
            await dpm.start()
            with pytest.raises(asyncio.TimeoutError):
                await dpm.replies(tmo=.01).__anext__()
            ready.set()
            async for item in dpm.replies(tmo=1):
                assert item.data == 42
                break

    async with local_server(monkeypatch, handler):
        await run_client(main)


@pytest.mark.asyncio
async def test_cancel_start_then_restart(monkeypatch):
    initialized = asyncio.Event()
    closed = asyncio.Event()

    async def handler(ws):
        if not initialized.is_set():
            assert json.loads(await ws.recv()) == {'type': 'connection_init'}
            initialized.set()
            await ws.wait_closed()
            closed.set()
        else:
            op = await subscribe(ws, ['A'])
            await send_readings(ws, op, 0, ('Scalar', 'scalarValue', 42))
            await ws.wait_closed()

    async def main(con):
        async with DPMContext(con) as dpm:
            await dpm.add_entry(7, 'A')
            starting = asyncio.create_task(dpm.start())
            await asyncio.wait_for(initialized.wait(), 1)
            starting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await starting
            await asyncio.wait_for(closed.wait(), 1)
            await dpm.start()
            assert (await dpm.__anext__()).data == 42

    async with local_server(monkeypatch, handler):
        await run_client(main)


@pytest.mark.asyncio
async def test_repeated_subscription_bursts_and_cancellation(monkeypatch):
    cycles, frames, batch_size = 6, 8, 4
    tags = (51, -7)
    drfs = ['A', 'B']
    waiting = asyncio.Queue()
    closed = asyncio.Queue()
    connections = []

    async def handler(ws):
        cycle = len(connections)
        connections.append(cycle)
        op = await subscribe(ws, drfs)
        for frame in range(frames):
            base = (cycle * frames + frame) * batch_size
            await send_readings(ws, op, frame % len(tags), *(
                ('Scalar', 'scalarValue', base + sample) for sample in range(batch_size)
            ))
        # The pull-based reader can only answer this after draining the burst
        # and requesting another item. No further readings are sent.
        await ws.send(json.dumps({'type': 'ping', 'payload': {'cycle': cycle}}))
        assert json.loads(await ws.recv()) == {'type': 'pong', 'payload': {'cycle': cycle}}
        waiting.put_nowait(cycle)
        complete = json.loads(await ws.recv())
        await ws.wait_closed()
        closed.put_nowait((cycle, complete, op, ws.close_code))

    async def consume(con, cycle):
        async with DPMContext(con) as dpm:
            await dpm.add_entries(zip(tags, drfs))
            await dpm.start()
            for frame in range(frames):
                for sample in range(batch_size):
                    item = await dpm.__anext__()
                    value = (cycle * frames + frame) * batch_size + sample
                    assert (item.tag, item.data) == (tags[frame % len(tags)], value)
            unexpected = await dpm.__anext__()
            pytest.fail(f'Unexpected reading after burst: {unexpected!r}')

    async def main(con):
        for cycle in range(cycles):
            consumer = asyncio.create_task(consume(con, cycle))
            try:
                assert await waiting.get() == cycle
            finally:
                consumer.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await consumer
            # Verify client-initiated cleanup before starting a replacement
            # connection or letting the server context close the socket.
            ended, complete, op, code = await closed.get()
            assert ended == cycle
            assert complete == {'type': 'complete', 'id': op}
            assert code == 1000

    async with local_server(monkeypatch, handler):
        await run_client(main)
    assert connections == list(range(cycles))


@pytest.mark.asyncio
async def test_restart_wakes_reader_without_delivering_replacement_data(monkeypatch):
    reading = asyncio.Event()
    initialized = False

    async def handler(ws):
        nonlocal initialized
        op = await subscribe(ws, ['A'])
        if not initialized:
            initialized = True
            await ws.send('{"type":"ping"}')
            assert json.loads(await ws.recv()) == {'type': 'pong'}
            reading.set()
        else:
            await send_readings(ws, op, 0, ('Scalar', 'scalarValue', 42))
        await ws.wait_closed()

    async def main(con):
        async with DPMContext(con) as dpm:
            await dpm.add_entry(7, 'A')
            await dpm.start()
            reader = asyncio.create_task(dpm.__anext__())
            await asyncio.wait_for(reading.wait(), 1)
            await dpm.start()
            with pytest.raises(StopAsyncIteration):
                await reader
            assert (await dpm.__anext__()).data == 42

    async with local_server(monkeypatch, handler):
        await run_client(main)


@pytest.mark.asyncio
async def test_missing_subprotocol_closes_socket(monkeypatch):
    closed = asyncio.Event()

    async def handler(ws):
        await ws.wait_closed()
        closed.set()

    async def main(con):
        async with DPMContext(con) as dpm:
            await dpm.add_entry(7, 'A')
            with pytest.raises(RuntimeError, match='protocol not negotiated'):
                await dpm.start()
            await asyncio.wait_for(closed.wait(), 1)
            with pytest.raises(StopAsyncIteration):
                await dpm.__anext__()

    async with local_server(monkeypatch, handler, protocols=None):
        await run_client(main)


@pytest.mark.asyncio
@pytest.mark.parametrize('code,error_name', [(1000, 'ConnectionClosedOK'),
                                            (1011, 'ConnectionClosedError')])
async def test_transport_disconnect_drains_readings_then_allows_restart(
    monkeypatch, code, error_name,
):
    errors = pytest.importorskip('websockets.exceptions')
    client = pytest.importorskip('websockets.asyncio.client')
    connect = client.connect
    attempts = 0
    subscriptions = 0
    first_read = asyncio.Event()
    closed = asyncio.Event()
    reason = 'closed without GraphQL complete'

    def counted_connect(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        return connect(*args, **kwargs)

    monkeypatch.setattr(client, 'connect', counted_connect)

    async def handler(ws):
        nonlocal subscriptions
        subscriptions += 1
        if subscriptions == 1:
            op = await subscribe(ws, ['A'])
            await send_readings(ws, op, 0, ('Scalar', 'scalarValue', 10),
                                ('Scalar', 'scalarValue', 11),
                                ('Scalar', 'scalarValue', 12))
            await asyncio.wait_for(first_read.wait(), 1)
            await ws.close(code=code, reason=reason)
            closed.set()
        else:
            assert subscriptions == 2
            op = await subscribe(ws, ['B', 'C'])
            await send_readings(ws, op, 1, ('Scalar', 'scalarValue', 20))
            await send_readings(ws, op, 0, ('Scalar', 'scalarValue', 21))
            await ws.send(json.dumps({'type': 'complete', 'id': op}))
            await ws.wait_closed()

    async def main(con):
        async with DPMContext(con) as dpm:
            await dpm.add_entry(7, 'A')
            await dpm.start()
            await dpm.remove_entry(7)
            await dpm.add_entries([(19, 'B'), (51, 'C')])

            first = await dpm.__anext__()
            assert (first.tag, first.data) == (7, 10)
            # The two unread samples from this batch are buffered at close.
            first_read.set()
            await asyncio.wait_for(closed.wait(), 1)
            for value in (11, 12):
                item = await dpm.__anext__()
                assert (item.tag, item.data) == (7, value)
            with pytest.raises(getattr(errors, error_name)) as failure:
                await dpm.__anext__()
            assert failure.value.rcvd is not None
            assert (failure.value.rcvd.code, failure.value.rcvd.reason) == (code, reason)
            with pytest.raises(StopAsyncIteration):
                await dpm.__anext__()
            assert (attempts, subscriptions) == (1, 1)

            await dpm.start()
            assert [(item.tag, item.data) async for item in dpm.replies(tmo=1)] == [
                (51, 20), (19, 21)]

    async with local_server(monkeypatch, handler):
        await run_client(main)
    assert (attempts, subscriptions) == (2, 2)


@pytest.mark.asyncio
async def test_rejects_unsupported_options_without_connecting(monkeypatch):
    pytest.importorskip('websockets.asyncio.client')

    async def no_connection(*args, **kwargs):
        pytest.fail('Unsupported options must not attempt a connection')

    monkeypatch.setenv('ACSYS_GRAPHQL_URL', 'ws://127.0.0.1:1/acsys/s')
    monkeypatch.setattr(acsys.Connection, 'create', no_connection)
    monkeypatch.setattr('websockets.asyncio.client.connect', no_connection)

    async def main(con):
        with pytest.raises(NotImplementedError, match='DPM node'):
            DPMContext(con, dpm_node='NODE')
        async with DPMContext(con) as dpm:
            assert not dpm.can_set
            with pytest.raises(NotImplementedError, match='model'):
                await dpm.start(model='MODEL')
            with pytest.raises(NotImplementedError, match='read-only'):
                await dpm.enable_settings()
            with pytest.raises(NotImplementedError, match='read-only'):
                await dpm.apply_settings([])
            with pytest.raises(ValueError, match='No devices'):
                await dpm.start()
            with pytest.raises(ValueError):
                await dpm.add_entries([(7, 'A'), (19, None)])
            assert dpm.get_entry(7) is None

    await run_client(main)


@pytest.fixture
def disconnected_graphql(monkeypatch):
    client = pytest.importorskip('websockets.asyncio.client')

    def no_connection(*args, **kwargs):
        pytest.fail('Rejected historical requests must not attempt a connection')

    monkeypatch.setattr(acsys.Connection, 'create', no_connection)
    monkeypatch.setattr(client, 'connect', no_connection)
    return SubscriptionConnection('ws://127.0.0.1:1/acsys/s')


@pytest.mark.asyncio
@pytest.mark.parametrize('drf', [
    'M:OUTTMP<-LOGGER:1700000000000:1700000001000',
    'G:AMANDA@P,30000,TRUE<-LOGGER:1700000000000:1700000001000:MCR',
    'G:AMANDA@P,30000,TRUE<-LOGGERSINGLE:1700000000000:1000:MCR',
    'G:AMANDA@P,30000,TRUE<-LOGGERSINGLE:1700000000000:1000',
    'G:AMANDA@P,30000,TRUE<-LOGGERDURATION:3600000:MCR',  # Wiki example.
    'G:AMANDA@P,30000,TRUE<-LOGGERDURATION:3600000',
    'M:OUTTMP[0]@e,23 <-OTHER',
    'M:OUTTMP<',  # Rust strips at the first '<', even without a full suffix.
])
async def test_rejects_source_drfs_during_registration(disconnected_graphql, drf):
    async with DPMContext(disconnected_graphql) as dpm:
        await dpm.add_entry(7, 'M:OUTTMP@I')
        with pytest.raises(NotImplementedError, match='source'):
            await dpm.add_entry(7, drf)
        assert dpm.get_entry(7) == 'M:OUTTMP@I'

        with pytest.raises(NotImplementedError, match='source'):
            await dpm.add_entries([(7, 'M:OUTTMP@p,1000'), (19, 'B'), (23, drf)])
        assert dpm.get_entry(7) == 'M:OUTTMP@I'
        assert dpm.get_entry(19) is None
        assert dpm.get_entry(23) is None
        assert [item async for item in dpm.replies(tmo=1)] == []


@pytest.mark.asyncio
@pytest.mark.parametrize('source', [
    'LOGGER:1700000000000:1700000001000:MCR',
    'LOGGERSINGLE:1700000000000:1000:MCR',
    'LOGGERDURATION:3600000:MCR',  # Wiki example: dpm.start('LOGGERDURATION:3600000:MCR')
])
async def test_rejects_positional_history_source_at_start(disconnected_graphql, source):
    async with DPMContext(disconnected_graphql) as dpm:
        drf = 'G:AMANDA@P,30000,TRUE'
        await dpm.add_entry(7, drf)
        # The current start argument is a model, not a default source.
        with pytest.raises(NotImplementedError, match='model'):
            await dpm.start(source)
        assert dpm.get_entry(7) == drf
        assert [item async for item in dpm.replies(tmo=1)] == []


@pytest.mark.asyncio
@pytest.mark.parametrize('drf', [
    'M:OUTTMP.STATUS', 'M:OUTTMP.basic_status@I', 'M:OUTTMP.STS[0].ALL',
    'M:OUTTMP.PRBSTS', 'M|OUTTMP', 'M|OUTTMP{0:3}.all@e,23', 'M|OUTTMP.ALL  \t',
    'M:OUTTMP.ANALOG', 'M:OUTTMP.analog_alarm', 'M:OUTTMP.AA', 'M:OUTTMP.PRANAB',
    'M@OUTTMP@p,1000', 'M@OUTTMP[0].ALL',
    'M:OUTTMP.DIGITAL', 'M:OUTTMP.digital_alarm', 'M:OUTTMP.DA', 'M:OUTTMP.PRDABL',
    'M$OUTTMP@I', 'M$OUTTMP.ALL',
])
async def test_rejects_structured_drf_blocks_atomically(drf):
    async with DPMContext(SubscriptionConnection('ws://127.0.0.1:1/acsys/s')) as dpm:
        await dpm.add_entry(7, 'M:OUTTMP@I')
        with pytest.raises(NotImplementedError, match='structured.*ALL') as exc:
            await dpm.add_entry(7, drf)
        assert repr(drf) in str(exc.value)
        with pytest.raises(NotImplementedError, match='structured.*ALL'):
            await dpm.add_entries([(7, 'M:OUTTMP@p,1000'), (19, 'B'), (23, drf)])
        assert dpm.get_entry(7) == 'M:OUTTMP@I'
        assert dpm.get_entry(19) is None
        assert dpm.get_entry(23) is None


@pytest.mark.asyncio
async def test_registration_preserves_non_block_drfs():
    drfs = [
        'M:OUTTMP.STATUS.RAW', 'M|OUTTMP.RAW', 'M|OUTTMP[0].ON@e,23',
        'M:OUTTMP.STS.BIT_NAMES', 'M:OUTTMP.AA[0].MIN', 'M@OUTTMP.TEXT',
        'M:OUTTMP.DIGITAL.STATUS', 'M$OUTTMP.RAW',
        'M:OUTTMP@S,V:STATE.STATUS,1,0,=', 'beamline:monitor:far.STATUS',
    ]
    async with DPMContext(SubscriptionConnection('ws://127.0.0.1:1/acsys/s')) as dpm:
        assert await dpm.add_entries(enumerate(drfs)) == []
        assert [dpm.get_entry(tag) for tag in range(len(drfs))] == drfs


@pytest.mark.asyncio
@pytest.mark.parametrize('url', [None, ''])
async def test_legacy_is_default(monkeypatch, url):
    if url is None:
        monkeypatch.delenv('ACSYS_GRAPHQL_URL', raising=False)
    else:
        monkeypatch.setenv('ACSYS_GRAPHQL_URL', url)
    fake = object()

    async def create():
        return fake

    async def main(con):
        assert con is fake
        assert isinstance(DPMContext(con).dpm, DPM)
        return 'legacy'

    monkeypatch.setattr(acsys.Connection, 'create', create)
    assert await run_client(main) == 'legacy'


@pytest.fixture
def fake_legacy_connection(monkeypatch):
    monkeypatch.delenv('ACSYS_GRAPHQL_URL', raising=False)
    connection = object()

    async def create():
        return connection

    monkeypatch.setattr(acsys.Connection, 'create', create)
    return connection


def test_run_client_from_sync_code(fake_legacy_connection):
    async def main(con, *, value):
        assert con is fake_legacy_connection
        assert asyncio.get_running_loop().is_running()
        return value

    assert acsys.run_client(main, value=42) == 42


@pytest.mark.asyncio
async def test_run_client_async_uses_callers_task(fake_legacy_connection):
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()

    async def main(con, *, value):
        assert con is fake_legacy_connection
        assert asyncio.get_running_loop() is loop
        assert asyncio.current_task() is task
        return value

    assert await acsys.run_client_async(main, value=42) == 42


@pytest.mark.asyncio
async def test_run_client_async_propagates_cancellation(fake_legacy_connection):
    started = asyncio.Event()
    cleaned_up = asyncio.Event()

    async def main(con):
        try:
            started.set()
            await asyncio.Future()
        finally:
            cleaned_up.set()

    task = asyncio.create_task(acsys.run_client_async(main))
    try:
        await asyncio.wait_for(started.wait(), 3)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert cleaned_up.is_set()


@pytest.mark.skipif(sys.version_info < (3, 14), reason='Older Python supports nested run_client')
@pytest.mark.asyncio
async def test_run_client_in_running_loop_points_to_async_api(monkeypatch):
    async def unexpected(*args, **kwargs):
        pytest.fail('run_client must reject the call before opening a connection or running main')

    monkeypatch.delenv('ACSYS_GRAPHQL_URL', raising=False)
    monkeypatch.setattr(acsys.Connection, 'create', unexpected)
    with pytest.raises(RuntimeError, match=r'await acsys\.run_client_async\('):
        acsys.run_client(unexpected)


@pytest.mark.skipif(sys.version_info < (3, 14), reason='Older Python still uses nest_asyncio')
def test_import_on_314_does_not_patch_asyncio():
    subprocess.run([sys.executable, '-c', '''
import asyncio
import sys

run, task = asyncio.run, asyncio.Task
import acsys

assert asyncio.run is run
assert asyncio.Task is task
assert 'nest_asyncio' not in sys.modules
'''], check=True, timeout=10)


@pytest.mark.asyncio
async def test_acnet_stream_close_awaits_cancellation(monkeypatch):
    class Protocol:
        def pop_reqid(self, reqid):
            return [(reqid, 'NODE', acsys.status.Status(0), b'reply', False)]

        def add_handler(self, reqid, handler):
            pass

        def end(self):
            pass

    connection = acsys.Connection()
    connection.protocol = Protocol()
    cancelled = []

    async def make_request(*args):
        return 17

    async def ack_request(reqid):
        pass

    async def cancel(reqid):
        cancelled.append(reqid)

    monkeypatch.setattr(connection, '_mk_req', make_request)
    monkeypatch.setattr(connection, '_ack_request', ack_request)
    monkeypatch.setattr(connection, '_cancel', cancel)
    stream = connection.request_stream('TASK@NODE', b'request')
    try:
        assert await stream.__anext__() == ('NODE', b'reply')
    finally:
        await stream.aclose()
    assert cancelled == [17]
