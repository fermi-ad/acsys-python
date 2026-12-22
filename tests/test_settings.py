import asyncio
import json
from importlib import util
from pathlib import Path
from threading import get_ident
from types import SimpleNamespace

import pytest

from acsys import _cli
from acsys.status import Status


ISSUER = "https://ad-auth.fnal.gov/realms/acsys"
CLIENT = "flutter-pkce"
URL = "https://ad-api.fnal.gov/acsys"
ACCESS = "fake-access-token"
PRIVATE = "fake-private-detail"
NOW = 1_700_000_000


@pytest.fixture
def offline(monkeypatch):
    requests = pytest.importorskip("requests")
    monkeypatch.setenv("ACSYS_AUTH_ISSUER", ISSUER)
    monkeypatch.setenv("ACSYS_AUTH_CLIENT_ID", CLIENT)
    monkeypatch.delenv("ACSYS_AUTH_SCOPE", raising=False)
    monkeypatch.setitem(_cli.OS_KEYRINGS, _cli.sys.platform, ("SecretService", "Keyring"))
    state = SimpleNamespace(
        lookups=[],
        posts=[],
        record=json.dumps({"access_token": ACCESS, "expires_at": NOW + 60}),
        body=b'{"data":{"setDevice":{"status":0}}}',
        http_status=200,
        keyring_error=None,
        transport_error=None,
    )

    class Keyring:
        priority = 1

        def get_password(self, service, account):
            state.lookups.append((service, account, get_ident()))
            if state.keyring_error:
                raise state.keyring_error
            return state.record

    def import_backend(name):
        assert name == "keyring.backends.SecretService"
        return SimpleNamespace(Keyring=Keyring)

    def send(adapter, request, **kwargs):
        state.posts.append((request, kwargs, adapter.max_retries, get_ident()))
        if state.transport_error:
            raise state.transport_error
        response = requests.Response()
        response.request = request
        response.url = request.url
        response.status_code = state.http_status
        response.headers["Location"] = "https://redirect.example.invalid/"
        response._content = state.body
        return response

    def unexpected_netrc(*args, **kwargs):
        pytest.fail("The setting request must not consult netrc")

    monkeypatch.setattr(_cli, "importlib", SimpleNamespace(import_module=import_backend))
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    monkeypatch.setattr(requests.sessions, "get_netrc_auth", unexpected_netrc)
    monkeypatch.setenv("HTTPS_PROXY", "https://proxy.example.invalid/")
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", "/fake/ca.pem")
    monkeypatch.setenv("ACSYS_GRAPHQL_URL", "wss://other.example.invalid/acsys/s")

    path = Path(__file__).resolve().parents[1] / "examples" / "_settings_demo.py"
    spec = util.spec_from_file_location("_settings_demo", path)
    settings = util.module_from_spec(spec)
    spec.loader.exec_module(settings)

    monkeypatch.setattr(settings, "time", lambda: NOW)
    return settings, state


@pytest.mark.parametrize("status", [0, 257, -255, -32767, 32767])
def test_set_beau_posts_one_scalar_mutation_and_returns_status(offline, status):
    settings, state = offline
    state.body = json.dumps({"data": {"setDevice": {"status": status}}}).encode()
    result = asyncio.run(settings.set_beau(12.5))

    assert isinstance(result, Status)
    assert result.value == status
    [(request, kwargs, retries, worker)] = state.posts
    assert worker != get_ident()
    account = json.dumps([ISSUER, CLIENT], separators=(",", ":"))
    assert state.lookups == [("acsys.oauth.access.v1", account, worker)]
    assert (request.method, request.url) == ("POST", URL)
    assert request.headers["Authorization"] == f"Bearer {ACCESS}"
    assert request.headers["Content-Type"] == "application/json"
    assert kwargs["verify"] is True
    assert not kwargs["proxies"]
    assert all(0 < timeout <= 10 for timeout in kwargs["timeout"])
    assert retries.total == 0
    body = json.loads(request.body)
    assert " ".join(body["query"].split()) == (
        'mutation SetBeau($value: DevValue!) { '
        'setDevice(device: "G:BEAU.SETTING", value: $value) { status } }'
    )
    assert body["variables"] == {"value": {"scalarVal": 12.5}}


@pytest.mark.parametrize("outcome", ["success", "redirect", "timeout"])
def test_set_amanda_410_posts_exact_mutation_once(offline, outcome):
    from requests.exceptions import ReadTimeout

    settings, state = offline
    if outcome == "redirect":
        state.http_status = 307
    elif outcome == "timeout":
        state.transport_error = ReadTimeout(PRIVATE)

    if outcome == "success":
        result = asyncio.run(settings.set_amanda_410())
        assert isinstance(result, Status)
        assert result.value == 0
    else:
        with pytest.raises(settings.SettingOutcomeUnknown, match=r"G:AMANDA\.SETTING"):
            asyncio.run(settings.set_amanda_410())

    [(request, _, retries, _)] = state.posts
    assert (request.method, request.url) == ("POST", URL)
    assert retries.total == 0
    body = json.loads(request.body)
    body["query"] = " ".join(body["query"].split())
    assert body == {
        "query": 'mutation SetAmanda410($value: DevValue!) { '
                 'setDevice(device: "G:AMANDA.SETTING", value: $value) { status } }',
        "variables": {"value": {"scalarVal": 410.0}},
    }
    assert type(body["variables"]["value"]["scalarVal"]) is float


def test_set_amanda_410_rejects_arguments(offline):
    settings, state = offline
    with pytest.raises(TypeError):
        asyncio.run(settings.set_amanda_410(411.0))
    assert not state.lookups and not state.posts


@pytest.mark.parametrize(
    "value", [True, None, "12.5", [12.5], float("nan"), float("inf"), -float("inf"), 10**400]
)
def test_invalid_scalar_does_not_read_keyring_or_post(offline, value):
    settings, state = offline
    with pytest.raises(ValueError, match="finite"):
        asyncio.run(settings.set_beau(value))
    assert not state.lookups and not state.posts


@pytest.mark.parametrize(("name", "value"), [
    ("ACSYS_AUTH_ISSUER", "https://other.example.invalid/realms/acsys"),
    ("ACSYS_AUTH_ISSUER", ISSUER + "/"),
    ("ACSYS_AUTH_CLIENT_ID", "another-client"),
    ("ACSYS_AUTH_CLIENT_ID", None),
])
def test_unapproved_login_config_does_not_read_keyring_or_post(offline, monkeypatch, name, value):
    settings, state = offline
    if value is None:
        monkeypatch.delenv(name)
    else:
        monkeypatch.setenv(name, value)
    with pytest.raises(settings.SettingError, match="approved") as caught:
        asyncio.run(settings.set_beau(1.0))
    assert not isinstance(caught.value, settings.SettingOutcomeUnknown)
    assert not state.lookups and not state.posts


@pytest.mark.parametrize("record", [
    None,
    PRIVATE,
    json.dumps({"access_token": ACCESS, "expires_at": NOW}),
    json.dumps({"access_token": ACCESS, "expires_at": NOW - 1}),
    json.dumps({"access_token": ACCESS, "expires_at": True}),
    json.dumps({"access_token": ACCESS + "\r\nX-Fake: yes", "expires_at": NOW + 60}),
])
def test_unusable_login_does_not_post(offline, record):
    settings, state = offline
    state.record = record
    with pytest.raises(settings.SettingError) as caught:
        asyncio.run(settings.set_beau(1.0))
    assert not isinstance(caught.value, settings.SettingOutcomeUnknown)
    assert PRIVATE not in str(caught.value) and ACCESS not in str(caught.value)
    assert len(state.lookups) == 1 and not state.posts


def test_keyring_failure_is_sanitized(offline):
    settings, state = offline
    state.keyring_error = RuntimeError(PRIVATE)
    with pytest.raises(settings.SettingError, match="local sign-in") as caught:
        asyncio.run(settings.set_beau(1.0))
    assert PRIVATE not in str(caught.value) and not state.posts
    assert caught.value.__context__ is None


@pytest.mark.parametrize(("http_status", "body"), [
    (307, b'{"data":{"setDevice":{"status":0}}}'),
    (401, PRIVATE.encode()),
    (503, PRIVATE.encode()),
    (200, PRIVATE.encode()),
    (200, b'null'),
    (200, b'{"data":{"setDevice":null}}'),
    (200, b'{"data":{"setDevice":{"status":true}}}'),
    (200, b'{"data":{"setDevice":{"status":1.0}}}'),
    (200, b'{"data":{"setDevice":{"status":32768}}}'),
    (200, b'{"data":{"setDevice":{"status":-32768}}}'),  # Rejected by Status.
    (200, json.dumps({
        "data": {"setDevice": {"status": 0}}, "errors": [{"message": PRIVATE}],
    }).encode()),
])
def test_unconfirmed_reply_is_unknown_and_not_retried(offline, http_status, body):
    settings, state = offline
    state.http_status, state.body = http_status, body
    with pytest.raises(settings.SettingOutcomeUnknown, match="outcome is unknown") as caught:
        asyncio.run(settings.set_beau(1.0))
    assert PRIVATE not in str(caught.value) and ACCESS not in str(caught.value)
    assert len(state.posts) == 1


def test_transport_timeout_is_unknown_and_not_retried(offline):
    from requests.exceptions import ReadTimeout

    settings, state = offline
    state.transport_error = ReadTimeout(PRIVATE)
    with pytest.raises(settings.SettingOutcomeUnknown, match="outcome is unknown") as caught:
        asyncio.run(settings.set_beau(1.0))
    assert PRIVATE not in str(caught.value) and ACCESS not in str(caught.value)
    assert caught.value.__context__ is None
    assert len(state.posts) == 1
