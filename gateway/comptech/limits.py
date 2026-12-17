"""Limits per application: requests per minute, tokens per minute and tokens per day.

The plan is docs/comptech/plan-step-3.md. In short:

- Windows are 60 one-second counters ("the last 60 seconds"); the day is the UTC day.
- Requests are counted at sign-in; refused calls are not counted.
- Each call reserves an estimate of its tokens before it runs (``estimate()``).
  Reports from LiteLLM (``report()``) are added up; once their sum is above zero
  it replaces the estimate. A sum of zero never lowers the charge: LiteLLM
  reports 0 for a failed attempt, and a model server may leave its usage out.
- When the call ends (``end()``), it is closed REPORT_GRACE_SECONDS later. With
  no count above zero by then, the minute keeps the estimate. The day keeps it
  too, unless the answer shows no model work could have been done
  (DAY_BACK_STATUSES: a refusal such as 400 or 429, or a failure of the model
  server, 5xx, so an outage does not use up the day). A timeout (408), a caller
  who left (499), or an answer with no count keeps it: the model may have
  worked. (LiteLLM sends no report at all when a caller leaves a completions
  stream.) A late report still counts; an amount reported after the call's
  minute has passed is charged to the current second.
- Tokens are always charged to the second and the day the call started, so a
  correction after midnight never changes the new day.
- A refusal raises ``LimitError`` with a plain sentence and, when waiting helps,
  the whole seconds to wait (at least 1).
"""

import hashlib
import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from itertools import chain, count
from typing import Final, Literal, TypeAlias

from gateway.comptech.events import RefusalEvents
from gateway.comptech.fingerprint import canonical

WINDOW_SECONDS: Final = 60
REPORT_GRACE_SECONDS: Final = 30.0
CLOSED_MEMORY_SECONDS: Final = 600.0  # how long a closed call still accepts a late report
CORRECTION_SECONDS: Final = REPORT_GRACE_SECONDS + CLOSED_MEMORY_SECONDS
DEFAULT_MAX_TOKENS: Final = 1024
LIMIT_NAMES: Final = ("requests_per_minute", "tokens_per_minute", "tokens_per_day")
# Answers after which a call with no count gives its estimate back to the day: refusals before any
# model work, and failures of the model server (an outage must not use up applications' days).
DAY_BACK_STATUSES: Final = frozenset({400, 401, 403, 404, 413, 422, 429, *range(500, 600)})


@dataclass(frozen=True)
class Limits:
    requests_per_minute: int
    tokens_per_minute: int
    tokens_per_day: int


class LimitError(Exception):
    def __init__(self, message: str, limit: str, limit_value: int, retry_after: int | None) -> None:
        super().__init__(message)
        self.message = message
        self.limit = limit
        self.limit_value = limit_value
        self.retry_after = retry_after


class Window:
    """Amounts in one-second counters; ``total`` sums the last 60 seconds."""

    def __init__(self) -> None:
        self.buckets: dict[int, int] = {}

    def _purge(self, second: int) -> None:
        for s in [s for s in self.buckets if s <= second - WINDOW_SECONDS]:
            del self.buckets[s]

    def total(self, second: int) -> int:
        self._purge(second)
        return sum(self.buckets.values())

    def add(self, second: int, amount: int, now_second: int) -> None:
        if second > now_second - WINDOW_SECONDS:  # an amount for a second already gone no longer matters
            self.buckets[second] = self.buckets.get(second, 0) + amount
            if self.buckets[second] <= 0:
                del self.buckets[second]

    def seconds_until_room(self, need: int, limit: int, second: int) -> int:
        """Whole seconds (at least 1) until total + need fits under limit, as old seconds drop out."""
        total = self.total(second)
        for s in sorted(self.buckets):
            total -= self.buckets[s]
            if total + need <= limit:
                return max(1, s + WINDOW_SECONDS - second)
        return WINDOW_SECONDS


_Action: TypeAlias = Literal["counted", "duplicate", "conflict", "unreported", "wrong_caller"]


@dataclass(frozen=True, slots=True)
class Charge:
    reserved: int
    reported: int
    minute: int
    day: int
    action: _Action
    conflict: bool

    def fields(self, status: int | None = None) -> Mapping[str, int]:
        minute, day = (self.minute, self.day) if self.reported else final_charge(self.reserved, 0, status)
        return {"reserved_tokens": self.reserved, "charged_minute_tokens": minute, "charged_day_tokens": day}


def final_charge(estimate: int, reported: int, status: int | None) -> tuple[int, int]:
    if reported > 0:
        return reported, reported
    return estimate, 0 if status in DAY_BACK_STATUSES else estimate


def caller_matches(record: Mapping[str, object], caller: str) -> bool:
    metadata: Final = record.get("metadata")
    alias: Final = metadata.get("user_api_key_alias") if isinstance(metadata, dict) else None
    return type(alias) is str and alias == caller


def _attempt(record: Mapping[str, object] | None, tokens: int) -> bytes:
    source: Final = record or {}
    call_id: Final = source.get("litellm_call_id")
    response_id: Final = source.get("id")
    started: Final = source.get("startTime")
    identity: Final = next(
        (value for value in (call_id, response_id) if isinstance(value, str) and value and value != "None"), None,
    )
    when: Final = started if type(started) in (int, float) else None
    key: Final = (identity, when) if identity else (tokens, dict(source))
    return hashlib.sha256(canonical(key)).digest()


def _usage(tokens: object, record: Mapping[str, object] | None) -> tuple[int, int | None] | None:
    if type(tokens) is not int or tokens <= 0:
        return None
    if record is None:
        return tokens, None
    prompt, completion = record.get("prompt_tokens", 0), record.get("completion_tokens", 0)
    if type(prompt) is not int or type(completion) is not int:
        return None
    if not 0 <= prompt <= tokens or not 0 <= completion <= tokens:
        return None
    if "prompt_tokens" not in record:
        return tokens, tokens - completion if "completion_tokens" in record else None
    if "completion_tokens" in record and prompt + completion != tokens:
        return None
    return tokens, prompt


@dataclass
class Reservation:
    caller: str
    estimate: int
    start_second: int
    start_day: str
    minute_charged: int  # what this call currently counts in the minute window
    day_charged: int  # what this call currently counts in its day
    reported: int = 0  # the sum of reports so far
    ended_at: float | None = None
    status: int | None = None  # the answer's HTTP status, when the call ended
    reader: bool = False
    attempts: Mapping[bytes, tuple[int, int | None]] = field(default_factory=dict)
    conflict: bool = False

    def expired(self, now: float) -> bool:
        return self.ended_at is not None and now - self.ended_at >= CORRECTION_SECONDS

    def count(self, tokens: object, record: Mapping[str, object] | None) -> _Action:
        if record is not None and not caller_matches(record, self.caller):
            return "wrong_caller"
        usage: Final = _usage(tokens, record)
        if usage is None:
            return "unreported"
        total, prompt = usage
        if self.reader:
            if self.reported:
                return "duplicate"
            self.reported = total
            return "counted"
        key: Final = _attempt(record, total)
        prior, split = self.attempts.get(key, (0, None))
        if self.conflict and prior >= total:
            return "duplicate"
        if prior == total and (split is None or prompt is None or split == prompt):
            if split is None and prompt is not None:
                self.attempts = {**self.attempts, key: usage}
            return "duplicate"
        if total >= prior:
            self.attempts = {**self.attempts, key: usage}
            self.reported += total - prior
        if prior:
            self.conflict = True
            return "conflict"
        return "counted"


@dataclass
class _AppState:
    requests: Window = field(default_factory=Window)
    tokens: Window = field(default_factory=Window)
    days: dict[str, int] = field(default_factory=dict)


def estimate(kind: str, data: dict, body_bytes: int, default_max_tokens: int = DEFAULT_MAX_TOKENS) -> tuple[int, dict]:
    """The token reservation for one call, and the body to hand on (with an answer limit written in
    when a chat or completion call gives none, so the model cannot write more than was reserved)."""
    if kind == "embedding":
        value = data.get("input")
        if isinstance(value, list) and value and all(isinstance(v, list) for v in value):
            return sum(len(v) for v in value), data
        if isinstance(value, list) and value and all(isinstance(v, int) for v in value):
            return len(value), data
        return math.ceil(body_bytes / 2), data
    prompt = math.ceil(body_bytes / 2)
    out = dict(data)
    given = [data[k] for k in ("max_completion_tokens", "max_tokens") if k in data]
    answer = max(given) if given else None  # both given: reserve the larger, whichever the model reads
    if answer is None:
        answer = default_max_tokens
        out["max_tokens"] = answer
    copies = max(int(data.get("n", 1) or 1), int(data.get("best_of", 1) or 1))
    prompts = len(data["prompt"]) if kind == "completion" and isinstance(data.get("prompt"), list) else 1
    return prompt + answer * copies * prompts, out


class Limiter:
    def __init__(
        self,
        limits_for: Callable[[str], Limits],
        events: RefusalEvents | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self.limits_for = limits_for
        self.events = events or RefusalEvents(clock, wall)
        self.clock = clock
        self.wall = wall
        self._apps: dict[str, _AppState] = {}
        self._open: dict[int, Reservation] = {}
        self._closed = dict[int, Reservation]()
        self._ids = count(1)
        self.unreported: dict[str, int] = {}  # calls closed with no count, per caller, since the last event

    # ----- helpers -----
    def _second(self) -> int:
        return int(self.clock())

    def _today(self) -> str:
        return datetime.fromtimestamp(self.wall(), timezone.utc).strftime("%Y-%m-%d")

    def _seconds_to_midnight(self) -> int:
        now = self.wall()
        return max(1, math.ceil(86400 - (now % 86400)))

    def _state(self, caller: str) -> _AppState:
        return self._apps.setdefault(caller, _AppState())

    def _refuse(self, caller: str, message: str, limit: str, value: int, retry: int | None) -> None:
        self.events.refused(caller, limit, value, retry)
        raise LimitError(message, limit, value, retry)

    # ----- before a call -----
    def check_request(self, caller: str) -> int:
        """Count one request, or refuse it (a refused request is not counted). Returns the second it was
        counted in, so a call refused later (for tokens, or its body) can be handed back."""
        limits = self.limits_for(caller)
        state, second = self._state(caller), self._second()
        if state.requests.total(second) + 1 > limits.requests_per_minute:
            retry = state.requests.seconds_until_room(1, limits.requests_per_minute, second)
            self._refuse(caller, f"This application has used its {limits.requests_per_minute} requests for this minute. "
                         f"Try again in {retry} seconds.", "requests_per_minute", limits.requests_per_minute, retry)
        state.requests.add(second, 1, second)
        return second

    def forget_request(self, caller: str, second: int) -> None:
        """Hand back a request counted by check_request, for a call refused afterwards."""
        self._state(caller).requests.add(second, -1, self._second())

    def reserve(self, caller: str, tokens: int, *, reader: bool = False) -> int:
        """Set tokens aside for a call, or refuse it. Returns the reservation number."""
        limits = self.limits_for(caller)
        state, second, today = self._state(caller), self._second(), self._today()
        if tokens > limits.tokens_per_minute:
            self._refuse(caller, f"This call alone needs about {tokens} tokens, more than this application's "
                         f"{limits.tokens_per_minute} per minute. Send a smaller call or a lower max_tokens.",
                         "tokens_per_minute", limits.tokens_per_minute, None)
        if tokens > limits.tokens_per_day:
            self._refuse(caller, f"This call alone needs about {tokens} tokens, more than this application's "
                         f"{limits.tokens_per_day} per day.", "tokens_per_day", limits.tokens_per_day, None)
        if state.tokens.total(second) + tokens > limits.tokens_per_minute:
            retry = state.tokens.seconds_until_room(tokens, limits.tokens_per_minute, second)
            self._refuse(caller, f"This application has used its {limits.tokens_per_minute} tokens for this minute. "
                         f"Try again in {retry} seconds.", "tokens_per_minute", limits.tokens_per_minute, retry)
        if state.days.get(today, 0) + tokens > limits.tokens_per_day:
            retry = self._seconds_to_midnight()
            self._refuse(caller, f"This application has used its {limits.tokens_per_day} tokens for today (UTC). "
                         "It can call again after midnight UTC.", "tokens_per_day", limits.tokens_per_day, retry)
        rid = next(self._ids)
        self._open[rid] = Reservation(caller, tokens, second, today, tokens, tokens, reader=reader)
        state.tokens.add(second, tokens, second)
        state.days[today] = state.days.get(today, 0) + tokens
        return rid

    # ----- reports and the end of a call -----
    def _set(self, r: Reservation, minute: int, day: int) -> None:
        state, now = self._state(r.caller), self._second()
        delta = minute - r.minute_charged
        if r.start_second > now - WINDOW_SECONDS:
            state.tokens.add(r.start_second, delta, now)
        elif delta > 0:
            state.tokens.add(now, delta, now)  # the call's minute has passed: charge the extra to this second
        state.days[r.start_day] = max(0, state.days.get(r.start_day, 0) + day - r.day_charged)
        r.minute_charged, r.day_charged = minute, day

    def report(
        self, rid: object, tokens: object, *, record: Mapping[str, object] | None = None,
    ) -> Charge | None:
        if type(rid) is not int:
            return None
        r: Final = self._open.get(rid) or self._closed.get(rid)
        if r is None or r.expired(self.clock()) or (r.reader and record is not None):
            return None
        action: Final = r.count(tokens, record)
        if action in ("counted", "conflict"):
            charged: Final = max(r.reported, r.estimate) if r.conflict else r.reported
            self._set(r, charged, charged)
        return Charge(r.estimate, r.reported, r.minute_charged, r.day_charged, action, r.conflict)

    def cancel(self, rid: int) -> None:
        """A reserved call that never ran (refused afterwards): give back its minute and day."""
        if type(rid) is not int:
            return
        r = self._open.pop(rid, None)
        if r is not None:
            self._set(r, 0, 0)

    def end(self, rid: int, status: int | None = None) -> None:
        if type(rid) is not int:
            return
        r = self._open.get(rid)
        if r is not None and r.ended_at is None:
            r.ended_at = self.clock()
            r.status = status
            if r.reader:
                self._close(rid, r)

    def _close(self, rid: int, reservation: Reservation) -> None:
        if reservation.reported == 0:
            self._set(reservation, *final_charge(reservation.estimate, 0, reservation.status))
            if reservation.status not in DAY_BACK_STATUSES:
                caller: Final = reservation.caller
                self.unreported[caller] = self.unreported.get(caller, 0) + 1
        del self._open[rid]

    def sweep(self) -> None:
        """Close calls that ended more than REPORT_GRACE_SECONDS ago; forget closed calls after a while."""
        now = self.clock()
        for rid, r in list(self._open.items()):
            if r.ended_at is not None and now - r.ended_at >= REPORT_GRACE_SECONDS:
                self._close(rid, r)
                self._closed[rid] = r
        for rid, closed in list(self._closed.items()):
            if closed.expired(now):
                del self._closed[rid]
        today = self._today()
        for state in self._apps.values():
            for day in [d for d in state.days if d < today]:
                if not any(r.start_day == day for r in chain(self._open.values(), self._closed.values())):
                    del state.days[day]

    def flush_unreported(self) -> None:
        """One event per caller with calls that closed with no token count (housekeeping)."""
        from gateway.comptech.events import emit_event, utc_now_text

        for caller, number in list(self.unreported.items()):
            emit_event({"type": "usage_unreported", "caller": caller, "calls": number, "at": utc_now_text(self.wall())})
            del self.unreported[caller]

    def open_count(self) -> int:
        return len(self._open)


RESERVATION_KEY: Final = "comptech_reservation"


def reservation_and_tokens(kwargs: object) -> tuple[object, object]:
    """From LiteLLM's record of a call: our reservation number and the call's total tokens (numbers only)."""
    record = kwargs.get("standard_logging_object") if isinstance(kwargs, dict) else None
    if not isinstance(record, dict):
        return None, None
    metadata = record.get("metadata")
    auth = metadata.get("user_api_key_auth_metadata") if isinstance(metadata, dict) else None
    rid = auth.get(RESERVATION_KEY) if isinstance(auth, dict) else None
    return rid, record.get("total_tokens")


def limits_from_settings(default: Mapping, override: Mapping | None) -> Limits:
    values = {name: int(default[name]) for name in LIMIT_NAMES}
    for name, value in (override or {}).items():
        values[name] = int(value)
    return Limits(**values)
