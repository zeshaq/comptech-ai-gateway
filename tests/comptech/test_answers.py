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


# ----- Fable's review of the build: findings 3a, 5 and 6 -----
def test_a_streamed_completion_chunk_passes():
    """The engine names a streamed completion chunk "text_completion.chunk" (litellm/types/utils.py)."""
    assert frame_allowed(chunk("x", obj="text_completion.chunk").rstrip(b"\n"))
    frames = chunk("a", obj="text_completion.chunk") + b"data: [DONE]\n\n"
    guard, sent = run(play([start(200, b"text/event-stream"), body(frames)]))
    assert received(sent) == frames and guard.error_kind is None


@pytest.mark.parametrize("echoed", [
    "litellm.APIError: the caller wrote: litellm.ContextWindowExceededError: please",
    "Hosted_vllmException - litellm.RateLimitError: echoed from the prompt",
])
def test_the_row_comes_only_from_the_start_of_the_engines_own_message(echoed):
    """Text further on can echo the caller: it must not choose the row (the engine's status does)."""
    assert row_for(500, echoed) is ROWS["model_server_unavailable"]
    assert row_for(500, engine_error(echoed, 500).decode()) is ROWS["model_server_unavailable"]
    guard, sent = run(play([start(500), body(engine_error(echoed, 500))]))
    assert guard.error_kind == "model_server_unavailable" and guard.engine_status == 500


def test_the_row_is_read_from_error_message_and_from_a_stream_frame():
    assert row_for(None, engine_error("litellm.ContextWindowExceededError: too long", 400).decode()).kind == "context_too_long"
    frame = b'data: {"error": {"message": "litellm.RateLimitError: busy"}}'
    guard, sent = run(play([start(200, b"text/event-stream"), body(frame + b"\n\n")]))
    assert guard.error_kind == "model_server_refused"
    raw = b"data: litellm.Timeout: took too long"
    guard, sent = run(play([start(200, b"text/event-stream"), body(raw + b"\n\n")]))
    assert guard.error_kind == "model_server_timeout"


def sized_chunk(size: int) -> bytes:
    """A valid chunk in OpenAI's shape whose frame (without its blank line) is exactly size bytes."""
    empty = b"data: " + json.dumps({"object": "chat.completion.chunk", "choices": [{"delta": {"content": ""}}]}).encode()
    frame = b"data: " + json.dumps({"object": "chat.completion.chunk",
                                     "choices": [{"delta": {"content": "x" * (size - len(empty))}}]}).encode()
    assert len(frame) == size and frame_allowed(frame)
    return frame


def test_a_valid_chunk_just_over_the_limit_ends_the_stream():
    """The cap, not the allow-list, must stop it: the frame is a valid chunk."""
    big = sized_chunk(answers.MAX_FRAME + 1)
    guard, sent = run(play([start(200, b"text/event-stream"), body(big + b"\n\n" + chunk("after"))]))
    assert received(sent) == answers.error_frame(ROWS["model_server_error"]) and guard.error_kind == "model_server_error"


def test_a_valid_chunk_of_exactly_the_limit_passes():
    exact = sized_chunk(answers.MAX_FRAME) + b"\n\n"
    guard, sent = run(play([start(200, b"text/event-stream"), body(exact + chunk("after"))]))
    assert received(sent) == exact + chunk("after") and guard.error_kind is None


@pytest.mark.parametrize("split", [b"\n", b"\r\n\r", b"\r"])
def test_a_frame_of_exactly_the_limit_passes_when_its_blank_line_arrives_split(split):
    exact = sized_chunk(answers.MAX_FRAME)
    end = b"\r\n\r\n" if split.startswith(b"\r") else b"\n\n"
    rest = end[len(split):]
    guard, sent = run(play([start(200, b"text/event-stream"), body(exact + split, more=True), body(rest + chunk("after"))]))
    assert guard.error_kind is None
    assert received(sent) == exact + b"\n\n" + chunk("after")


def test_a_run_with_no_frame_end_closes_at_the_piece_that_crosses_the_limit():
    """Valid-looking data with no frame end: nothing is passed or held past the limit, and the answer closes at
    the piece that crosses it, not later."""
    piece = 256 * 1024
    head = sized_chunk(answers.MAX_FRAME + 2 * piece)  # never ends: no blank line is ever sent
    pieces = [head[i:i + piece] for i in range(0, len(head), piece)]
    sent: list[dict] = []

    async def send(message):
        sent.append(message)

    async def go():
        guard = AnswerGuard(send)
        await guard(start(200, b"text/event-stream"))
        for number, data in enumerate(pieces, 1):
            await guard(body(data, more=True))
            if sum(len(p) for p in pieces[:number]) <= answers.MAX_FRAME:
                assert sent[-1]["more_body"] is True and sent[-1]["body"] == b"", number
            else:
                assert sent[-1]["more_body"] is False, number  # closed by this piece
                assert sent[-1]["body"] == answers.error_frame(ROWS["model_server_error"])
                return guard, number
        raise AssertionError("the run was never cut")

    guard, number = run(go())
    assert number == answers.MAX_FRAME // piece + 1 and guard._buffer == b"" and guard.error_kind == "model_server_error"


def test_the_last_frame_may_end_in_a_single_newline():
    frames = chunk("a") + b"data: [DONE]\n"
    guard, sent = run(play([start(200, b"text/event-stream"), body(frames)]))
    assert guard.error_kind is None and received(sent) == chunk("a") + b"data: [DONE]\n\n"


def test_deeply_nested_text_is_an_error_row_not_a_crash():
    nested = "[" * 100_000 + "]" * 100_000
    assert row_for(500, nested) is ROWS["model_server_unavailable"]
    assert frame_allowed(b"data: " + nested.encode()) is False
    guard, sent = run(play([start(200, b"text/event-stream"), body(b"data: " + nested.encode() + b"\n\n")]))
    assert guard.error_kind == "model_server_error"
    shallow = "[" * 20_000 + "]" * 20_000  # under MAX_ERROR_BODY, still too deep for the parser
    guard, sent = run(play([start(500), body(b'{"error": ' + shallow.encode() + b"}")]))
    assert guard.error_kind == "model_server_unavailable" and guard.answer_status == 502


def test_an_error_body_past_its_limit_is_not_held_and_gets_the_general_row():
    message = "litellm.ContextWindowExceededError: " + "x" * answers.MAX_ERROR_BODY
    whole = engine_error(message, 400)
    pieces = [whole[i:i + 4096] for i in range(0, len(whole), 4096)]
    guard, sent = run(play([start(400), *[body(p, more=True) for p in pieces], body(b"")]))
    assert guard.error_kind == "model_server_error" and guard.answer_status == 502
    assert guard._held == [] and guard._held_bytes <= answers.MAX_ERROR_BODY
    assert json.loads(received(sent))["error"]["code"] == "model_server_error"
    # Just under the limit, the class at the start still chooses.
    small = engine_error("litellm.ContextWindowExceededError: too long", 400)
    guard, sent = run(play([start(400), body(small)]))
    assert guard.error_kind == "context_too_long"


def test_many_frames_are_read_once():
    """Thousands of frames in one piece, and one frame in thousands of small pieces: each byte is searched a
    bounded number of times. Counted, not timed: the search is wrapped to count the bytes it looks at."""
    looked = []
    real = answers._FRAME_END

    class Counting:
        def search(self, data, pos=0):
            match = real.search(data, pos)
            looked.append((match.end() if match else len(data)) - pos)
            return match

    frames = b"".join(chunk(str(i)) for i in range(5000))
    answers._FRAME_END = Counting()
    try:
        guard, sent = run(play([start(200, b"text/event-stream"), body(frames)]))
        assert received(sent) == frames
        assert sum(looked) <= 2 * len(frames)
        looked.clear()
        one = chunk("z" * 20000)
        pieces = [body(one[i:i + 7], more=True) for i in range(0, len(one), 7)]
        guard, sent = run(play([start(200, b"text/event-stream"), *pieces, body(b"")]))
        assert received(sent) == one
        assert sum(looked) <= 2 * len(one)
    finally:
        answers._FRAME_END = real
