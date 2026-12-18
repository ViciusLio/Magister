"""The Control Room's pages and their scripts must come from the same version.

Dress rehearsal (17/12): after an update a browser served a cached old index.html with the new
app.js, and boot crashed on a missing element. `no-cache` lets the browser keep a copy but makes
it ask the server (a cheap 304 when nothing changed) before using it.
"""

from __future__ import annotations

from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

NO_CACHE = {"Cache-Control": "no-cache"}


class RevalidatedStaticFiles(StaticFiles):
    """Static files the browser must revalidate before every use."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response
