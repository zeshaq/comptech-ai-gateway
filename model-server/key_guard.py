"""A key on every route of the model server (step 6), loaded into vLLM with --middleware key_guard.KeyGuard.

A "middleware" is a small piece of code that a web server runs on every request before its own code. vLLM's web
server follows ASGI, the standard way Python web servers pass requests to such code, so this guard sees every
request first and turns away any without the key.

vLLM's own key setting guards only some of its routes: in 0.35.0, POST /invocations runs the model without a
key, and /tokenize, /detokenize and /metrics are open too. This guard sits in front of all of them. Every
request, and every websocket, must carry "Authorization: Bearer <key>", except GET or HEAD /health, which
Docker's health check uses.

The key comes from VLLM_API_KEY, which the stack file fills from the .env file's COMPTECH_GW_MODEL_API_KEY.
The guard refuses a key shorter than 32 characters. vLLM's web server builds it only at the first request, so
that refusal alone would leave vLLM running and answering 500; the container's entry point
(launch_model.py) checks the key's length before vLLM starts, so a short key stops the container. The guard
never logs the key or a request.

Python's standard library only, so it runs inside vLLM's image as it is.
"""

import hmac
import os
from typing import Final

KEY_ENV: Final = "VLLM_API_KEY"
MIN_KEY_LENGTH: Final = 32
OPEN_PATHS: Final = frozenset({"/health"})
OPEN_METHODS: Final = frozenset({"GET", "HEAD"})
REFUSAL: Final = b'{"error":"A valid key is needed to call this model server."}'


class KeyGuard:
    """The middleware. vLLM adds a class with app.add_middleware(KeyGuard), so it takes only app."""

    def __init__(self, app, key: str | None = None) -> None:
        key = os.environ.get(KEY_ENV, "") if key is None else key
        if len(key) < MIN_KEY_LENGTH:
            raise RuntimeError(
                f"The model server needs {KEY_ENV} of at least {MIN_KEY_LENGTH} characters "
                "(COMPTECH_GW_MODEL_API_KEY in the .env file)."
            )
        self.app = app
        self._expected = b"bearer " + key.encode()

    def _allowed(self, scope) -> bool:
        if scope["type"] == "http" and scope.get("path") in OPEN_PATHS and scope.get("method") in OPEN_METHODS:
            return True
        given = [value for name, value in scope.get("headers", []) if name.lower() == b"authorization"]
        if len(given) != 1:
            return False
        scheme, _, token = given[0].partition(b" ")
        return hmac.compare_digest(scheme.lower() + b" " + token.strip(), self._expected)

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] not in ("http", "websocket") or self._allowed(scope):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        await send({"type": "http.response.start", "status": 401, "headers": [
            (b"content-type", b"application/json"), (b"content-length", str(len(REFUSAL)).encode()),
            (b"www-authenticate", b"Bearer")]})
        await send({"type": "http.response.body", "body": REFUSAL})
