import asyncio
from importlib import util
from pathlib import Path
from types import SimpleNamespace

import pytest

import acsys
from acsys import dpm


ENDPOINT = "wss://site.example.invalid/subscription"
STAMP = 1_700_000_000
BASE_ARGS = ("--site-read", "--endpoint", ENDPOINT)


@pytest.fixture
def offline(monkeypatch):
    path = Path(__file__).resolve().parents[1] / "examples" / "site_acceptance.py"
    spec = util.spec_from_file_location("site_acceptance", path)
    runner = util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("ACSYS_GRAPHQL_URL", "wss://ambient.example.invalid/subscription")
    monkeypatch.setattr(runner, "time", lambda: STAMP + 1)
    state = SimpleNamespace(replies=[], calls=[], wait=False)

    class Context:
        def __init__(self, con):
            assert con.endpoint == ENDPOINT
            state.calls.append("connect")

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            state.calls.append("close")

        async def add_entries(self, entries):
            state.calls.append(list(entries))

        async def start(self):
            state.calls.append("start")

        def __aiter__(self):
            return self

        async def __anext__(self):
            if state.wait:
                try:
                    await asyncio.Future()
                finally:
                    state.calls.append("cancel receive")
            if not state.replies:
                raise StopAsyncIteration
            reply = state.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

    class Watchdog:
        def __init__(self, interval, action, args):
            assert interval > runner.READ_TIMEOUT > 0
            assert action is runner.os._exit
            assert args == (124,)

        def start(self):
            state.calls.append("watchdog start")

        def cancel(self):
            state.calls.append("watchdog cancel")

    async def unexpected_acnet(*args, **kwargs):
        pytest.fail("Site acceptance must not open an ACNET connection")

    monkeypatch.setattr(acsys.Connection, "create", unexpected_acnet)
    monkeypatch.setattr(dpm, "DPMContext", Context)
    monkeypatch.setattr(runner, "Timer", Watchdog)
    return runner, state


def reading(tag, value):
    return dpm.ItemData(tag, STAMP * 1000, value)


@pytest.mark.parametrize("args", [
    (),
    ("--endpoint", ENDPOINT, "--scalar", "fake-name"),
    ("--site-read", "--scalar", "fake-name"),
    BASE_ARGS,
    BASE_ARGS + ("--scalar", " "),
    BASE_ARGS + ("--scalar", "fake-name") * 9,
    BASE_ARGS + ("--scalar", "fake-name", "--max-age", "nan"),
    BASE_ARGS + ("--scalar", "fake-name", "--max-age", "-1"),
    ("--site-read", "--endpoint", "ws://site.example.invalid", "--scalar", "fake-name"),
    ("--site-read", "--endpoint", "wss://fake-secret@site.example.invalid", "--scalar", "fake-name"),
    ("--site-read", "--endpoint", ENDPOINT + "?fake-secret", "--scalar", "fake-name"),
    BASE_ARGS + ("--unknown", "fake-secret"),
])
def test_refuses_without_explicit_valid_inputs(offline, args, capsys):
    runner, state = offline
    with pytest.raises(SystemExit) as exit_info:
        runner.main(args)
    assert exit_info.value.code == 2
    assert state.calls == []
    output = capsys.readouterr()
    for detail in (ENDPOINT, "fake-name", "fake-secret"):
        assert detail not in output.out + output.err


@pytest.mark.parametrize("variable", ["CI", "GITHUB_ACTIONS"])
def test_refuses_ci(offline, monkeypatch, variable, capsys):
    runner, state = offline
    monkeypatch.setenv(variable, "true")
    assert runner.main((*BASE_ARGS, "--scalar", "fake-name")) == 2
    assert state.calls == []
    assert "CI" in capsys.readouterr().err


def test_one_batch_out_of_order_first_replies_only(offline, capsys):
    runner, state = offline
    state.replies = [reading(2, "fake-value"), reading(1, 123.25),
                     dpm.ItemStatus(1, 0), reading(3, [234.25, 345.25])]
    assert runner.main((*BASE_ARGS, "--scalar", "fake-scalar", "--text", "fake-text",
                        "--waveform", "fake-waveform", "--max-age", "2")) == 0
    assert state.calls == ["watchdog start", "connect",
                           [(1, "fake-scalar"), (2, "fake-text"), (3, "fake-waveform")],
                           "start", "close", "watchdog cancel"]
    assert runner.os.environ["ACSYS_GRAPHQL_URL"] == "wss://ambient.example.invalid/subscription"
    output = capsys.readouterr()
    assert output.err == ""
    assert output.out.splitlines() == [
        "tag=1 type=scalar count=1 timestamp=2023-11-14T22:13:20+00:00",
        "tag=2 type=text count=1 timestamp=2023-11-14T22:13:20+00:00",
        "tag=3 type=waveform count=2 timestamp=2023-11-14T22:13:20+00:00",
    ]


def test_limit_accepts_eight_repeated_selectors(offline):
    runner, state = offline
    args = [arg for tag in range(1, 9) for arg in ("--scalar", f"fake-{tag}")]
    state.replies = [reading(tag, 1.0) for tag in range(8, 0, -1)]
    assert runner.main((*BASE_ARGS, *args)) == 0
    assert state.calls[2] == [(tag, f"fake-{tag}") for tag in range(1, 9)]


@pytest.mark.parametrize(("kind", "item", "options", "message"), [
    ("text", reading(1, 1.0), (), "type mismatch"),
    ("scalar", reading(1, True), (), "type mismatch"),
    ("waveform", reading(1, []), (), "type mismatch"),
    ("waveform", reading(1, [1.0, "fake-value"]), (), "type mismatch"),
    ("scalar", dpm.ItemStatus(1, 0), (), "status reply"),
    ("scalar", reading(1, 1.0), ("--max-age", "0.5"), "stale reading"),
    ("scalar", reading(7, 1.0), (), "unexpected tag"),
    ("scalar", RuntimeError("fake-secret"), (), "read failed"),
    ("scalar", None, (), "ended before every tag"),
])
def test_rejects_failed_batch(offline, capsys, kind, item, options, message):
    runner, state = offline
    state.replies = [] if item is None else [item]
    assert runner.main((*BASE_ARGS, f"--{kind}", "fake-name", *options)) == 1
    assert state.calls[-2:] == ["close", "watchdog cancel"]
    output = capsys.readouterr()
    assert output.out == ""
    assert message in output.err
    for detail in (ENDPOINT, "fake-name", "fake-secret", "fake-value"):
        assert detail not in output.err


def test_timeout_cancels_read_closes_context_and_cancels_watchdog(offline, monkeypatch, capsys):
    runner, state = offline
    state.wait = True
    monkeypatch.setattr(runner, "READ_TIMEOUT", 0.01)
    monkeypatch.delenv("ACSYS_GRAPHQL_URL")
    assert runner.main((*BASE_ARGS, "--scalar", "fake-name")) == 124
    assert state.calls[-4:] == ["start", "cancel receive", "close", "watchdog cancel"]
    assert "ACSYS_GRAPHQL_URL" not in runner.os.environ
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err == "Site read timed out.\n"
