"""Minimal standard-library HTTP transport used when requests is unavailable."""

from __future__ import annotations

import json as json_module
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


class TransportConnectionError(OSError):
    pass


class TransportTimeoutError(TimeoutError):
    pass


class TransportRequestError(OSError):
    pass


class TransportRedirectError(TransportRequestError):
    pass


class _RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise TransportRedirectError(
            f"Provider endpoint redirected unexpectedly to {newurl!r}."
        )


class Response:
    def __init__(self, status_code: int, body: bytes, headers=None):
        self.status_code = status_code
        self.headers = headers if headers is not None else {}
        self.ok = 200 <= status_code < 300
        self.text = body.decode("utf-8", errors="replace")

    def json(self):
        return json_module.loads(self.text)


def post(
    url: str,
    *,
    headers: dict[str, str],
    json: dict,
    timeout: int,
    allow_redirects: bool = False,
) -> Response:
    request = Request(
        url,
        data=json_module.dumps(json, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        opener = build_opener() if allow_redirects else build_opener(_RejectRedirects)
        with opener.open(request, timeout=timeout) as response:
            return Response(response.status, response.read(), response.headers)
    except HTTPError as exc:
        return Response(exc.code, exc.read(), exc.headers)
    except TimeoutError as exc:
        raise TransportTimeoutError(str(exc)) from exc
    except URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise TransportTimeoutError(str(exc)) from exc
        raise TransportConnectionError(str(exc)) from exc
    except OSError as exc:
        raise TransportRequestError(str(exc)) from exc
