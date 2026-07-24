from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from threading import Thread

import pytest

import epub_dual_language.http_transport as http_transport
from epub_dual_language.http_transport import post


class _Handler(BaseHTTPRequestHandler):
    status = 200
    body = b'{"ok": true}'
    redirect = False

    def do_POST(self):  # noqa: N802 - stdlib callback name.
        if self.redirect:
            self.send_response(302)
            self.send_header("Location", f"http://{self.server.server_address[0]}:{self.server.server_address[1]}/elsewhere")
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            return
        self.send_response(self.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(self.body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *_args):
        return


def _serve(handler_type):
    server = HTTPServer(("127.0.0.1", 0), handler_type)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def test_standard_library_transport_parses_success_and_status() -> None:
    handler = type("SuccessHandler", (_Handler,), {})
    # Some Windows endpoint-security products occasionally abort the first
    # newly-created loopback connection. Recreate the isolated server once;
    # this tests response parsing rather than OS socket policy.
    for attempt in range(2):
        server = _serve(handler)
        try:
            response = post(
                f"http://127.0.0.1:{server.server_port}/chat/completions",
                headers={"Authorization": "Bearer test"},
                json={"model": "test"},
                timeout=2,
            )
            assert response.ok
            assert response.json() == {"ok": True}
            break
        except http_transport.TransportRequestError:
            if attempt:
                raise
        finally:
            server.shutdown()
            server.server_close()


def test_standard_library_transport_does_not_follow_redirects() -> None:
    rejector = http_transport._RejectRedirects()
    with pytest.raises(http_transport.TransportRedirectError, match="redirected"):
        rejector.redirect_request(None, None, 302, "Found", {}, "https://elsewhere.example")
