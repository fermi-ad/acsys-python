"""Standalone console commands; no auth side effects on library import."""

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import importlib
from importlib import metadata, util
import json
from math import ceil
import os
import re
import secrets
import shutil
import sys
from time import time
from urllib.parse import urlsplit

from ._login_callback import FIXED_REDIRECT_URI, CallbackError, LoopbackCallback

SERVICE = "acsys.oauth.access.v1"
NETWORK_TIMEOUT = (5, 10)
# Select built-in OS backends directly. Never load keyring's configured backend,
# third-party plugins, or a chainer that could write to a plaintext backend.
OS_KEYRINGS = {
    "linux": ("SecretService", "Keyring"),
    "darwin": ("macOS", "Keyring"),
}


class LoginError(Exception):
    pass


def _https_origin(url):
    if not isinstance(url, str) or not re.fullmatch(
        r"https://[A-Za-z0-9.\-:\[\]/_~]+", url
    ):
        raise ValueError("Not a supported HTTPS URL")
    parts = urlsplit(url)
    if (
        not parts.hostname
        or parts.port == 0
        or any(p in {".", ".."} for p in parts.path.split("/"))
    ):
        raise ValueError("Invalid HTTPS URL")
    return parts.hostname, parts.port or 443


@dataclass(frozen=True)
class ClientConfig:
    issuer: str
    client_id: str
    scope: str

    @classmethod
    def from_environment(cls):
        issuer = os.environ.get("ACSYS_AUTH_ISSUER", "")
        client_id = os.environ.get("ACSYS_AUTH_CLIENT_ID", "")
        scope = os.environ.get("ACSYS_AUTH_SCOPE", "")
        if not issuer or not client_id:
            raise LoginError(
                "Sign-in is unconfigured. Set ACSYS_AUTH_ISSUER and ACSYS_AUTH_CLIENT_ID as directed by your deployment owner."
            )
        try:
            _https_origin(issuer)
            if issuer.endswith("/"):
                raise ValueError
        except ValueError:
            raise LoginError(
                "ACSYS_AUTH_ISSUER must be the exact HTTPS realm issuer URL with no trailing slash."
            ) from None
        if not re.fullmatch(r"[!-~]+", client_id):
            raise LoginError(
                "ACSYS_AUTH_CLIENT_ID must be a public client identifier without whitespace."
            )
        scopes = scope.split(" ") if scope else []
        if "offline_access" in scopes or any(
            not re.fullmatch(r"[!#-\[\]-~]+", item) for item in scopes
        ):
            raise LoginError(
                "ACSYS_AUTH_SCOPE must contain space-separated OAuth scopes without offline_access."
            )
        return cls(issuer, client_id, scope)

    @property
    def keyring_account(self):
        # One local sign-in per issuer/client pair, not per user identity.
        return json.dumps([self.issuer, self.client_id], separators=(",", ":"))


class AccessStore:
    def __init__(self, config):
        self.account = config.keyring_account
        try:
            module, cls = OS_KEYRINGS[sys.platform]
            backend = getattr(
                importlib.import_module(f"keyring.backends.{module}"), cls
            )
            # Some backends determine native-service availability via priority.
            if backend.priority <= 0:
                raise RuntimeError

            class NativeKeyring(backend):
                keychain = None  # Use the default macOS Keychain.

                def set_properties_from_env(self):
                    pass  # Do not allow KEYRING_PROPERTY_* overrides.

            self.backend = NativeKeyring()
        except Exception:
            raise LoginError(
                "A supported OS keyring is required. Install acsys[login] and unlock or enable your OS credential store."
            ) from None

    def read(self):
        record = self._read_record()
        return None if record is None else record[1]

    def _read_record(self):
        try:
            value = self.backend.get_password(SERVICE, self.account)
            if value is None:
                return None
            record = json.loads(value)
            if (
                not _valid_access_token(record["access_token"])
                or type(record["expires_at"]) is not int
            ):
                raise ValueError
            return record["access_token"], record["expires_at"]
        except Exception:
            raise LoginError(
                "Could not read the local sign-in from the OS keyring. If the entry is invalid, run acsys logout."
            ) from None

    def write(self, token, expires_at):
        try:
            record = json.dumps({"access_token": token, "expires_at": expires_at})
            self.backend.set_password(SERVICE, self.account, record)
        except Exception:
            raise LoginError("Could not save the sign-in to the OS keyring.") from None

    def delete(self):
        try:
            if self.backend.get_password(SERVICE, self.account) is not None:
                self.backend.delete_password(SERVICE, self.account)
        except Exception:
            raise LoginError(
                "Could not remove the local sign-in from the OS keyring."
            ) from None


def _valid_access_token(token):
    return (
        isinstance(token, str)
        and re.fullmatch(r"[A-Za-z0-9._~+/\-]+=*", token) is not None
    )


def _require_http_ok(response):
    if response.status_code != 200:
        raise ValueError("Expected HTTP 200")
    return response


def _discover(session, issuer):
    try:
        response = session.get(
            issuer + "/.well-known/openid-configuration",
            withhold_token=True,
            allow_redirects=False,
            timeout=NETWORK_TIMEOUT,
        )
        metadata = _require_http_ok(response).json()
        authorization = metadata["authorization_endpoint"]
        token = metadata["token_endpoint"]
        origin = _https_origin(issuer)
        if metadata["issuer"] != issuer or any(
            _https_origin(url) != origin for url in (authorization, token)
        ):
            raise ValueError
        methods = metadata.get("code_challenge_methods_supported")
        if not isinstance(methods, list) or "S256" not in methods:
            raise ValueError
        return (
            authorization,
            token,
            metadata.get("authorization_response_iss_parameter_supported") is True,
        )
    except Exception:
        raise LoginError(
            "Could not verify Keycloak discovery. Check the HTTPS issuer, its same-origin endpoints, TLS, and S256 support."
        ) from None


def _fixed_redirect_from_environment():
    redirect_uri = os.environ.get("ACSYS_AUTH_REDIRECT_URI")
    if redirect_uri is None:
        return False
    if redirect_uri != FIXED_REDIRECT_URI:
        raise LoginError(
            f"ACSYS_AUTH_REDIRECT_URI must be exactly {FIXED_REDIRECT_URI} "
            "or unset to use an ephemeral port."
        )
    return True


def _authorize(config, *, fixed_redirect=False):
    try:
        from authlib.integrations.requests_client import OAuth2Session
    except ImportError:
        raise LoginError("Install acsys[login] to enable browser sign-in.") from None

    with OAuth2Session(
        config.client_id,
        scope=config.scope or None,
        token_endpoint_auth_method="none",
        code_challenge_method="S256",
    ) as session:
        # Don't pick up netrc credentials, environmental proxies, or CA overrides.
        session.trust_env = False
        authorization, token_endpoint, require_issuer = _discover(
            session, config.issuer
        )
        verifier = secrets.token_urlsafe(48)
        try:
            with LoopbackCallback(
                config.issuer, require_issuer, fixed_redirect=fixed_redirect
            ) as callback:
                session.redirect_uri = callback.redirect_uri
                url, state = session.create_authorization_url(
                    authorization, code_verifier=verifier
                )
                print(
                    "Opening the system browser. This sign-in saves an access token in the OS keyring.",
                    flush=True,
                )
                code = callback.wait(url, state)
        except CallbackError as exc:
            raise LoginError(str(exc)) from None
        except OSError:
            raise LoginError(
                "Could not use the local sign-in callback listener."
            ) from None

        try:
            session.register_compliance_hook("access_token_response", _require_http_ok)
            issued_at = int(time())  # A conservative start time, before the exchange.
            token = session.fetch_token(
                token_endpoint,
                grant_type="authorization_code",
                code=code,
                code_verifier=verifier,
                allow_redirects=False,
                timeout=NETWORK_TIMEOUT,
            )
            access_token = token["access_token"]
            lifetime = token["expires_in"]
            if (
                not _valid_access_token(access_token)
                or token["token_type"].lower() != "bearer"
                or type(lifetime) is not int
                or lifetime <= 0
                or issued_at + lifetime <= time()
            ):
                raise ValueError
            return access_token, issued_at + lifetime
        except Exception:
            raise LoginError(
                "Keycloak did not return a usable, unexpired bearer access token."
            ) from None


def _auth_status(config, store):
    expires_at = store.read()
    if expires_at is None:
        state = "Not signed in locally."
    else:
        expiration = datetime.fromtimestamp(expires_at, tz=timezone.utc)
        remaining = expires_at - time()
        state = (
            "Signed in locally."
            if remaining > 0
            else "Local sign-in has expired. Run acsys login to sign in again."
        )

    print(state)
    print("Local only; not validated by the server.")
    print(f"Configured issuer: {config.issuer}")
    print(f"Configured client ID: {config.client_id}")
    if expires_at is None:
        return 1

    print(f"Expires at: {expiration:%Y-%m-%d %H:%M:%S} UTC")
    print(f"Time remaining: {timedelta(seconds=max(0, ceil(remaining)))}")
    return 0 if remaining > 0 else 1


def _installed_version():
    try:
        return metadata.version("acsys")
    except metadata.PackageNotFoundError:
        return "unknown"


class _VersionAction(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        print(f"acsys {_installed_version()}")
        parser.exit()


def _environment_type():
    if sys.prefix != sys.base_prefix or hasattr(sys, "real_prefix"):
        return "virtualenv"
    if os.path.isdir(os.path.join(sys.prefix, "conda-meta")):
        return "Conda"
    return "system/other"


def _canonical_path(path):
    return os.path.normcase(os.path.realpath(path))


def _doctor_environment():
    print(f"Environment: {_environment_type()}")
    print(f"Python executable: {sys.executable or 'unknown'}")
    print(f"Active prefix: {sys.prefix}")
    active = _canonical_path(sys.prefix)
    for name in ("VIRTUAL_ENV", "CONDA_PREFIX"):
        inherited = os.getenv(name)
        print(f"Inherited {name}: {inherited or 'not set'}")
        if inherited and _canonical_path(inherited) != active:
            print(f"  {name} differs from the active prefix (possibly inherited).")

    path_python = shutil.which("python", path=os.environ.get("PATH", ""))
    print(f"PATH python: {path_python or 'not found'}")
    if path_python and sys.executable:
        # Resolve directory aliases, but don't equate launchers from different
        # environments just because their executable symlinks share a target.
        if (
            _canonical_path(os.path.dirname(path_python))
            != _canonical_path(os.path.dirname(sys.executable))
            or _canonical_path(path_python) != _canonical_path(sys.executable)
        ):
            print("  PATH python differs from the interpreter running ACSys.")
    print("  Cannot infer shell aliases or functions; check with 'command -V python'.")


def _doctor(args):
    print(f"Installed: acsys {_installed_version()}")
    python_version = sys.version_info[:3]
    print("Python: " + ".".join(map(str, python_version)))
    if python_version < (3, 9, 21):
        print("  Use Python 3.9.21 or newer and recreate your environment.")
    _doctor_environment()

    # Match run_client's opt-in without printing or validating the endpoint.
    graphql = bool(os.getenv("ACSYS_GRAPHQL_URL"))
    print("Transport: " + ("GraphQL (opt-in)" if graphql else "ACNET (default)"))
    for feature, extra, modules in (
        ("GraphQL", "graphql", ("websockets",)),
        ("Login", "login", ("authlib", "requests", "keyring")),
        ("Legacy ACNET settings", "settings", ("gssapi",)),
    ):
        # Look up top-level modules only: dotted lookups may import the parent.
        missing = [name for name in modules if util.find_spec(name) is None]
        if missing:
            print(f"{feature}: missing {', '.join(missing)}")
            print(f'  In this environment: python -m pip install "acsys[{extra}]"')
            if extra == "graphql" and graphql:
                print("  To use ACNET instead, unset ACSYS_GRAPHQL_URL.")
        else:
            print(f"{feature}: dependencies found")

    print(
        "Dependency imports and versions not tested; "
        "try 'python -m pip check' with the reported interpreter."
    )
    print(
        "Kerberos and device-setting permissions not tested; "
        "use 'klist' to inspect local tickets."
    )
    auth_status = 0
    if args.auth:
        print("Local authentication:", flush=True)
        auth_status = _auth_command("auth")
    else:
        print("OS keyring and local sign-in not checked; try 'acsys doctor --auth'.")
    print("Server-side authentication and authorization are not verified by doctor.")

    if args.network or args.read is not None:
        from ._probe import probe

        print("Checking GraphQL only; ACNET connectivity is not tested.", flush=True)
        return probe(args.read)

    print("Network not tested (ACNET or GraphQL). For GraphQL, explicitly set ACSYS_GRAPHQL_URL")
    print("and run 'acsys doctor --network' or 'acsys doctor --read DRF'.")
    return auth_status


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="acsys",
        description="Diagnose the local ACSys installation or manage sign-in.",
    )
    parser.add_argument(
        "--version",
        action=_VersionAction,
        nargs=0,
        help="Show the installed ACSys version and exit",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    doctor = commands.add_parser("doctor", help="Check the local ACSys environment")
    doctor.add_argument("--auth", action="store_true", help="Check local sign-in status")
    doctor.add_argument(
        "--network",
        action="store_true",
        help="Probe the GraphQL endpoint explicitly set in ACSYS_GRAPHQL_URL",
    )
    doctor.add_argument(
        "--read",
        metavar="DRF",
        help=(
            "Wait for one GraphQL reply, even for a periodic DRF, or time out. "
            "A DRF is required; there is no default device. "
            "Prefer an immediate request (@I). Implies --network."
        ),
    )
    commands.add_parser("login", help="Sign in using the system browser")
    commands.add_parser("logout", help="Remove the local access token")
    auth = commands.add_parser("auth", help="Inspect local authentication")
    auth.add_subparsers(dest="auth_command", required=True).add_parser(
        "status", help="Show local sign-in status"
    )
    args = parser.parse_args(argv)
    if args.command == "doctor":
        return _doctor(args)
    return _auth_command(args.command)


def _auth_command(command):
    try:
        config = ClientConfig.from_environment()
        fixed_redirect = command == "login" and _fixed_redirect_from_environment()
        store = AccessStore(config)
        if command == "login":
            # Check the store before starting a browser flow.
            store.read()
            store.write(*_authorize(config, fixed_redirect=fixed_redirect))
            print("Signed in locally.")
        elif command == "logout":
            store.delete()
            print("Signed out locally. Browser SSO and issued tokens are not revoked.")
        else:
            return _auth_status(config, store)
        return 0
    except LoginError as exc:
        print(f"acsys: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("acsys: Cancelled.", file=sys.stderr)
        return 130
    except Exception:
        # Never print an exception from OAuth, the browser, or credential storage.
        print(
            "acsys: Could not complete the local authentication command.",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    sys.exit(main())
