"""Unit tests for gateway/comptech/limits.py and events.py (step 3). Clocks are the test's own."""

import json
from datetime import datetime, timezone
from typing import Final

import pytest

from gateway.comptech import events, limits
from gateway.comptech.events import RefusalEvents
from gateway.comptech.limits import Limiter, LimitError, Limits, estimate, reservation_and_tokens

A, B = "platform-a/report-writer", "platform-b/report-writer"


class Clock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


@pytest.fixture()
def sent(monkeypatch):
    out: list[dict] = []
    monkeypatch.setattr(events, "_sink", out.append)
    return out


def make(rpm=3, tpm=1000, tpd=5000, wall_start=None):
    clock = Clock()
    wall = Clock(wall_start if wall_start is not None else datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc).timestamp())
    lim = Limiter(lambda caller: Limits(rpm, tpm, tpd), RefusalEvents(clock, wall), clock, wall)
    return lim, clock, wall


def refused(fn, *args) -> LimitError:
    with pytest.raises(LimitError) as e:
        fn(*args)
    return e.value


# ----- requests per minute -----
def test_requests_per_minute_and_the_window_edge(sent):
    lim, clock, _ = make(rpm=3)
    for _ in range(3):
        lim.check_request(A)
    e = refused(lim.check_request, A)
    assert e.limit == "requests_per_minute" and e.retry_after == 60 and "3 requests" in e.message
    clock.now += 59
    refused(lim.check_request, A)
    clock.now += 1  # 60 seconds after the first three
    lim.check_request(A)


def test_refused_requests_are_not_counted(sent):
    lim, clock, _ = make(rpm=1)
    lim.check_request(A)
    for _ in range(50):
        refused(lim.check_request, A)
    clock.now += 60
    lim.check_request(A)  # the 50 refusals did not keep the window full


def test_forgotten_requests_free_their_place(sent):
    lim, _, _ = make(rpm=1)
    second = lim.check_request(A)
    lim.forget_request(A, second)
    lim.check_request(A)


def test_retry_after_counts_down(sent):
    lim, clock, _ = make(rpm=2)
    lim.check_request(A)
    clock.now += 20
    lim.check_request(A)
    clock.now += 10
    assert refused(lim.check_request, A).retry_after == 30  # the first request leaves the window in 30 seconds


# ----- tokens -----
def test_tokens_per_minute_with_reservations(sent):
    lim, clock, _ = make(tpm=1000)
    lim.reserve(A, 600)
    e = refused(lim.reserve, A, 500)
    assert e.limit == "tokens_per_minute" and e.retry_after == 60
    clock.now += 60
    lim.reserve(A, 500)


def test_a_call_bigger_than_the_whole_limit_has_its_own_sentence(sent):
    lim, _, _ = make(tpm=1000, tpd=5000)
    e = refused(lim.reserve, A, 1001)
    assert "This call alone" in e.message and e.retry_after is None
    lim2, _, _ = make(tpm=10_000, tpd=5000)
    e = refused(lim2.reserve, A, 6000)
    assert e.limit == "tokens_per_day" and e.retry_after is None


def test_the_first_report_replaces_the_estimate_and_more_reports_add(sent):
    lim, clock, _ = make(tpm=1000, tpd=10_000)
    rid = lim.reserve(A, 900)
    lim.report(rid, 0)  # LiteLLM's failure report for a first attempt
    lim.report(rid, 33)  # the retry's success report
    lim.reserve(A, 967)  # 33 + 967 = 1000 fits
    refused(lim.reserve, A, 1)


def test_no_report_keeps_the_estimate_for_minute_and_day_and_raises_an_event(sent):
    """LiteLLM sends no report when a caller leaves a completions stream early: that call is not free."""
    lim, clock, _ = make(tpm=1000, tpd=1000)
    rid = lim.reserve(A, 800)
    lim.end(rid, 200)
    clock.now += limits.REPORT_GRACE_SECONDS
    lim.sweep()
    refused(lim.reserve, A, 300)  # the minute still holds 800
    clock.now += 60
    e = refused(lim.reserve, A, 300)  # and so does the day
    assert e.limit == "tokens_per_day"
    lim.flush_unreported()
    assert sent[-1]["type"] == "usage_unreported" and sent[-1]["calls"] == 1 and sent[-1]["caller"] == A


@pytest.mark.parametrize("status", [400, 401, 403, 404, 413, 422, 429, 500, 502, 503, 504])
def test_no_model_work_possible_gives_the_day_back(sent, status):
    """Refusals before any model work, and failures of the model server (an outage must not use up the day)."""
    lim, clock, _ = make(tpm=1000, tpd=1000)
    rid = lim.reserve(A, 800)
    lim.end(rid, status)
    clock.now += limits.REPORT_GRACE_SECONDS
    lim.sweep()
    refused(lim.reserve, A, 300)  # the minute still holds 800
    clock.now += 60
    lim.reserve(A, 1000)  # the day got the 800 back


@pytest.mark.parametrize("status", [408, 499, 200, None])
def test_model_work_possible_keeps_the_day(sent, status):
    """A timeout (408), a caller who left (499), or an answer with no count: the model may have worked."""
    lim, clock, _ = make(tpm=1000, tpd=1000)
    rid = lim.reserve(A, 800)
    lim.end(rid, status)
    clock.now += limits.REPORT_GRACE_SECONDS
    lim.sweep()
    clock.now += 60
    assert refused(lim.reserve, A, 300).limit == "tokens_per_day"


@pytest.mark.parametrize("reports", [[0], [0, 0, 0], []])
def test_zero_reports_never_lower_the_charge(sent, reports):
    """LiteLLM reports 0 for a failed attempt, and some model servers leave usage out."""
    lim, clock, _ = make(tpm=1000, tpd=10_000)
    rid = lim.reserve(A, 900)
    for value in reports:
        lim.report(rid, value)
    refused(lim.reserve, A, 200)  # still 900 in the minute


def test_a_late_extra_lands_in_the_current_second(sent):
    lim, clock, _ = make(tpm=10_000, tpd=10**9)
    rid = lim.reserve(A, 100)
    clock.now += 90  # the call's own minute has passed
    lim.report(rid, 9_950)
    e = refused(lim.reserve, A, 200)  # the extra 9,850 counts now: 9,850 + 200 > 10,000
    assert e.limit == "tokens_per_minute"


def test_a_late_report_still_counts(sent):
    lim, clock, wall = make(tpm=10_000, tpd=1000)
    rid = lim.reserve(A, 800)
    lim.end(rid)
    clock.now += limits.REPORT_GRACE_SECONDS
    lim.sweep()
    lim.report(rid, 700)  # arrives after the call was closed
    clock.now += 60
    refused(lim.reserve, A, 400)  # 700 counted for the day


def test_delayed_duplicate_does_not_debit_another_minute_or_the_day() -> None:
    lim, clock, _ = make(tpm=1000, tpd=1000)
    rid: Final = lim.reserve(A, 250)
    lim.report(rid, 100)
    lim.end(rid, 200)
    clock.now += limits.REPORT_GRACE_SECONDS + 1
    lim.sweep()
    clock.now += 121
    lim.report(rid, 100)
    lim.reserve(A, 900)
    assert refused(lim.reserve, A, 1).limit == "tokens_per_day"


@pytest.mark.parametrize(("first", "second", "room"), [(150, 200, 1000), (200, 150, 1000), (150, 1100, 800)])
def test_conflicts_after_midnight_only_debit_excess_over_an_expired_reservation(
    first: int, second: int, room: int,
) -> None:
    lim, clock, wall = make(tpm=1000, tpd=1100, wall_start=86_399)
    rid: Final = lim.reserve(A, 900)
    lim.end(rid, 200)
    clock.now += limits.REPORT_GRACE_SECONDS + limits.WINDOW_SECONDS
    wall.now += limits.REPORT_GRACE_SECONDS + limits.WINDOW_SECONDS
    lim.sweep()
    attempt: Final = {"litellm_call_id": "one", "metadata": {"user_api_key_alias": A}}
    lim.report(rid, first, record=attempt)
    lim.report(rid, second, record=attempt)
    lim.reserve(A, room)
    assert refused(lim.reserve, A, 1).limit == "tokens_per_minute"
    clock.now += limits.WINDOW_SECONDS
    lim.reserve(A, 1100 - room)
    assert refused(lim.reserve, A, 1).limit == "tokens_per_day"


def test_matching_totals_on_distinct_engine_attempts_still_add() -> None:
    lim, _, _ = make(tpm=1000)
    rid: Final = lim.reserve(A, 900)
    base: Final = {"id": "reused", "metadata": {"user_api_key_alias": A}}
    for attempt in ("first", "second", "first"):
        lim.report(rid, 100, record={**base, "litellm_call_id": attempt})
    lim.reserve(A, 800)
    assert refused(lim.reserve, A, 1).limit == "tokens_per_minute"


def test_attempt_identity_survives_a_result_id_change_but_not_a_new_start_time() -> None:
    lim, _, _ = make(tpm=1000)
    rid: Final = lim.reserve(A, 900)
    base: Final = {"litellm_call_id": "one", "metadata": {"user_api_key_alias": A}}
    for started, identifier in ((1, "one"), (1, "response"), (2, "response")):
        lim.report(rid, 100, record={**base, "startTime": started, "id": identifier})
    lim.reserve(A, 800)
    assert refused(lim.reserve, A, 1).limit == "tokens_per_minute"


def test_other_and_missing_aliases_cannot_release_a_reservation_without_a_ledger() -> None:
    lim, _, _ = make(tpm=1000)
    rid: Final = lim.reserve(A, 900)
    for metadata in ({}, {"user_api_key_alias": B}):
        lim.report(rid, 10, record={"metadata": metadata})
    assert refused(lim.reserve, A, 101).limit == "tokens_per_minute"


def test_anonymous_reports_only_collapse_exact_replays() -> None:
    lim, _, _ = make(tpm=1000)
    rid: Final = lim.reserve(A, 900)
    for response in ("first", "other", "first"):
        lim.report(rid, 100, record={"response": response, "metadata": {"user_api_key_alias": A}})
    lim.reserve(A, 800)
    assert refused(lim.reserve, A, 1).limit == "tokens_per_minute"


def test_a_charge_cannot_change_after_its_receipt_expires_between_sweeps() -> None:
    lim, clock, _ = make(tpm=1000, tpd=1000)
    rid: Final = lim.reserve(A, 900)
    lim.end(rid, 200)
    clock.now += limits.REPORT_GRACE_SECONDS
    lim.sweep()
    clock.now += limits.CLOSED_MEMORY_SECONDS - 1
    lim.report(rid, 150)
    clock.now += 1
    lim.report(rid, 200)
    lim.reserve(A, 850)
    assert refused(lim.reserve, A, 1).limit == "tokens_per_day"


def test_invalid_reservation_cannot_rewrite_the_first_charge() -> None:
    lim, _, _ = make(tpm=1000)
    lim.reserve(A, 900)
    for invalid in (True, 1.0, "1"):
        lim.report(invalid, 10)
    assert refused(lim.reserve, A, 101).limit == "tokens_per_minute"


def test_only_verified_reader_usage_can_replace_a_reader_reservation() -> None:
    lim, _, _ = make(tpm=1000, tpd=1000)
    rid: Final = lim.reserve(A, 900, reader=True)
    lim.report(rid, 1, record={"id": "engine-report", "metadata": {"user_api_key_alias": A}})
    assert refused(lim.reserve, A, 101).limit == "tokens_per_minute"
    lim.report(rid, 140)
    lim.report(rid, 140)
    lim.end(rid, 200)
    lim.report(rid, 1, record={"id": "late-report", "metadata": {"user_api_key_alias": A}})
    lim.reserve(A, 860)
    assert refused(lim.reserve, A, 1).limit == "tokens_per_minute"


@pytest.mark.parametrize(("status", "day_charge"), [(408, 900), (504, 900), (499, 900), (200, 900), (500, 0)])
def test_reader_without_usage_has_a_known_final_charge(status: int, day_charge: int) -> None:
    lim, clock, _ = make(tpm=1000, tpd=1000)
    rid: Final = lim.reserve(A, 900, reader=True)
    lim.report(rid, 0)
    lim.end(rid, status)
    assert refused(lim.reserve, A, 101).limit == "tokens_per_minute"
    clock.now += limits.WINDOW_SECONDS
    lim.reserve(A, 1000 - day_charge)
    assert refused(lim.reserve, A, 1).limit == ("tokens_per_day" if day_charge else "tokens_per_minute")


def test_midnight_charges_the_day_the_call_started(sent):
    before_midnight = datetime(2026, 12, 12, 23, 59, 50, tzinfo=timezone.utc).timestamp()
    lim, clock, wall = make(tpm=100_000, tpd=1000, wall_start=before_midnight)
    rid = lim.reserve(A, 900)
    wall.now += 20  # now the next UTC day
    clock.now += 20
    lim.report(rid, 900)
    lim.reserve(A, 1000)  # the new day is untouched by the old day's call
    e = refused(lim.reserve, A, 1)
    assert e.limit == "tokens_per_day" and 1 <= e.retry_after <= 86400


def test_midnight_keeps_the_original_day_total_until_corrections_settle() -> None:
    lim, clock, wall = make(tpm=10_000, tpd=1000, wall_start=86_399)
    first: Final = lim.reserve(A, 100)
    rid: Final = lim.reserve(A, 250)
    lim.end(first, 200)
    lim.end(rid, 200)
    clock.now += 152
    wall.now += 152
    lim.sweep()
    lim.report(rid, 150)
    lim.reserve(A, 1000)
    wall.now -= 152
    lim.reserve(A, 750)
    assert refused(lim.reserve, A, 1).limit == "tokens_per_day"


def test_reports_that_are_not_numbers_are_ignored(sent):
    lim, _, _ = make(tpm=1000)
    rid = lim.reserve(A, 900)
    for bad in (None, "33", True, -5, 3.5):
        lim.report(rid, bad)
    lim.report("not-a-number", 1)
    refused(lim.reserve, A, 200)  # still the estimate


def test_applications_and_issuers_count_apart(sent):
    lim, _, _ = make(rpm=1, tpm=1000)
    lim.check_request(A)
    lim.check_request(B)  # same application id under another issuer
    lim.check_request("platform-a/sql-helper")
    lim.reserve(A, 1000)
    lim.reserve(B, 1000)


def test_memory_stays_bounded(sent):
    lim, clock, _ = make(rpm=1_000_000, tpm=10**9, tpd=10**9)
    for _ in range(5000):
        lim.check_request(A)
        rid = lim.reserve(A, 1)
        lim.end(rid)
        clock.now += 0.1
    clock.now += limits.REPORT_GRACE_SECONDS
    lim.sweep()  # the last calls close now...
    clock.now += limits.CLOSED_MEMORY_SECONDS
    lim.sweep()  # ...and are forgotten one memory period later
    state = lim._apps[A]
    assert len(state.requests.buckets) <= 60 and len(state.tokens.buckets) <= 60
    assert lim.open_count() == 0 and len(lim._closed) == 0


# ----- estimates -----
def test_estimates():
    chat = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}
    tokens, out = estimate("chat", chat, 100)
    assert tokens == 50 + 1024 and out["max_tokens"] == 1024  # an answer limit is written in
    tokens, out = estimate("chat", {**chat, "max_tokens": 10, "n": 3}, 100)
    assert tokens == 50 + 30 and out["max_tokens"] == 10
    tokens, _ = estimate("chat", {**chat, "max_completion_tokens": 7}, 10)
    assert tokens == 5 + 7
    tokens, _ = estimate("chat", {**chat, "max_completion_tokens": 7, "max_tokens": 900}, 10)
    assert tokens == 5 + 900  # both given: the larger is reserved
    tokens, _ = estimate("completion", {"model": "m", "prompt": ["a", "b", "c"], "max_tokens": 5, "best_of": 4}, 20)
    assert tokens == 10 + 5 * 4 * 3
    assert estimate("embedding", {"model": "m", "input": "hello"}, 41)[0] == 21
    assert estimate("embedding", {"model": "m", "input": [1, 2, 3]}, 9)[0] == 3
    assert estimate("embedding", {"model": "m", "input": [[1, 2], [3]]}, 9)[0] == 3
    assert estimate("chat", chat, 100, default_max_tokens=200)[0] == 250


def test_reading_litellm_records():
    record = {"standard_logging_object": {"total_tokens": 33, "metadata": {"user_api_key_auth_metadata": {"comptech_reservation": 7}}}}
    assert reservation_and_tokens(record) == (7, 33)
    assert reservation_and_tokens({}) == (None, None)
    assert reservation_and_tokens({"standard_logging_object": {"metadata": None}}) == (None, None)
    assert reservation_and_tokens(None) == (None, None)


# ----- events -----
def test_first_refusal_sent_then_folded_then_closed(sent):
    lim, clock, _ = make(rpm=1)
    lim.check_request(A)
    for _ in range(5):
        refused(lim.check_request, A)
    assert len(sent) == 1 and sent[0]["type"] == "limit_refused" and sent[0]["caller"] == A and sent[0]["folded"] == 0
    lim.events.flush()
    assert len(sent) == 1  # the burst is not quiet yet
    clock.now += events.FOLD_SECONDS
    lim.events.flush()
    assert sent[-1] == {**sent[-1], "type": "limit_refused_burst_ended", "folded": 4}


def test_events_hold_no_secret_text(sent):
    lim, _, _ = make(rpm=0 + 1)
    lim.check_request(A)
    refused(lim.check_request, A)
    text = json.dumps(sent)
    assert set(sent[0]) == {"type", "caller", "limit", "limit_value", "retry_after_seconds", "folded", "at"}
    assert "Bearer" not in text and "token\"" not in text


def test_event_sink_failure_does_not_stop_a_refusal(monkeypatch):
    def broken(event):
        raise OSError("disk full")

    monkeypatch.setattr(events, "_sink", events._log_sink)
    monkeypatch.setattr("builtins.print", lambda *a, **k: broken(None))
    lim, _, _ = make(rpm=1)
    lim.check_request(A)
    refused(lim.check_request, A)  # the refusal still happens


def test_shutdown_flushes_every_burst(sent):
    lim, clock, _ = make(rpm=1)
    lim.check_request(A)
    for _ in range(3):
        refused(lim.check_request, A)
    lim.events.flush(everything=True)  # at shutdown, even a burst that is not quiet yet
    assert sent[-1]["type"] == "limit_refused_burst_ended" and sent[-1]["folded"] == 2
