import json
from unittest.mock import AsyncMock

import pytest

from acsys._graphql import SubscriptionConnection
from acsys.dpm import DPMContext


@pytest.mark.asyncio
async def test_epics_pv_names_and_tags_over_mock_graphql(monkeypatch):
    client = pytest.importorskip('websockets.asyncio.client')
    endpoint = 'ws://unused.invalid/acsys/s'
    ws = AsyncMock(subprotocol='graphql-transport-ws')
    ws.recv.return_value = json.dumps({'type': 'connection_ack'})
    connect = AsyncMock(return_value=ws)
    monkeypatch.setattr(client, 'connect', connect)

    async with DPMContext(SubscriptionConnection(endpoint)) as dpm:
        await dpm.add_entries([
            (41, 'TEST:SINE'),
            (-7, 'TEST:COUNTER'),
            (103, 'TEST:WAVE:F64'),
            (6, 'TEST:STRING:UNICODE'),
        ])
        await dpm.start()

        connect.assert_awaited_once_with(endpoint, subprotocols=['graphql-transport-ws'])
        init, subscribe = [json.loads(call.args[0]) for call in ws.send.await_args_list]
        assert init == {'type': 'connection_init'}
        assert subscribe['type'] == 'subscribe'
        assert 'acceleratorData(drfs: $drfs)' in subscribe['payload']['query']
        assert subscribe['payload']['variables'] == {
            'drfs': ['TEST:SINE', 'TEST:COUNTER', 'TEST:WAVE:F64', 'TEST:STRING:UNICODE'],
        }

        # refId is a request position, not the caller's tag or the arrival order.
        op_id = subscribe['id']
        ws.recv.side_effect = [
            json.dumps({'id': op_id, 'type': 'next', 'payload': {'data': {
                'acceleratorData': {'refId': ref_id, 'data': [
                    {'timestamp': 1, 'result': result},
                ]},
            }}})
            for ref_id, result in [
                (3, {'__typename': 'Text', 'textValue': 'µ雪'}),
                (1, {'__typename': 'Scalar', 'scalarValue': 12}),
                (0, {'__typename': 'Scalar', 'scalarValue': 0.25}),
                (2, {'__typename': 'ScalarArray', 'scalarArrayValue': [1.5, -2.0]}),
            ]
        ] + [json.dumps({'id': op_id, 'type': 'complete'})]

        assert [(item.tag, item.data) async for item in dpm] == [
            (6, 'µ雪'), (-7, 12.0), (41, 0.25), (103, [1.5, -2.0]),
        ]

    ws.close.assert_awaited_once()
