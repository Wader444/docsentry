"""Vercel entry point: expose the FastAPI workbench as an ASGI app.

vercel.json rewrites every route here with the original path in the
__path query parameter; this wrapper restores it so FastAPI routing and
the workspace-password middleware see the real path.
"""
import os
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("VERCEL", "1")

from docsentry.web.server import app as _app  # noqa: E402


class RestorePath:
    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            query = parse_qsl(scope.get("query_string", b"").decode(), keep_blank_values=True)
            original = dict(query).pop("__path", None)
            if original is not None:
                scope = dict(scope)
                scope["path"] = "/" + original.lstrip("/")
                scope["raw_path"] = scope["path"].encode()
                scope["query_string"] = urlencode(
                    [(k, v) for k, v in query if k != "__path"]).encode()
        await self.inner(scope, receive, send)


app = RestorePath(_app)
