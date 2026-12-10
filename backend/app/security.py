"""Optional HTTP Basic Auth for self-hosted deployments.

The app has no user accounts. When exposed to the internet (e.g. Coolify), set
``BASIC_AUTH_USER`` and ``BASIC_AUTH_PASSWORD`` to protect the whole app with a
single shared credential. Leave both empty for local development.
"""
from __future__ import annotations

import base64
import binascii
import secrets
from collections.abc import Awaitable, Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

_REALM = 'Basic realm="CrypTorTracking"'


class BasicAuthMiddleware(BaseHTTPMiddleware):
    def __init__(
        self,
        app,
        *,
        username: str,
        password: str,
        exempt_paths: set[str] | frozenset[str] = frozenset(),
    ) -> None:
        super().__init__(app)
        self.username = username
        self.password = password
        self.exempt_paths = frozenset(exempt_paths)

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path in self.exempt_paths:
            return await call_next(request)

        header = request.headers.get("Authorization", "")
        scheme, _, credentials = header.partition(" ")
        if scheme.lower() == "basic" and credentials:
            try:
                decoded = base64.b64decode(credentials, validate=True).decode("utf-8")
            except (binascii.Error, UnicodeDecodeError):
                decoded = ""
            username, separator, password = decoded.partition(":")
            if (
                separator
                and secrets.compare_digest(
                    username.encode("utf-8"), self.username.encode("utf-8")
                )
                and secrets.compare_digest(
                    password.encode("utf-8"), self.password.encode("utf-8")
                )
            ):
                return await call_next(request)

        return JSONResponse(
            {"detail": "Authentication required"},
            status_code=401,
            headers={"WWW-Authenticate": _REALM},
        )
