"""The outermost layer of the Comptech gateway: what a request may contain.

Every request passes through ``RequestFilter``. A dedicated synthetic Reader
grant uses reader_route.py and a pinned HTTPS client. Only the text gateway
forwards model calls to LiteLLM.

- **Paths:** only the exact paths in allowlist.py; anything else is 404.
- **Methods:** POST for model calls, GET for the model list and the probes; anything else is 405.
- **No websockets** and **no query strings**.
- **Sign-in:** every call but the probes needs a token from a listed issuer, for
  a registered application (signin.py), checked before any body is read. The
  checked identity goes into the request's scope for LiteLLM's sign-in hook
  (signin_hook.py); the token itself does not reach LiteLLM.
- **Headers:** only a short list reaches LiteLLM; every other header is dropped.
  LiteLLM reads many headers of its own (``x-litellm-model``, ``x-litellm-tags``,
  ``x-litellm-user-id``, other key headers, ``origin`` for browser access, ...).
- **Bodies of text model calls:** JSON only, not compressed, at most
  ``COMPTECH_GW_MAX_BODY_BYTES`` (10 MB by default), and checked field by field
  and value by value against body_rules.py: only standard OpenAI fields, only
  text messages, only function tools, and ``model`` must be text. LiteLLM accepts
  many more fields and values, some of which pick another provider, an address or
  credentials, or make it fetch a picture link.
  LiteLLM then gets a fresh copy of exactly what was checked.
- **Model rules** (model_rules.py, step 5): the model must be one this application
  may call (its platform's approved list, of the kinds it may use), checked before
  any limit is reserved; an application that may call no model is refused before
  its body is read. The model list (``GET /v1/models``) is answered here, per
  application, from the same rules; LiteLLM never answers it.
- **Answer headers:** only a short list goes back. LiteLLM adds headers that
  name the model server's address (``x-litellm-model-api-base``) and more.
- **Answers to model calls** (answers.py): an error from the engine (LiteLLM) is
  replaced by our own, from a fixed table; a stream passes frame by frame, only
  frames in OpenAI's shape. No text of the engine's reaches a caller.

A refusal is a plain JSON answer; the request never reaches LiteLLM.
"""

import asyncio
import io
import json
import math
import os
import re
import sys
from collections.abc import Awaitable, Callable, Mapping
from typing import Final

from starlette.concurrency import run_in_threadpool
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from gateway.comptech.allowlist import COMPTECH_EXACT_PATHS
from gateway.comptech.answers import AnswerGuard
from gateway.comptech.body_rules import BodyError, check_body
from gateway.comptech.limits import Limiter, LimitError, estimate
from gateway.comptech.logs import own_line
from gateway.comptech.model_rules import ModelRules
from gateway.comptech.reader_backend import ReaderBackend
from gateway.comptech.reader_body import MAX_BODY_BYTES as READER_MAX_BODY_BYTES
from gateway.comptech.reader_body import reader_json_media
from gateway.comptech.reader_route import Admission, Denied, Interrupted, ReaderRoute, deadline_for, while_connected
from gateway.comptech.records import Ledger
from gateway.comptech.signin import Identity, SignIn, SignInError
from gateway.comptech.signin_hook import RESERVATION_SCOPE_KEY, SCOPE_KEY

DEFAULT_MAX_BODY_BYTES: Final = 10_000_000
MAX_NESTING: Final = 32

# The kind of call each model-call path takes (see body_rules.py). A path here takes POST only.
BODY_KINDS: Final[Mapping[str, str]] = {
    "/v1/chat/completions": "chat",
    "/chat/completions": "chat",
    "/v1/completions": "completion",
    "/completions": "completion",
    "/v1/embeddings": "embedding",
    "/embeddings": "embedding",
}
GET_PATHS: Final = COMPTECH_EXACT_PATHS - BODY_KINDS.keys()
# Answered by the filter from the model rules, per application (never by LiteLLM).
MODEL_LIST_PATHS: Final = frozenset({"/v1/models", "/models"})
# The probes answer without a key, so the container platform can check the gateway is up.
PROBE_PATHS: Final = frozenset(p for p in GET_PATHS if p.startswith("/health/"))

# The only request headers LiteLLM is shown. Names are lower case, as ASGI gives them.
ALLOWED_HEADERS: Final = frozenset(
    {b"host", b"content-type", b"content-length", b"accept", b"accept-encoding", b"user-agent", b"connection"}
)

# The only answer headers that go back to the caller.
ALLOWED_RESPONSE_HEADERS: Final = frozenset(
    {b"content-type", b"content-length", b"cache-control", b"retry-after", b"www-authenticate"}
)

assert BODY_KINDS.keys() <= COMPTECH_EXACT_PATHS
assert MODEL_LIST_PATHS <= GET_PATHS


class _Refusal(Exception):
    def __init__(self, status: int, message: str, identity=None, retry_after: int | None = None,
                 reason: str | None = None, model: str | None = None, model_kind: str | None = None,
                 call_id: str | None = None) -> None:
        self.status = status
        self.message = message
        self.identity = identity
        self.retry_after = retry_after
        self.reason = reason  # a short category for the record of a refusal
        self.model = model  # model-rules refusals: a model of the caller's platform, never the caller's own text
        self.model_kind = model_kind
        self.call_id = call_id


def _limit_refusal(error: LimitError, identity) -> "_Refusal":
    return _Refusal(429, error.message, identity, error.retry_after, reason=error.limit)


def _rules_refusal(refusal, identity) -> "_Refusal":
    return _Refusal(403, refusal.message, identity, reason=refusal.reason, model=refusal.model,
                    model_kind=refusal.model_kind)


MODEL_RULE_REASONS: Final = frozenset({"no_models_allowed", "model_kind_not_allowed", "model_not_approved"})


_REASONS: Final[Mapping[int, str]] = {400: "body", 405: "method", 413: "body_too_large", 415: "body_form", 429: "limit"}
KEEPER_DOWN: Final = "This platform's record keeper cannot be reached, so calls cannot be recorded. Try again shortly."


# What the log says for a refusal after sign-in. Fixed words only: the caller's own message
# (which can quote field names from the body) never reaches the log.
_LOGGED_REASONS: Final[Mapping[int, str]] = {
    400: "the request was refused (query string, body form or fields)",
    405: "wrong method",
    413: "the request body is too large",
    415: "the body must be plain JSON",
}
_PRINTABLE: Final = re.compile(r"[^\x20-\x7e]")


def _clean(text: str, limit: int = 200) -> str:
    """Printable ASCII only, cut short: nothing a caller sends can forge or flood a log line."""
    return _PRINTABLE.sub("?", text)[:limit]


def _log_refusal(status: int, reason: str, identity) -> None:
    """One line per refusal: the status, the reason, and who, once known. Never any token text."""
    who = f" caller={_clean(identity.name, 100)}" if identity is not None else ""
    own_line(f"comptech-gateway: refused ({status}){who}: {_clean(reason)}")


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key == name:
            return value.decode("latin-1")
    return None


def _no_constants(name: str) -> object:
    raise ValueError(f"{name} is not valid JSON")


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"{text} is too large")
    return value


def _nesting_depth(data: object) -> int:
    """Deepest nesting of lists and objects, counted without recursion."""
    deepest = 0
    todo: list[tuple[object, int]] = [(data, 1)]
    while todo:
        node, depth = todo.pop()
        if isinstance(node, (dict, list)):
            deepest = max(deepest, depth)
            if deepest > MAX_NESTING:
                return deepest
            todo.extend((child, depth + 1) for child in (node.values() if isinstance(node, dict) else node))
    return deepest


def serialise(data: dict) -> bytes:
    try:
        return json.dumps(data, allow_nan=False).encode()
    except (ValueError, OverflowError):
        raise _Refusal(400, "The request body holds a number this gateway cannot pass on.") from None


def check_and_parse(path: str, body: bytes) -> dict:
    """Raise _Refusal unless the body is acceptable; return what was checked."""
    try:
        data = json.loads(body, parse_constant=_no_constants, parse_float=_finite_float)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise _Refusal(400, "The request body must be valid JSON.") from None
    if _nesting_depth(data) > MAX_NESTING:
        raise _Refusal(400, f"The request body is nested more than {MAX_NESTING} levels deep.")
    try:
        check_body(BODY_KINDS[path], data)
    except BodyError as e:
        raise _Refusal(400, str(e)) from None
    serialise(data)  # refuse now anything that cannot be passed on
    return data


async def _send_json(send: Send, status: int, payload: object, extra_headers: list | None = None) -> None:
    body = json.dumps(payload).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
            + (extra_headers or []),
        }
    )
    await send({"type": "http.response.body", "body": body})


async def _send_refusal(send: Send, refusal: _Refusal) -> None:
    if refusal.status == 404:
        await _send_json(send, 404, {"detail": "Not Found"})
    elif refusal.status == 405:
        await _send_json(send, 405, {"detail": "Method Not Allowed"})
    else:
        kind = {401: "auth_error", 403: "permission_error", 429: "rate_limit_error", 503: "service_unavailable"}.get(
            refusal.status, "invalid_request_error"
        )
        extra = []
        if refusal.status == 401:
            extra.append((b"www-authenticate", b"Bearer"))
        if refusal.retry_after is not None:
            extra.append((b"retry-after", str(int(refusal.retry_after)).encode()))
        if refusal.call_id:
            extra.append((b"x-comptech-call-id", refusal.call_id.encode()))
        await _send_json(
            send,
            refusal.status,
            {"error": {"message": refusal.message, "type": kind, "code": str(refusal.status)}},
            extra or None,
        )


class RequestFilter:
    def __init__(
        self, inner: ASGIApp, *, rules: ModelRules, signin: SignIn, max_body_bytes: int | None = None,
        limiter: Limiter | None = None,
        ledger: Ledger | None = None,
        reader_backend: ReaderBackend | None = None,
    ) -> None:
        if not isinstance(rules, ModelRules):
            raise TypeError("The request filter needs the model rules: there is no 'no rules means allow'.")
        self.inner = inner
        self.rules = rules
        self.signin = signin
        self.limiter = limiter
        self.ledger = ledger  # records.Ledger (step 4)
        self.reader = (
            ReaderRoute(rules.reader, reader_backend.complete, limiter, ledger, serving=lambda: self.ready)
            if rules.reader is not None and reader_backend is not None and ledger is not None and limiter is not None
            and reader_backend.model == rules.reader.model and reader_backend.host == rules.reader.host else None
        )
        # Nothing is served until main.py's start-up checks have passed (set there).
        # With uvicorn's lifespan switched off they never run, so every answer stays 503.
        self.ready = False
        self.stop_reason: str | None = None
        configured_max: Final = (
            max_body_bytes
            if max_body_bytes is not None
            else int(os.environ.get("COMPTECH_GW_MAX_BODY_BYTES", DEFAULT_MAX_BODY_BYTES))
        )
        self.max_body_bytes = min(configured_max, READER_MAX_BODY_BYTES) if rules.reader else configured_max

    def stop_serving(self, reason: str) -> None:
        """Answer 503 from now on, with this reason. The probes say so too, so the platform restarts us."""
        self.stop_reason = reason
        self.ready = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope["type"]
        if kind == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if kind != "http":
            await self.inner(scope, receive, send)
            return
        if not self.ready:
            reason = self.stop_reason or "The gateway has not finished its start-up checks."
            await _send_json(send, 503, {"detail": reason})
            return
        reservation = None
        counted: list = []  # (caller, second) of a counted request, handed back if the call is refused
        try:
            identity, data, body_bytes = await self._check(scope, receive, counted)
            if isinstance(data, Admission):
                if self.reader is None:
                    raise _Refusal(503, "The private Reader is unavailable.", identity, reason="reader_unavailable")
                try:
                    result: Final = await self.reader.handle(
                        data, receive, lambda: self._read_body(receive), counted.clear
                    )
                except LimitError as e:
                    raise _limit_refusal(e, identity) from None
                except _Refusal as refusal:
                    refusal.identity = identity
                    raise
                finally:
                    for caller, second in counted:
                        self.limiter.forget_request(caller, second)
                    counted.clear()
                if isinstance(result, Denied):
                    raise _Refusal(
                        result.status, result.message, identity, reason=result.reason, call_id=result.call_id
                    )
                if result is not None:
                    await result(scope, receive, send)
                return
            body = None
            if data is not None:
                tokens = 0
                if self.limiter is not None:
                    tokens, data = estimate(BODY_KINDS[scope["path"]], data, body_bytes,
                                            self.signin.default_max_tokens_for(identity.name))
                body = serialise(data)
                if self.limiter is not None:
                    try:
                        reservation = self.limiter.reserve(identity.name, tokens)
                    except LimitError as e:
                        raise _limit_refusal(e, identity) from None
                if self.ledger is not None and reservation is not None:
                    await self._write_ahead(reservation, identity, scope["path"], data, tokens, receive)
        except asyncio.CancelledError:
            for caller, second in counted:
                self.limiter.forget_request(caller, second)
            raise
        except _Refusal as refusal:
            for caller, second in counted:  # a refused call is not counted as a request
                self.limiter.forget_request(caller, second)
            # Every refusal after sign-in is recorded (folded), the keeper's own gate included: its count is
            # written once the keeper is back. Sign-in refusals (401 and 403 with no reason) are not: their
            # identity is not trusted.
            signin_refusal = refusal.status in (401, 403) and refusal.reason is None
            if (self.ledger is not None and refusal.identity is not None and not signin_refusal
                    and refusal.reason != "final_queued"):
                self.ledger.refused(refusal.identity.name, refusal.reason or _REASONS.get(refusal.status, "refused"),
                                    refusal.status, model=refusal.model, model_kind=refusal.model_kind)
            # Sign-in refusals log themselves; limit refusals are events (limits.py).
            if refusal.identity is not None and refusal.reason in MODEL_RULE_REASONS:
                model = f" model={refusal.model}" if refusal.model else ""
                _log_refusal(refusal.status, f"model rules: {refusal.reason}{model}", refusal.identity)
            elif refusal.identity is not None and not signin_refusal and refusal.status != 429:
                _log_refusal(refusal.status, _LOGGED_REASONS.get(refusal.status, "refused"), refusal.identity)
            if refusal.status != 499:
                await _send_refusal(send, refusal)
            return
        if data is None and identity is not None and scope["path"] in MODEL_LIST_PATHS:
            await _send_json(send, 200, self.rules.model_list(identity.name))
            return
        headers = [(k, v) for k, v in scope.get("headers", []) if k in ALLOWED_HEADERS and k != b"content-length"]
        if body is not None:
            headers.append((b"content-length", str(len(body)).encode()))
            receive = _replay(body, receive)
        state = {k: v for k, v in (scope.get("state") or {}).items() if k not in (SCOPE_KEY, RESERVATION_SCOPE_KEY)}
        if identity is not None:
            state[SCOPE_KEY] = identity
        if reservation is not None:
            state[RESERVATION_SCOPE_KEY] = reservation
        answer_status: list[int] = []
        caller_left: list[bool] = []
        answer_done: list[bool] = []

        async def send_and_note(message: Message) -> None:
            if message["type"] == "http.response.start":
                answer_status.append(message.get("status", 0))
            elif message["type"] == "http.response.body" and not message.get("more_body", False):
                answer_done.append(True)
            await send(message)

        async def receive_and_note() -> Message:
            message = await receive()
            if message["type"] == "http.disconnect" and not answer_done:
                caller_left.append(True)  # the caller went away before the answer was complete
            return message

        outgoing = _filter_answer_headers(send_and_note)
        # Model calls: the engine's errors and stream frames are judged before anything reaches the caller.
        answer = AnswerGuard(outgoing) if data is not None else None
        try:
            await self.inner({**scope, "headers": headers, "state": state}, receive_and_note,
                             answer if answer is not None else outgoing)
        finally:
            # Limits and the record's outcome follow the engine's own status; the record also keeps what the
            # caller got and the error table's row.
            status = answer.engine_status if answer is not None else (answer_status[0] if answer_status else None)
            if reservation is not None:
                self.limiter.end(reservation, status)
                if self.ledger is not None:
                    changed = answer is not None and answer.answer_status != answer.engine_status
                    self.ledger.note_end(reservation, status, bool(caller_left),
                                         answer_status=answer.answer_status if changed else None,
                                         error_kind=answer.error_kind if answer is not None else None)

    async def _check(self, scope: Scope, receive: Receive, counted: list):
        """Raise _Refusal, or return (identity, checked body data, body size); data is None for a GET,
        identity is None for the probes."""
        path = scope.get("path", "")
        method = scope.get("method", "")
        if path not in COMPTECH_EXACT_PATHS:
            raise _Refusal(404, "Not Found")
        if scope.get("query_string"):
            raise _Refusal(400, "Query strings are not accepted by this gateway.")
        if self.rules.reader is not None and path not in PROBE_PATHS:
            if scope.get("scheme") != "https" or scope.get("raw_path", path.encode()) != path.encode():
                raise _Refusal(403, "Reader needs the exact private HTTPS route.")
            if any(name.lower() in (b"forwarded", b"x-forwarded-proto") for name, _ in scope.get("headers", ())):
                raise _Refusal(403, "Reader requires a direct HTTPS connection.")
        identity = None if path in PROBE_PATHS else self._sign_in(scope)
        if identity is not None and self.ledger is not None and self.ledger.gate_closed(identity.name):
            raise _Refusal(503, KEEPER_DOWN, identity, reason="keeper_unavailable")  # before counting or reading
        if identity is not None and self.limiter is not None:
            try:
                counted.append((identity.name, self.limiter.check_request(identity.name)))  # before the body is read
            except LimitError as e:
                raise _limit_refusal(e, identity) from None
        try:
            return await self._check_request(scope, receive, path, method, identity)
        except _Refusal as refusal:
            refusal.identity = identity
            raise

    async def _check_request(self, scope: Scope, receive: Receive, path: str, method: str, identity):
        if path in GET_PATHS:
            if method != "GET":
                raise _Refusal(405, "Method Not Allowed")
            if _header(scope, b"transfer-encoding") or (_header(scope, b"content-length") or "0") != "0":
                raise _Refusal(400, "A GET request must not have a body.")
            return identity, None, 0
        if method != "POST":
            raise _Refusal(405, "Method Not Allowed")
        nothing = self.rules.nothing_allowed(identity.name)
        if nothing is not None:
            raise _rules_refusal(nothing, identity)  # before the body is read
        content_type: Final = _header(scope, b"content-type")
        encoding: Final = _header(scope, b"content-encoding")
        if self.rules.reader is not None:
            if not reader_json_media(content_type, encoding):
                raise _Refusal(415, "Reader requires uncompressed UTF-8 application/json.")
        elif (content_type or "").split(";")[0].strip().lower() != "application/json":
            raise _Refusal(415, "The request body must be sent as application/json.")
        elif (encoding or "identity").strip().lower() != "identity":
            raise _Refusal(415, "Compressed request bodies are not accepted by this gateway.")
        declared = _header(scope, b"content-length")
        if declared is not None and (not re.fullmatch("[0-9]{1,20}", declared) or int(declared) > self.max_body_bytes):
            raise _Refusal(413, "The request body is too large.")
        if self.rules.reader is not None:
            grant: Final = self.rules.reader.grants.get(identity.name)
            if grant is None or self.rules.check(identity.name, self.rules.reader.model) is not None:
                raise _Refusal(403, "This application has no Reader grant.", reason="no_models_allowed")
            deadline: Final = deadline_for(scope)
            if isinstance(deadline, Denied):
                raise _Refusal(deadline.status, deadline.message, reason=deadline.reason)
            cap: Final = self.signin.default_max_tokens_for(identity.name)
            return identity, Admission(identity.name, grant, deadline, cap), 0
        body = await self._read_body(receive)
        # Parsing a large body takes time; keep it off the event loop that serves other calls.
        data = await run_in_threadpool(check_and_parse, path, body)
        refusal = self.rules.check(identity.name, data.get("model"))
        if refusal is not None:
            raise _rules_refusal(refusal, identity)  # before any limit is reserved or anything is recorded in advance
        return identity, data, len(body)

    async def _write_ahead(
        self, reservation: int, identity: Identity, path: str, data: Mapping[str, object], tokens: int, receive: Receive
    ) -> None:
        """Write the record before the call. If the keeper cannot take it and the platform refuses in that
        case (the default), give the call's limits back and refuse it."""
        model: Final = str(data.get("model", ""))
        try:
            ack: Final = await while_connected(
                receive,
                lambda _: self.ledger.start(
                    reservation, identity.name, model, BODY_KINDS[path], data,
                    model_kind=self.rules.kind_of(model), model_host=self.rules.host_of_model(model),
                    reserved_tokens=tokens,
                ),
            )
        except asyncio.CancelledError:
            self.limiter.cancel(reservation)
            if not self.ledger.cancel_before_dispatch(reservation, 499):
                self.ledger.refused(identity.name, "cancelled_before_dispatch", 499)
            raise
        if isinstance(ack, Interrupted):
            self.limiter.cancel(reservation)
            closed: Final = self.ledger.cancel_before_dispatch(reservation, ack.value)
            reason: Final = "final_queued" if closed else "cancelled_before_dispatch"
            raise _Refusal(ack.value, "The client went away.", identity, reason=reason)
        if ack:
            return
        platform = self.ledger.platform_of(identity.name)
        if platform.refuse:
            self.limiter.cancel(reservation)
            self.ledger.keeper_refused(reservation)  # its own final record: not recorded again as a refusal
            raise _Refusal(503, KEEPER_DOWN, identity, reason="final_queued")
        from gateway.comptech.events import emit_event, utc_now_text
        import time as _time

        emit_event({"type": "call_not_recorded_in_advance", "caller": identity.name, "at": utc_now_text(_time.time())})

    def _sign_in(self, scope: Scope):
        """Refuse before reading or parsing anything a caller has not signed for."""
        sent = [v for k, v in scope.get("headers", []) if k == b"authorization"]
        try:
            return self.signin.check(sent)
        except SignInError as e:
            _log_refusal(e.status, e.log, e.identity)
            raise _Refusal(e.status, e.message) from None

    async def _read_body(self, receive: Receive) -> bytes:
        body: Final = io.BytesIO()
        while True:
            try:
                message: Final = await receive()
            except OSError:
                raise _Refusal(499, "The client went away.") from None
            if message["type"] == "http.disconnect":
                raise _Refusal(499, "The client went away.")
            chunk: Final = message.get("body", b"")
            if body.tell() + len(chunk) > self.max_body_bytes:
                raise _Refusal(413, "The request body is too large.")
            body.write(chunk)
            if not message.get("more_body", False):
                return body.getvalue()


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


def _filter_answer_headers(send: Send) -> Send:
    async def filtered(message: Message) -> None:
        if message["type"] == "http.response.start":
            message = {**message, "headers": [(k, v) for k, v in message.get("headers", []) if k.lower() in ALLOWED_RESPONSE_HEADERS]}
        await send(message)

    return filtered


def stop_when_ended(task, gateway: "RequestFilter", what: str) -> None:
    """If this background task ever ends while serving, stop serving and log it once."""

    def ended(finished) -> None:
        if finished.cancelled() and not gateway.ready:
            return  # cancelled at shutdown
        gateway.stop_serving(f"The gateway stopped serving: {what} ended. It needs a restart.")
        print(f"comptech-gateway: {what} ended; serving stopped.", file=sys.stderr, flush=True)

    task.add_done_callback(ended)
