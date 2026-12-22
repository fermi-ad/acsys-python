import asyncio
from collections import deque
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import acsys.dpm as legacy
from acsys.dpm import dpm_protocol as wire
from acsys.status import ACNET_ARG, ACNET_REQREJ, ACNET_REQTMO, ACNET_SUCCESS


TAG = -19
DRF = 'X:TEST.READING'
INVALID_DRF = 'invalid drf'


def test_omitted_metadata_is_local_to_each_reading():
    first = legacy.ItemData(TAG, 0, 1.0)
    second = legacy.ItemData(TAG, 0, 2.0)
    first.meta['units'] = 'V'
    assert second.meta == {}


@pytest.mark.filterwarnings('error::DeprecationWarning')
def test_preferred_status_checks_do_not_emit_deprecations():
    assert ACNET_SUCCESS.is_success
    assert not ACNET_SUCCESS.is_warning
    assert ACNET_REQREJ.is_fatal


def message(kind, **fields):
    msg = kind()
    for name, value in fields.items():
        setattr(msg, name, value)
    return msg


def reading():
    return message(wire.Scalar_reply, ref_id=TAG, timestamp=1700000000125, data=7.25)


class OfflineDPM:
    def __init__(self):
        self.streams = deque([[]])
        self.opens = 0
        self.requests = []
        self.failure = None
        self.make_canonical_taskname = AsyncMock(return_value='DPMD@MOCK')

    async def request_stream(self, task, msg, **kwargs):
        assert isinstance(msg, wire.OpenList_request)
        self.opens += 1
        messages = self.streams.popleft()
        if isinstance(messages, Exception):
            raise messages
        yield task, message(wire.OpenList_reply, list_id=self.opens)
        for msg in messages:
            if isinstance(msg, Exception):
                raise msg
            yield task, msg

    async def request_reply(self, task, msg, **kwargs):
        assert msg.list_id == self.opens
        self.requests.append(msg)
        status = ACNET_SUCCESS
        if isinstance(msg, wire.AddToList_request):
            if msg.drf_request == INVALID_DRF or (
                    self.failure == 're-register' and msg.list_id == 2 and msg.drf_request == DRF):
                status = ACNET_ARG
        elif isinstance(msg, wire.Authenticate_request):
            return task, message(wire.Authenticate_reply, serviceName='mock@EXAMPLE.INVALID')
        elif isinstance(msg, wire.EnableSettings_request):
            assert msg.MIC == b'mock-signature'
            if self.failure == 'enable-settings' and msg.list_id == 2:
                status = ACNET_REQREJ
        elif isinstance(msg, wire.ApplySettings_request):
            # Record the request but never acknowledge it: its outcome is unknown.
            raise ACNET_REQTMO
        else:
            assert isinstance(msg, wire.StartList_request)
            if self.failure == 'start-list' and msg.list_id == 2:
                status = ACNET_REQREJ
        return task, message(wire.Status_reply, status=status.value)


@pytest.fixture
def offline(monkeypatch):
    monkeypatch.setattr(legacy, 'find_dpm', AsyncMock(return_value='MOCK'))
    monkeypatch.setattr(legacy, 'getpass', SimpleNamespace(getuser=lambda: 'mock-user'))
    return OfflineDPM()


@pytest.fixture
def fake_gssapi(monkeypatch):
    flags = SimpleNamespace(replay_detection=1, integrity=2, out_of_sequence_detection=3)
    security_context = SimpleNamespace(
        complete=False,
        step=lambda token: b'mock-token',
        get_signature=lambda data: b'mock-signature',
    )
    gssapi = SimpleNamespace(
        raw=SimpleNamespace(types=SimpleNamespace(RequirementFlag=flags)),
        creds=SimpleNamespace(Credentials=lambda **kw: SimpleNamespace(name='mock@FNAL.GOV', lifetime=60)),
        Name=str,
        SecurityContext=lambda **kw: security_context,
        MechType=SimpleNamespace(kerberos='mock'),
    )
    spec = SimpleNamespace(loader=SimpleNamespace(exec_module=lambda module: None))
    monkeypatch.setattr(legacy, 'importlib', SimpleNamespace(
        util=SimpleNamespace(find_spec=lambda name: spec, module_from_spec=lambda spec: gssapi),
        import_module=lambda name: gssapi,
    ))


@pytest.mark.asyncio
async def test_legacy_registration_keeps_entries_accepted_by_dpm(offline):
    async with legacy.DPMContext(offline) as dpm:
        assert dpm.get_entry(TAG) is None
        await dpm.add_entry(TAG, DRF)
        assert dpm.get_entry(TAG) == DRF

        with pytest.raises(type(ACNET_ARG)) as caught:
            await dpm.add_entry(TAG, INVALID_DRF)
        assert caught.value == ACNET_ARG
        assert dpm.get_entry(TAG) == DRF

        assert await dpm.add_entries([(51, INVALID_DRF), (52, DRF)]) == [(51, ACNET_ARG)]
        assert dpm.get_entry(51) is None
        assert dpm.get_entry(52) == DRF


@pytest.mark.asyncio
async def test_legacy_replies_attach_metadata_and_preserve_device_status(offline):
    offline.streams[0] = [
        message(wire.DeviceInfo_reply, ref_id=TAG, di=123, name='X:TEST', description='Mock device', units='V'),
        reading(),
        message(wire.Status_reply, ref_id=TAG, status=ACNET_REQREJ.value),
    ]
    async with legacy.DPMContext(offline) as dpm:
        await dpm.add_entry(TAG, DRF)
        await dpm.start()
        replies = dpm.replies(tmo=1)
        data = await replies.__anext__()
        status = await replies.__anext__()

    assert isinstance(data, legacy.ItemData) and data.is_reading_for(TAG)
    assert data.stamp == datetime(2023, 11, 14, 22, 13, 20, 125000, tzinfo=timezone.utc)
    assert data.data == 7.25
    assert data.meta == dict(di=123, name='X:TEST', desc='Mock device', units='V', format_hint=None)
    assert isinstance(status, legacy.ItemStatus) and status.is_status_for(TAG)
    assert status.status == ACNET_REQREJ
    assert offline.opens == 1  # A device status doesn't trigger reconnection.


@pytest.mark.asyncio
@pytest.mark.parametrize('role', [None, 'mock-operator'])
async def test_legacy_restarts_acquisition_and_recovers_settings_without_replaying(offline, fake_gssapi, role):
    offline.streams.append([reading()])
    offline.streams[0] = [ACNET_REQTMO]
    async with legacy.DPMContext(offline) as dpm:
        await dpm.add_entry(TAG, DRF)
        await dpm.enable_settings(role)
        await dpm.start(model='mock-model')
        with pytest.raises(type(ACNET_REQTMO)) as caught:
            await dpm.apply_settings((TAG, 7.25))
        assert caught.value == ACNET_REQTMO

        data = await asyncio.wait_for(dpm.__anext__(), timeout=1)
        assert data.is_reading_for(TAG) and data.data == 7.25
        assert dpm.get_entry(TAG) == DRF
        assert dpm.can_set

    assert offline.opens == 2
    added = [(req.list_id, req.ref_id, req.drf_request) for req in offline.requests
             if isinstance(req, wire.AddToList_request) and not req.drf_request.startswith('#')]
    assert added == [(1, TAG, DRF), (2, TAG, DRF)]
    restarted = [(req.list_id, req.model) for req in offline.requests if isinstance(req, wire.StartList_request)]
    assert restarted == [(1, 'mock-model'), (2, 'mock-model')]
    roles = [(req.list_id, req.drf_request) for req in offline.requests
             if isinstance(req, wire.AddToList_request) and req.drf_request.startswith('#ROLE:')]
    assert roles == ([(1, '#ROLE:mock-operator'), (2, '#ROLE:mock-operator')] if role else [])
    assert [req.list_id for req in offline.requests if isinstance(req, wire.EnableSettings_request)] == [1, 2]
    assert [req.list_id for req in offline.requests if isinstance(req, wire.ApplySettings_request)] == [1]


@pytest.mark.asyncio
async def test_legacy_restore_starts_with_per_entry_rejection(offline, fake_gssapi):
    offline.streams[0] = [ACNET_REQTMO]
    offline.streams.append([reading()])
    offline.failure = 're-register'
    other_tag = TAG + 1
    async with legacy.DPMContext(offline) as dpm:
        await dpm.add_entry(other_tag, DRF)
        await dpm.add_entry(TAG, 'X:OTHER.READING')
        await dpm.enable_settings()
        await dpm.start()
        data = await asyncio.wait_for(dpm.__anext__(), 1)
        assert data.is_reading_for(TAG)
        assert dpm.get_entry(other_tag) == DRF  # Retain the intended list for a future reconnect.
        assert dpm.can_set

    assert [req.list_id for req in offline.requests if isinstance(req, wire.StartList_request)] == [1, 2]


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['open-list', 'enable-settings', 'start-list'])
async def test_legacy_failed_restore_disables_settings(offline, fake_gssapi, failure):
    offline.streams[0] = [ACNET_REQTMO]
    offline.streams.append(ACNET_REQREJ if failure == 'open-list' else [])
    async with legacy.DPMContext(offline) as dpm:
        await dpm.add_entry(TAG, DRF)
        await dpm.enable_settings('mock-operator')
        await dpm.start()
        offline.failure = failure

        with pytest.raises(type(ACNET_REQREJ)) as caught:
            await asyncio.wait_for(dpm.__anext__(), timeout=1)
        assert caught.value == ACNET_REQREJ
        assert not dpm.can_set
        with pytest.raises(RuntimeError, match='settings are disabled'):
            await dpm.apply_settings((TAG, 7.25))

    assert not any(isinstance(req, wire.ApplySettings_request) for req in offline.requests)


@pytest.mark.asyncio
async def test_legacy_concurrent_start_runs_after_restore(offline, fake_gssapi):
    offline.streams[0] = [ACNET_REQTMO]
    offline.streams.append([reading()])
    authenticating, resume_auth, starting = (asyncio.Event() for _ in range(3))
    request_reply = offline.request_reply

    async def pause_auth(task, msg, **kwargs):
        if isinstance(msg, wire.Authenticate_request) and msg.list_id == 2:
            authenticating.set()
            await resume_auth.wait()
        return await request_reply(task, msg, **kwargs)

    async def start_new_model(dpm):
        starting.set()
        await dpm.start(model='new-model')

    offline.request_reply = pause_auth
    async with legacy.DPMContext(offline) as dpm:
        await dpm.add_entry(TAG, DRF)
        await dpm.enable_settings()
        await dpm.start(model='original-model')
        restore = asyncio.create_task(dpm.__anext__())
        start = None
        try:
            await asyncio.wait_for(authenticating.wait(), 1)
            start = asyncio.create_task(start_new_model(dpm))
            await asyncio.wait_for(starting.wait(), 1)
            resume_auth.set()
            data, _ = await asyncio.wait_for(asyncio.gather(restore, start), 1)
            assert data.is_reading_for(TAG)
        finally:
            resume_auth.set()
            if start is not None:
                start.cancel()
            restore.cancel()
            await asyncio.gather(restore, *([start] if start else []), return_exceptions=True)

    restarted = [(req.list_id, req.model) for req in offline.requests if isinstance(req, wire.StartList_request)]
    assert restarted == [(1, 'original-model'), (2, 'original-model'), (2, 'new-model')]


@pytest.mark.asyncio
@pytest.mark.parametrize('cancel', [False, True], ids=['failure', 'cancellation'])
async def test_legacy_interrupted_restore_blocks_queued_setting(offline, fake_gssapi, cancel):
    offline.streams[0] = [ACNET_REQTMO]
    offline.streams.append([])
    restarting, resume_start, applying = (asyncio.Event() for _ in range(3))
    request_reply = offline.request_reply

    async def pause_start(task, msg, **kwargs):
        if isinstance(msg, wire.StartList_request) and msg.list_id == 2:
            restarting.set()
            await resume_start.wait()
        return await request_reply(task, msg, **kwargs)

    async def apply(dpm):
        applying.set()
        await dpm.apply_settings((TAG, 7.25))

    offline.request_reply = pause_start
    offline.failure = 'start-list'
    async with legacy.DPMContext(offline) as dpm:
        await dpm.add_entry(TAG, DRF)
        await dpm.enable_settings()
        await dpm.start()
        restore = asyncio.create_task(dpm.__anext__())
        setting = None
        try:
            await asyncio.wait_for(restarting.wait(), 1)
            setting = asyncio.create_task(apply(dpm))
            await asyncio.wait_for(applying.wait(), 1)
            if cancel:
                restore.cancel()
            resume_start.set()
            with pytest.raises(asyncio.CancelledError if cancel else type(ACNET_REQREJ)):
                await asyncio.wait_for(restore, 1)
            with pytest.raises(RuntimeError, match='settings are disabled'):
                await asyncio.wait_for(setting, 1)
            assert not dpm.can_set
        finally:
            resume_start.set()
            if setting is not None:
                setting.cancel()
            restore.cancel()
            await asyncio.gather(restore, *([setting] if setting else []), return_exceptions=True)

    assert not any(isinstance(req, wire.ApplySettings_request) for req in offline.requests)


@pytest.mark.asyncio
async def test_legacy_cancelled_restore_unblocks_mutation_without_replay_reply(offline):
    offline.streams[0] = [ACNET_REQTMO]
    offline.streams.append([])
    replaying, cleanup_replay, cancelled_replay, updating = (asyncio.Event() for _ in range(4))
    request_reply = offline.request_reply
    new_drf = 'X:OTHER.READING'

    async def no_replay_reply(task, msg, **kwargs):
        if isinstance(msg, wire.AddToList_request) and msg.list_id == 2 and msg.drf_request == DRF:
            replaying.set()
            try:
                # Rescue a stuck test during cleanup, not with a server reply.
                await cleanup_replay.wait()
                raise ACNET_REQTMO
            except asyncio.CancelledError:
                cancelled_replay.set()
                raise
        return await request_reply(task, msg, **kwargs)

    async def update_entry(dpm):
        updating.set()
        await dpm.add_entry(TAG, new_drf)

    offline.request_reply = no_replay_reply
    async with legacy.DPMContext(offline) as dpm:
        await dpm.add_entry(TAG, DRF)
        restore = asyncio.create_task(dpm.__anext__())
        tasks = {restore}
        try:
            await asyncio.wait_for(replaying.wait(), 1)
            update = asyncio.create_task(update_entry(dpm))
            tasks.add(update)
            await asyncio.wait_for(updating.wait(), 1)
            assert not update.done(), 'entry update interleaved with restoration'
            restore.cancel()
            _, pending = await asyncio.wait(tasks, timeout=1)
            assert not pending, 'restore or queued mutation waited for a replay reply'
            with pytest.raises(asyncio.CancelledError):
                restore.result()
            update.result()
            assert cancelled_replay.is_set(), 'replay request was not cancelled'
            assert dpm.get_entry(TAG) == new_drf
        finally:
            cleanup_replay.set()
            for task in tasks:
                task.cancel()
            done, pending = await asyncio.wait(tasks, timeout=1)
            await asyncio.gather(*done, return_exceptions=True)
            assert not pending, 'restore or queued mutation outlived cleanup'
