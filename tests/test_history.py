import asyncio
import json
from importlib import util
from pathlib import Path

import pytest


NOW = 1_700_000_000
START = NOW - 420
END = NOW - 300
PROTOCOL = 'graphql-transport-ws'


@pytest.fixture
def history(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    path = root / 'examples' / 'history_check.py'
    if not path.is_file() and not (root / 'acsys').is_dir():
        pytest.skip('The installed-wheel test tree omits the source-only history example.')
    spec = util.spec_from_file_location('history_check', path)
    example = util.module_from_spec(spec)
    spec.loader.exec_module(example)
    monkeypatch.setattr(example, 'time', lambda: NOW + 0.75)
    return example


def batch(*timestamps):
    return {'type': 'next', 'payload': {'data': {'acceleratorData': {
        'refId': 0, 'data': [
            {'timestamp': stamp, 'result': {'__typename': 'Scalar', 'scalarValue': 12.5}}
            for stamp in timestamps
        ],
    }}}}


COMPLETE = {'type': 'complete'}


@pytest.fixture
def serve_history():
    serve = pytest.importorskip('websockets.asyncio.server').serve

    async def run(history, *frames, disconnect=False):
        operations = []

        async def handler(ws):
            assert ws.request.path == '/acsys/s'
            assert ws.subprotocol == PROTOCOL
            assert json.loads(await ws.recv()) == {'type': 'connection_init'}
            await ws.send('{"type":"connection_ack"}')
            op = json.loads(await ws.recv())
            operations.append(op)
            for frame in frames:
                await ws.send(json.dumps(dict(frame, id=op['id'])))
            if not disconnect:
                async for message in ws:
                    operations.append(json.loads(message))

        try:
            async with serve(handler, '127.0.0.1', 0, subprotocols=[PROTOCOL]) as server:
                port = server.sockets[0].getsockname()[1]
                url = f'ws://127.0.0.1:{port}/acsys/s'
                return await asyncio.wait_for(history.read_history(url), 3)
        finally:
            op, = operations  # No second subscription or live fallback.
            assert op['type'] == 'subscribe'
            query = ' '.join(op['payload']['query'].split())
            assert query.startswith('subscription ')
            assert '($drfs: [String!]!, $startTime: Float!, $endTime: Float!)' in query
            assert 'acceleratorData(drfs: $drfs, startTime: $startTime, endTime: $endTime)' in query
            assert op['payload']['variables'] == {
                'drfs': ['M:OUTTMP@p,30000'], 'startTime': START, 'endTime': END,
            }

    return run


@pytest.mark.asyncio
async def test_past_window_completes_with_scalar_samples(history, serve_history):
    assert await serve_history(history, batch(START, START + 30.125), batch(END), COMPLETE) == [
        (START, 12.5), (START + 30.125, 12.5), (END, 12.5),
    ]


@pytest.mark.asyncio
async def test_empty_is_a_clean_completion(history, serve_history):
    assert await serve_history(history, batch(), COMPLETE) == []


@pytest.mark.asyncio
@pytest.mark.parametrize('frames,message', [
    ((batch(START - 0.125),), 'outside'),
    ((batch(END + 0.125),), 'outside'),
    ((batch(START), batch(START)), 'strictly increasing'),
    ((batch(END), batch(START)), 'strictly increasing'),
    ((batch(float('nan')),), 'finite'),
    (({'type': 'error', 'payload': [{'message': 'unavailable'}]},), 'GraphQL error'),
    (({'type': 'next', 'payload': {'errors': [{'message': 'unavailable'}]}},), 'GraphQL error'),
    (({'type': 'next', 'payload': {'data': {'acceleratorData': {'refId': 0, 'data': [
        {'timestamp': NOW, 'result': {'__typename': 'StatusReply', 'status': 123}},
    ]}}}},), 'status 123'),
])
async def test_invalid_history_is_not_completion(history, serve_history, frames, message):
    with pytest.raises(history.HistoryError, match=message):
        await serve_history(history, *frames, COMPLETE)


@pytest.mark.asyncio
async def test_sample_limit_applies_across_batches(history, serve_history, monkeypatch):
    monkeypatch.setattr(history, 'MAX_SAMPLES', 2)
    with pytest.raises(history.HistoryError, match='sample limit'):
        await serve_history(history, batch(START), batch(START + 1, END), COMPLETE)


@pytest.mark.asyncio
async def test_samples_without_completion_time_out(history, serve_history, monkeypatch):
    monkeypatch.setattr(history, 'READ_TIMEOUT', 0.5)
    with pytest.raises(asyncio.TimeoutError):
        await serve_history(history, batch(START))


@pytest.mark.asyncio
async def test_transport_close_without_completion_is_not_empty(history, serve_history):
    exc = pytest.importorskip('websockets.exceptions')
    with pytest.raises(exc.ConnectionClosed):
        await serve_history(history, disconnect=True)


@pytest.mark.parametrize('endpoint,lookups_expected,dial_expected', [
    ('wss://example.invalid/acsys/s', ['example.invalid'], ('proxy.invalid', 8080)),
    ('wss://localhost/acsys/s', [], ('localhost', 443)),
    ('wss://127.0.0.1/acsys/s', [], ('127.0.0.1', 443)),
    ('wss://[::1]/acsys/s', [], ('::1', 443)),
    ('ws://localhost/acsys/s', [], ('127.0.0.1', 80)),
])
def test_cli_proxy_routing(history, monkeypatch, capsys, endpoint, lookups_expected, dial_expected):
    client = pytest.importorskip('websockets.asyncio.client')
    lookups = []
    dials = []

    def get_proxy(uri):
        lookups.append(uri.host)
        return 'http://proxy.invalid:8080'

    async def dial(self, factory, host, port, **kwargs):
        dials.append((host, port))
        raise OSError('private transport details')

    monkeypatch.setattr(client, 'get_proxy', get_proxy)
    monkeypatch.setattr(asyncio.BaseEventLoop, 'create_connection', dial)
    assert history.main(['--endpoint', endpoint]) == 1
    assert lookups == lookups_expected
    assert dials == [dial_expected]
    output = capsys.readouterr()
    assert not output.out
    assert output.err == 'History check failed before completion (OSError).\n'


@pytest.mark.parametrize('outcome,code,text', [
    ([], 0, 'empty interval'),
    ([(START, 12.5)], 0, f'timestamp={START} value=12.5\nHistory complete: 1 sample(s).'),
    (RuntimeError('transport failed'), 1, 'failed before completion'),
    (asyncio.TimeoutError(), 124, 'timed out before completion'),
])
def test_cli_reports_distinct_outcomes(history, monkeypatch, capsys, outcome, code, text):
    url = 'ws://127.0.0.1:8765/acsys/s'

    async def read_history(endpoint):
        assert endpoint == url
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(history, 'read_history', read_history)
    assert history.main(['--endpoint', url]) == code
    captured = capsys.readouterr()
    assert text in (captured.err if code else captured.out)
    assert not (captured.out if code else captured.err)


def test_cli_requires_explicit_endpoint(history, monkeypatch, capsys):
    monkeypatch.setenv('ACSYS_GRAPHQL_URL', 'wss://must-not-be-used.invalid/acsys/s')
    with pytest.raises(SystemExit) as exc:
        history.main([])
    assert exc.value.code == 2
    assert '--endpoint' in capsys.readouterr().err
