"""What callers get back from a model call when the engine answers with an error, or streams.

The engine (the LiteLLM code inside the gateway) words its errors itself, with its own name and often
the model server's text, which can hold the model server's address or echo the prompt. None of that text
ever reaches a caller (plan-no-litellm-name.md):

- **Errors: a fixed table.** Each kind of engine error maps to one row: our status, OpenAI's error type and
  ``code``, and our sentence. The engine's error class is read only from the start of its error's own message
  (``error.message`` in its JSON answer, or the frame's text), never from anywhere else in the body: the rest
  can echo the caller's text, which must not choose the row. When the class is not known, the engine's status
  chooses; when that is not known either, the last row. A
  model server's 401, 404 or 429 becomes 502: passing it on would tell the caller their own token, path or
  limit was at fault. A call too long for the model stays 400 with ``context_length_exceeded``. At most
  ``MAX_ERROR_BODY`` bytes of an error are held to choose its row; a longer one gets the general row.
- **Streams: an allow-list of frames.** A stream is cut into its frames (``data: ...`` blocks ending in a
  blank line), joined across the pieces they arrive in, read once from start to end (never searched again
  from the start), and at most ``MAX_FRAME`` bytes long: a longer frame, or a longer run with no frame end,
  ends the stream with our error frame (a frame of exactly ``MAX_FRAME`` bytes passes, even when its blank
  line arrives in two pieces). The stream's last frame may end in a single newline. Only these pass, unchanged: a chunk in OpenAI's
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

# The engine starts its error messages with "litellm.<Class>:" (sometimes with a module path).
_CLASS_AT_START: Final = re.compile(r"\s*litellm\.(?:[A-Za-z_][A-Za-z0-9_]*\.)*([A-Za-z][A-Za-z0-9]*)\s*:")


def error_message(text: str) -> str:
    """The engine error's own message: ``error.message`` (or ``message``, ``detail``) of a JSON answer or a
    ``data:`` frame holding one; else the text itself, after any ``data:``."""
    body = text.strip()
    if body.startswith("data:"):
        body = body[len("data:"):].strip()
    try:
        parsed = json.loads(body)
    except (ValueError, RecursionError):  # RecursionError: text nested deeper than Python's parser goes
        return body
    if isinstance(parsed, dict):
        inner = parsed.get("error", parsed)
        if isinstance(inner, dict):
            for key in ("message", "detail"):
                if isinstance(inner.get(key), str):
                    return inner[key]
        if isinstance(inner, str):
            return inner
    return ""


def row_for(engine_status: int | None, text: str) -> Row:
    """The row for an engine error: by its class when its message starts with one we know, else by status."""
    match = _CLASS_AT_START.match(error_message(text))
    kind = CLASS_ROWS.get(match.group(1)) if match else None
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
# "text_completion.chunk" is what the engine names a streamed completion chunk (litellm/types/utils.py,
# TextCompletionResponse with stream=True); "text_completion" is what its OpenAI client passes on.
CHUNK_OBJECTS: Final = frozenset({"chat.completion.chunk", "text_completion", "text_completion.chunk"})
_FRAME_END: Final = re.compile(rb"\r?\n\r?\n")
# The longest frame passed on, in bytes. A chunk is a few hundred bytes; a frame or run past this ends the stream.
MAX_FRAME: Final = 1024 * 1024
# The most of an engine error's body held to choose its row. An engine error is a few hundred bytes; past this
# the rest is dropped and the general row is used (the class sits at the start, but a body this long is not one
# the table knows).
MAX_ERROR_BODY: Final = 64 * 1024


def _unfinished_length(buffer: bytearray) -> int:
    """The length of an unfinished frame, not counting the start of a frame end that may have arrived
    (at most 3 bytes of "\r\n\r\n"): a frame of exactly MAX_FRAME bytes whose blank line arrives split is
    not too long."""
    tail = 0
    while tail < 3 and tail < len(buffer) and buffer[len(buffer) - 1 - tail] in b"\r\n":
        tail += 1
    return len(buffer) - tail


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
    except (ValueError, RecursionError):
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
        self._held_bytes = 0
        self._held_too_long = False  # an error body past MAX_ERROR_BODY: the general row
        self._buffer = bytearray()  # grows in place: a frame arriving in many small pieces is not copied each time
        self._scanned = 0  # how far into _buffer the frame-end search has already looked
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
            if not self._held_too_long:
                if self._held_bytes + len(chunk) > MAX_ERROR_BODY:
                    self._held_too_long = True
                    self._held.clear()  # nothing more is kept
                else:
                    self._held.append(chunk)
                    self._held_bytes += len(chunk)
            if not more:
                row = (ROWS["model_server_error"] if self._held_too_long
                       else row_for(self.engine_status, b"".join(self._held).decode("utf-8", "replace")))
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
        buffer = self._buffer
        buffer.extend(chunk)
        out = []
        pos = 0
        # Search only what has not been searched: a frame end is at most 4 bytes, so 3 bytes back is enough.
        start = max(0, self._scanned - 3)
        while not self._ended:
            match = _FRAME_END.search(buffer, start)
            if match is None:
                break
            if match.start() - pos > MAX_FRAME:
                out.append(self._too_long())
                break
            out.append(self._judge(bytes(buffer[pos:match.start()])))
            pos = start = match.end()
        if self._ended:
            buffer.clear()
        elif pos:
            del buffer[:pos]  # only the unfinished frame stays
        self._scanned = len(buffer)
        if not self._ended and _unfinished_length(buffer) > MAX_FRAME:
            out.append(self._too_long())
            buffer.clear()
        if not more and not self._ended and buffer.strip():
            out.append(self._judge(bytes(buffer)))
            buffer.clear()
        # After an error frame the answer ends here, whatever the engine still sends.
        await self.send({"type": "http.response.body", "body": b"".join(out), "more_body": more and not self._ended})

    def _too_long(self) -> bytes:
        """A frame, or a run with no frame end, longer than MAX_FRAME: never held or passed on."""
        row = ROWS["model_server_error"]
        self.error_kind = row.kind
        self._ended = True
        return error_frame(row)

    def _judge(self, frame: bytes) -> bytes:
        # The stream's last frame may end in a single newline ("data: [DONE]\n") rather than a blank line.
        frame = frame.rstrip(b"\r\n")
        if not frame.strip():
            return b""
        if frame_allowed(frame):
            return frame + b"\n\n"
        row = row_for(None, frame.decode("utf-8", "replace"))
        # A known engine class picks its row; an unknown frame is the general "could not answer" row.
        self.error_kind = row.kind
        self._ended = True
        return error_frame(row)

