"""Approved settings via the authenticated ACSys HTTPS API."""

import asyncio
import math
from enum import Enum
from time import time

from acsys._cli import AccessStore, ClientConfig, LoginError
from acsys.status import Status

__all__ = ["set_beau", "set_amanda_410", "SettingError", "SettingOutcomeUnknown"]

_ENDPOINT = "https://ad-api.fnal.gov/acsys"
_APPROVED_LOGIN = ("https://ad-auth.fnal.gov/realms/acsys", "flutter-pkce")
_TIMEOUT = (5, 10)  # Connect and read timeouts, in seconds.


class _Setting(Enum):
    BEAU = ("G:BEAU.SETTING", """
mutation SetBeau($value: DevValue!) {
    setDevice(device: "G:BEAU.SETTING", value: $value) { status }
}
""")
    AMANDA_410 = ("G:AMANDA.SETTING", """
mutation SetAmanda410($value: DevValue!) {
    setDevice(device: "G:AMANDA.SETTING", value: $value) { status }
}
""")


class SettingError(RuntimeError):
    """The setting could not be completed or confirmed."""


class SettingOutcomeUnknown(SettingError):
    """The request may have taken effect; do not retry blindly."""


def _local_access_token() -> str:
    try:
        config = ClientConfig.from_environment()
    except LoginError:
        config = None
    if config is None or (config.issuer, config.client_id) != _APPROVED_LOGIN:
        raise SettingError(
            "Configure the approved ACSys issuer and client before signing in."
        )

    try:
        record = AccessStore(config)._read_record()
    except LoginError:
        # Raise outside the handler so the keyring exception is not retained.
        pass
    else:
        if record is not None:
            token, expires_at = record
            if expires_at > time():
                return token
        raise SettingError("No unexpired local sign-in. Run acsys login.")
    raise SettingError(
        "Could not read the local sign-in. Check the OS keyring and acsys login."
    )


def _post_setting(setting: _Setting, scalar: float) -> Status:
    if not isinstance(setting, _Setting):
        raise TypeError("Expected an approved setting.")
    device, mutation = setting.value
    try:
        import requests
    except ImportError:
        requests = None
    if requests is None:
        raise SettingError("Install acsys[login] to use the setting API.")

    token = _local_access_token()

    try:
        # A fresh Session uses the stock adapters (zero retries). Do not let
        # netrc, environmental proxies or CA bundle overrides affect this POST.
        with requests.Session() as session:
            session.trust_env = False
            response = session.post(
                _ENDPOINT,
                headers={"Authorization": f"Bearer {token}"},
                json={"query": mutation, "variables": {"value": {"scalarVal": scalar}}},
                timeout=_TIMEOUT,
                allow_redirects=False,
                verify=True,
            )
            if response.status_code == 200:
                payload = response.json()
                if isinstance(payload, dict) and "errors" not in payload:
                    code = payload["data"]["setDevice"]["status"]
                    if type(code) is int:
                        return Status(code)  # Preserve Status's existing range checks.
    except (requests.RequestException, ValueError, KeyError, TypeError, RecursionError):
        pass
    # Neither the raw response nor the underlying exception belongs in diagnostics.
    raise SettingOutcomeUnknown(
        f"{device} outcome is unknown. Verify the setting before retrying."
    )


async def set_beau(value: float) -> Status:
    """Send one finite scalar setting to G:BEAU.SETTING and return its status.

    Requires an unexpired local ``acsys login`` for the approved issuer/client.
    A returned status may indicate an ACNET failure; check ``is_success``.
    Invalid input raises ValueError; local sign-in failures raise SettingError.
    An unconfirmed request raises SettingOutcomeUnknown and is never retried.
    Cancelling the await does not stop an in-flight POST; verify the setting
    before retrying after cancellation.
    """
    if type(value) not in (int, float):
        raise ValueError("The setting must be a finite real number.")
    try:
        scalar = float(value)
    except OverflowError:
        scalar = math.inf
    if not math.isfinite(scalar):
        raise ValueError("The setting must be a finite real number.")
    return await asyncio.to_thread(_post_setting, _Setting.BEAU, scalar)


async def set_amanda_410() -> Status:
    """Send the fixed scalar 410.0 to G:AMANDA.SETTING and return its status.

    Requires an unexpired local ``acsys login``. Check ``is_success`` on the
    returned status. An unconfirmed request raises SettingOutcomeUnknown and
    is never retried. Cancelling the await does not stop an in-flight POST.
    """
    return await asyncio.to_thread(_post_setting, _Setting.AMANDA_410, 410.0)
