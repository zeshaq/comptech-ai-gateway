"""The record of every call (step 4): keepers, queues and gates per platform, and the call ledger.

The plan is docs/comptech/plan-step-4.md. In short:

- Each platform (issuer) has its own keeper (a file, or an HTTP address on the local network),
  its own queue of entries waiting to be written, and its own gate: while entries wait too long
  or too many wait, that platform's calls are refused (503). Records never fail the probes.
- Every entry has a unique id: "<start-up id>-<platform label>-<number per keeper>"; the HTTP keeper
  also gets it as an Idempotency-Key header. A "keeper_check" note is written only to test a keeper
  after a failed write-ahead record, before the gate opens again.
- A model call gets a write-ahead record before it runs (the call waits for it) and a final record
  once it has ended and LiteLLM has reported, or REPORT_WAIT_SECONDS after the end.
- Entries are built from a closed list of keys; no token, key, header, address or error text. (Start notes
  name each model's host and port from the rules file, so the rules in force are on record.)
"""

import asyncio
import json
import os
import ssl
import stat
import time
import uuid
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Final

from gateway.comptech import fingerprint as fp
from gateway.comptech.logs import own_line

GATE_MAX_AGE_SECONDS: Final = 60.0
GATE_MAX_ENTRIES: Final = 1000
GATE_MAX_BYTES: Final = 50 * 1024 * 1024
REPORT_WAIT_SECONDS: Final = 30.0
RETRY_SECONDS: Final = 3.0
WRITE_AHEAD_SECONDS: Final = 5.0  # one deadline for a write-ahead record, from the moment it is sent
BATCH: Final = 100
HTTP_TIMEOUT_SECONDS: Final = 5.0
SHUTDOWN_DRAIN_SECONDS: Final = 10.0
FOLD_SECONDS: Final = 10.0
LATE_REPORT_SECONDS: Final = 120.0  # how long a finished call is kept, to catch a report that comes after its final
LOG_PREFIX: Final = "comptech-records:"

# The form of the records. 2 (15 December 2026): the engine_* names in place of names holding the engine's own
# name, and error_kind and engine_status in final records (plan-no-litellm-name.md). In the start note.
RECORD_VERSION: Final = 2

CALL_KEYS: Final = frozenset(
    {
        "entry", "id", "phase", "call", "platform", "caller", "model", "model_kind", "kind", "started", "ended",
        "duration_ms", "outcome", "status", "prompt_tokens", "completion_tokens", "total_tokens", "cost",
        "prompt_fingerprint", "answer_fingerprint", "fingerprint_key_id", "engine_named_caller", "reason",
        "prompt_text", "answer_text", "folded", "start_up_id", "engine_prompt_matches", "engine_model_matches",
        "error_kind", "engine_status",
    }
)


def _log(message: str) -> None:
    try:
        own_line(f"{LOG_PREFIX} {message}")
    except Exception:
        pass


def utc_text(wall: float) -> str:
    return datetime.fromtimestamp(wall, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


# ----- keepers -----
class KeeperError(Exception):
    pass


class FileKeeper:
    """Appends one JSON line per entry, flushed to disk before a write counts. Runs off the event loop."""

    def __init__(self, path: str) -> None:
        from concurrent.futures import ThreadPoolExecutor

        self.path = path
        self._fd: int | None = None
        # A thread of its own: a disk that hangs blocks only this keeper, never the shared thread pool
        # (other platforms' keepers, name lookups). One thread also means one write at a time.
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="comptech-records")

    def _open(self) -> int:
        # O_NONBLOCK: opening a FIFO (or other special file) for writing must fail, never wait.
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
        fd = os.open(self.path, flags, 0o600)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise KeeperError("the record file is not a regular file")
        try:
            os.fchmod(fd, 0o600)  # also for a file that was there before
        except OSError:
            os.close(fd)
            raise KeeperError("the record file cannot be made private (is it owned by another user?)") from None
        return fd

    def _fd_current(self) -> int:
        """Reopen when the file was moved away or replaced (rotation)."""
        if self._fd is not None:
            try:
                on_disk = os.stat(self.path, follow_symlinks=False)
                mine = os.fstat(self._fd)
                if (on_disk.st_ino, on_disk.st_dev) == (mine.st_ino, mine.st_dev):
                    return self._fd
            except FileNotFoundError:
                pass
            os.close(self._fd)
            self._fd = None
        self._fd = self._open()
        return self._fd

    def _write_sync(self, lines: bytes) -> None:
        fd = self._fd_current()
        size = os.fstat(fd).st_size
        try:
            view = memoryview(lines)
            while view:
                written = os.write(fd, view)
                view = view[written:]
            os.fsync(fd)
        except OSError:
            try:  # a write that failed part-way (a full disk) must not leave half a line
                os.ftruncate(fd, size)
            except OSError:
                pass
            raise

    async def write(self, entries: list[dict]) -> None:
        lines = b"".join(json.dumps(e, sort_keys=True, ensure_ascii=True).encode() + b"\n" for e in entries)
        try:
            await asyncio.get_running_loop().run_in_executor(self._thread, self._write_sync, lines)
        except OSError as e:
            raise KeeperError(f"the record file cannot be written ({e.strerror})") from None

    async def close(self) -> None:
        self._thread.shutdown(wait=False, cancel_futures=True)
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None


class HttpKeeper:
    """POSTs each entry as JSON. Only a 2xx answer counts. Up to 4 pooled connections, no redirects."""

    def __init__(self, url: str, token: str, ca_file: str | None = None) -> None:
        import httpx

        self.url = url
        self._headers = {"authorization": f"Bearer {token}", "content-type": "application/json"}
        verify: ssl.SSLContext | bool = ssl.create_default_context(cafile=ca_file) if ca_file else True
        self._client = httpx.AsyncClient(
            timeout=HTTP_TIMEOUT_SECONDS, follow_redirects=False, trust_env=False, verify=verify,
            limits=httpx.Limits(max_connections=4, max_keepalive_connections=4),
        )

    async def write(self, entries: list[dict]) -> None:
        for entry in entries:
            try:
                response = await asyncio.wait_for(
                    self._client.post(self.url, content=json.dumps(entry, sort_keys=True).encode(),
                                      headers={**self._headers, "idempotency-key": str(entry["id"])}),
                    timeout=HTTP_TIMEOUT_SECONDS,
                )
            except Exception as e:
                raise KeeperError(f"the record keeper cannot be reached ({type(e).__name__})") from None
            if not 200 <= response.status_code < 300:
                raise KeeperError(f"the record keeper answered {response.status_code}")

    async def close(self) -> None:
        await self._client.aclose()


# ----- one platform -----
@dataclass
class _Waiting:
    entry: dict
    since: float
    size: int


class PlatformRecords:
    def __init__(self, label: str, keeper, key: bytes, key_id: str, keep_text: frozenset[str], refuse: bool,
                 start_up_id: str, clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time) -> None:
        self.label = label
        self.keeper = keeper
        self.key = key
        self.key_id = key_id
        self.keep_text = keep_text
        self.refuse = refuse
        self.start_up_id = start_up_id
        self.clock = clock
        self.wall = wall
        self._number = 0
        self._calls = 0
        self._queue: deque[_Waiting] = deque()
        self._bytes = 0
        self._dropped = 0
        self._wake = asyncio.Event()
        self._write_ahead_failed = False  # set by a failed write-ahead; cleared by any successful write
        self._inflight: asyncio.Future | None = None  # the batch being written; never abandoned
        self._inflight_count = 0

    def new_id(self) -> str:
        """Unique across platforms and starts: the start-up id, this platform's label, a number per keeper."""
        self._number += 1
        return f"{self.start_up_id}-{self.label}-{self._number}"

    def new_call_number(self) -> int:
        """Calls are numbered per platform, so no keeper learns another platform's volume."""
        self._calls += 1
        return self._calls

    def make(self, entry_kind: str, /, **values) -> dict:
        # Call records use a closed list of keys; notes and events are built by the gateway from known values.
        entry = {k: v for k, v in values.items() if entry_kind != "call" or k in CALL_KEYS}
        entry.update({"entry": entry_kind, "id": self.new_id(), "platform": self.label, "start_up_id": self.start_up_id})
        return entry

    # writing
    async def write_now(self, entry: dict, deadline: float | None = None) -> bool:
        """Write one entry before going on (the write-ahead record, notes), within one deadline from now.
        False when the keeper cannot take it in time; a failed write also closes this platform's gate."""
        try:
            await asyncio.wait_for(self.keeper.write([entry]), timeout=deadline or WRITE_AHEAD_SECONDS)
            self._write_ahead_failed = False
            return True
        except (KeeperError, TimeoutError) as e:
            _log(f"{self.label}: {e if isinstance(e, KeeperError) else 'the record keeper did not answer in time'}")
            self._write_ahead_failed = True
            return False

    def enqueue(self, entry: dict) -> None:
        size = len(json.dumps(entry))
        self._queue.append(_Waiting(entry, self.clock(), size))
        self._bytes += size
        if not self.refuse:  # "allow": drop the oldest past the limits, with a count
            while len(self._queue) > GATE_MAX_ENTRIES or self._bytes > GATE_MAX_BYTES:
                old = self._queue.popleft()
                self._bytes -= old.size
                self._dropped += 1
        self._wake.set()

    def gate_closed(self) -> bool:
        """True while this platform's calls must be refused because its entries are not getting written."""
        if not self.refuse:
            return False
        if self._write_ahead_failed:
            return True  # until a write succeeds again (the writer keeps trying)
        if not self._queue:
            return False
        return (self.clock() - self._queue[0].since > GATE_MAX_AGE_SECONDS or len(self._queue) > GATE_MAX_ENTRIES
                or self._bytes > GATE_MAX_BYTES)

    def waiting(self) -> int:
        return len(self._queue)

    async def drain_once(self, timeout: float = WRITE_AHEAD_SECONDS * 4) -> bool | None:
        """Write up to one batch. True: the queue is empty; False: the keeper failed, or the batch is still
        being written after `timeout`; None: more is waiting. A batch once started is never abandoned and
        never started again: the next call waits for the same write, so nothing is written twice."""
        if self._inflight is None:
            if self._dropped:
                self._queue.appendleft(_Waiting(self.make("event", type="records_dropped", count=self._dropped,
                                                           at=utc_text(self.wall())), self.clock(), 0))
                self._dropped = 0
            if not self._queue:
                return True
            batch = [w.entry for _, w in zip(range(BATCH), self._queue)]
            self._inflight_count = len(batch)
            self._inflight = asyncio.ensure_future(self.keeper.write(batch))
        done, _ = await asyncio.wait({self._inflight}, timeout=max(0.0, timeout))
        if not done:
            _log(f"{self.label}: the record keeper is slow; {len(self._queue)} entries waiting")
            return False
        finished, self._inflight = self._inflight, None
        try:
            finished.result()
        except Exception as e:
            _log(f"{self.label}: {e if isinstance(e, KeeperError) else type(e).__name__}; {len(self._queue)} entries waiting")
            return False
        self._write_ahead_failed = False  # the keeper takes writes again
        for _ in range(self._inflight_count):
            self._bytes -= self._queue.popleft().size
        return True if not self._queue else None

    async def run(self) -> None:
        """Runs until cancelled: writes waiting entries, retrying every RETRY_SECONDS."""
        while True:
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=RETRY_SECONDS)
            except TimeoutError:
                pass
            self._wake.clear()
            try:
                while True:
                    result = await self.drain_once()
                    if result is True:
                        break
                    if result is False:  # sleep only after a failure; more waiting is written at once
                        await asyncio.sleep(RETRY_SECONDS)
                if self._write_ahead_failed:  # a failed write-ahead with nothing queued: test the keeper
                    await self._probe_keeper()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                _log(f"{self.label}: writer round failed: {type(e).__name__}")

    async def _probe_keeper(self) -> None:
        """Reopen the gate once the keeper takes a small note again."""
        await self.write_now(self.make("keeper_check", at=utc_text(self.wall())))

    async def drain(self, seconds: float) -> None:
        """Write what waits, within `seconds` in all (each batch gets only the time left)."""
        deadline = self.clock() + seconds
        while (self._queue or self._inflight) and self.clock() < deadline:
            if await self.drain_once(timeout=deadline - self.clock()) is False:
                await asyncio.sleep(min(1.0, max(0.0, deadline - self.clock())))


# ----- calls -----
@dataclass
class Call:
    platform: PlatformRecords
    caller: str
    application: str
    model: str
    kind: str
    started_wall: float
    started: float
    prompt_fingerprint: str
    number: int = 0
    model_kind: str | None = None  # from the model rules (step 5)
    model_host: str | None = None  # the model's host and port in the rules file, to compare with LiteLLM's address
    messages_fingerprint: str | None = None  # of the chat messages alone, to compare with LiteLLM's record
    prompt_text: object = None
    status: int | None = None  # the engine's answer status (outcome and limits follow it)
    answer_status: int | None = None  # the status the caller got, when the gateway's error table changed it
    error_kind: str | None = None  # the error table's row (request_filter.py), when the engine answered an error
    ended: float | None = None
    caller_left: bool = False
    reports: int = 0
    failed_report: bool = False
    tokens: dict = field(default_factory=dict)
    cost: float | None = None
    answer_fingerprint: str | None = None
    answer_text: object = None
    named_caller: bool | None = None
    prompt_matches: bool | None = None
    model_matches: bool | None = None  # LiteLLM's model group is the checked model (step 5)
    final_written: bool = False


def outcome_of(call: Call, refused: bool = False) -> str:
    if refused:
        return "refused"
    if call.caller_left:
        return "caller_left"
    status = call.status
    if status == 408:
        return "timed_out"
    if status is not None and 200 <= status < 300:
        if call.failed_report:
            return "stream_failed"
        return "answered" if call.reports else "unknown"
    if status is not None and 400 <= status < 500:
        return "model_refused"
    if status is not None and 500 <= status < 600:
        return "model_failed"
    return "unknown"


class Ledger:
    """Follows each model call from its write-ahead record to its final record."""

    def __init__(self, platforms: Mapping[str, PlatformRecords], clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time) -> None:
        self.platforms = platforms
        self.clock = clock
        self.wall = wall
        self._calls: dict[int, Call] = {}
        # (caller, reason, model) -> [last sent, folded, last refusal, status, model kind]. The model is always one
        # of the caller's platform's models or None (model_rules.py), so the keys stay few.
        self._folds: dict[tuple[str, str, str | None], list] = {}
        self._finished: dict[int, tuple[Call, float]] = {}  # calls whose final is written, for late reports
        # Each model's deployment ids in LiteLLM's router (set by main.py after start-up): two models on one host
        # and port are told apart by these.
        self.deployment_ids: Mapping[str, frozenset[str]] = {}

    def platform_of(self, caller: str) -> PlatformRecords:
        return self.platforms[caller.split("/", 1)[0]]

    def gate_closed(self, caller: str) -> bool:
        return self.platform_of(caller).gate_closed()

    async def start(self, rid: int, caller: str, model: str, kind: str, body: dict, model_kind: str | None = None,
                    model_host: str | None = None) -> bool:
        """Write the write-ahead record. False when it could not be written."""
        platform = self.platform_of(caller)
        application = caller.split("/", 1)[1]
        content = fp.prompt_content(kind, body)
        call = Call(platform, caller, application, model, kind, self.wall(), self.clock(),
                    fp.fingerprint(platform.key, platform.key_id, application, "prompt", content),
                    number=platform.new_call_number(), model_kind=model_kind, model_host=model_host,
                    prompt_text=content if application in platform.keep_text else None)
        if kind == "chat":
            call.messages_fingerprint = fp.fingerprint(platform.key, platform.key_id, application, "messages",
                                                       body.get("messages"))
        self._calls[rid] = call
        entry = platform.make("call", phase="write_ahead", call=call.number, caller=caller, model=model, model_kind=model_kind,
                              kind=kind, started=utc_text(call.started_wall), prompt_fingerprint=call.prompt_fingerprint,
                              fingerprint_key_id=platform.key_id)
        if call.prompt_text is not None:
            entry["prompt_text"] = call.prompt_text
        return await platform.write_now(entry)

    def keeper_refused(self, rid: int) -> None:
        """The write-ahead could not be written and the call was refused: queue its final, in case it was stored."""
        call = self._calls.pop(rid, None)
        if call is not None:
            call.ended = self.clock()
            self._final(rid, call, "refused", reason="keeper_unavailable")

    def note_end(self, rid: int, status: int | None, caller_left: bool, answer_status: int | None = None,
                 error_kind: str | None = None) -> None:
        """status: the engine's answer status. answer_status and error_kind: what the gateway's error table made
        of an error (request_filter.py), when it did."""
        call = self._calls.get(rid)
        if call is None:
            return
        call.status, call.ended, call.caller_left = status, self.clock(), caller_left
        call.answer_status, call.error_kind = answer_status, error_kind
        if call.reports:
            self._final(rid, call)

    def note_report(self, rid: object, record: Mapping, response_cost: object) -> None:
        call = self._calls.get(rid) if isinstance(rid, int) else None
        if call is None or call.final_written:
            finished = self._finished.get(rid) if isinstance(rid, int) else None
            if finished is not None:
                self._late_report(finished[0], record)
            return
        call.reports += 1
        if record.get("status") == "failure":
            call.failed_report = True
        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
            value = record.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                call.tokens[key] = call.tokens.get(key, 0) + value
        # LiteLLM gives 0.0 for a model with no price (every local model): that is "not known", so null.
        if isinstance(response_cost, (int, float)) and not isinstance(response_cost, bool) and response_cost > 0:
            call.cost = (call.cost or 0.0) + float(response_cost)
        answer = fp.answer_content(call.kind, record.get("response"))
        if answer is not None:
            call.answer_fingerprint = fp.fingerprint(call.platform.key, call.platform.key_id, call.application, "answer", answer)
            if call.application in call.platform.keep_text:
                call.answer_text = answer
        metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
        named = metadata.get("user_api_key_alias")
        call.named_caller = named == call.caller
        if call.messages_fingerprint is not None and isinstance(record.get("messages"), list):
            # The messages LiteLLM recorded must be the ones the write-ahead record fingerprinted.
            theirs = fp.fingerprint(call.platform.key, call.platform.key_id, call.application, "messages", record["messages"])
            call.prompt_matches = theirs == call.messages_fingerprint
        # LiteLLM must have called the model the model rules checked. Its model group is the name it was asked
        # for (a rewrite before the router shows here); the address it used is compared with the model's host and
        # port in the rules file (an alias, fallback or wildcard inside the router shows there, because one host
        # never carries both kinds). Once a report shows a mismatch, the call keeps it.
        matches = _model_matches(record, call, self.deployment_ids.get(call.model))
        first_mismatch = matches is False and call.model_matches is not False
        if matches is False or (matches is True and call.model_matches is None):
            call.model_matches = matches  # false stays false; a report with no address does not undo true
        if not call.named_caller or first_mismatch:
            from gateway.comptech.events import emit_event

            if not call.named_caller:
                emit_event({"type": "engine_named_another_caller", "caller": call.caller, "at": utc_text(self.wall())})
            if first_mismatch:
                emit_event({"type": "engine_called_another_model", "caller": call.caller, "model": call.model,
                            "at": utc_text(self.wall())})
        if call.ended is not None:
            self._final(rid, call)

    def _final(self, rid: int, call: Call, outcome: str | None = None, reason: str | None = None) -> None:
        if call.final_written:
            return
        call.final_written = True
        self._calls.pop(rid, None)
        self._finished[rid] = (call, self.clock())
        ended = call.ended if call.ended is not None else self.clock()
        entry = call.platform.make(
            "call", phase="final", call=call.number, caller=call.caller, model=call.model, model_kind=call.model_kind, kind=call.kind,
            started=utc_text(call.started_wall), duration_ms=int((ended - call.started) * 1000),
            outcome=outcome or outcome_of(call),
            status=call.answer_status if call.answer_status is not None else call.status, cost=call.cost,
            prompt_tokens=call.tokens.get("prompt_tokens"), completion_tokens=call.tokens.get("completion_tokens"),
            total_tokens=call.tokens.get("total_tokens"), prompt_fingerprint=call.prompt_fingerprint,
            answer_fingerprint=call.answer_fingerprint, fingerprint_key_id=call.platform.key_id,
            engine_named_caller=call.named_caller, engine_prompt_matches=call.prompt_matches,
            engine_model_matches=call.model_matches, error_kind=call.error_kind,
            engine_status=call.status if call.error_kind is not None else None,
        )
        if reason:
            entry["reason"] = reason
        if call.prompt_text is not None:
            entry["prompt_text"] = call.prompt_text
        if call.answer_text is not None:
            entry["answer_text"] = call.answer_text
        call.platform.enqueue(entry)

    def _late_report(self, call: Call, record: Mapping) -> None:
        """A report after the call's final record (LiteLLM reports some attempts from a background worker).
        The final cannot change, but a mismatch it shows still raises the event."""
        if _model_matches(record, call, self.deployment_ids.get(call.model)) is False and call.model_matches is not False:
            call.model_matches = False
            from gateway.comptech.events import emit_event

            emit_event({"type": "engine_called_another_model", "caller": call.caller, "model": call.model,
                        "after_final": True, "at": utc_text(self.wall())})

    def sweep(self) -> None:
        """Write the finals of calls that ended REPORT_WAIT_SECONDS ago with no report from LiteLLM."""
        now = self.clock()
        for rid, (_, written) in list(self._finished.items()):
            if now - written >= LATE_REPORT_SECONDS:
                del self._finished[rid]
        for rid, call in list(self._calls.items()):
            if call.ended is not None and now - call.ended >= REPORT_WAIT_SECONDS:
                self._final(rid, call)
        self.flush_folds()

    def stop_all(self) -> None:
        """At shutdown: a final record for every open call."""
        for rid, call in list(self._calls.items()):
            call.ended = call.ended or self.clock()
            self._final(rid, call, "gateway_stopped")

    def open_calls(self) -> int:
        return len(self._calls)

    # refusals after sign-in, folded like events
    def refused(self, caller: str, reason: str, status: int, model: str | None = None,
                model_kind: str | None = None) -> None:
        """A refusal after sign-in. ``model`` is given only for a model of the caller's platform (model_rules.py)."""
        now = self.clock()
        key = (caller, reason, model)
        fold = self._folds.get(key)
        if fold is None or now - fold[0] >= FOLD_SECONDS:
            folded = fold[1] if fold else 0
            self._folds[key] = [now, 0, now, status, model_kind]
            platform = self.platform_of(caller)
            platform.enqueue(platform.make("call", phase="final", caller=caller, outcome="refused", reason=reason,
                                           status=status, started=utc_text(self.wall()), folded=folded,
                                           **_model_fields(model, model_kind)))
        else:
            fold[1] += 1
            fold[2] = now

    def flush_folds(self, everything: bool = False) -> None:
        now = self.clock()
        for (caller, reason, model), fold in list(self._folds.items()):
            if not everything and now - fold[2] < FOLD_SECONDS:
                continue
            if fold[1]:
                platform = self.platform_of(caller)
                platform.enqueue(platform.make("call", phase="refusals_folded", caller=caller, outcome="refused",
                                               reason=reason, status=fold[3], folded=fold[1], started=utc_text(self.wall()),
                                               **_model_fields(model, fold[4])))
            del self._folds[(caller, reason, model)]


def _model_matches(record: Mapping, call: Call, deployment_ids: frozenset[str] | None = None) -> bool | None:
    """True: LiteLLM's record names the checked model, at that model's host and port (and, when known, one of its
    deployments). False: any of these differs. None: the record does not say (some failures come before a
    model server is chosen)."""
    from gateway.comptech.model_rules import host_of

    group, address, model_id = record.get("model_group"), record.get("api_base"), record.get("model_id")
    if group and group != call.model:
        return False
    if address and call.model_host is not None and host_of(address) != call.model_host:
        return False
    if model_id and deployment_ids and str(model_id) not in deployment_ids:
        return False
    if group == call.model and address and call.model_host is not None:
        return True
    return None


def _model_fields(model: str | None, model_kind: str | None) -> dict:
    return {"model": model, "model_kind": model_kind} if model is not None else {}


def new_start_up_id() -> str:
    return uuid.uuid4().hex[:12]


def event_sink_for(ledger: Ledger, fallback: Callable[[dict], None]) -> Callable[[dict], None]:
    """Events go to the keeper of the caller's platform; events with no known platform to the log."""

    def sink(event: dict) -> None:
        caller = event.get("caller")
        label = caller.split("/", 1)[0] if isinstance(caller, str) and "/" in caller else None
        platform = ledger.platforms.get(label) if label else None
        if platform is None:
            fallback(event)
            return
        platform.enqueue(platform.make("event", **event))
        fallback(event)  # also in the gateway's own log, as before

    return sink
