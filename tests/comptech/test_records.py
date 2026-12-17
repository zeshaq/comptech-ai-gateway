"""Unit tests for gateway/comptech/records.py and fingerprint.py (step 4)."""

import asyncio
import io
import json
from pathlib import Path
import os
import threading
from collections.abc import Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Final

import pytest

from gateway.comptech import fingerprint as fp
from gateway.comptech import limits, records
from gateway.comptech.records import FileKeeper, HttpKeeper, KeeperError, Ledger, PlatformRecords, outcome_of

KEY = b"k" * 40
CHAT = {"model": "local-model", "messages": [{"role": "user", "content": "hello"}], "temperature": 0.2, "user": "u1"}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class MemoryKeeper:
    def __init__(self) -> None:
        self.entries: list[dict] = []
        self.down = False

    async def write(self, entries):
        if self.down:
            raise KeeperError("down")
        self.entries.extend(entries)

    async def close(self):
        pass


def run(coro):
    return asyncio.run(coro)


def platform(label="platform-a", refuse=True, keep_text=frozenset(), clock=None):
    return PlatformRecords(label, MemoryKeeper(), KEY, "k1", keep_text, refuse, "start1", clock or Clock())


# ----- fingerprints -----
def test_fingerprint_definition():
    content = fp.prompt_content("chat", CHAT)
    assert content == {"messages": CHAT["messages"]}  # settings such as temperature and user are left out
    one = fp.fingerprint(KEY, "k1", "report-writer", "prompt", content)
    assert one.startswith("hmac-sha256:k1:") and len(one.split(":")[2]) == 64
    assert one == fp.fingerprint(KEY, "k1", "report-writer", "prompt", json.loads(json.dumps(content)))
    assert one != fp.fingerprint(KEY, "k1", "sql-helper", "prompt", content)  # another application
    assert one != fp.fingerprint(KEY, "k1", "report-writer", "answer", content)  # another field
    assert one != fp.fingerprint(b"x" * 40, "k1", "report-writer", "prompt", content)  # another key
    assert one != fp.fingerprint(KEY, "k1", "report-writer", "prompt", {"messages": [{"role": "user", "content": "hellO"}]})


def test_canonical_form_handles_odd_characters():
    assert fp.canonical({"b": "\udc80", "a": "é"}) == b'{"a":"\\u00e9","b":"\\udc80"}'


def test_text_and_text_parts_differ():
    plain = fp.fingerprint(KEY, "k1", "a", "prompt", {"messages": [{"role": "user", "content": "hi"}]})
    parts = fp.fingerprint(KEY, "k1", "a", "prompt", {"messages": [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]})
    assert plain != parts


def test_answer_content():
    chat = {"choices": [{"message": {"content": "a", "tool_calls": None, "role": "assistant"}}, {"message": {"content": "b"}}]}
    assert fp.answer_content("chat", chat) == [{"content": "a", "reasoning_content": None, "tool_calls": None},
                                               {"content": "b", "reasoning_content": None, "tool_calls": None}]
    assert fp.answer_content("completion", {"choices": [{"text": "x"}]}) == [{"text": "x"}]
    assert fp.answer_content("embedding", {"data": [{"embedding": [1.0]}]}) is None
    assert fp.answer_content("chat", None) is None


def test_offline_tool(monkeypatch, capsys):
    monkeypatch.setenv("COMPTECH_GW_RECORD_KEY_X", KEY.decode())
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(CHAT)))
    assert fp.main(["--key-env", "COMPTECH_GW_RECORD_KEY_X", "--key-id", "k1", "--application", "report-writer",
                    "--field", "prompt", "--kind", "chat"]) == 0
    assert capsys.readouterr().out.strip() == fp.fingerprint(KEY, "k1", "report-writer", "prompt", fp.prompt_content("chat", CHAT))


# ----- the file keeper -----
def test_file_keeper_appends_flushes_and_is_private(tmp_path):
    path = tmp_path / "a.jsonl"
    keeper = FileKeeper(str(path))
    run(keeper.write([{"id": "1"}, {"id": "2"}]))
    path.chmod(0o640)
    run(keeper.write([{"id": "3"}]))
    assert [json.loads(l)["id"] for l in path.read_text().splitlines()] == ["1", "2", "3"]
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    run(keeper.close())


def test_file_keeper_reopens_after_rotation(tmp_path):
    path = tmp_path / "a.jsonl"
    keeper = FileKeeper(str(path))
    run(keeper.write([{"id": "1"}]))
    path.rename(tmp_path / "a.jsonl.1")
    run(keeper.write([{"id": "2"}]))
    assert [json.loads(l)["id"] for l in path.read_text().splitlines()] == ["2"]


def test_file_keeper_refuses_links_and_odd_files(tmp_path):
    target = tmp_path / "elsewhere.jsonl"
    target.write_text("")
    (tmp_path / "link.jsonl").symlink_to(target)
    with pytest.raises(KeeperError):
        run(FileKeeper(str(tmp_path / "link.jsonl")).write([{"id": "1"}]))
    os.mkfifo(tmp_path / "fifo.jsonl")
    with pytest.raises(KeeperError):
        run(FileKeeper(str(tmp_path / "fifo.jsonl")).write([{"id": "1"}]))


def test_two_file_keepers_cannot_append_to_the_same_record_through_hard_links(tmp_path: Path) -> None:
    first, second = tmp_path / "first.jsonl", tmp_path / "second.jsonl"
    north, south = FileKeeper(str(first)), FileKeeper(str(second))
    try:
        run(north.write([{"id": "north-1"}]))
        second.hardlink_to(first)
        for keeper in (south, north):
            with pytest.raises(KeeperError):
                run(keeper.write([{"id": "private"}]))
        assert json.loads(first.read_text()) == {"id": "north-1"}
        second.unlink()
        run(north.write([{"id": "north-2"}]))
        run(south.write([{"id": "south-1"}]))
        assert [json.loads(line)["id"] for line in first.read_text().splitlines()] == ["north-1", "north-2"]
        assert json.loads(second.read_text()) == {"id": "south-1"}
    finally:
        run(north.close())
        run(south.close())


def test_file_keeper_failure_is_a_keeper_error(tmp_path):
    folder = tmp_path / "ro"
    folder.mkdir()
    folder.chmod(0o500)
    try:
        with pytest.raises(KeeperError):
            run(FileKeeper(str(folder / "a.jsonl")).write([{"id": "1"}]))
    finally:
        folder.chmod(0o700)


# ----- the HTTP keeper -----
@pytest.fixture()
def keeper_server():
    seen: list[dict] = []
    state = {"status": 200}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("content-length", 0)))
            seen.append({"auth": self.headers.get("authorization"), "key": self.headers.get("idempotency-key"),
                         "body": json.loads(body), "path": self.path})
            if state["status"] == 302:
                self.send_response(302)
                self.send_header("location", "/elsewhere")
            else:
                self.send_response(state["status"])
            self.send_header("content-length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/v1/entries", seen, state
    server.shutdown()


def test_http_keeper_posts_with_token_and_idempotency_key(keeper_server):
    url, seen, state = keeper_server

    async def go():
        keeper = HttpKeeper(url, "t" * 20)
        await keeper.write([{"id": "s-1", "entry": "call"}])
        await keeper.close()

    run(go())
    assert seen == [{"auth": "Bearer " + "t" * 20, "key": "s-1", "body": {"id": "s-1", "entry": "call"}, "path": "/v1/entries"}]


@pytest.mark.parametrize("status", [500, 401, 400, 302])
def test_http_keeper_counts_only_2xx(keeper_server, status):
    url, seen, state = keeper_server
    state["status"] = status

    async def go():
        keeper = HttpKeeper(url, "t" * 20)
        try:
            await keeper.write([{"id": "s-1"}])
        finally:
            await keeper.close()

    with pytest.raises(KeeperError):
        run(go())
    assert all(s["path"] == "/v1/entries" for s in seen)  # a redirect is not followed


def test_http_keeper_down_is_a_keeper_error():
    async def go():
        keeper = HttpKeeper("http://127.0.0.1:9/v1/entries", "t" * 20)
        try:
            await keeper.write([{"id": "s-1"}])
        finally:
            await keeper.close()

    with pytest.raises(KeeperError):
        run(go())


# ----- one platform: ids, queue, gate -----
def test_unique_ids_per_keeper():
    p = platform()
    assert [p.new_id() for _ in range(3)] == ["start1-platform-a-1", "start1-platform-a-2", "start1-platform-a-3"]


def test_call_entries_use_a_closed_key_list():
    p = platform()
    entry = p.make("call", caller="platform-a/x", api_base="http://secret", error_str="boom", headers={"a": 1})
    assert "api_base" not in entry and "error_str" not in entry and "headers" not in entry


def test_gate_closes_on_age_count_and_size_then_recovers():
    clock = Clock()
    p = platform(clock=clock)
    p.keeper.down = True
    p.enqueue({"id": "1"})
    assert not p.gate_closed()
    clock.now += records.GATE_MAX_AGE_SECONDS + 1
    assert p.gate_closed()
    p.keeper.down = False
    assert run(p.drain_once())
    assert not p.gate_closed()
    p.keeper.down = True
    for i in range(records.GATE_MAX_ENTRIES + 1):
        p.enqueue({"id": str(i)})
    assert p.gate_closed()


def test_allow_drops_the_oldest_and_counts():
    p = platform(refuse=False)
    p.keeper.down = True
    for i in range(records.GATE_MAX_ENTRIES + 5):
        p.enqueue({"id": str(i)})
    assert p.waiting() == records.GATE_MAX_ENTRIES and not p.gate_closed()
    p.keeper.down = False
    while not run(p.drain_once()):
        pass
    assert p.keeper.entries[0]["type"] == "records_dropped" and p.keeper.entries[0]["count"] == 5


# ----- the ledger -----
def ledger_with(**kwargs):
    clock = Clock()
    a, b = platform("platform-a", clock=clock, **kwargs), platform("platform-b", clock=clock)
    return Ledger({"platform-a": a, "platform-b": b}, clock), a, b, clock


def report(tokens=33, status="success", alias="platform-a/report-writer", answer="hi there", model_group="local-model"):
    return {"status": status, "prompt_tokens": tokens - 3, "completion_tokens": 3, "total_tokens": tokens,
            "model_group": model_group,
            "response": {"choices": [{"message": {"content": answer}}]}, "metadata": {"user_api_key_alias": alias},
            "messages": CHAT["messages"], "error_str": "secret error", "api_base": "http://secret-host:8000/v1"}


def test_write_ahead_then_final_with_the_contract_fields():
    ledger, a, b, clock = ledger_with()
    assert run(ledger.start(7, "platform-a/report-writer", "local-model", "chat", CHAT, model_kind="own",
                            model_host="secret-host:8000"))
    ledger.note_report(7, report(), None)
    clock.now += 0.5
    ledger.note_end(7, 200, False)
    run(a.drain_once())
    write_ahead, final = a.keeper.entries
    assert write_ahead["phase"] == "write_ahead" and write_ahead["prompt_fingerprint"].startswith("hmac-sha256:k1:")
    assert final["phase"] == "final" and final["outcome"] == "answered" and final["total_tokens"] == 33
    assert final["cost"] is None and final["model_kind"] == "own" and final["engine_named_caller"] is True
    assert write_ahead["model_kind"] == "own" and final["engine_model_matches"] is True
    assert final["answer_fingerprint"].startswith("hmac-sha256:k1:") and final["duration_ms"] == 500
    text = json.dumps(a.keeper.entries)
    assert "hello" not in text and "hi there" not in text and "secret" not in text and "u1" not in text
    assert b.keeper.entries == []  # the other platform's keeper gets nothing


def reader_metadata() -> Mapping[str, str | int]:
    return {
        "installation": "north", "product": "lab", "feature": "ocr",
        "call_id": "a" * 32, "correlation_id": "b" * 32, "reader_version": "lab-3",
        "copy_version": "contrast-v1-line-v1-" + "c" * 32 + "-2", "line_index": 2,
        "model_policy": "offline", "sensitivity": "synthetic",
    }


@pytest.mark.parametrize(("prompt", "completion", "charged"), [(30, 10, 40), (0, 0, 400)])
def test_reader_records_are_linked_without_persisting_images_or_readings(
    prompt: int, completion: int, charged: int,
) -> None:
    ledger, keeper, other, _ = ledger_with()
    meta: Final = {**reader_metadata(), "prompt_text": "secret field", "platform": "platform-b"}
    attempt: Final = records.ReaderAttempt("d" * 32, meta, "1" * 40, 400)
    meta["call_id"] = "changed while writing"
    image: Final = {"type": "image_url", "image_url": {"url": "data:image/png;base64,inlinepixels"}}
    body: Final = {"messages": [{"role": "user", "content": [image]}], "response_format": {"type": "json_object"}}
    assert run(ledger.start(1, "platform-a/ocr", "vision", "chat", body, model_kind="own", reader=attempt))
    ledger.note_report(1, report(alias="platform-a/ocr", answer="injected"), 1.25)
    ledger.reader_answer(1, "private reply", prompt, completion)
    ledger.note_end(1, 200, False)
    ledger.note_report(1, report(), 1.5)
    assert run(keeper.drain_once())
    start, final = keeper.keeper.entries
    assert start["id"] != final["id"] and start["call"] == final["call"]
    assert start["phase"] == "write_ahead" and final["phase"] == "final"
    for entry in (start, final):
        assert {key: entry[key] for key in reader_metadata()} == reader_metadata()
        assert entry["gateway_call_id"] == attempt.gateway_call_id
        assert entry["expected_model_revision"] == attempt.revision
        assert entry["reserved_tokens"] == attempt.reserved_tokens
        assert entry["platform"] == "platform-a"
    assert start.get("model_revision") is None and final["model_revision"] == attempt.revision
    assert final["engine_status"] == final["status"] == 200 and final["outcome"] == "answered"
    assert final["prompt_tokens"] == prompt and final["completion_tokens"] == completion
    assert final["total_tokens"] == prompt + completion
    assert final["charged_minute_tokens"] == final["charged_day_tokens"] == charged
    assert final["cost"] is final["engine_named_caller"] is final["engine_prompt_matches"] is None
    assert final["engine_model_matches"] is None
    answer: Final = {"choices": [{"message": {"content": "private reply"}}]}
    assert final["answer_fingerprint"] == fp.fingerprint(KEY, "k1", "ocr", "answer", fp.answer_content("chat", answer))
    assert final["prompt_fingerprint"] == fp.fingerprint(KEY, "k1", "ocr", "prompt", fp.prompt_content("chat", body))
    stored: Final = json.dumps(keeper.keeper.entries)
    assert all(marker not in stored for marker in ("secret", "injected", "inlinepixels", "private reply", "changed"))
    assert other.keeper.entries == []


@pytest.mark.parametrize(("keep", "refuse"), [(True, True), (False, False)])
def test_reader_never_accepts_unsafe_keeper_settings(keep: bool, refuse: bool) -> None:
    ledger, keeper, _, _ = ledger_with(keep_text=frozenset({"ocr"} if keep else ()), refuse=refuse)
    attempt: Final = records.ReaderAttempt("d" * 32, reader_metadata(), "1" * 40, 400)
    assert not run(ledger.start(1, "platform-a/ocr", "vision", "chat", CHAT, model_kind="own", reader=attempt))
    ledger.keeper_refused(1)
    assert run(keeper.drain_once())
    assert ledger.open_calls() == 0 and keeper.keeper.entries == []


def test_cancelled_reader_write_gets_one_refused_final_without_a_charge() -> None:
    ledger, keeper, _, _ = ledger_with()
    attempt: Final = records.ReaderAttempt("d" * 32, reader_metadata(), "1" * 40, 400)
    assert run(ledger.start(1, "platform-a/ocr", "vision", "chat", CHAT, model_kind="own", reader=attempt))
    assert ledger.cancel_before_dispatch(1, 499)
    assert not ledger.cancel_before_dispatch(1, 499)
    ledger.stop_all()
    assert run(keeper.drain_once())
    start, final = keeper.keeper.entries
    assert start["gateway_call_id"] == final["gateway_call_id"]
    assert final["outcome"] == "refused" and final["reason"] == "cancelled_before_dispatch"
    assert final["status"] == 499 and final["engine_status"] is final["model_revision"] is None
    assert final["charged_minute_tokens"] == final["charged_day_tokens"] == 0


@pytest.mark.parametrize(
    ("status", "public", "outcome", "day_charge"),
    [(200, 502, "model_failed", 400), (307, 502, "model_failed", 400), (408, 504, "timed_out", 400),
     (499, 499, "caller_left", 400), (503, 502, "model_failed", 0)],
)
def test_reader_failure_preserves_usage_policy_and_unconfirmed_revision(
    status: int, public: int, outcome: str, day_charge: int,
) -> None:
    ledger, keeper, _, _ = ledger_with()
    attempt: Final = records.ReaderAttempt("d" * 32, reader_metadata(), "1" * 40, 400)
    assert run(ledger.start(1, "platform-a/ocr", "vision", "chat", CHAT, model_kind="own", reader=attempt))
    ledger.note_end(1, status, status == 499, answer_status=public, error_kind="model_server_error")
    assert run(keeper.drain_once())
    start, final = keeper.keeper.entries
    assert final["model_revision"] is final["total_tokens"] is final["answer_fingerprint"] is None
    assert final["outcome"] == outcome and final["status"] == public and final["engine_status"] == status
    assert final["charged_minute_tokens"] == start["reserved_tokens"]
    assert final["charged_day_tokens"] == day_charge


def test_ledger_ignores_non_integer_reservation_aliases() -> None:
    ledger, keeper, _, _ = ledger_with()
    assert run(ledger.start(1, "platform-a/report-writer", "local-model", "chat", CHAT))
    assert not run(ledger.start(True, "platform-a/another", "local-model", "chat", CHAT))
    ledger.note_report(True, report(99), None)
    ledger.note_report(1, report(50), None)
    ledger.note_end(1, 200, False)
    assert run(keeper.drain_once())
    assert keeper.keeper.entries[-1]["total_tokens"] == 50


def engine_callback(
    rid: int, name: str, count: int, *, alias: str = "platform-a/report-writer", answer: str = "hi there",
) -> Mapping[str, object]:
    return {
        "standard_logging_object": {
            **report(count, answer=answer), "litellm_call_id": name,
            "metadata": {"user_api_key_alias": alias,
                         "user_api_key_auth_metadata": {limits.RESERVATION_KEY: rid}},
        },
    }


@pytest.mark.parametrize("late", [False, True])
def test_another_application_cannot_supply_usage_or_text(monkeypatch: pytest.MonkeyPatch, late: bool) -> None:
    from gateway.comptech import events

    ledger, keeper, other, clock = ledger_with(keep_text=frozenset({"report-writer"}))
    log: Final = io.StringIO()
    sink: Final = records.event_sink_for(ledger, lambda event: print(json.dumps(event), file=log))
    monkeypatch.setattr(events, "_sink", sink)
    limiter: Final = limits.Limiter(lambda _: limits.Limits(4, 1000, 1000), clock=clock, wall=clock)
    caller: Final = "platform-a/report-writer"
    rid: Final = limiter.reserve(caller, 250)
    assert run(ledger.start(rid, caller, "local-model", "chat", CHAT))
    foreign: Final = engine_callback(rid, "private-id", 100, alias="platform-b/private", answer="private text")
    if not late:
        records.record_usage(limiter, ledger, foreign)
    ledger.note_end(rid, 200, False)
    limiter.end(rid, 200)
    clock.now += limits.REPORT_GRACE_SECONDS
    limiter.sweep()
    ledger.sweep()
    records.record_usage(limiter, ledger, foreign)
    records.record_usage(limiter, ledger, foreign)
    with pytest.raises(limits.LimitError):
        limiter.reserve(caller, 751)
    assert run(keeper.drain_once())
    _, final = (entry for entry in keeper.keeper.entries if entry["entry"] == "call")
    assert final["total_tokens"] is final["answer_fingerprint"] is final["engine_prompt_matches"] is None
    assert final.get("answer_text") is None and other.keeper.entries == []
    assert final["engine_named_caller"] is (None if late else False)
    mismatch, = (event for event in keeper.keeper.entries if event.get("type") == "engine_named_another_caller")
    assert mismatch["caller"] == caller and mismatch.get("after_final", False) is late
    assert "private" not in log.getvalue() and "private" not in json.dumps(keeper.keeper.entries)


@pytest.mark.parametrize(("status", "minute", "day"), [(200, 250, 250), (503, 250, 0), (499, 0, 0)])
def test_text_records_include_the_charge_even_without_a_callback(status: int, minute: int, day: int) -> None:
    ledger, keeper, _, clock = ledger_with()
    assert run(ledger.start(1, "platform-a/report-writer", "local-model", "chat", CHAT, reserved_tokens=250))
    if status == 499:
        assert ledger.cancel_before_dispatch(1, status)
    else:
        ledger.note_end(1, status, False)
    clock.now += records.REPORT_WAIT_SECONDS
    ledger.sweep()
    assert not ledger.cancel_before_dispatch(1, status)
    assert run(keeper.drain_once())
    start, final = keeper.keeper.entries
    assert start["reserved_tokens"] == final["reserved_tokens"] == 250
    assert final["charged_minute_tokens"] == minute and final["charged_day_tokens"] == day
    assert final["total_tokens"] is None


@pytest.mark.parametrize(("status", "charged_day"), [(200, 250), (503, 0)])
def test_malformed_engine_counts_cannot_reduce_the_reservation_or_block_a_valid_report(
    status: int, charged_day: int,
) -> None:
    ledger, keeper, _, clock = ledger_with()
    limiter: Final = limits.Limiter(lambda _: limits.Limits(4, 1000, 1000), clock=clock, wall=clock)
    caller: Final = "platform-a/report-writer"
    rid: Final = limiter.reserve(caller, 250)
    assert run(ledger.start(rid, caller, "local-model", "chat", CHAT))
    good: Final = engine_callback(rid, "one", 100)
    original: Final = good["standard_logging_object"]
    assert isinstance(original, dict)
    records.record_usage(limiter, ledger, {"standard_logging_object": {**original, "total_tokens": 10}})
    ledger.note_end(rid, status, False)
    limiter.end(rid, status)
    clock.now += limits.REPORT_GRACE_SECONDS
    limiter.sweep()
    ledger.sweep()
    with pytest.raises(limits.LimitError):
        limiter.reserve(caller, 751)
    records.record_usage(limiter, ledger, good)
    assert run(keeper.drain_once())
    _, final, correction = keeper.keeper.entries
    assert final["total_tokens"] is None and final["charged_minute_tokens"] == 250
    assert final["charged_day_tokens"] == charged_day
    assert correction["charged_day_tokens"] == correction["total_tokens"] == 100
    limiter.reserve(caller, 900)


def test_late_usage_is_linked_once_across_midnight_without_altering_the_final() -> None:
    clock: Final = Clock()
    clock.now = 86_399.0
    keeper: Final = platform(clock=clock)
    ledger: Final = Ledger({"platform-a": keeper}, clock, clock)
    limiter: Final = limits.Limiter(lambda _: limits.Limits(4, 1000, 1000), clock=clock, wall=clock)
    caller: Final = "platform-a/report-writer"
    rid: Final = limiter.reserve(caller, 250)
    assert run(ledger.start(rid, caller, "local-model", "chat", CHAT, reserved_tokens=250))
    ledger.note_end(rid, 200, False)
    limiter.end(rid, 200)
    clock.now += limits.REPORT_GRACE_SECONDS + 1
    limiter.sweep()
    ledger.sweep()
    assert run(keeper.drain_once())
    start, final = keeper.keeper.entries
    assert final["total_tokens"] is None
    clock.now += 121
    limiter.sweep()
    ledger.sweep()
    for _ in range(2):
        records.record_usage(limiter, ledger, engine_callback(rid, "private-response-id", 100))
    assert run(keeper.drain_once())
    assert final["total_tokens"] is None
    correction, = keeper.keeper.entries[2:]
    assert correction["phase"] == "usage_correction"
    assert correction["call"] == start["call"] and correction["start_up_id"] == start["start_up_id"]
    assert correction["started"] == start["started"]
    assert correction["reserved_tokens"] == 250
    assert correction["charged_minute_tokens"] == final["charged_minute_tokens"] == 250
    assert correction["total_tokens"] == correction["charged_day_tokens"] == 100
    assert "private-response-id" not in json.dumps(correction)
    limiter.reserve(caller, 1000)


def test_usage_replay_does_not_hide_mismatches_or_charge_twice() -> None:
    ledger, keeper, _, clock = ledger_with()
    limiter: Final = limits.Limiter(lambda _: limits.Limits(4, 1000, 1000), clock=clock, wall=clock)
    caller: Final = "platform-a/report-writer"
    rid: Final = limiter.reserve(caller, 250)
    assert run(ledger.start(rid, caller, "local-model", "chat", CHAT, model_host="secret-host:8000"))
    records.record_usage(limiter, ledger, engine_callback(rid, "one", 100))
    payload: Final = engine_callback(rid, "one", 100)
    original: Final = payload["standard_logging_object"]
    assert isinstance(original, dict)
    stale: Final = {"standard_logging_object": {**original, "model_group": "unexpected-model", "messages": []}}
    records.record_usage(limiter, ledger, stale)
    records.record_usage(limiter, ledger, engine_callback(rid, "one", 100, alias="another"))
    records.record_usage(limiter, ledger, payload)
    ledger.note_end(rid, 200, False)
    limiter.end(rid, 200)
    records.record_usage(limiter, ledger, payload)
    assert run(keeper.drain_once())
    _, final = keeper.keeper.entries
    assert final["engine_model_matches"] is False and final["total_tokens"] == 100
    assert final["engine_prompt_matches"] is final["engine_named_caller"] is False
    limiter.reserve(caller, 900)


@pytest.mark.parametrize(("first", "second"), [(100, 180), (180, 100), (100, 100)])
def test_conflicting_usage_keeps_the_higher_charge_and_audits_the_discrepancy(first: int, second: int) -> None:
    ledger, keeper, _, clock = ledger_with()
    limiter: Final = limits.Limiter(lambda _: limits.Limits(4, 1000, 1000), clock=clock, wall=clock)
    caller: Final = "platform-a/report-writer"
    rid: Final = limiter.reserve(caller, 250)
    assert run(ledger.start(rid, caller, "local-model", "chat", CHAT))
    records.record_usage(limiter, ledger, engine_callback(rid, "same", first))
    ledger.note_end(rid, 200, False)
    limiter.end(rid, 200)
    new: Final = engine_callback(rid, "same", second)["standard_logging_object"]
    assert isinstance(new, dict)
    changed: Final = {"standard_logging_object": {**new, "prompt_tokens": 45, "completion_tokens": second - 45}}
    for payload in (changed, engine_callback(rid, "same", first), changed):
        records.record_usage(limiter, ledger, payload)
    assert run(keeper.drain_once())
    _, final, correction = keeper.keeper.entries
    assert final["total_tokens"] == first and correction["total_tokens"] == max(first, second)
    assert correction["reason"] == "conflicting_usage" and correction["charged_day_tokens"] == 250
    limiter.reserve(caller, 750)
    with pytest.raises(limits.LimitError):
        limiter.reserve(caller, 1)


def test_a_rewritten_error_keeps_the_engine_status_and_the_table_row():
    """The caller got the gateway's 502; the record keeps what the engine answered and the error table's row,
    and the outcome follows the engine (plan-no-litellm-name.md)."""
    ledger, a, _, clock = ledger_with()
    run(ledger.start(1, "platform-a/report-writer", "local-model", "chat", CHAT))
    ledger.note_report(1, report(), None)
    ledger.note_end(1, 401, False, answer_status=502, error_kind="model_server_refused")
    run(ledger.start(2, "platform-a/report-writer", "local-model", "chat", CHAT))
    ledger.note_report(2, report(), None)
    ledger.note_end(2, 200, False)
    run(a.drain_once())
    finals = [e for e in a.keeper.entries if e.get("phase") == "final"]
    assert finals[0]["status"] == 502 and finals[0]["engine_status"] == 401
    assert finals[0]["error_kind"] == "model_server_refused" and finals[0]["outcome"] == "model_refused"
    assert finals[1]["status"] == 200 and finals[1]["engine_status"] is None and finals[1]["error_kind"] is None


def test_no_record_field_or_event_names_the_engine():
    assert not [k for k in records.CALL_KEYS if "litellm" in k.lower()]
    assert records.RECORD_VERSION == 3
    source = Path(records.__file__).read_text()
    assert '"type": "litellm' not in source


def test_keep_text_for_one_application_only():
    ledger, a, _, _ = ledger_with(keep_text=frozenset({"report-writer"}))
    run(ledger.start(1, "platform-a/report-writer", "m", "chat", CHAT))
    ledger.note_report(1, report(), 0.0)
    ledger.note_end(1, 200, False)
    run(ledger.start(2, "platform-a/sql-helper", "m", "chat", CHAT))
    ledger.note_report(2, report(alias="platform-a/sql-helper"), None)
    ledger.note_end(2, 200, False)
    run(a.drain_once())
    kept = [e for e in a.keeper.entries if e.get("caller") == "platform-a/report-writer"]
    other = [e for e in a.keeper.entries if e.get("caller") == "platform-a/sql-helper"]
    assert all("prompt_text" in e for e in kept) and "answer_text" in kept[-1]
    assert not any("prompt_text" in e or "answer_text" in e for e in other)
    assert kept[-1]["cost"] is None  # LiteLLM's 0.0 for a model with no price means "not known"


def test_final_waits_for_the_report_or_the_wait_time():
    ledger, a, _, clock = ledger_with()
    run(ledger.start(1, "platform-a/report-writer", "m", "chat", CHAT))
    ledger.note_end(1, 200, False)
    assert len(a.keeper.entries) == 1 and a.waiting() == 0  # no final yet: LiteLLM has not reported
    clock.now += records.REPORT_WAIT_SECONDS
    ledger.sweep()
    run(a.drain_once())
    final = a.keeper.entries[-1]
    assert final["outcome"] == "unknown" and final["engine_named_caller"] is None and final["total_tokens"] is None


def test_another_caller_named_raises_an_event(monkeypatch):
    from gateway.comptech import events

    sent = []
    monkeypatch.setattr(events, "_sink", sent.append)
    ledger, a, _, _ = ledger_with()
    run(ledger.start(1, "platform-a/report-writer", "m", "chat", CHAT))
    ledger.note_report(1, report(alias="platform-a/sql-helper"), None)
    assert sent and sent[0]["type"] == "engine_named_another_caller"


def test_the_model_kind_comes_from_the_model_rules():
    # A hosted model's records say hosted (the allowed path for hosted models is otherwise untested until
    # they can be turned on).
    ledger, a, _, _ = ledger_with()
    run(ledger.start(1, "platform-a/report-writer", "relay-model", "chat", CHAT, model_kind="hosted"))
    ledger.note_report(1, report(model_group="relay-model"), None)
    ledger.note_end(1, 200, False)
    run(ledger.start(2, "platform-a/report-writer", "local-model", "chat", CHAT, model_kind="own"))
    ledger.note_report(2, report(), None)
    ledger.note_end(2, 200, False)
    run(a.drain_once())
    kinds = sorted((e["model"], e["phase"], e["model_kind"]) for e in a.keeper.entries)
    assert kinds == [("local-model", "final", "own"), ("local-model", "write_ahead", "own"),
                     ("relay-model", "final", "hosted"), ("relay-model", "write_ahead", "hosted")]


def test_litellm_calling_another_model_is_recorded_and_raises_an_event(monkeypatch):
    from gateway.comptech import events

    sent = []
    monkeypatch.setattr(events, "_sink", sent.append)
    ledger, a, _, _ = ledger_with()
    run(ledger.start(1, "platform-a/report-writer", "local-model", "chat", CHAT, model_kind="own"))
    ledger.note_report(1, report(model_group="relay-model"), None)
    ledger.note_end(1, 200, False)
    run(ledger.start(2, "platform-a/report-writer", "local-model", "chat", CHAT, model_kind="own"))
    ledger.note_end(2, 200, False)
    ledger.stop_all()  # no report from LiteLLM: not known
    run(a.drain_once())
    finals = [e for e in a.keeper.entries if e["phase"] == "final"]
    assert [f["engine_model_matches"] for f in finals] == [False, None]
    assert [e["type"] for e in sent] == ["engine_called_another_model"] and sent[0]["model"] == "local-model"


def test_model_rule_refusals_carry_the_model_and_fold_per_model():
    ledger, a, b, clock = ledger_with()
    for _ in range(3):
        ledger.refused("platform-a/report-writer", "model_kind_not_allowed", 403, model="relay-model", model_kind="hosted")
    ledger.refused("platform-a/report-writer", "model_not_approved", 403)  # a name off the platform: no model
    ledger.refused("platform-a/report-writer", "model_not_approved", 403, model="other-model", model_kind="own")
    clock.now += records.FOLD_SECONDS
    ledger.flush_folds()
    run(a.drain_once())
    seen = [(e["phase"], e["reason"], e.get("model"), e.get("model_kind"), e["folded"]) for e in a.keeper.entries]
    assert seen == [
        ("final", "model_kind_not_allowed", "relay-model", "hosted", 0),
        ("final", "model_not_approved", None, None, 0),
        ("final", "model_not_approved", "other-model", "own", 0),
        ("refusals_folded", "model_kind_not_allowed", "relay-model", "hosted", 2),
    ]
    assert "model" not in a.keeper.entries[1]
    assert b.keeper.entries == []


def test_keeper_refused_and_shutdown_finals():
    ledger, a, _, _ = ledger_with()
    a.keeper.down = True
    assert not run(ledger.start(1, "platform-a/report-writer", "m", "chat", CHAT))
    ledger.keeper_refused(1)
    a.keeper.down = False
    run(ledger.start(2, "platform-a/report-writer", "m", "chat", CHAT))
    ledger.stop_all()
    run(a.drain_once())
    outcomes = [(e.get("outcome"), e.get("reason")) for e in a.keeper.entries if e.get("phase") == "final"]
    assert ("refused", "keeper_unavailable") in outcomes and ("gateway_stopped", None) in outcomes
    assert ledger.open_calls() == 0


def test_refusals_are_folded():
    ledger, a, _, clock = ledger_with()
    for _ in range(5):
        ledger.refused("platform-a/report-writer", "requests_per_minute", 429)
    clock.now += records.FOLD_SECONDS
    ledger.flush_folds()
    run(a.drain_once())
    assert [e["phase"] for e in a.keeper.entries] == ["final", "refusals_folded"]
    assert a.keeper.entries[1]["folded"] == 4


@pytest.mark.parametrize(
    ("status", "left", "reports", "failed", "outcome"),
    [
        (200, False, 1, False, "answered"), (200, False, 1, True, "stream_failed"), (200, True, 1, False, "caller_left"),
        (408, False, 0, False, "timed_out"), (404, False, 1, True, "model_refused"), (503, False, 1, True, "model_failed"),
        (None, False, 0, False, "unknown"), (200, False, 0, False, "unknown"),
    ],
)
def test_outcomes(status, left, reports, failed, outcome):
    call = records.Call(platform(), "platform-a/x", "x", "m", "chat", 0.0, 0.0, "fp")
    call.status, call.caller_left, call.reports, call.failed_report = status, left, reports, failed
    assert outcome_of(call) == outcome


def test_events_go_to_their_platform_only():
    ledger, a, b, _ = ledger_with()
    logged = []
    sink = records.event_sink_for(ledger, logged.append)
    sink({"type": "limit_refused", "caller": "platform-b/report-writer"})
    sink({"type": "something", "caller": None})
    assert a.waiting() == 0 and b.waiting() == 1 and len(logged) == 2


class HangingKeeper(MemoryKeeper):
    async def write(self, entries):
        await asyncio.sleep(3600)


def test_write_ahead_has_a_deadline_and_a_failure_closes_the_gate():
    p = PlatformRecords("platform-a", HangingKeeper(), KEY, "k1", frozenset(), True, "s", Clock())
    assert run(p.write_now({"id": "1"}, deadline=0.05)) is False
    assert p.gate_closed()  # a failed write-ahead closes the gate at once
    p.keeper = MemoryKeeper()
    assert run(p.write_now({"id": "2"}))
    assert not p.gate_closed()


def test_more_waiting_is_not_a_failure():
    p = platform()
    for i in range(records.BATCH + 1):
        p.enqueue({"id": str(i)})
    assert run(p.drain_once()) is None  # more waiting: the writer goes on at once
    assert run(p.drain_once()) is True
    p.keeper.down = True
    p.enqueue({"id": "x"})
    assert run(p.drain_once()) is False


def test_call_numbers_are_per_platform():
    ledger, a, b, _ = ledger_with()
    run(ledger.start(1, "platform-a/report-writer", "m", "chat", CHAT))
    run(ledger.start(2, "platform-b/report-writer", "m", "chat", CHAT))
    run(ledger.start(3, "platform-a/report-writer", "m", "chat", CHAT))
    assert [e["call"] for e in a.keeper.entries] == [1, 2] and [e["call"] for e in b.keeper.entries] == [1]
    assert all("-platform-a-" in e["id"] for e in a.keeper.entries)


def test_litellm_prompt_comparison():
    ledger, a, _, _ = ledger_with()
    run(ledger.start(1, "platform-a/report-writer", "m", "chat", CHAT))
    ledger.note_report(1, report(), None)  # LiteLLM recorded the same messages
    ledger.note_end(1, 200, False)
    run(ledger.start(2, "platform-a/report-writer", "m", "chat", CHAT))
    other = report()
    other["messages"] = [{"role": "user", "content": "something else"}]
    ledger.note_report(2, other, None)
    ledger.note_end(2, 200, False)
    run(a.drain_once())
    finals = [e for e in a.keeper.entries if e.get("phase") == "final"]
    assert [f["engine_prompt_matches"] for f in finals] == [True, False]


def test_streamed_completion_answers_use_the_message_content():
    streamed = {"choices": [{"message": {"content": "abc"}, "text": None}]}
    other = {"choices": [{"message": {"content": "xyz"}}]}
    assert fp.answer_content("completion", streamed) == [{"text": "abc"}]
    assert fp.fingerprint(KEY, "k1", "a", "answer", fp.answer_content("completion", streamed)) != \
        fp.fingerprint(KEY, "k1", "a", "answer", fp.answer_content("completion", other))


def test_a_failed_write_leaves_no_half_line(tmp_path, monkeypatch):
    path = tmp_path / "a.jsonl"
    keeper = FileKeeper(str(path))
    run(keeper.write([{"id": "1"}]))
    size = path.stat().st_size
    real_write = os.write

    def half_then_full(fd, data):
        real_write(fd, bytes(data[: len(data) // 2]))
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(records.os, "write", half_then_full)
    with pytest.raises(KeeperError):
        run(keeper.write([{"id": "2", "pad": "x" * 100}]))
    monkeypatch.setattr(records.os, "write", real_write)
    assert path.stat().st_size == size
    run(keeper.write([{"id": "3"}]))
    assert [json.loads(l)["id"] for l in path.read_text().splitlines()] == ["1", "3"]


class SlowKeeper(MemoryKeeper):
    def __init__(self):
        super().__init__()
        self.release = asyncio.Event()
        self.calls = 0

    async def write(self, entries):
        self.calls += 1
        await self.release.wait()
        self.entries.extend(entries)


def test_a_slow_batch_is_never_abandoned_or_written_twice():
    async def scenario():
        p = PlatformRecords("platform-a", SlowKeeper(), KEY, "k1", frozenset(), True, "s", Clock())
        for i in range(3):
            p.enqueue({"id": str(i)})
        assert await p.drain_once(timeout=0.01) is False  # still being written
        assert await p.drain_once(timeout=0.01) is False  # the same write, not a second one
        p.keeper.release.set()
        assert await p.drain_once(timeout=1) is True
        assert p.keeper.calls == 1 and [e["id"] for e in p.keeper.entries] == ["0", "1", "2"]

    run(scenario())


def test_a_hung_disk_does_not_block_the_shared_thread_pool(tmp_path, monkeypatch):
    import threading

    stuck = threading.Event()
    keeper = FileKeeper(str(tmp_path / "a.jsonl"))
    monkeypatch.setattr(keeper, "_write_sync", lambda lines: stuck.wait(10))

    async def scenario():
        for _ in range(64):  # many write-aheads give up waiting on the hung disk
            try:
                await asyncio.wait_for(keeper.write([{"id": "x"}]), timeout=0.001)
            except (TimeoutError, KeeperError):
                pass
        return await asyncio.wait_for(asyncio.to_thread(lambda: "shared pool still free"), timeout=2)

    try:
        assert run(scenario()) == "shared pool still free"
    finally:
        stuck.set()


def test_a_file_owned_by_another_user_is_refused_plainly(tmp_path, monkeypatch):
    def denied(fd, mode):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(records.os, "fchmod", denied)
    with pytest.raises(KeeperError) as e:
        run(FileKeeper(str(tmp_path / "a.jsonl")).write([{"id": "1"}]))
    assert "another user" in str(e.value)


def test_engine_model_matches_compares_the_address_and_keeps_a_mismatch(monkeypatch):
    from gateway.comptech import events

    sent = []
    monkeypatch.setattr(events, "_sink", sent.append)
    ledger, a, _, _ = ledger_with()
    # A router alias or fallback keeps the model group's name but uses another deployment's address.
    run(ledger.start(1, "platform-a/report-writer", "local-model", "chat", CHAT, model_kind="own", model_host="vllm:8000"))
    ledger.note_report(1, {**report(), "api_base": "http://relay.svc:8000/v1"}, None)
    ledger.note_report(1, {**report(), "api_base": "http://vllm:8000/v1"}, None)  # a later good report hides nothing
    ledger.note_end(1, 200, False)
    # A failure before any model server was chosen gives no address: not known.
    run(ledger.start(2, "platform-a/report-writer", "local-model", "chat", CHAT, model_kind="own", model_host="vllm:8000"))
    ledger.note_report(2, {**report(status="failure"), "api_base": ""}, None)
    ledger.note_end(2, 500, False)
    run(ledger.start(3, "platform-a/report-writer", "local-model", "chat", CHAT, model_kind="own", model_host="vllm:8000"))
    ledger.note_report(3, {**report(), "api_base": "http://VLLM:8000/v1/"}, None)
    ledger.note_end(3, 200, False)
    run(a.drain_once())
    finals = {e["call"]: e["engine_model_matches"] for e in a.keeper.entries if e["phase"] == "final"}
    assert [finals[n] for n in sorted(finals)] == [False, None, True]
    assert [e["type"] for e in sent] == ["engine_called_another_model"]  # once, for the first mismatch


def test_model_mismatch_edges(monkeypatch):
    from gateway.comptech import events

    sent = []
    monkeypatch.setattr(events, "_sink", sent.append)
    ledger, a, _, clock = ledger_with()
    ledger.deployment_ids = {"local-model": frozenset({"dep-1"})}
    start = dict(model_kind="own", model_host="vllm:8000")
    good = {**report(), "api_base": "http://vllm:8000/v1", "model_id": "dep-1"}
    # 1: two mismatching reports raise the event once.
    run(ledger.start(1, "platform-a/report-writer", "local-model", "chat", CHAT, **start))
    ledger.note_report(1, {**good, "api_base": "http://relay.svc:8000/v1"}, None)
    ledger.note_report(1, {**good, "model_group": "relay-model"}, None)
    ledger.note_end(1, 200, False)
    # 2: a later report with no address does not undo true; an empty report says nothing.
    run(ledger.start(2, "platform-a/report-writer", "local-model", "chat", CHAT, **start))
    ledger.note_report(2, good, None)
    ledger.note_report(2, {**good, "api_base": ""}, None)
    ledger.note_report(2, {}, None)
    ledger.note_end(2, 200, False)
    # 3: another deployment on the same host and port.
    run(ledger.start(3, "platform-a/report-writer", "local-model", "chat", CHAT, **start))
    ledger.note_report(3, {**good, "model_id": "dep-other"}, None)
    ledger.note_end(3, 200, False)
    # 4: a mismatch reported after the final record still raises the event.
    run(ledger.start(4, "platform-a/report-writer", "local-model", "chat", CHAT, **start))
    ledger.note_report(4, good, None)
    ledger.note_end(4, 200, False)  # the final is written here
    ledger.note_report(4, {**good, "api_base": "http://relay.svc:8000/v1"}, None)
    ledger.note_report(4, {**good, "api_base": "http://relay.svc:8000/v1"}, None)
    run(a.drain_once())
    finals = {e["call"]: e["engine_model_matches"] for e in a.keeper.entries if e["phase"] == "final"}
    assert [finals[n] for n in sorted(finals)] == [False, True, False, True]
    model_events = [e for e in sent if e["type"] == "engine_called_another_model"]
    assert len(model_events) == 3 and model_events[-1]["after_final"] is True
    # Finished calls are forgotten after a while.
    clock.now += records.LATE_REPORT_SECONDS
    ledger.sweep()
    ledger.note_report(4, {**good, "api_base": "http://relay.svc:8000/v1"}, None)
    assert len([e for e in sent if e["type"] == "engine_called_another_model"]) == 3
