import asyncio
from types import SimpleNamespace

import pytest

from acsys.dpm import DPM, dpm_protocol as wire
from acsys.status import ACNET_ARG, ACNET_REQREJ, ACNET_SUCCESS


TIMEOUT = 2
DRF = 'X:TEST.READING'


def offline_dpm(request_reply):
    dpm = DPM(SimpleNamespace(request_reply=request_reply), node=None)
    dpm.list_id = 1
    return dpm


def status_reply(task, status=ACNET_SUCCESS):
    reply = wire.Status_reply()
    reply.status = status.value
    return task, reply


async def wait_for_tasks(*tasks):
    # Unlike wait_for(task), a deadline here does not cancel the task under test.
    _, pending = await asyncio.wait(tasks, timeout=TIMEOUT)
    assert not pending, 'entry operations did not finish before the deadline'


@pytest.mark.asyncio
@pytest.mark.parametrize('interruption', ['cancel', 'cancel-twice', 'unexpected-error'])
async def test_interrupted_batch_cancels_children_before_lock_release(monkeypatch, interruption):
    blocked_tag, failing_tag = -19, 42
    replacement = 'X:OTHER.READING'
    blocked, fail_request, allow_reply, edit_started = (asyncio.Event() for _ in range(4))
    children = {}
    children_done_at_release = []

    async def request_reply(task, msg, **kwargs):
        assert isinstance(msg, wire.AddToList_request)
        if msg.drf_request != replacement:
            children[msg.ref_id] = asyncio.current_task()
            if msg.ref_id == failing_tag:
                await fail_request.wait()
                raise RuntimeError('unexpected offline failure')
            blocked.set()
            await allow_reply.wait()
        return status_reply(task)

    dpm = offline_dpm(request_reply)
    release = dpm._state_sem.release

    def record_release():
        children_done_at_release.append({tag: child.done() for tag, child in children.items()})
        release()

    monkeypatch.setattr(dpm._state_sem, 'release', record_release)

    async def edit():
        edit_started.set()
        await dpm.add_entry(blocked_tag, replacement)

    entries = [(blocked_tag, DRF)]
    if interruption == 'unexpected-error':
        entries.append((failing_tag, DRF))
    batch = asyncio.create_task(dpm.add_entries(entries))
    next_edit = None
    try:
        await asyncio.wait_for(blocked.wait(), TIMEOUT)
        next_edit = asyncio.create_task(edit())
        await asyncio.wait_for(edit_started.wait(), TIMEOUT)

        if interruption == 'unexpected-error':
            fail_request.set()
            # In the old code the batch is woken by the failed child before
            # this waiter resumes, while the sibling's reply is still held.
            await wait_for_tasks(children[failing_tag])
        else:
            batch.cancel()
            # Deliver a second cancellation while the first is being handled.
            await asyncio.sleep(0)
            if interruption == 'cancel-twice':
                batch.cancel()

        await wait_for_tasks(batch, next_edit)
        next_edit.result()
        if interruption == 'unexpected-error':
            with pytest.raises(RuntimeError, match='unexpected offline failure'):
                batch.result()
        else:
            with pytest.raises(asyncio.CancelledError):
                batch.result()
        assert children_done_at_release[0] == {tag: True for tag, _ in entries}
        assert children[blocked_tag].cancelled()
        assert dpm.get_entry(blocked_tag) == replacement
    finally:
        # Rescue a stuck test without satisfying the assertions above.
        allow_reply.set()
        fail_request.set()
        tasks = {batch, *children.values()}
        if next_edit is not None:
            tasks.add(next_edit)
        await wait_for_tasks(*tasks)
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_batch_limits_concurrency_and_aggregates_statuses_by_tag():
    entries = [(tag, DRF) for tag in range(-50, 53)]
    failures = {-43: ACNET_ARG, 52: ACNET_REQREJ}
    at_capacity, allow_replies = asyncio.Event(), asyncio.Event()
    in_flight = peak = 0

    async def request_reply(task, msg, **kwargs):
        nonlocal in_flight, peak
        assert isinstance(msg, wire.AddToList_request)
        in_flight += 1
        peak = max(peak, in_flight)
        if in_flight == 100:
            at_capacity.set()
        try:
            await allow_replies.wait()
            return status_reply(task, failures.get(msg.ref_id, ACNET_SUCCESS))
        finally:
            in_flight -= 1

    dpm = offline_dpm(request_reply)
    batch = asyncio.create_task(dpm.add_entries(entries))
    try:
        await asyncio.wait_for(at_capacity.wait(), TIMEOUT)
    finally:
        allow_replies.set()
        await wait_for_tasks(batch)
        result = batch.result()

    assert peak == 100
    assert sorted(result) == sorted(failures.items())
    assert all(dpm.get_entry(tag) == (None if tag in failures else drf) for tag, drf in entries)
