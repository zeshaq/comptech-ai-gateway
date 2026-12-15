"""Unit tests for answers.py: the engine's errors become the gateway's own, from a fixed table, and a stream
passes only frames in OpenAI's shape (plan-no-litellm-name.md, points 1 and 8)."""

import asyncio
import json

import pytest

from gateway.comptech import answers
from gateway.comptech.answers import ROWS, AnswerGuard, frame_allowed, row_for

ENGINE_TEXT = "litellm.BadRequestError: Hosted_vllmException - http://10.0.0.7:8000 said: secret prompt"


def run(coro):
    return asyncio.run(coro)


async def play(messages: list[dict]) -> tuple[AnswerGuard, list[dict]]:
    sent: list[dict] = []

    async def send(message):
        sent.append(message)

    guard = AnswerGuard(send)
    for message in messages:
        await guard(message)
    return guard, sent


def start(status: int, content_type: bytes = b"application/json") -> dict:
    return {"type": "http.response.start", "status": status, "headers": [(b"content-type", content_type)]}


def body(data: bytes, more: bool = False) -> dict:
    return {"type": "http.response.body", "body": data, "more_body": more}


def engine_error(message: str, status: int) -> bytes:
    return json.dumps({"error": {"message": message, "type": None, "param": None, "code": str(status)}}).encode()


def received(sent: list[dict]) -> bytes:
    return b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")


# ----- the table -----
@pytest.mark.parametrize(
    ("text", "status", "kind"),
    [
        ("litellm.ContextWindowExceededError: litellm.BadRequestError: too long", 400, "context_too_long"),
        ("litellm.BadRequestError: bad schema", 400, "call_not_accepted"),
        ("litellm.AuthenticationError: no key", 401, "model_server_refused"),
        ("litellm.NotFoundError: no model", 404, "model_server_refused"),
        ("litellm.RateLimitError: busy", 429, "model_server_refused"),
        ("litellm.Timeout: took too long", 408, "model_server_timeout"),
        ("litellm.APIConnectionError: refused", 500, "model_server_unavailable"),
        ("litellm.exceptions.ServiceUnavailableError: down", 503, "model_server_unavailable"),
        ("something else entirely", 400, "call_not_accepted"),
        ("something else entirely", 401, "model_server_refused"),
        ("something else entirely", 504, "model_server_timeout"),
        ("something else entirely", 500, "model_server_unavailable"),
        ("something else entirely", 418, "model_server_error"),
        ("litellm.SomethingNewError: x", None, "model_server_error"),
    ],
)
def test_rows(text, status, kind):
    assert row_for(status, text).kind == kind


def test_the_model_servers_refusals_become_502_and_too_long_stays_400():
    assert {ROWS[k].status for k in ("model_server_refused", "model_server_unavailable", "model_server_error")} == {502}
    assert ROWS["model_server_timeout"].status == 504
    assert ROWS["context_too_long"].status == 400 and ROWS["context_too_long"].code == "context_length_exceeded"
    for row in ROWS.values():
        assert "litellm" not in json.dumps(row.__dict__).lower()


# ----- errors -----
@pytest.mark.parametrize(("status", "expected"), [(400, 400), (401, 502), (404, 502), (429, 502), (500, 502), (408, 504)])
def test_an_engine_error_is_replaced(status, expected):
    guard, sent = run(play([start(status), body(engine_error(ENGINE_TEXT.replace("BadRequestError", "X"), status)[:20], True),
                            body(engine_error(ENGINE_TEXT.replace("BadRequestError", "X"), status)[20:])]))
    assert sent[0]["status"] == expected
    text = received(sent)
    assert b"litellm" not in text.lower() and b"10.0.0.7" not in text and b"secret" not in text
    error = json.loads(text)["error"]
    assert error["message"] == row_for(status, "").message and guard.answer_status == expected
    assert guard.engine_status == status and guard.error_kind == row_for(status, "").kind
    assert dict(sent[0]["headers"])[b"content-length"] == str(len(text)).encode()


def test_a_good_answer_passes_unchanged():
    answer = json.dumps({"object": "chat.completion", "choices": [{"message": {"content": "litellm is a word"}}]}).encode()
    guard, sent = run(play([start(200), body(answer)]))
    assert sent == [start(200), body(answer)] and guard.error_kind is None and guard.answer_status == 200


# ----- streams -----
def chunk(content: str, obj: str = "chat.completion.chunk") -> bytes:
    return b"data: " + json.dumps({"object": obj, "choices": [{"delta": {"content": content}}]}).encode() + b"\n\n"


def test_frames_in_openai_shape_pass_even_across_pieces():
    stream = chunk("Hello") + b": ping\n\n" + chunk("litellm", "text_completion") + b"data: [DONE]\n\n"
    pieces = [stream[i:i + 7] for i in range(0, len(stream), 7)]
    messages = [start(200, b"text/event-stream")] + [body(p, True) for p in pieces] + [body(b"")]
    guard, sent = run(play(messages))
    assert received(sent) == stream  # nothing inside a chunk is changed: the model may say any word
    assert guard.error_kind is None and sent[-1]["more_body"] is False


@pytest.mark.parametrize(
    "frame",
    [
        b'data: {"error": {"message": "litellm.APIConnectionError: http://10.0.0.7 refused", "code": "500"}}',
        b"data: litellm.Timeout: the model at http://10.0.0.7 took too long",
        b'event: fallback\ndata: {"object": "chat.completion.chunk"}',
        b'data: {"object": "something.else"}',
        b"data: [\x80 not text",
    ],
)
def test_any_other_frame_ends_the_stream_with_our_error(frame):
    stream = chunk("Hi") + frame + b"\n\n" + chunk("after")
    guard, sent = run(play([start(200, b"text/event-stream"), body(stream, True), body(chunk("later"), True), body(b"")]))
    text = received(sent)
    assert text.startswith(chunk("Hi")) and b"after" not in text and b"later" not in text
    assert b"litellm" not in text.lower() and b"10.0.0.7" not in text
    error = json.loads(text[len(chunk("Hi")):].removeprefix(b"data: "))["error"]
    assert error["code"] in {r.code for r in ROWS.values()} and guard.error_kind is not None
    # The answer is closed once, right after our error frame; the engine's later pieces are dropped.
    assert [m.get("more_body") for m in sent if m["type"] == "http.response.body"][-1] is False
    assert sum(1 for m in sent if m["type"] == "http.response.body" and not m.get("more_body")) == 1


def test_a_known_engine_class_in_a_stream_chooses_its_row():
    frame = b'data: {"error": {"message": "litellm.Timeout: slow"}}\n\n'
    guard, sent = run(play([start(200, b"text/event-stream"), body(frame)]))
    assert guard.error_kind == "model_server_timeout"


def test_a_last_frame_without_its_blank_line_is_judged():
    guard, sent = run(play([start(200, b"text/event-stream"), body(b"data: litellm.Error: x")]))
    assert b"litellm" not in received(sent).lower() and guard.error_kind == "model_server_error"


@pytest.mark.parametrize(
    ("frame", "ok"),
    [
        (b": keep-alive", True),
        (b": a\n: b", True),
        (b"data: [DONE]", True),
        (b'data: {"object": "chat.completion.chunk", "choices": []}', True),
        (b'data: {"object": "chat.completion.chunk", "error": {}}', False),
        (b'data: {"object": "chat.completion"}', False),
        (b"data: [1, 2]", False),
        (b'data: {"object": "chat.completion.chunk"}\ndata: {"object": "chat.completion.chunk"}', False),
    ],
)
def test_frame_allowed(frame, ok):
    assert frame_allowed(frame) is ok


def test_the_class_pattern_needs_the_engines_own_form():
    assert answers.row_for(None, "a BadRequestError: happened").kind == "model_server_error"
