"""The outermost layer of the Comptech gateway: what a request may contain.

Every request passes through ``RequestFilter`` before LiteLLM sees it:

- **Paths:** only the exact paths in allowlist.py; anything else is 404.
- **Methods:** POST for model calls, GET for the model list and the probes; anything else is 405.
- **No websockets** and **no query strings**.
- **Headers:** only a short list reaches LiteLLM; every other header is dropped.
  LiteLLM reads many headers of its own (``x-litellm-model``, ``x-litellm-tags``,
  ``x-litellm-user-id``, other key headers, ``origin`` for browser access, ...).
- **Bodies of model calls:** JSON only, not compressed, at most
  ``COMPTECH_GW_MAX_BODY_BYTES`` (10 MB by default), and only the standard
  OpenAI fields for that call. LiteLLM accepts many more fields, some of which
  pick another provider (``custom_llm_provider``), an address or credentials,
  so the call would leave for a hosted service while the model name still
  says the local one.

A refusal is a plain JSON answer; the request never reaches LiteLLM.
"""

import json
import os
from collections.abc import Awaitable, Callable, Mapping
from typing import Final

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from gateway.comptech.allowlist import COMPTECH_EXACT_PATHS

DEFAULT_MAX_BODY_BYTES: Final = 10_000_000

_CHAT_FIELDS: Final = frozenset(
    {
        "model", "messages", "temperature", "top_p", "n", "stream", "stream_options", "stop",
        "max_tokens", "max_completion_tokens", "presence_penalty", "frequency_penalty", "logit_bias",
        "logprobs", "top_logprobs", "user", "response_format", "seed", "tools", "tool_choice",
        "parallel_tool_calls",
    }
)
_COMPLETION_FIELDS: Final = frozenset(
    {
        "model", "prompt", "suffix", "max_tokens", "temperature", "top_p", "n", "stream", "stream_options",
        "logprobs", "echo", "stop", "presence_penalty", "frequency_penalty", "best_of", "logit_bias", "user",
        "seed",
    }
)
_EMBEDDING_FIELDS: Final = frozenset({"model", "input", "encoding_format", "dimensions", "user"})

# The body fields each model-call path accepts. A path here takes POST only.
BODY_FIELDS: Final[Mapping[str, frozenset[str]]] = {
    "/v1/chat/completions": _CHAT_FIELDS,
    "/chat/completions": _CHAT_FIELDS,
    "/v1/completions": _COMPLETION_FIELDS,
    "/completions": _COMPLETION_FIELDS,
    "/v1/embeddings": _EMBEDDING_FIELDS,
    "/embeddings": _EMBEDDING_FIELDS,
}
GET_PATHS: Final = COMPTECH_EXACT_PATHS - BODY_FIELDS.keys()

# The only request headers LiteLLM is shown. Names are lower case, as ASGI gives them.
ALLOWED_HEADERS: Final = frozenset(
    {b"host", b"content-type", b"content-length", b"authorization", b"accept", b"accept-encoding", b"user-agent", b"connection"}
)

assert BODY_FIELDS.keys() <= COMPTECH_EXACT_PATHS


class _Refusal(Exception):
    def __init__(self, status: int, message: str) -> None:
        self.status = status
        self.message = message


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key == name:
            return value.decode("latin-1")
    return None


def check_fields(path: str, body: bytes) -> None:
    """Raise _Refusal unless the body is a JSON object with only the allowed fields for this path."""
    try:
        data = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise _Refusal(400, "The request body must be valid JSON.") from None
    if not isinstance(data, dict):
        raise _Refusal(400, "The request body must be a JSON object.")
    extra = sorted(set(data) - BODY_FIELDS[path])
    if extra:
        raise _Refusal(400, f"These fields are not accepted by this gateway: {', '.join(extra)}.")


async def _send_json(send: Send, status: int, payload: object) -> None:
    body = json.dumps(payload).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
        }
    )
    await send({"type": "http.response.body", "body": body})


async def _send_refusal(send: Send, refusal: _Refusal) -> None:
    if refusal.status == 404:
        await _send_json(send, 404, {"detail": "Not Found"})
    elif refusal.status == 405:
        await _send_json(send, 405, {"detail": "Method Not Allowed"})
    else:
        await _send_json(
            send,
            refusal.status,
            {"error": {"message": refusal.message, "type": "invalid_request_error", "code": str(refusal.status)}},
        )


class RequestFilter:
    def __init__(self, inner: ASGIApp, max_body_bytes: int | None = None) -> None:
        self.inner = inner
        self.max_body_bytes = (
            max_body_bytes
            if max_body_bytes is not None
            else int(os.environ.get("COMPTECH_GW_MAX_BODY_BYTES", DEFAULT_MAX_BODY_BYTES))
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope["type"]
        if kind == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if kind != "http":
            await self.inner(scope, receive, send)
            return
        try:
            receive = await self._check(scope, receive)
        except _Refusal as refusal:
            await _send_refusal(send, refusal)
            return
        clean_scope = dict(scope)
        clean_scope["headers"] = [(k, v) for k, v in scope.get("headers", []) if k in ALLOWED_HEADERS]
        await self.inner(clean_scope, receive, send)

    async def _check(self, scope: Scope, receive: Receive) -> Receive:
        path = scope.get("path", "")
        method = scope.get("method", "")
        if path not in COMPTECH_EXACT_PATHS:
            raise _Refusal(404, "Not Found")
        if scope.get("query_string"):
            raise _Refusal(400, "Query strings are not accepted by this gateway.")
        if path in GET_PATHS:
            if method != "GET":
                raise _Refusal(405, "Method Not Allowed")
            if _header(scope, b"transfer-encoding") or (_header(scope, b"content-length") or "0") != "0":
                raise _Refusal(400, "A GET request must not have a body.")
            return receive
        if method != "POST":
            raise _Refusal(405, "Method Not Allowed")
        content_type = (_header(scope, b"content-type") or "").split(";")[0].strip().lower()
        if content_type != "application/json":
            raise _Refusal(415, "The request body must be sent as application/json.")
        encoding = (_header(scope, b"content-encoding") or "identity").strip().lower()
        if encoding != "identity":
            raise _Refusal(415, "Compressed request bodies are not accepted by this gateway.")
        declared = _header(scope, b"content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > self.max_body_bytes):
            raise _Refusal(413, "The request body is too large.")
        body = await self._read_body(receive)
        check_fields(path, body)
        return _replay(body, receive)

    async def _read_body(self, receive: Receive) -> bytes:
        chunks: list[bytes] = []
        size = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                raise _Refusal(400, "The client went away.")
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > self.max_body_bytes:
                raise _Refusal(413, "The request body is too large.")
            chunks.append(chunk)
            if not message.get("more_body", False):
                return b"".join(chunks)


def _replay(body: bytes, receive: Receive) -> Callable[[], Awaitable[Message]]:
    """A receive() that gives the checked body once, then hands over to the real one (for disconnects)."""
    sent = False

    async def replay() -> Message:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return replay
