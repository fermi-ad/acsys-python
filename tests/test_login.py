import base64
import hashlib
import http.client
from importlib import metadata, util
import json
import socket
import sys
from threading import Event
from time import monotonic
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from acsys import _cli, _login_callback

ISSUER = "https://keycloak.example.invalid/realms/test"
CLIENT = "public-test-client"
ACCESS = "mock-access-token"
CODE = "mock-authorization-code"
PRIVATE = "mock-sensitive-detail"
FIXED_REDIRECT = "http://localhost:60000/acsys/callback"


@pytest.fixture
def local_auth(monkeypatch):
    monkeypatch.setenv("ACSYS_AUTH_ISSUER", ISSUER)
    monkeypatch.setenv("ACSYS_AUTH_CLIENT_ID", CLIENT)
    monkeypatch.setenv("ACSYS_AUTH_SCOPE", "live-read")
    monkeypatch.setitem(
        _cli.OS_KEYRINGS, _cli.sys.platform, ("SecretService", "Keyring")
    )

    class OSKeyring:
        priority = 1
        entries = {}

        def get_password(self, service, account):
            return self.entries.get((service, account))

        def set_password(self, service, account, value):
            self.entries[service, account] = value

        def delete_password(self, service, account):
            del self.entries[service, account]

    def import_backend(name):
        assert name == "keyring.backends.SecretService"
        return SimpleNamespace(Keyring=OSKeyring)

    monkeypatch.setattr(
        _cli, "importlib", SimpleNamespace(import_module=import_backend)
    )
    return OSKeyring


@pytest.fixture
def oauth(monkeypatch, local_auth):
    pytest.importorskip("authlib")
    from requests import Response
    from requests.adapters import HTTPAdapter

    monkeypatch.delenv("ACSYS_AUTH_REDIRECT_URI", raising=False)
    monkeypatch.setattr(_login_callback, "CALLBACK_TIMEOUT", 3)
    env = SimpleNamespace(
        requests=[],
        browser=[],
        keyring=local_auth,
        metadata={
            "issuer": ISSUER,
            "authorization_endpoint": ISSUER + "/protocol/openid-connect/auth",
            "token_endpoint": ISSUER + "/protocol/openid-connect/token",
            "code_challenge_methods_supported": ["S256"],
            "authorization_response_iss_parameter_supported": True,
        },
        token={
            "access_token": ACCESS,
            "expires_in": 300,
            "token_type": "Bearer",
            "refresh_token": PRIVATE,
            "id_token": PRIVATE,
        },
        token_status=200,
        discovery_status=200,
    )

    def send(self, request, **kwargs):
        env.requests.append(request)
        assert kwargs["verify"] is True
        assert kwargs["timeout"] == _cli.NETWORK_TIMEOUT
        response = Response()
        response.request = request
        response.url = request.url
        if (
            request.url == ISSUER + "/.well-known/openid-configuration"
            and request.method == "GET"
        ):
            response.status_code = env.discovery_status
            payload = env.metadata
        elif (
            request.url == ISSUER + "/protocol/openid-connect/token"
            and request.method == "POST"
        ):
            response.status_code = env.token_status
            payload = env.token
        else:
            pytest.fail(
                f"Unexpected HTTP call: {request.method} {urlsplit(request.url).hostname}"
            )
        response._content = json.dumps(payload).encode()
        response.headers["Location"] = "https://redirect.example.invalid/"
        return response

    monkeypatch.setattr(HTTPAdapter, "send", send)

    def unexpected_browser(url, **kwargs):
        env.browser.append(url)
        return False

    monkeypatch.setattr(_login_callback.webbrowser, "open", unexpected_browser)
    return env


def callback(redirect, query, *, host=None, method="GET", path=None):
    parts = urlsplit(redirect)
    assert parts.hostname in {"127.0.0.1", "localhost"}
    # Use IPv4 directly, but send the authority a browser would use.
    conn = http.client.HTTPConnection("127.0.0.1", parts.port, timeout=2)
    try:
        headers = {"Host": host or parts.netloc}
        conn.request(
            method,
            (path or parts.path) + "?" + urlencode(query, doseq=True),
            headers=headers,
        )
        response = conn.getresponse()
        assert response.getheader("Cache-Control") == "no-store"
        return response.status, response.read()
    finally:
        conn.close()


def install_browser(monkeypatch, env, replies=None, *, check_rejections=False):
    def browser(url, **kwargs):
        env.browser.append(url)
        query = parse_qs(urlsplit(url).query)
        redirect, state = query["redirect_uri"][0], query["state"][0]
        valid = {"state": state, "code": CODE, "iss": ISSUER}
        if check_rejections:
            parts = urlsplit(redirect)
            other_host = "127.0.0.1" if parts.hostname == "localhost" else "localhost"
            other_authority = f"{other_host}:{parts.port}"
            for invalid, options, status in [
                (dict(valid, state="wrong"), {}, 400),
                (dict(valid, state=[state, state]), {}, 400),
                (dict(valid, code=[CODE, CODE]), {}, 400),
                (dict(valid, error="access_denied"), {}, 400),
                (dict(valid, iss="https://other.example.invalid"), {}, 400),
                ({"state": state, "code": CODE}, {}, 400),
                (valid, {"host": "wrong.example.invalid"}, 400),
                (valid, {"host": other_authority}, 400),
                (valid, {"path": "/not-the-callback"}, 404),
                (valid, {"method": "POST"}, 501),
            ]:
                assert callback(redirect, invalid, **options)[0] == status
        status, body = callback(redirect, replies(state) if replies else valid)
        assert status == 200
        assert (
            CODE.encode() not in body
            and state.encode() not in body
            and PRIVATE.encode() not in body
        )
        return True

    # Drive the browser asynchronously through the real local listener. Propagate
    # assertions to the test, rather than silently losing them in its thread.
    errors = []
    finished = Event()

    def run(url, **kwargs):
        try:
            return browser(url, **kwargs)
        except BaseException as exc:
            errors.append(exc)
            return False
        finally:
            finished.set()

    monkeypatch.setattr(_login_callback.webbrowser, "open", run)
    return errors, finished


@pytest.fixture
def diagnostics_only(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail(
            "Diagnostics must not use auth config, keyring, browser, or sockets"
        )

    monkeypatch.setattr(_cli.ClientConfig, "from_environment", unexpected)
    monkeypatch.setattr(_cli, "AccessStore", unexpected)
    monkeypatch.setattr(_cli, "_authorize", unexpected)
    monkeypatch.setattr(_login_callback.webbrowser, "open", unexpected)
    monkeypatch.setattr(socket, "socket", unexpected)
    monkeypatch.setattr(socket, "getaddrinfo", unexpected)
    monkeypatch.setattr(socket, "create_connection", unexpected)


def test_cli_version(diagnostics_only, monkeypatch, capsys):
    def installed_version(name):
        assert name == "acsys"
        return "1.2.3+test"

    monkeypatch.setattr(metadata, "version", installed_version)
    with pytest.raises(SystemExit) as exc:
        _cli.main(["--version"])
    assert exc.value.code == 0
    output = capsys.readouterr()
    assert output.out == "acsys 1.2.3+test\n"
    assert output.err == ""


def test_cli_version_without_metadata(diagnostics_only, monkeypatch, capsys):
    def missing(name):
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr(metadata, "version", missing)
    with pytest.raises(SystemExit) as exc:
        _cli.main(["--version"])
    assert exc.value.code == 0
    output = capsys.readouterr()
    assert output.out == "acsys unknown\n"
    assert output.err == ""


@pytest.mark.parametrize(
    "endpoint",
    [None, "", "wss://private.invalid/hidden"],
    ids=["unset", "empty", "opt-in"],
)
@pytest.mark.parametrize(
    "modules",
    [(), ("websockets", "authlib", "requests", "keyring", "gssapi")],
    ids=["base", "all-extras"],
)
def test_doctor_dependencies(endpoint, modules, diagnostics_only, monkeypatch, capsys):
    if endpoint is None:
        monkeypatch.delenv("ACSYS_GRAPHQL_URL", raising=False)
    else:
        monkeypatch.setenv("ACSYS_GRAPHQL_URL", endpoint)
    for name in ("ISSUER", "CLIENT_ID", "SCOPE", "REDIRECT_URI"):
        monkeypatch.setenv(f"ACSYS_AUTH_{name}", PRIVATE)

    def find_spec(name):
        assert name in {"websockets", "authlib", "requests", "keyring", "gssapi"}
        return object() if name in modules else None

    monkeypatch.setattr(util, "find_spec", find_spec)
    assert _cli.main(["doctor"]) == 0
    output = capsys.readouterr()
    assert output.err == ""
    assert f"Python: {'.'.join(map(str, sys.version_info[:3]))}" in output.out
    assert "Transport: " + ("GraphQL" if endpoint else "ACNET") in output.out
    if modules:
        for feature in ("GraphQL", "Login", "Legacy ACNET settings"):
            assert f"{feature}: dependencies found" in output.out
        assert "pip install" not in output.out
    else:
        assert "GraphQL: missing websockets" in output.out
        assert "Login: missing authlib, requests, keyring" in output.out
        assert "Legacy ACNET settings: missing gssapi" in output.out
        for extra in ("graphql", "login", "settings"):
            assert f'python -m pip install "acsys[{extra}]"' in output.out
        assert ("unset ACSYS_GRAPHQL_URL" in output.out) == bool(endpoint)
    assert PRIVATE not in output.out
    assert "://" not in output.out
    if endpoint:
        assert endpoint not in output.out


@pytest.mark.parametrize("environment", ["virtualenv", "Conda", "system/other"])
def test_doctor_environment(
    environment, diagnostics_only, monkeypatch, tmp_path, capsys
):
    prefix = tmp_path / "active"
    prefix.mkdir()
    monkeypatch.setenv("ACSYS_AUTH_CLIENT_ID", PRIVATE)
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(
        sys, "base_prefix", str(tmp_path if environment == "virtualenv" else prefix)
    )
    monkeypatch.delattr(sys, "real_prefix", raising=False)
    if environment == "Conda":
        (prefix / "conda-meta").mkdir()
    monkeypatch.setattr(sys, "version_info", (3, 9, 20))
    assert _cli.main(["doctor"]) == 0
    output = capsys.readouterr()
    assert output.err == ""
    assert f"Environment: {environment}" in output.out
    assert "Python: 3.9.20" in output.out
    assert "Python 3.9.21 or newer" in output.out
    assert str(prefix) in output.out
    assert PRIVATE not in output.out


@pytest.mark.parametrize("path_python", ["active", "alias", "other-venv", "base", None])
def test_doctor_path_python(path_python, diagnostics_only, monkeypatch, tmp_path, capsys):
    python = "python.exe" if sys.platform == "win32" else "python"
    base = tmp_path / "base" / "bin" / python
    base.parent.mkdir(parents=True)
    base.touch(mode=0o755)
    active = tmp_path / "active"
    alias = tmp_path / "alias"
    try:
        for env in (active, tmp_path / "other-venv"):
            binary = env / "bin" / python
            binary.parent.mkdir(parents=True)
            binary.symlink_to(base)
        alias.symlink_to(active, target_is_directory=True)
    except (NotImplementedError, OSError):
        pytest.skip("Creating symlinks is unavailable on this system")
    executable = active / "bin" / python
    monkeypatch.setattr(sys, "prefix", str(active))
    monkeypatch.setattr(sys, "base_prefix", str(base.parent.parent))
    monkeypatch.setattr(sys, "executable", str(executable))
    monkeypatch.setenv("VIRTUAL_ENV", str(alias))
    monkeypatch.setenv("CONDA_PREFIX", str(base.parent.parent))
    if path_python:
        monkeypatch.setenv("PATH", str(tmp_path / path_python / "bin"))
    else:
        monkeypatch.delenv("PATH", raising=False)
    monkeypatch.setattr(metadata, "version", lambda name: "1.2.3+doctor")
    assert _cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "acsys 1.2.3+doctor" in out
    assert f"Python executable: {executable}\n" in out
    assert f"Active prefix: {active}\n" in out
    assert f"Inherited VIRTUAL_ENV: {alias}\n" in out
    assert f"Inherited CONDA_PREFIX: {base.parent.parent}\n" in out
    assert "VIRTUAL_ENV differs" not in out
    assert "CONDA_PREFIX differs" in out
    assert ("PATH python differs" in out) == (path_python in {"other-venv", "base"})
    assert "Cannot infer shell aliases" in out
    if path_python:
        assert f"PATH python: {tmp_path / path_python / 'bin' / python}\n" in out
    else:
        assert "PATH python: not found" in out


@pytest.fixture
def doctor_probe(monkeypatch):
    calls = []

    def probe(read=None):
        calls.append(read)
        return 7

    monkeypatch.setitem(sys.modules, "acsys._probe", SimpleNamespace(probe=probe))
    return calls


@pytest.mark.parametrize(
    "options,read",
    [
        ([], None),
        (["--network"], None),
        (["--read", "M:OUTTMP@I"], "M:OUTTMP@I"),
        (["--network", "--read", "M:OUTTMP@I"], "M:OUTTMP@I"),
        (["--read", ""], ""),
    ],
)
def test_doctor_probe(options, read, doctor_probe, diagnostics_only, capsys):
    assert _cli.main(["doctor", *options]) == (7 if options else 0)
    assert doctor_probe == ([read] if options else [])
    assert ("Network not tested" in capsys.readouterr().out) == (not options)


def test_doctor_read_requires_drf(doctor_probe, diagnostics_only, capsys):
    with pytest.raises(SystemExit) as exc:
        _cli.main(["doctor", "--read"])

    assert exc.value.code == 2
    assert doctor_probe == []
    output = capsys.readouterr()
    assert "argument --read: expected one argument" in output.err
    assert not output.out


def test_doctor_auth_and_network(monkeypatch, doctor_probe, capsys):
    monkeypatch.delenv("ACSYS_AUTH_ISSUER", raising=False)
    assert _cli.main(["doctor", "--auth", "--network"]) == 7
    assert doctor_probe == [None]
    assert "unconfigured" in capsys.readouterr().err


def test_unconfigured(capsys, monkeypatch):
    monkeypatch.delenv("ACSYS_AUTH_ISSUER", raising=False)
    monkeypatch.delenv("ACSYS_AUTH_CLIENT_ID", raising=False)
    assert _cli.main(["login"]) == 2
    assert "unconfigured" in capsys.readouterr().err


@pytest.mark.parametrize(
    "issuer",
    [
        "http://example.invalid/realm",
        "https://user:secret@example.invalid",
        "https://example.invalid/?q=hidden",
        "https://example.invalid/../realm",
    ],
)
def test_invalid_issuer(issuer, oauth, monkeypatch, capsys):
    monkeypatch.setenv("ACSYS_AUTH_ISSUER", issuer)
    assert _cli.main(["login"]) == 2
    assert "HTTPS realm issuer" in capsys.readouterr().err
    assert not oauth.requests


@pytest.mark.parametrize(
    "remaining,expected_code,expected_state,expected_duration",
    [
        (3660, 0, "Signed in locally.", "1:01:00"),
        (0.5, 0, "Signed in locally.", "0:00:01"),
        (0, 1, "Local sign-in has expired.", "0:00:00"),
        (-1, 1, "Local sign-in has expired.", "0:00:00"),
        (None, 1, "Not signed in locally.", None),
    ],
)
@pytest.mark.parametrize("command", [["auth", "status"], ["doctor", "--auth"]])
def test_auth_status_local_only(
    command,
    remaining,
    expected_code,
    expected_state,
    expected_duration,
    local_auth,
    monkeypatch,
    capsys,
):
    expires_at = 1_735_689_600  # 2025-01-01 00:00:00 UTC
    monkeypatch.setattr(_cli, "time", lambda: expires_at - (remaining or 0))

    def unexpected_side_effect(*args, **kwargs):
        pytest.fail("Status must not access the network or change the keyring")

    monkeypatch.setattr(socket, "socket", unexpected_side_effect)
    monkeypatch.setattr(socket, "getaddrinfo", unexpected_side_effect)
    monkeypatch.setattr(local_auth, "set_password", unexpected_side_effect)
    monkeypatch.setattr(local_auth, "delete_password", unexpected_side_effect)
    if remaining is not None:
        config = _cli.ClientConfig.from_environment()
        local_auth.entries[_cli.SERVICE, config.keyring_account] = json.dumps(
            {"access_token": ACCESS, "expires_at": expires_at, "sub": PRIVATE}
        )

    assert _cli.main(command) == expected_code
    output = capsys.readouterr()
    assert output.err == ""
    assert expected_state in output.out
    assert "Local only; not validated by the server." in output.out
    assert f"Configured issuer: {ISSUER}" in output.out
    assert f"Configured client ID: {CLIENT}" in output.out
    if expected_duration is None:
        assert "Expires at:" not in output.out
        assert "Time remaining:" not in output.out
    else:
        assert "Expires at: 2025-01-01 00:00:00 UTC" in output.out
        assert f"Time remaining: {expected_duration}" in output.out
    assert all(secret not in output.out for secret in (ACCESS, PRIVATE, "live-read"))


@pytest.mark.parametrize(
    "redirect_uri", [None, FIXED_REDIRECT], ids=["ephemeral", "fixed"]
)
def test_login_status_logout(redirect_uri, oauth, monkeypatch, capsys):
    if redirect_uri is not None:
        monkeypatch.setenv("ACSYS_AUTH_REDIRECT_URI", redirect_uri)
    addresses = []
    server_bind = _login_callback.LoopbackCallback.server_bind

    def record_bind(server):
        requested = server.server_address
        server_bind(server)
        addresses.append((requested, server.socket.getsockname()))

    monkeypatch.setattr(_login_callback.LoopbackCallback, "server_bind", record_bind)
    errors, finished = install_browser(monkeypatch, oauth, check_rejections=True)
    assert _cli.main(["auth", "status"]) == 1
    assert _cli.main(["login"]) == 0
    assert finished.wait(2) and not errors
    authorization = urlsplit(oauth.browser[0])
    assert (
        authorization._replace(query="").geturl()
        == oauth.metadata["authorization_endpoint"]
    )
    params = parse_qs(authorization.query)
    [redirect] = params["redirect_uri"]
    port = urlsplit(redirect).port
    if redirect_uri is None:
        assert port > 0
        assert redirect == f"http://127.0.0.1:{port}/acsys/callback"
        requested_port = 0
    else:
        assert redirect == redirect_uri
        requested_port = 60000
    assert addresses == [(("127.0.0.1", requested_port), ("127.0.0.1", port))]
    _, exchange = oauth.requests
    assert "Authorization" not in exchange.headers
    form = parse_qs(exchange.body)
    verifier = form.pop("code_verifier")[0]
    assert 43 <= len(verifier) <= 128 and verifier != params["state"][0]
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )
    assert params["code_challenge"] == [challenge]
    assert params["code_challenge_method"] == ["S256"]
    assert params["scope"] == ["live-read"]
    assert params["response_type"] == ["code"]
    assert form == {
        "client_id": [CLIENT],
        "grant_type": ["authorization_code"],
        "redirect_uri": params["redirect_uri"],
        "code": [CODE],
    }
    with pytest.raises(ConnectionRefusedError):
        callback(params["redirect_uri"][0], {"state": params["state"][0], "code": CODE})
    [(key, value)] = oauth.keyring.entries.items()
    assert key == (_cli.SERVICE, json.dumps([ISSUER, CLIENT], separators=(",", ":")))
    record = json.loads(value)
    assert record == {"access_token": ACCESS, "expires_at": record["expires_at"]}
    assert _cli.main(["auth", "status"]) == 0
    monkeypatch.setenv("ACSYS_AUTH_CLIENT_ID", "different-client")
    assert _cli.main(["auth", "status"]) == 1
    assert _cli.main(["logout"]) == 0
    assert key in oauth.keyring.entries
    monkeypatch.setenv("ACSYS_AUTH_CLIENT_ID", CLIENT)
    monkeypatch.setattr(_cli, "time", lambda: record["expires_at"] + 1)
    assert _cli.main(["auth", "status"]) == 1
    assert _cli.main(["logout"]) == 0
    assert _cli.main(["logout"]) == 0
    assert _cli.main(["auth", "status"]) == 1
    assert not oauth.keyring.entries
    assert len(oauth.requests) == 2
    output = capsys.readouterr()
    assert "expired" in output.out
    assert output.err == ""
    for secret in (ACCESS, CODE, PRIVATE, verifier, params["state"][0]):
        assert secret not in output.out


@pytest.mark.parametrize(
    "redirect_uri",
    [
        "",
        FIXED_REDIRECT + "/",
        FIXED_REDIRECT + "?x=1",
        FIXED_REDIRECT + "#fragment",
        FIXED_REDIRECT + " ",
        FIXED_REDIRECT.replace("http:", "https:"),
        FIXED_REDIRECT.replace("localhost", "LOCALHOST"),
        FIXED_REDIRECT.replace("localhost", "127.0.0.1"),
        FIXED_REDIRECT.replace("localhost", "[::1]"),
        FIXED_REDIRECT.replace("localhost", "user@localhost"),
        FIXED_REDIRECT.replace("60000", "60001"),
    ],
)
def test_login_rejects_nonexact_redirect(redirect_uri, oauth, monkeypatch, capsys):
    monkeypatch.setenv("ACSYS_AUTH_REDIRECT_URI", redirect_uri)
    assert _cli.main(["login"]) == 2
    error = capsys.readouterr().err
    assert "ACSYS_AUTH_REDIRECT_URI" in error and FIXED_REDIRECT in error
    assert not oauth.requests and not oauth.browser and not oauth.keyring.entries


def test_fixed_redirect_port_conflict(oauth, monkeypatch, capsys):
    monkeypatch.setenv("ACSYS_AUTH_REDIRECT_URI", FIXED_REDIRECT)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupied:
        occupied.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        occupied.bind(("127.0.0.1", 60000))
        occupied.listen()
        assert _cli.main(["login"]) == 2
    error = capsys.readouterr().err
    assert "127.0.0.1:60000" in error and "already in use" in error
    assert not oauth.browser and not oauth.keyring.entries
    assert all(request.method != "POST" for request in oauth.requests)


@pytest.mark.parametrize(
    "field,value",
    [
        ("issuer", "https://wrong.example.invalid/realm"),
        ("token_endpoint", "http://keycloak.example.invalid/endpoint"),
        ("authorization_endpoint", "https://wrong.example.invalid/endpoint"),
        ("code_challenge_methods_supported", ["plain"]),
    ],
)
def test_discovery_rejects_untrusted_metadata(field, value, oauth, monkeypatch, capsys):
    oauth.metadata[field] = value
    install_browser(monkeypatch, oauth)
    assert _cli.main(["login"]) == 2
    assert not oauth.browser
    assert len(oauth.requests) == 1
    assert not oauth.keyring.entries
    assert "verify Keycloak discovery" in capsys.readouterr().err


@pytest.mark.parametrize(
    "status,patch",
    [
        (302, {}),
        (400, {"error": "invalid_grant", "error_description": PRIVATE}),
        (200, {"expires_in": 0}),
        (200, {"expires_in": True}),
        (200, {"token_type": "not-bearer"}),
        (200, {"access_token": None}),
    ],
)
def test_exchange_rejects_unusable_response(status, patch, oauth, monkeypatch, capsys):
    oauth.token_status = status
    oauth.token.update(patch)
    install_browser(monkeypatch, oauth)
    assert _cli.main(["login"]) == 2
    assert len(oauth.requests) == 2
    assert not oauth.keyring.entries
    output = capsys.readouterr()
    assert "usable" in output.err
    assert all(
        value not in output.out + output.err for value in (CODE, ACCESS, PRIVATE)
    )


def test_discovery_does_not_follow_redirect(oauth, monkeypatch, capsys):
    oauth.discovery_status = 302
    install_browser(monkeypatch, oauth)
    assert _cli.main(["login"]) == 2
    assert "discovery" in capsys.readouterr().err
    assert not oauth.browser
    assert len(oauth.requests) == 1


def test_provider_denial_is_sanitized(oauth, monkeypatch, capsys):
    install_browser(
        monkeypatch,
        oauth,
        lambda state: {
            "state": state,
            "iss": ISSUER,
            "error": "access_denied",
            "error_description": PRIVATE,
        },
    )
    assert _cli.main(["login"]) == 2
    output = capsys.readouterr()
    assert "denied" in output.err and PRIVATE not in output.out + output.err
    assert len(oauth.requests) == 1
    assert not oauth.keyring.entries


@pytest.mark.parametrize(
    "opened,message", [(False, "Could not open"), (True, "timed out")]
)
def test_no_callback_closes_listener(opened, message, oauth, monkeypatch, capsys):
    monkeypatch.setattr(_login_callback, "CALLBACK_TIMEOUT", 0.2)

    def browser(url, **kwargs):
        oauth.browser.append(url)
        return opened

    monkeypatch.setattr(_login_callback.webbrowser, "open", browser)
    assert _cli.main(["login"]) == 2
    assert message in capsys.readouterr().err
    redirect = parse_qs(urlsplit(oauth.browser[0]).query)["redirect_uri"][0]
    with pytest.raises(ConnectionRefusedError):
        callback(redirect, {})
    assert len(oauth.requests) == 1
    assert not oauth.keyring.entries


def test_incomplete_request_cannot_extend_callback_deadline(oauth, monkeypatch, capsys):
    monkeypatch.setattr(_login_callback, "CALLBACK_TIMEOUT", 0.5)
    connected = Event()
    clients = []

    def browser(url, **kwargs):
        redirect = urlsplit(parse_qs(urlsplit(url).query)["redirect_uri"][0])
        conn = socket.create_connection((redirect.hostname, redirect.port), timeout=2)
        clients.append(conn)
        conn.sendall(b"GET /acsys/callback HTTP/1.1\r\nHost: ")
        connected.set()
        return True

    monkeypatch.setattr(_login_callback.webbrowser, "open", browser)
    start = monotonic()
    try:
        assert _cli.main(["login"]) == 2
        assert connected.is_set()
        assert monotonic() - start < _login_callback.REQUEST_TIMEOUT
        assert "timed out" in capsys.readouterr().err
        assert len(oauth.requests) == 1
    finally:
        for client in clients:
            client.close()


def test_keyring_unavailable_has_no_fallback(oauth, monkeypatch, capsys):
    def unavailable(name):
        raise RuntimeError(PRIVATE)

    monkeypatch.setattr(_cli.importlib, "import_module", unavailable)
    install_browser(monkeypatch, oauth)
    assert _cli.main(["login"]) == 2
    output = capsys.readouterr()
    assert "OS keyring is required" in output.err and PRIVATE not in output.err
    assert not oauth.requests and not oauth.browser


def test_keyring_write_failure_is_not_success(oauth, monkeypatch, capsys):
    def locked(self, service, account, value):
        raise RuntimeError(value)

    monkeypatch.setattr(oauth.keyring, "set_password", locked)
    install_browser(monkeypatch, oauth)
    assert _cli.main(["login"]) == 2
    output = capsys.readouterr()
    assert "Could not save" in output.err
    assert ACCESS not in output.out + output.err
    assert "Signed in" not in output.out
    assert not oauth.keyring.entries
