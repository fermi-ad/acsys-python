import asyncio

import pytest

import acsys


@pytest.mark.asyncio
@pytest.mark.parametrize('disconnect', [False, True])
async def test_cancelled_command_keeps_its_ack_slot(disconnect):
    protocol = acsys.__AcnetdProtocol()
    loop = asyncio.get_running_loop()
    abandoned, waiting = loop.create_future(), loop.create_future()
    abandoned.cancel()
    protocol.qCmd.put_nowait(abandoned)
    protocol.qCmd.put_nowait(waiting)
    if disconnect:
        protocol.connection_lost(None)
        assert waiting.done()
    else:
        def packet(payload):
            return len(payload).to_bytes(4, 'big') + payload

        protocol.data_received(packet(b'\x00\x02old') + packet(b'\x00\x02new'))
        assert waiting.result() == b'\x00\x02new'
    assert protocol.qCmd.empty()


@pytest.mark.asyncio
async def test_late_reply_after_cancel_does_not_interrupt_disconnect(monkeypatch):
    con = object.__new__(acsys.Connection)
    con.protocol = acsys.__AcnetdProtocol()
    registered = asyncio.Event()

    async def request(*args):
        registered.set()
        return 11

    monkeypatch.setattr(con, '_mk_req', request)
    task = asyncio.create_task(con.request_reply('MOCK', b''))
    await asyncio.wait_for(registered.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    con.protocol.connection_lost(None)
    assert not con.protocol._rpy_map
