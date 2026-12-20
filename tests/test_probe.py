import asyncio
import json
import logging
from contextlib import asynccontextmanager

import pytest

from acsys import Connection, _probe


PROTOCOL = 'graphql-transport-ws'
DRF = 'X:SYNTHETIC@I'
PRIVATE = 'do-not-print-this'


@pytest.fixture(autouse=True)
def no_fallback(monkeypatch):
    async def unexpected(*args, **kwargs):
        pytest.fail('probe must not open an ACNET connection')

    monkeypatch.setattr(Connection, 'create', unexpected)
    monkeypatch.delenv('ACSYS_GRAPHQL_URL', raising=False)


@asynccontextmanager
async def server(handler, *, subprotocols=(PROTOCOL,), **kwargs):
    serve = pytest.importorskip('websockets.asyncio.server').serve
    async with serve(handler, '127.0.0.1', 0, subprotocols=subprotocols, **kwargs) as listener:
        yield 'ws://127.0.0.1:' + str(listener.sockets[0].getsockname()[1])


async def run_probe(monkeypatch, url, drf=None):
    monkeypatch.setenv('ACSYS_GRAPHQL_URL', url)
    return await asyncio.wait_for(asyncio.to_thread(_probe.probe, drf), 3)


@pytest.mark.parametrize('url', [
    None, '', ' ', 'https://example.invalid', 'ws://example.invalid',
    'ws://127.0.0.1.example.invalid', 'wss:///missing-host', 'wss://host:0',
    'wss://host:65536', 'wss://host:', 'wss://[::1]extra',
    'wss://host/path?', 'wss://host/path#', f'wss://host/?{PRIVATE}',
    f'wss://user:{PRIVATE}@host/path', 'wss://@host', 'ws://localhost\\@other',
    'ws://127.0.0.1/\tpath',
])
def test_rejects_endpoint_before_connect(monkeypatch, capsys, url):
    def unexpected():
        pytest.fail('invalid endpoint must be rejected before connecting')

    monkeypatch.setattr(_probe, '_connector', unexpected)
    if url is not None:
        monkeypatch.setenv('ACSYS_GRAPHQL_URL', url)
    assert _probe.probe() != 0
    output = capsys.readouterr()
    assert output.err and PRIVATE not in output.err
    assert not output.out


def test_unsupported_websockets_version_fails_closed(monkeypatch, capsys):
    websockets = pytest.importorskip('websockets')
    monkeypatch.setattr(websockets, '__version__', '16.0')
    monkeypatch.setenv('ACSYS_GRAPHQL_URL', 'ws://127.0.0.1:1')
    assert _probe.probe() != 0
    assert 'requires websockets 15 to block redirects' in capsys.readouterr().err


@pytest.mark.parametrize('endpoint,proxy,expected_dial', [
    ('wss://example.invalid/probe', 'http://proxy.invalid:8080', ('proxy.invalid', 8080)),
    ('wss://example.invalid/probe', None, ('example.invalid', 443)),
    ('wss://localhost/probe', None, ('localhost', 443)),
    ('wss://127.0.0.2/probe', None, ('127.0.0.2', 443)),
    ('wss://[::1]/probe', None, ('::1', 443)),
    ('ws://localhost/probe', None, ('127.0.0.1', 80)),
    ('ws://127.0.0.1/probe', None, ('127.0.0.1', 80)),
    ('ws://[::1]/probe', None, ('::1', 80)),
])
def test_proxy_routing(monkeypatch, capsys, endpoint, proxy, expected_dial):
    client = pytest.importorskip('websockets.asyncio.client')
    lookups = []
    dials = []

    def get_proxy(uri):
        lookups.append(uri.host)
        return proxy

    async def dial(self, factory, host, port, **kwargs):
        dials.append((host, port))
        raise OSError(PRIVATE)

    monkeypatch.setattr(client, 'get_proxy', get_proxy)
    monkeypatch.setattr(asyncio.BaseEventLoop, 'create_connection', dial)
    monkeypatch.setenv('ACSYS_GRAPHQL_URL', endpoint)
    assert _probe.probe() == 1
    assert lookups == (['example.invalid'] if 'example.invalid' in endpoint else [])
    assert dials == [expected_dial]
    output = capsys.readouterr()
    assert not output.out
    assert output.err == 'acsys: GraphQL check failed.\n'


async def initialize(ws):
    assert ws.subprotocol == PROTOCOL
    assert 'Authorization' not in ws.request.headers
    assert 'Cookie' not in ws.request.headers
    assert json.loads(await ws.recv()) == {'type': 'connection_init'}
    await ws.send('{"type":"connection_ack"}')


@pytest.mark.asyncio
async def test_network_ack_without_subscription(monkeypatch, capsys, caplog):
    messages = []

    async def handler(ws):
        assert ws.request.path == '/' + PRIVATE
        assert ws.subprotocol == PROTOCOL
        messages.append(json.loads(await ws.recv()))
        await ws.send(json.dumps({'type': 'ping', 'payload': PRIVATE}))
        messages.append(json.loads(await ws.recv()))
        await ws.send('{"type":"connection_ack"}')
        messages.extend([json.loads(message) async for message in ws])

    caplog.set_level(logging.DEBUG, logger='websockets.client')
    async with server(handler, logger=logging.Logger('test.server')) as url:
        # A configured proxy must not receive any traffic or credentials.
        monkeypatch.setenv('ws_proxy', 'http://fake-user:fake-pass@127.0.0.1:1')
        monkeypatch.setenv('no_proxy', '')
        assert await run_probe(monkeypatch, url.replace('127.0.0.1', 'localhost') + '/' + PRIVATE) == 0
    assert messages == [{'type': 'connection_init'}, {'type': 'pong', 'payload': PRIVATE}]
    assert PRIVATE not in caplog.text
    assert capsys.readouterr().out == 'GraphQL connection acknowledged.\n'


@pytest.mark.asyncio
@pytest.mark.parametrize('read', [None, DRF])
@pytest.mark.parametrize('same_origin', [True, False])
async def test_rejects_redirect_without_following(monkeypatch, capsys, read, same_origin):
    paths = []

    async def handler(ws):
        # Permit a buggy client to finish its check so the path assertions
        # detect a follow rather than relying on an unreachable destination.
        await initialize(ws)
        await ws.wait_closed()

    async def destination_request(conn, request):
        paths.append(request.path)

    async with server(handler, process_request=destination_request) as target:
        async def redirect(conn, request):
            paths.append(request.path)
            if request.path != '/probe':
                return None
            response = conn.respond(302, PRIVATE)
            response.headers['Location'] = ('' if same_origin else target) + '/' + PRIVATE
            return response

        async with server(handler, process_request=redirect) as url:
            assert await run_probe(monkeypatch, url + '/probe', read) != 0
    assert paths == ['/probe']
    output = capsys.readouterr()
    assert 'redirect' in output.err and PRIVATE not in output.err


@pytest.mark.asyncio
@pytest.mark.parametrize('result', [
    {'__typename': 'Text', 'textValue': PRIVATE},
    {'__typename': 'StatusReply', 'status': -255},
    None,  # Server completes without a reading.
])
async def test_one_dpm_acquisition(monkeypatch, capsys, result):
    operations = []

    async def handler(ws):
        await initialize(ws)
        operation = json.loads(await ws.recv())
        operations.append(operation)
        op_id = operation['id']
        if result is None:
            await ws.send(json.dumps({'id': op_id, 'type': 'complete'}))
        else:
            await ws.send(json.dumps({'id': op_id, 'type': 'next', 'payload': {'data': {
                'acceleratorData': {'refId': 0, 'data': [{'timestamp': 1, 'result': result}]},
            }}}))
        operations.extend([json.loads(message) async for message in ws])

    async with server(handler) as url:
        status = await run_probe(monkeypatch, url, DRF)
    operation = operations[0]
    assert operation['type'] == 'subscribe'
    assert operation['payload']['query'].startswith('subscription ')
    assert operation['payload']['variables'] == {'drfs': [DRF]}
    assert operations[1:] == ([] if result is None else [{'id': operation['id'], 'type': 'complete'}])
    output = capsys.readouterr()
    assert PRIVATE not in output.out + output.err and DRF not in output.out + output.err
    assert (status == 0) == (result is not None and result['__typename'] == 'Text')


@pytest.mark.asyncio
async def test_periodic_probe_stops_after_first_reply(monkeypatch, capsys):
    drf = 'X:SYNTHETIC@p,50'  # 20 Hz (50 ms period).
    connections = []
    operations = []
    closed = asyncio.Event()

    async def handler(ws):
        connections.append(ws)
        await initialize(ws)
        operation = json.loads(await ws.recv())
        operations.append(operation)
        # Burst separate replies without waiting for the client or sending a
        # server-side complete. Later statuses must not alter the result.
        for timestamp, result in [
            (1000, {'__typename': 'Text', 'textValue': PRIVATE}),
            (1050, {'__typename': 'StatusReply', 'status': -255}),
            (1100, {'__typename': 'StatusReply', 'status': -256}),
        ]:
            await ws.send(json.dumps({'id': operation['id'], 'type': 'next', 'payload': {'data': {
                'acceleratorData': {'refId': 0, 'data': [{'timestamp': timestamp, 'result': result}]},
            }}}))
        operations.extend([json.loads(message) async for message in ws])
        closed.set()

    async with server(handler) as url:
        assert await run_probe(monkeypatch, url, drf) == 0
        await asyncio.wait_for(closed.wait(), 1)

    assert len(connections) == 1
    subscribe, complete = operations  # No additional subscriptions or polling.
    assert subscribe['type'] == 'subscribe'
    assert subscribe['payload']['variables'] == {'drfs': [drf]}
    assert complete == {'id': subscribe['id'], 'type': 'complete'}
    output = capsys.readouterr()
    assert output.out == 'DPM reading received.\n'
    assert not output.err


@pytest.mark.asyncio
async def test_http_upgrade_timeout_closes_socket(monkeypatch, capsys):
    pytest.importorskip('websockets.asyncio.client')
    monkeypatch.setattr(_probe, '_TIMEOUT', 0.3)
    closed = asyncio.Event()
    paths = []

    async def handler(reader, writer):
        try:
            paths.append((await reader.readuntil(b'\r\n\r\n')).splitlines()[0])
            assert await reader.read() == b''
            closed.set()
        finally:
            writer.close()
            await writer.wait_closed()

    async with await asyncio.start_server(handler, '127.0.0.1', 0) as listener:
        url = 'ws://127.0.0.1:' + str(listener.sockets[0].getsockname()[1])
        assert await run_probe(monkeypatch, url + '/probe') != 0
        await asyncio.wait_for(closed.wait(), 1)
    assert paths == [b'GET /probe HTTP/1.1']
    assert 'timed out' in capsys.readouterr().err


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['no-protocol', 'reject-ack', 'no-ack', 'no-reading', 'error'])
async def test_failed_probe_closes_without_retry(monkeypatch, capsys, failure):
    connections = []
    closed = []
    monkeypatch.setattr(_probe, '_TIMEOUT', 0.3)
    monkeypatch.setattr(_probe, '_CLOSE_TIMEOUT', 0.2)

    read = DRF if failure in ('no-reading', 'error') else None

    async def handler(ws):
        connections.append(ws)
        if read is not None:
            await initialize(ws)
            op = json.loads(await ws.recv())
            assert op['type'] == 'subscribe'
            if failure == 'error':
                await ws.send(json.dumps({'type': 'error', 'id': op['id'], 'payload': [PRIVATE]}))
            else:
                assert json.loads(await ws.recv())['type'] == 'complete'
        elif failure != 'no-protocol':
            assert json.loads(await ws.recv()) == {'type': 'connection_init'}
            if failure == 'reject-ack':
                await ws.send(json.dumps({'type': 'connection_error', 'payload': PRIVATE}))
        await ws.wait_closed()
        closed.append(ws)

    async with server(handler, subprotocols=None if failure == 'no-protocol' else (PROTOCOL,)) as url:
        assert await run_probe(monkeypatch, url, read) != 0
    assert len(connections) == 1 and closed == connections
    output = capsys.readouterr()
    assert not output.out and PRIVATE not in output.err
    if failure in ('no-reading', 'no-ack'):
        assert 'timed out' in output.err
