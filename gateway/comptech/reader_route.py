import asyncio
import json
import re
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Final, TypeAlias, TypeVar

from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from gateway.comptech.answers import ROWS, error_body
from gateway.comptech.limits import Limiter, estimate
from gateway.comptech.reader_backend import MAX_REPLY_BYTES, ReaderFailure, ReaderSuccess
from gateway.comptech.reader_body import ReaderGrant, ReaderRejection, parse_reader
from gateway.comptech.reader_policy import ReaderPolicy
from gateway.comptech.records import Ledger, ReaderAttempt

_T: Final = TypeVar("_T")
_Connected: TypeAlias = Callable[[], bool]
_Complete: TypeAlias = Callable[[bytes, _Connected, Callable[[], None]], Awaitable[ReaderSuccess | ReaderFailure]]
_MAX_SECONDS: Final = 30
_CALL_ID: Final = "X-Comptech-Call-ID"
_REVISION: Final = "X-Comptech-Model-Revision"
_DEADLINE: Final = b"x-comptech-deadline-ms"


class Interrupted(Enum):
    DISCONNECTED = 499
    EXPIRED = 408


async def while_connected(
    receive: Receive, operation: Callable[[_Connected], Awaitable[_T]], deadline: float | None = None
) -> _T | Interrupted:
    async def watch() -> None:
        try:
            await receive()
        except OSError:
            return

    watcher: Final = asyncio.create_task(watch())

    def connected() -> bool:
        return not watcher.done() and (deadline is None or asyncio.get_running_loop().time() < deadline)

    async def run() -> _T | Interrupted:
        if watcher.done():
            return Interrupted.DISCONNECTED
        if deadline is not None and asyncio.get_running_loop().time() >= deadline:
            return Interrupted.EXPIRED
        return await operation(connected)

    pending: Final = asyncio.create_task(run())
    try:
        timeout: Final = None if deadline is None else max(0.0, deadline - asyncio.get_running_loop().time())
        await asyncio.wait((watcher, pending), timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        if pending.done() and not watcher.done():
            await asyncio.wait((watcher,), timeout=0)
        if watcher.done():
            return Interrupted.DISCONNECTED
        if not pending.done() or (deadline is not None and asyncio.get_running_loop().time() >= deadline):
            return Interrupted.EXPIRED
        return pending.result()
    finally:
        watcher.cancel()
        pending.cancel()
        await asyncio.gather(watcher, pending, return_exceptions=True)


@dataclass(frozen=True, slots=True)
class Denied:
    status: int
    message: str
    reason: str
    call_id: str | None = None


_BUSY: Final = Denied(503, "The private Reader is busy.", "reader_busy")
_EXPIRED: Final = Denied(408, "The Reader deadline expired.", "reader_deadline")
_INVALID: Final = Denied(400, "The Reader request headers are invalid.", "body_form")


def deadline_for(scope: Scope) -> float | Denied:
    if scope["path"] != "/v1/chat/completions":
        return Denied(403, "Reader requires the private HTTPS chat route.", "reader_route")
    headers: Final = tuple((key.lower(), value) for key, value in scope["headers"])
    names: Final = tuple(name for name, _ in headers)
    if any(name.startswith(b"x-") and name != _DEADLINE for name in names):
        return _INVALID
    if len(names) != len(set(names)) or (b"content-length" in names and b"transfer-encoding" in names):
        return _INVALID
    values: Final = dict(headers)
    if b"transfer-encoding" in values and values[b"transfer-encoding"].lower() != b"chunked":
        return _INVALID
    expires: Final = values.get(_DEADLINE, b"")
    if not re.fullmatch(rb"[1-9][0-9]{0,12}", expires):
        return _INVALID
    started: Final = asyncio.get_running_loop().time()
    remaining: Final = (int(expires) * 1_000_000 - time.time_ns()) / 1_000_000_000
    if remaining <= 0:
        return _EXPIRED
    return started + min(remaining, _MAX_SECONDS)


@dataclass(frozen=True, slots=True)
class Admission:
    caller: str
    grant: ReaderGrant
    deadline: float
    cap: int


@dataclass(frozen=True, slots=True)
class _Prepared:
    body: bytes = field(repr=False)
    attempt: ReaderAttempt
    data: Mapping[str, object] = field(repr=False)


def _prepare(raw: bytes, ticket: Admission, policy: ReaderPolicy) -> _Prepared | Denied:
    checked: Final = parse_reader(raw, policy.model, ticket.grant)
    if isinstance(checked, ReaderRejection):
        reason: Final = "reader_not_allowed" if checked.status == 403 else "reader_request"
        return Denied(checked.status, checked.message, reason)
    reserved, data = estimate("chat", dict(checked.body), len(raw), ticket.cap)
    body: Final = json.dumps(data, separators=(",", ":"), allow_nan=False).encode()
    attempt: Final = ReaderAttempt(secrets.token_hex(16), checked.metadata, policy.revision, reserved)
    return _Prepared(body, attempt, data)


def _failed(call_id: str, failure: ReaderFailure) -> Response:
    row: Final = ROWS[failure.error_kind]
    return Response(error_body(row), row.status, {_CALL_ID: call_id}, media_type="application/json")


def _response_bytes(model: str, result: ReaderSuccess) -> bytes:
    return json.dumps({
        "id": f"chatcmpl-{secrets.token_hex(16)}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{
            "index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": result.content}
        }],
        "usage": {
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "total_tokens": result.total_tokens,
        },
    }, separators=(",", ":"), ensure_ascii=False).encode()


class ReaderRoute:
    def __init__(
        self, policy: ReaderPolicy, complete: _Complete, limiter: Limiter, ledger: Ledger,
        *, serving: Callable[[], bool],
    ) -> None:
        self.policy = policy
        self.complete = complete
        self.limiter = limiter
        self.ledger = ledger
        self.serving = serving
        issuers: Final = frozenset(caller.split("/", 1)[0] for caller in policy.grants)
        self.admissions = {issuer: asyncio.Semaphore(2) for issuer in issuers}
        self.decoding = asyncio.Semaphore(2)
        self.inference = asyncio.Lock()

    async def handle(
        self, ticket: Admission, receive: Receive, read: Callable[[], Awaitable[bytes]], on_dispatch: Callable[[], None]
    ) -> Denied | ASGIApp | None:
        admission: Final = self.admissions[ticket.caller.split("/", 1)[0]]
        if self.inference.locked() or admission.locked() or self.decoding.locked():
            return _BUSY
        async with admission:
            try:
                checked: Final = await self._check(ticket, read)
            except asyncio.CancelledError:
                self.ledger.refused(ticket.caller, "cancelled_before_dispatch", 499)
                raise
            if isinstance(checked, Denied):
                return checked
            if not self.serving():
                return Denied(503, "The private Reader is unavailable.", "gateway_stopped")
            if self.inference.locked():
                return _BUSY
            return await self._admit(ticket, checked, receive, on_dispatch)

    async def _check(self, ticket: Admission, read: Callable[[], Awaitable[bytes]]) -> _Prepared | Denied:
        try:
            async with asyncio.timeout_at(ticket.deadline):
                raw: Final = await read()
                if self.decoding.locked():
                    return _BUSY
                await self.decoding.acquire()
                prepared: Final = asyncio.get_running_loop().run_in_executor(None, _prepare, raw, ticket, self.policy)
                prepared.add_done_callback(lambda _: self.decoding.release())
                return await asyncio.shield(prepared)
        except TimeoutError:
            return _EXPIRED

    async def _admit(
        self, ticket: Admission, item: _Prepared, receive: Receive, on_dispatch: Callable[[], None]
    ) -> Denied | ASGIApp | None:
        rid: Final = self.limiter.reserve(ticket.caller, item.attempt.reserved_tokens, reader=True)
        recorded: Final = asyncio.Event()

        async def write(_: _Connected) -> bool:
            saved: Final = await self.ledger.start(
                rid, ticket.caller, self.policy.model, "chat", item.data, model_kind="own",
                model_host=self.policy.host, reader=item.attempt,
            )
            if saved:
                recorded.set()
            return saved

        try:
            ack: Final = await while_connected(receive, write, ticket.deadline)
        except asyncio.CancelledError:
            if not self._cancel(rid, 499):
                self.ledger.refused(ticket.caller, "cancelled_before_dispatch", 499)
            raise
        except Exception:
            closed_early: Final = self._cancel(rid, 503)
            return Denied(
                503, "The Reader call could not be recorded.",
                "final_queued" if closed_early else "keeper_unavailable",
            )
        if isinstance(ack, Interrupted):
            closed: Final = self._cancel(rid, ack.value)
            category: Final = "cancelled_before_dispatch" if ack.value == 499 else _EXPIRED.reason
            return Denied(
                ack.value, _EXPIRED.message, "final_queued" if closed else category,
                item.attempt.gateway_call_id if recorded.is_set() else None,
            )
        if not ack:
            self.limiter.cancel(rid)
            self.ledger.keeper_refused(rid)
            return Denied(503, "The Reader call could not be recorded.", "final_queued")
        if not self.serving() or self.inference.locked():
            self._cancel(rid, 503)
            message: Final = _BUSY.message if self.serving() else "The private Reader is unavailable."
            return Denied(503, message, "final_queued", item.attempt.gateway_call_id)
        async with self.inference:
            return await self._complete(rid, ticket.deadline, item, receive, on_dispatch)

    def _cancel(self, rid: int, status: int, error_kind: str | None = None) -> bool:
        self.limiter.cancel(rid)
        return self.ledger.cancel_before_dispatch(rid, status, error_kind)

    async def _complete(
        self, rid: int, deadline: float, item: _Prepared, receive: Receive, on_dispatch: Callable[[], None]
    ) -> Denied | ASGIApp | None:
        dispatched: Final = asyncio.Event()

        async def dispatch(connected: _Connected) -> ReaderSuccess | ReaderFailure:
            def begin() -> None:
                dispatched.set()
                on_dispatch()

            reply: Final = await self.complete(item.body, lambda: connected() and self.serving(), begin)
            if dispatched.is_set() and isinstance(reply, ReaderSuccess):
                charge: Final = self.limiter.report(rid, reply.total_tokens)
                self.ledger.reader_answer(
                    rid, reply.content, reply.prompt_tokens, reply.completion_tokens, charge=charge
                )
            return reply

        call_id: Final = item.attempt.gateway_call_id
        try:
            result: Final = await while_connected(receive, dispatch, deadline)
        except asyncio.CancelledError:
            if dispatched.is_set():
                self._end(rid, 499, caller_left=True)
            else:
                self._cancel(rid, 499)
            raise
        except Exception:
            if not dispatched.is_set():
                self._cancel(rid, 503)
                return Denied(503, "The private Reader is unavailable.", "final_queued", call_id)
            self._end(rid, None, "model_server_error")
            return _failed(call_id, ReaderFailure(None, "model_server_error"))
        if not dispatched.is_set():
            if isinstance(result, ReaderFailure) and self.serving() and result.error_kind == "model_server_unavailable":
                self._cancel(rid, ROWS[result.error_kind].status, result.error_kind)
                return _failed(call_id, result)
            status: Final = result.value if isinstance(result, Interrupted) else 503
            self._cancel(rid, status)
            message: Final = _EXPIRED.message if status == 408 else "The private Reader is unavailable."
            return Denied(status, message, "final_queued", call_id)
        match result:
            case Interrupted.DISCONNECTED:
                self._end(rid, 499, caller_left=True)
                return None
            case Interrupted.EXPIRED:
                timeout: Final = ReaderFailure(408, "model_server_timeout")
                self._end(rid, 408, timeout.error_kind)
                return _failed(call_id, timeout)
            case ReaderFailure():
                self._end(rid, result.engine_status, result.error_kind)
                return _failed(call_id, result)
            case ReaderSuccess():
                if not self.serving():
                    self.limiter.end(rid, 200)
                    self.ledger.note_end(rid, 200, False, answer_status=503, error_kind="gateway_stopped")
                    return Denied(503, "The private Reader is unavailable.", "final_queued", call_id)
                body: Final = _response_bytes(self.policy.model, result)
                if asyncio.get_running_loop().time() >= deadline:
                    self._end(rid, 408, "model_server_timeout")
                    return _failed(call_id, ReaderFailure(408, "model_server_timeout"))
                if len(body) > MAX_REPLY_BYTES:
                    failure: Final = ReaderFailure(200, "model_server_error")
                    self._end(rid, 200, failure.error_kind)
                    return _failed(call_id, failure)
                response: Final = Response(
                    body, headers={_CALL_ID: call_id, _REVISION: self.policy.revision}, media_type="application/json"
                )
                return self._deliver(rid, response, deadline)

    def _deliver(self, rid: int, response: Response, deadline: float) -> ASGIApp:
        async def deliver(scope: Scope, receive: Receive, send: Send) -> None:
            try:
                async with asyncio.timeout_at(deadline):
                    await send({"type": "http.response.start", "status": 200, "headers": response.raw_headers})
                    if not self.serving():
                        self.ledger.note_end(rid, 200, False, error_kind="gateway_stopped")
                        return
                    if asyncio.get_running_loop().time() >= deadline:
                        self.ledger.note_end(rid, 200, False, error_kind="delivery_timeout")
                        return
                    await send({"type": "http.response.body", "body": response.body})
            except TimeoutError:
                self.ledger.note_end(rid, 200, False, error_kind="delivery_timeout")
            except OSError:
                self.ledger.note_end(rid, 200, True, answer_status=499)
            except asyncio.CancelledError:
                self.ledger.note_end(rid, 200, True, answer_status=499)
                raise
            else:
                self.ledger.note_end(rid, 200, False)
            finally:
                self.limiter.end(rid, 200)

        return deliver

    def _end(self, rid: int, status: int | None, error: str | None = None, *, caller_left: bool = False) -> None:
        self.limiter.end(rid, status)
        self.ledger.note_end(
            rid, status, caller_left, answer_status=ROWS[error].status if error else None, error_kind=error
        )
