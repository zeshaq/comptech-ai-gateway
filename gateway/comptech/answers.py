"""What callers get back from a model call when the engine answers with an error, or streams.

The engine (the LiteLLM code inside the gateway) words its errors itself, with its own name and often
the model server's text, which can hold the model server's address or echo the prompt. None of that text
ever reaches a caller (plan-no-litellm-name.md):

- **Errors: a fixed table.** Each kind of engine error maps to one row: our status, OpenAI's error type and
  ``code``, and our sentence. The engine's error class is read from its message only to choose the row;
  when it is not known, the engine's status chooses; when that is not known either, the last row. A
  model server's 401, 404 or 429 becomes 502: passing it on would tell the caller their own token, path or
  limit was at fault. A call too long for the model stays 400 with ``context_length_exceeded``.
- **Streams: an allow-list of frames.** A stream is cut into its frames (``data: ...`` blocks ending in a
  blank line), joined across the pieces they arrive in. Only these pass, unchanged: a chunk in OpenAI's
  shape, ``data: [DONE]``, and comment lines (keep-alive pings). Anything else (the engine writes errors
  in at least two shapes) is replaced by one error frame of ours, built from the same table, and the
  stream ends there. Nothing inside a chunk is searched or changed: a model may say any word.

Nothing here changes what reaches the model: it only judges what comes back.
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from starlette.types import Message, Send


@dataclass(frozen=True)
class Row:
    kind: str  # recorded as error_kind
    status: int
    type: str  # OpenAI's error type
    code: str
    message: str


ROWS: Final[Mapping[str, Row]] = {
    r.kind: r
    for r in (
        Row("context_too_long", 400, "invalid_request_error", "context_length_exceeded",
            "The call is too long for the model. Send shorter messages, or ask for fewer answer tokens."),
        Row("call_not_accepted", 400, "invalid_request_error", "invalid_request",
            "The model server could not accept this call's fields or values."),
        Row("model_server_refused", 502, "server_error", "model_server_refused", "The model server refused this call."),
        Row("model_server_timeout", 504, "server_error", "model_server_timeout", "The model server did not answer in time."),
        Row("model_server_unavailable", 502, "server_error", "model_server_unavailable",
            "The model server could not be reached, or it failed."),
        Row("model_server_error", 502, "server_error", "model_server_error", "The model server could not answer this call."),
    )
}

# The engine's error classes (litellm/exceptions.py and the OpenAI client's), each to its row.
CLASS_ROWS: Final[Mapping[str, str]] = {
    "ContextWindowExceededError": "context_too_long",
    "BadRequestError": "call_not_accepted",
    "UnprocessableEntityError": "call_not_accepted",
    "UnsupportedParamsError": "call_not_accepted",
    "JSONSchemaValidationError": "call_not_accepted",
    "InvalidRequestError": "call_not_accepted",
    "AuthenticationError": "model_server_refused",
    "PermissionDeniedError": "model_server_refused",
    "NotFoundError": "model_server_refused",
    "RateLimitError": "model_server_refused",
    "ContentPolicyViolationError": "model_server_refused",
    "Timeout": "model_server_timeout",
    "APITimeoutError": "model_server_timeout",
    "APIConnectionError": "model_server_unavailable",
    "ServiceUnavailableError": "model_server_unavailable",
    "InternalServerError": "model_server_unavailable",
    "BadGatewayError": "model_server_unavailable",
    "MidStreamFallbackError": "model_server_unavailable",
}

# The engine writes its class into its messages as "litellm.<Class>:" (sometimes with a module path).
_CLASS_IN_MESSAGE: Final = re.compile(r"litellm\.(?:[A-Za-z_][A-Za-z0-9_]*\.)*([A-Za-z][A-Za-z0-9]*)\s*:")


def row_for(engine_status: int | None, text: str) -> Row:
    """The row for an engine error: by its class when the text names one we know, else by its status."""
    for match in _CLASS_IN_MESSAGE.finditer(text):
        kind = CLASS_ROWS.get(match.group(1))
        if kind is not None:
            return ROWS[kind]
    if engine_status in (400, 422):
        return ROWS["call_not_accepted"]
    if engine_status in (401, 403, 404, 429):
        return ROWS["model_server_refused"]
    if engine_status in (408, 504):
        return ROWS["model_server_timeout"]
    if engine_status is not None and 500 <= engine_status < 600:
        return ROWS["model_server_unavailable"]
    return ROWS["model_server_error"]


def error_body(row: Row) -> bytes:
    return json.dumps({"error": {"message": row.message, "type": row.type, "param": None, "code": row.code}}).encode()


# ----- streams -----
CHUNK_OBJECTS: Final = frozenset({"chat.completion.chunk", "text_completion"})
_FRAME_END: Final = re.compile(rb"\r?\n\r?\n")


def frame_allowed(frame: bytes) -> bool:
    """True for a frame that may pass unchanged: comment lines only, data: [DONE], or one chunk in OpenAI's shape."""
    try:
        text = frame.decode("utf-8")
    except UnicodeDecodeError:
        return False
    lines = [line.rstrip("\r") for line in text.split("\n")]
    if all(line.startswith(":") for line in lines):
        return True
    if len(lines) != 1 or not lines[0].startswith("data: "):
        return False
    data = lines[0][len("data: "):]
    if data == "[DONE]":
        return True
    try:
        chunk = json.loads(data)
    except ValueError:
        return False
    return isinstance(chunk, dict) and "error" not in chunk and chunk.get("object") in CHUNK_OBJECTS


def error_frame(row: Row) -> bytes:
    return b"data: " + error_body(row) + b"\n\n"


class AnswerGuard:
    """Sits between the engine and the caller for one model call. Remembers what the engine answered
    (engine_status) and what the caller got (error_kind, answer_status), for the call's record."""

    def __init__(self, send: Send) -> None:
        self.send = send
        self.engine_status: int | None = None
        self.answer_status: int | None = None
        self.error_kind: str | None = None
        self._mode: str | None = None  # "pass", "error" or "stream"
        self._held: list[bytes] = []
        self._buffer = b""
        self._ended = False  # a stream closed by our error frame

    async def __call__(self, message: Message) -> None:
        if message["type"] == "http.response.start":
            await self._start(message)
        elif message["type"] == "http.response.body":
            await self._body(message)
        else:
            await self.send(message)

    async def _start(self, message: Message) -> None:
        status = message.get("status", 0)
        self.engine_status = status
        headers = message.get("headers", [])
        content_type = next((v for k, v in headers if k.lower() == b"content-type"), b"").split(b";")[0].strip().lower()
        if status >= 400:
            self._mode = "error"  # held until the whole body is in, then replaced
            return
        self._mode = "stream" if content_type == b"text/event-stream" else "pass"
        self.answer_status = status
        await self.send(message)

    async def _body(self, message: Message) -> None:
        more = message.get("more_body", False)
        chunk = message.get("body", b"")
        if self._mode == "error":
            self._held.append(chunk)
            if not more:
                row = row_for(self.engine_status, b"".join(self._held).decode("utf-8", "replace"))
                self.error_kind, self.answer_status = row.kind, row.status
                body = error_body(row)
                await self.send({"type": "http.response.start", "status": row.status, "headers": [
                    (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
                await self.send({"type": "http.response.body", "body": body, "more_body": False})
            return
        if self._mode != "stream":
            await self.send(message)
            return
        if self._ended:
            return  # the caller's answer was closed by our error frame; the rest of the engine's stream is dropped
        self._buffer += chunk
        out = []
        while not self._ended:
            match = _FRAME_END.search(self._buffer)
            if match is None:
                break
            frame, self._buffer = self._buffer[:match.start()], self._buffer[match.end():]
            out.append(self._judge(frame))
        if not more and not self._ended and self._buffer.strip():
            out.append(self._judge(self._buffer))
            self._buffer = b""
        # After an error frame the answer ends here, whatever the engine still sends.
        await self.send({"type": "http.response.body", "body": b"".join(out), "more_body": more and not self._ended})

    def _judge(self, frame: bytes) -> bytes:
        if not frame.strip():
            return b""
        if frame_allowed(frame):
            return frame + b"\n\n"
        row = row_for(None, frame.decode("utf-8", "replace"))
        # A known engine class picks its row; an unknown frame is the general "could not answer" row.
        self.error_kind = row.kind
        self._ended = True
        return error_frame(row)

