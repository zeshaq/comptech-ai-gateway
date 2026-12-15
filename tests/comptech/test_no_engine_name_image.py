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
    assert engine_name_lines("ok\nengine said [engine]\nLITELLM_OFFLINE_MODE is set from outside") == ["engine said [engine]"]


@pytest.fixture(scope="module")
def stack(tmp_path_factory):
    from tests.comptech.test_image import _config_with_timeout

    with Stack(IMAGE, config=_config_with_timeout(tmp_path_factory.mktemp("cfg"), 2)) as s:
        yield s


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
    # Positive check: the collection holds real answers, streamed ones included.
    assert answers[0]["status"] == 200 and "comptech-stub-reply" in answers[0]["body"]
    assert answers[1]["status"] == 200 and "data: [DONE]" in answers[1]["body"]
    assert answers[5]["status"] == 200 and "local-model" in answers[5]["body"]
    assert [a["status"] for a in answers[10:]] == [404, 405, 400]
    assert shows_name(collect(answers)) == []


@pytest.mark.parametrize(
    ("mode", "status", "kind"),
    [
        ("mode-answer-400", 400, "call_not_accepted"),
        ("mode-answer-401", 502, "model_server_refused"),
        ("mode-answer-404", 502, "model_server_refused"),
        ("mode-answer-429", 502, "model_server_refused"),
        ("mode-broken", 502, None),
        ("mode-drop", 502, None),
        ("fail-chat", 502, "model_server_unavailable"),
        ("echo-fail-chat", 502, "model_server_unavailable"),
        ("slow-chat", 504, "model_server_timeout"),
    ],
)
def test_engine_errors_become_ours(stack, mode, status, kind):
    stack.stub_control(mode)
    try:
        answer = stack.gateway_call("POST", "/v1/chat/completions", {**CHAT, "messages": [
            {"role": "user", "content": f"canary-{mode}"}]})
    finally:
        stack.stub_control("serve-chat")
    assert answer["status"] == status, answer
    error = json.loads(answer["body"])["error"]
    assert error["message"] in MESSAGES and (kind is None or error["code"] == ROWS[kind].code), answer
    assert shows_name(collect([answer])) == [] and "stub:8000" not in answer["body"] and "canary" not in answer["body"]
    # Point 8: the record keeps the engine's status and the table's row.
    wait_for(lambda: any(e.get("phase") == "final" and e.get("error_kind") == error_kind(error)
                         for e in stack.record_entries()), 60, "the call's final record")
    final = [e for e in stack.record_entries() if e.get("phase") == "final" and e.get("error_kind") == error_kind(error)][-1]
    assert final["status"] == status and isinstance(final["engine_status"], int)


def error_kind(error: dict) -> str:
    return next(r.kind for r in ROWS.values() if r.code == error["code"])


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
    assert started and started[0]["record_version"] == 2
    assert any(e.get("phase") == "final" and "engine_model_matches" in e for e in entries)
    assert shows_name(json.dumps(entries)) == []


def test_a_refused_start_names_only_the_operators_setting():
    from tests.comptech.test_image import start_and_expect_refusal

    stderr = start_and_expect_refusal({"LITELLM_OFFLINE_MODE": "true", "COMPTECH_GW_MODEL_API_BASE": None})
    assert "LITELLM_OFFLINE_MODE is set from outside the gateway" in stderr and "has no address" in stderr
    assert engine_name_lines(stderr) == []
