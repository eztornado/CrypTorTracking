"""Serve the built React SPA from FastAPI, with history-mode fallback."""
from __future__ import annotations

from pathlib import Path

from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope


class SPAStaticFiles(StaticFiles):
    """Static files + ``index.html`` fallback for client-side routes.

    API paths are never rewritten to the SPA: unknown ``/api/...`` requests keep
    returning a 404 JSON response instead of the HTML shell.
    """

    async def get_response(self, path: str, scope: Scope) -> Response:
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if (
                exc.status_code == 404
                and path != "api"
                and not path.startswith("api/")
                and "." not in Path(path).name
            ):
                return await super().get_response("index.html", scope)
            raise
