"""The routes the Comptech gateway answers. Exact paths only, no prefixes.

Anything not listed answers 404, at every request (see main.py). Add a path
only when a caller needs it, with a test in tests/comptech/.
"""

import json
from typing import Final

from starlette.types import ASGIApp, Receive, Scope, Send

COMPTECH_EXACT_PATHS: Final[frozenset[str]] = frozenset(
    {
        # Model calls (OpenAI-compatible)
        "/v1/chat/completions",
        "/chat/completions",
        "/v1/completions",
        "/completions",
        "/v1/embeddings",
        "/embeddings",
        "/v1/models",
        "/models",
        # Probes for the container platform. No other /health/... path.
        "/health/liveliness",
        "/health/liveness",
        "/health/readiness",
    }
)


def is_allowed(path: str) -> bool:
    """True only for an exact match. A trailing slash or a double slash is not a match."""
    return path in COMPTECH_EXACT_PATHS


_NOT_FOUND_BODY: Final = json.dumps({"detail": "Not Found"}).encode()


class AllowlistOnly:
    """ASGI wrapper: requests and websockets reach the app only on allowed paths."""

    def __init__(self, inner: ASGIApp) -> None:
        self.inner = inner

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope["type"]
        if kind in ("http", "websocket") and not is_allowed(scope.get("path", "")):
            if kind == "http":
                await send(
                    {
                        "type": "http.response.start",
                        "status": 404,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"content-length", str(len(_NOT_FOUND_BODY)).encode()),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": _NOT_FOUND_BODY})
            else:
                await send({"type": "websocket.close", "code": 1008})
            return
        await self.inner(scope, receive, send)
