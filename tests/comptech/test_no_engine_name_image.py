"""Image tests of plan-no-litellm-name.md: no answer, nothing the model server receives, no log line and no record
shows the engine's name (LiteLLM) or its maker's (Berri AI); errors keep their meaning.

Every search is trusted only after a positive check on the same collection: proof that it holds what was meant
to be searched. Every gateway these tests start is also checked at clean-up for the name in its log
(docker_stack.engine_name_lines).
    COMPTECH_GW_IMAGE=comptech-gw:dev pytest tests/comptech/test_no_engine_name_image.py
"""

import json
import os
import re

import pytest

from gateway.comptech.answers import ROWS
from gateway.comptech.records import RECORD_VERSION
from tests.comptech.docker_stack import Stack, engine_name_lines, wait_for

IMAGE = os.environ.get("COMPTECH_GW_IMAGE")
pytestmark = pytest.mark.skipif(not IMAGE, reason="set COMPTECH_GW_IMAGE to a built image")

NAMES = re.compile(r"litellm|berri", re.IGNORECASE)
CHAT = {"model": "local-model", "messages": [{"role": "user", "content": "hello"}]}
MESSAGES = {row.message for row in ROWS.values()}


def shows_name(text: str) -> list[str]:
    return NAMES.findall(text)


def test_the_search_finds_the_name():
    """The searches below would find the name if it were there."""
    assert shows_name('{"error": "litellm.BadRequestError"}') and shows_name("Berri AI") and shows_name("LiteLLM")
    assert engine_name_lines("ok\nengine said [engine]\nLITELLM_OFFLINE_MODE is set from outside") == [
        "engine said [engine]", "LITELLM_OFFLINE_MODE is set from outside"]  # outside a refusal: no exception
    refusal = ("Comptech AI Gateway will not start:\n- LITELLM_OFFLINE_MODE is set from outside the gateway.\n"
               "- litellm.callbacks.X is present\nafter the refusal: LITELLM_MODE")
    assert engine_name_lines(refusal) == ["- litellm.callbacks.X is present", "after the refusal: LITELLM_MODE"]
    assert engine_name_lines("comptech-egress: refused lookup 'license.litellm.ai'") == []
    assert engine_name_lines("comptech-gateway: refused (403) caller=a/berri-reports: model rules") == []
    # Only a line that starts with one of the gateway's own prefixes; the same text later in a line is searched.
    assert engine_name_lines("x comptech-event: litellm.BadRequestError") == ["x comptech-event: litellm.BadRequestError"]


@pytest.fixture(scope="module")
def stack(tmp_path_factory):
    from tests.comptech.test_image import _config_with_timeout

    with Stack(IMAGE, config=_config_with_timeout(tmp_path_factory.mktemp("cfg"), 2)) as s:
        yield s


def stream_text(answer: dict) -> str:
    """The text a streamed answer carried, chat or completion; fails on any frame that is not a chunk."""
    assert answer["status"] == 200, answer
    parts = []
    for frame in answer["body"].split("\n\n"):
        if not frame.strip() or frame.strip() == "data: [DONE]":
            continue
        data = json.loads(frame.removeprefix("data: "))
        assert "error" not in data and data["object"] in ("chat.completion.chunk", "text_completion", "text_completion.chunk"), frame
        for choice in data["choices"]:
            parts.append((choice.get("delta") or {}).get("content") or choice.get("text") or "")
    return "".join(parts)


def call_numbers(stack) -> set:
    return {(e.get("platform"), e.get("call")) for e in stack.record_entries() if e.get("phase") == "write_ahead"}


def collect(answers: list[dict]) -> str:
    return json.dumps([{"body": a["body"], "headers": a["headers"]} for a in answers])


# ----- points 1 and 8: answers -----
def test_good_answers_on_every_route_name_nothing(stack):
    calls = [
        ("POST", "/v1/chat/completions", CHAT), ("POST", "/chat/completions", {**CHAT, "stream": True}),
        ("POST", "/v1/completions", {"model": "local-model", "prompt": "hi"}),
        ("POST", "/v1/completions", {"model": "local-model", "prompt": "hi", "stream": True}),
        ("POST", "/v1/embeddings", {"model": "local-model", "input": "hi"}),
        ("GET", "/v1/models", None), ("GET", "/models", None),
        ("GET", "/health/liveliness", None), ("GET", "/health/liveness", None), ("GET", "/health/readiness", None),
        ("GET", "/nowhere", None), ("PUT", "/v1/chat/completions", CHAT),
        ("POST", "/v1/chat/completions", {"model": "local-model", "messages": "not a list"}),
    ]
    answers = stack.probe_many([stack.gateway_request(m, p, b) for m, p, b in calls], via=stack.caller)
    # Positive checks: the collection holds real answers of each kind, streamed ones whole and with their content
    # (a stream our error frame had cut would also be 200).
    assert answers[0]["status"] == 200 and "comptech-stub-reply" in answers[0]["body"]
    assert stream_text(answers[1]) == "comptech-stub-reply" and answers[1]["body"].rstrip().endswith("data: [DONE]")
    assert answers[2]["status"] == 200 and "comptech-stub-reply" in json.loads(answers[2]["body"])["choices"][0]["text"]
    assert stream_text(answers[3]) == "".join(f"hi-part{i} " for i in range(20))
    assert answers[3]["body"].rstrip().endswith("data: [DONE]")
    assert answers[4]["status"] == 200 and json.loads(answers[4]["body"])["data"][0]["embedding"] == [0.1, 0.2, 0.3]
    assert answers[5]["status"] == 200 and "local-model" in answers[5]["body"]
    assert [a["status"] for a in answers[10:]] == [404, 405, 400]
    assert shows_name(collect(answers)) == []


@pytest.mark.parametrize(
    ("mode", "status", "kind", "engine_status"),
    [
        ("mode-answer-400", 400, "call_not_accepted", 400),
        ("mode-answer-too-long", 400, "context_too_long", 400),
        ("mode-answer-401", 502, "model_server_refused", 401),
        ("mode-answer-404", 502, "model_server_refused", 404),
        ("mode-answer-429", 502, "model_server_refused", 429),
        ("mode-broken", 502, "model_server_unavailable", 500),
        ("mode-drop", 502, "model_server_unavailable", 500),
        ("fail-chat", 502, "model_server_unavailable", 500),
        ("echo-fail-chat", 502, "model_server_unavailable", 500),
        ("slow-chat", 504, "model_server_timeout", 408),
    ],
)
def test_engine_errors_become_ours(stack, mode, status, kind, engine_status):
    before = call_numbers(stack)
    stack.stub_control(mode)
    try:
        answer = stack.gateway_call("POST", "/v1/chat/completions", {**CHAT, "messages": [
            {"role": "user", "content": f"canary-{mode}"}]})
    finally:
        stack.stub_control("serve-chat")
    assert answer["status"] == status, answer
    error = json.loads(answer["body"])["error"]
    assert error["message"] == ROWS[kind].message and error["code"] == ROWS[kind].code, answer
    assert shows_name(collect([answer])) == [] and "stub:8000" not in answer["body"] and "canary" not in answer["body"]
    # Point 8: this call's own record (found by its call number, not by a row an earlier case may also have made)
    # keeps the engine's exact status, what the caller got, and the table's row.
    wait_for(lambda: len(call_numbers(stack) - before) == 1, 60, "this call's write-ahead record")
    [(platform, number)] = call_numbers(stack) - before
    wait_for(lambda: any(e.get("phase") == "final" and (e.get("platform"), e.get("call")) == (platform, number)
                         for e in stack.record_entries()), 60, "this call's final record")
    [final] = [e for e in stack.record_entries()
               if e.get("phase") == "final" and (e.get("platform"), e.get("call")) == (platform, number)]
    assert (final["status"], final["engine_status"], final["error_kind"]) == (status, engine_status, kind), final


@pytest.mark.parametrize("mode", ["mode-stream-break", "mode-stream-error"])
def test_a_stream_that_breaks_ends_with_our_error_frame(stack, mode):
    stack.stub_control(mode)
    try:
        answer = stack.gateway_call("POST", "/v1/chat/completions", {**CHAT, "stream": True})
    finally:
        stack.stub_control("serve-chat")
    assert answer["status"] == 200 and "comptech-stub-reply" in answer["body"], answer  # the first chunk came
    frames = [f for f in answer["body"].split("\n\n") if f.strip()]
    if mode == "mode-stream-error" or not frames[-1].startswith("data: [DONE]"):
        last = json.loads(frames[-1].removeprefix("data: "))
        assert last["error"]["message"] in MESSAGES, answer
    assert shows_name(collect([answer])) == [] and "stub:8000" not in answer["body"]


# ----- point 2: what the model server receives -----
def test_the_model_server_never_sees_the_name(stack):
    stack.probe_many([stack.gateway_request("POST", "/v1/chat/completions", CHAT),
                      stack.gateway_request("POST", "/v1/completions", {"model": "local-model", "prompt": "hi"}),
                      stack.gateway_request("POST", "/v1/embeddings", {"model": "local-model", "input": "hi"})],
                     via=stack.caller)
    seen = stack.stub_seen_requests()
    # Positive check: the stub kept each kind of call. Chat and embedding calls carry the gateway's User-Agent (the
    # engine's own HTTP client); completions go through the OpenAI client inside the engine, which sends its own
    # ("AsyncOpenAI/Python ..."): it names no engine, and is recorded as such in the plan.
    by_path = {}
    for request in seen:
        by_path.setdefault(request["path"], []).append(request)
    agents = {path: {r["headers"].get("User-Agent") or r["headers"].get("user-agent") for r in by_path[path]}
              for path in ("/v1/chat/completions", "/v1/completions", "/v1/embeddings")}
    assert agents["/v1/chat/completions"] == agents["/v1/embeddings"] == {"comptech-ai-gateway/1"}, agents
    assert all(a and a.startswith("AsyncOpenAI/Python") for a in agents["/v1/completions"]), agents
    assert shows_name(json.dumps(seen)) == []


# ----- points 3 and 4: logs and records -----
def test_logs_and_records_name_nothing(stack):
    logs = stack.logs()
    # Positive check: the log holds the start-up lines and some of the engine's own (renamed) lines.
    assert "comptech-gateway: premium_user=False" in logs and "Uvicorn running" in logs
    assert engine_name_lines(logs) == []
    entries = stack.record_entries()
    started = [e for e in entries if e.get("entry") == "gateway_started"]
    assert started and started[0]["record_version"] == RECORD_VERSION
    assert any(e.get("phase") == "final" and "engine_model_matches" in e for e in entries)
    assert shows_name(json.dumps(entries)) == []


def test_a_refused_start_names_only_the_operators_setting():
    from tests.comptech.test_image import start_and_expect_refusal

    stderr = start_and_expect_refusal({"LITELLM_OFFLINE_MODE": "true", "COMPTECH_GW_MODEL_API_BASE": None})
    assert "LITELLM_OFFLINE_MODE is set from outside the gateway" in stderr and "has no address" in stderr
    assert engine_name_lines(stderr) == []
