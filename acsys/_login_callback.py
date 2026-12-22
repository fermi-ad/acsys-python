"""One-shot loopback receiver for the native OAuth client."""

import errno
import hmac
import os
import re
import socket
import webbrowser
from http.server import BaseHTTPRequestHandler
from socketserver import TCPServer
from threading import Event, Thread, Timer
from time import monotonic
from urllib.parse import parse_qs

HOST = "127.0.0.1"
PATH = "/acsys/callback"
FIXED_PORT = 60000
FIXED_AUTHORITY = f"localhost:{FIXED_PORT}"
FIXED_REDIRECT_URI = f"http://{FIXED_AUTHORITY}{PATH}"
CALLBACK_TIMEOUT = 300
REQUEST_TIMEOUT = 2


class CallbackError(Exception):
    pass


class _Handler(BaseHTTPRequestHandler):
    def handle(self):
        # Inactivity timeouts alone do not bound a request that trickles bytes.
        remaining = min(REQUEST_TIMEOUT, self.server.deadline - monotonic())
        if remaining <= 0:
            return
        with _RequestDeadline(self.connection, remaining):
            super().handle()

    def log_message(self, format, *args):
        pass  # Request lines can contain authorization codes and state.

    def send_error(self, code, message=None, explain=None):
        self._reply(code, b"The sign-in callback was not accepted.")

    def _reply(self, code, body):
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if getattr(self, "command", None) != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        target = self.requestline.split()[1]
        path, separator, query = target.partition("?")
        if path != PATH:
            self.send_error(404)
            return
        if (
            self.headers.get_all("Host") != [self.server.authority]
            or not separator
            or re.search(r"%(?![0-9a-fA-F]{2})|#", query)
        ):
            self.send_error(400)
            return
        try:
            params = parse_qs(
                query,
                keep_blank_values=True,
                strict_parsing=True,
                errors="strict",
                max_num_fields=16,
            )
        except ValueError:
            self.send_error(400)
            return
        state = _single(params, "state")
        code = _single(params, "code")
        error = _single(params, "error")
        issuer = params.get("iss")
        if (
            state is None
            or not state.isascii()
            or not hmac.compare_digest(state, self.server.state)
            or (
                issuer != [self.server.issuer]
                and (issuer is not None or self.server.require_issuer)
            )
            or not (
                (code and "error" not in params) or (error and "code" not in params)
            )
            or monotonic() >= self.server.deadline
        ):
            self.send_error(400)
            return
        self.server.result = (code, error is not None)
        self._reply(200, b"Return to the ACSys terminal to see the sign-in result.")


def _single(params, name):
    values = params.get(name, [])
    if len(values) == 1 and values[0] and all(33 <= ord(c) <= 126 for c in values[0]):
        return values[0]
    return None


class _RequestDeadline:
    def __init__(self, connection, seconds):
        self.connection = connection
        self.timer = Timer(seconds, self._shutdown)
        self.timer.daemon = True

    def _shutdown(self):
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def __enter__(self):
        self.timer.start()

    def __exit__(self, *exc):
        self.timer.cancel()


class LoopbackCallback(TCPServer):
    timeout = 0.1

    def __init__(self, issuer, require_issuer, *, fixed_redirect=False):
        port = FIXED_PORT if fixed_redirect else 0
        # On POSIX, let a fresh login rebind after the previous connection closes.
        # Do not enable this on Windows, where it can share an active listener.
        self.allow_reuse_address = fixed_redirect and os.name == "posix"
        try:
            super().__init__((HOST, port), _Handler)
        except OSError as exc:
            if fixed_redirect and exc.errno == errno.EADDRINUSE:
                raise CallbackError(
                    f"The sign-in callback port {HOST}:{port} is already in use. "
                    "Free the port and retry."
                ) from None
            raise
        self.authority = FIXED_AUTHORITY if fixed_redirect else f"{HOST}:{self.server_address[1]}"
        self.redirect_uri = f"http://{self.authority}{PATH}"
        self.issuer = issuer
        self.require_issuer = require_issuer
        self.result = None

    def handle_error(self, request, client_address):
        # A dropped browser connection should not log the request or its values.
        pass

    def wait(self, url, state):
        self.state = state
        self.deadline = monotonic() + CALLBACK_TIMEOUT
        browser_failed = Event()

        def launch():
            try:
                if webbrowser.open(url, new=1):
                    return
            except Exception:
                pass
            browser_failed.set()

        # Some browser launchers block until their window closes.
        Thread(target=launch, daemon=True).start()
        while self.result is None and monotonic() < self.deadline:
            if browser_failed.is_set():
                raise CallbackError("Could not open the system browser for sign-in.")
            self.timeout = min(self.timeout, max(0, self.deadline - monotonic()))
            self.handle_request()
        if self.result is None:
            raise CallbackError("Sign-in timed out waiting for the browser callback.")
        code, denied = self.result
        if denied:
            raise CallbackError("Sign-in was denied or cancelled by the provider.")
        return code
