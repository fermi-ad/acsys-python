"""Read-only GraphQL checks for the doctor CLI.

The no-redirect connector relies on websockets 15's redirect hook. Other
major versions are rejected rather than assuming the hook is still honored.
The timeout bounds the probe, not the OS resolver: an outstanding DNS lookup
can outlive the check and delay interpreter shutdown.
"""

import asyncio
import ipaddress
import json
import logging
import os
import re
import sys
from contextlib import asynccontextmanager, closing, suppress
from urllib.parse import urlsplit

from ._graphql import QUERY, SubscriptionConnection, _OPERATION_ID, _PROTOCOL, receive


_TIMEOUT = 10
_CLOSE_TIMEOUT = 1
_TAG = 0
_AUTHORITY = re.compile(r'(?:[a-zA-Z0-9._-]+|\[[a-fA-F0-9:.]+\])(?::[0-9]+)?')

# Even when application debug logging is enabled, don't log URLs or frames.
_WIRE_LOG = logging.Logger(__name__ + '.wire')
_WIRE_LOG.disabled = True


class _ProbeError(Exception):
    """Failure with a fixed message safe to show to the user."""


def _validate_endpoint(endpoint):
    if (any(not '!' <= char <= '~' for char in endpoint)
            or any(char in endpoint for char in '?#\\')):
        raise ValueError
    url = urlsplit(endpoint)
    if (url.scheme not in ('ws', 'wss') or not _AUTHORITY.fullmatch(url.netloc)
            or url.port == 0):
        raise ValueError
    hostname = url.hostname
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        if url.netloc.startswith('['):
            raise
        address = None

    if hostname == 'localhost' and url.scheme == 'ws':
        # Don't depend on DNS or hosts-file configuration for cleartext.
        return {'host': '127.0.0.1', 'proxy': None}
    if hostname == 'localhost' or (address is not None and address.is_loopback):
        return {'proxy': None}
    if url.scheme == 'ws':
        raise ValueError
    return {}  # Let websockets resolve the system proxy for remote wss.


def _connector():
    try:
        from websockets import __version__
        from websockets.asyncio.client import connect
        from websockets.exceptions import InvalidStatus
    except ImportError:
        raise _ProbeError('Install the acsys[graphql] extra to run this check.') from None

    if __version__.split('.')[0] != '15' or not callable(getattr(connect, 'process_redirect', None)):
        raise _ProbeError('This check requires websockets 15 to block redirects.')

    class NoRedirectConnect(connect):
        def process_redirect(self, exc):
            if isinstance(exc, InvalidStatus) and 300 <= exc.response.status_code < 400:
                return _ProbeError('WebSocket redirects are not allowed.')
            return exc  # Only a returned URI would cause another connection.

    return NoRedirectConnect


@asynccontextmanager
async def _session(con, connect, dial_options):
    loop = asyncio.get_running_loop()
    close_deadline = loop.time() + _TIMEOUT + _CLOSE_TIMEOUT
    dial = connect(
        con.endpoint, subprotocols=[_PROTOCOL], logger=_WIRE_LOG,
        open_timeout=_TIMEOUT, close_timeout=_CLOSE_TIMEOUT, ping_interval=None,
        **dial_options,
    )
    try:
        ws = await dial
    except BaseException:
        # The opening handshake may already have a transport. Drain its abort
        # before closing our event loop, even if opening was cancelled.
        ws = getattr(dial, 'connection', None)
        if ws is not None:
            ws.transport.abort()
            await ws.wait_closed()
        raise
    # A peer that stops reading can stall writes (even DPM's final complete).
    # Give normal shutdown a grace period, then abort the underlying transport.
    abort = loop.call_at(close_deadline, ws.transport.abort)
    try:
        if ws.subprotocol != _PROTOCOL:
            raise _ProbeError('The server did not negotiate graphql-transport-ws.')
        await ws.send(json.dumps({'type': 'connection_init'}))
        if (await receive(ws))['type'] != 'connection_ack':
            raise _ProbeError('The server did not acknowledge the GraphQL connection.')
        yield ws
    finally:
        try:
            await ws.close()
        except BaseException:
            # The overall timeout can fire while a normal close is in progress.
            ws.transport.abort()
            await ws.wait_closed()
            raise
        finally:
            abort.cancel()


async def _read_once(con, ws, drf):
    from .dpm import DPMContext

    async with DPMContext(con) as dpm:
        await dpm.add_entry(_TAG, drf)
        # SubscriptionList.start() creates its own redirect-capable socket.
        # Start the operation on our already acknowledged socket instead;
        # DPM handles decoding, completion and shutdown as usual.
        await ws.send(json.dumps({
            'id': _OPERATION_ID, 'type': 'subscribe',
            'payload': {'query': QUERY, 'variables': {'drfs': [dpm.get_entry(_TAG)]}},
        }))
        dpm.ws, dpm.tags = ws, (_TAG,)
        try:
            item = await dpm.__anext__()
        except StopAsyncIteration:
            raise _ProbeError('The subscription ended without a reading.') from None
        if not item.is_reading_for(_TAG):
            raise _ProbeError('The device returned a status instead of a reading.')


async def _check(con, connect, dial_options, read):
    async with _session(con, connect, dial_options) as ws:
        if read is not None:
            await _read_once(con, ws, read)


def _run_check(con, connect, dial_options, read):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise _ProbeError('Run this synchronous check outside an active event loop.')

    # Unlike asyncio.run(), closing the loop doesn't wait for a resolver
    # thread if DNS is still outstanding after the connection times out.
    with closing(asyncio.new_event_loop()) as loop:
        loop.set_debug(False)  # asyncio debug logs can include the address.
        task = loop.create_task(asyncio.wait_for(_check(con, connect, dial_options, read), _TIMEOUT))
        try:
            loop.run_until_complete(task)
        finally:
            if not task.done():  # For example, Ctrl-C on Python 3.9.
                task.cancel()
                with suppress(asyncio.CancelledError):
                    loop.run_until_complete(task)


def probe(read=None):
    """Check the explicit endpoint, optionally requiring one DPM reading."""
    endpoint = os.environ.get('ACSYS_GRAPHQL_URL')
    if not endpoint:
        print('acsys: Set ACSYS_GRAPHQL_URL to the GraphQL WebSocket URL.', file=sys.stderr)
        return 2
    try:
        dial_options = _validate_endpoint(endpoint)
    except ValueError:
        print('acsys: Use a wss URL (ws only on loopback), without userinfo, '
              'query or fragment.', file=sys.stderr)
        return 2
    if read is not None and (not isinstance(read, str) or not read.strip()):
        print('acsys: Supply a nonblank DRF for the read check.', file=sys.stderr)
        return 2

    try:
        con = SubscriptionConnection(endpoint)
        _run_check(con, _connector(), dial_options, read)
    except _ProbeError as exc:
        print(f'acsys: {exc}', file=sys.stderr)
    except asyncio.TimeoutError:
        print('acsys: GraphQL check timed out.', file=sys.stderr)
    except KeyboardInterrupt:
        print('acsys: Cancelled.', file=sys.stderr)
        return 130
    except Exception:
        # Exception details may contain the endpoint, DRF or server payloads.
        print('acsys: GraphQL check failed.', file=sys.stderr)
    else:
        print('GraphQL connection acknowledged.' if read is None else 'DPM reading received.')
        return 0
    return 1
