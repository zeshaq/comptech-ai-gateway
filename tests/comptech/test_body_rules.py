"""Unit tests for gateway/comptech/body_rules.py (plan point 3): values, not only field names."""

import pytest

from gateway.comptech.body_rules import BodyError, check_body

CHAT = {"model": "local-model", "messages": [{"role": "user", "content": "hi"}]}


def ok(kind: str, body: dict) -> None:
    check_body(kind, body)


def refused(kind: str, body: object) -> str:
    with pytest.raises(BodyError) as e:
        check_body(kind, body)
    return str(e.value)


def test_plain_chat_accepted():
    ok("chat", CHAT)


def test_full_chat_accepted():
    ok(
        "chat",
        {
            **CHAT,
            "messages": [
                {"role": "system", "content": "be brief"},
                {"role": "user", "content": [{"type": "text", "text": "hi"}]},
                {"role": "assistant", "content": None, "tool_calls": [{"id": "1", "type": "function", "function": {"name": "f", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "1", "content": "42"},
            ],
            "temperature": 0.2, "top_p": 1, "n": 1, "stream": True, "stream_options": {"include_usage": True},
            "stop": ["\n"], "max_completion_tokens": 10, "presence_penalty": 0,
            "frequency_penalty": 0.5, "logit_bias": {"50256": -100}, "logprobs": True, "top_logprobs": 2,
            "user": "app-1", "response_format": {"type": "json_schema", "json_schema": {"name": "x", "schema": {}}},
            "seed": 7, "tools": [{"type": "function", "function": {"name": "f", "parameters": {"type": "object"}}}],
            "tool_choice": {"type": "function", "function": {"name": "f"}}, "parallel_tool_calls": False,
        },
    )


@pytest.mark.parametrize("model", ["", None, ["local-model"], 5, {"name": "local-model"}])
def test_model_must_be_text(model):
    assert "model must be text" in refused("chat", {**CHAT, "model": model})


@pytest.mark.parametrize("model", ["openai/gpt-4o", "hosted_vllm/local-model", "LOCAL-MODEL"])
def test_which_model_is_left_to_the_model_rules(model):
    # Whether this caller may call the model is model_rules.py's decision, so any text passes here
    # and the message for a missing model never lists the gateway's models.
    ok("chat", {**CHAT, "model": model})
    assert "local-model" not in refused("chat", {**CHAT, "model": None})


@pytest.mark.parametrize(
    "part",
    [
        {"type": "image_url", "image_url": {"url": "http://93.184.216.35/b.png"}},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
        {"type": "input_audio", "input_audio": {"data": "x", "format": "wav"}},
        {"type": "file", "file": {"file_id": "x"}},
        {"type": "text", "text": "hi", "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": 5},
    ],
)
def test_only_text_parts_in_messages(part):
    body = {**CHAT, "messages": [{"role": "user", "content": [part]}]}
    message = refused("chat", body)
    if part["type"] != "text":
        assert "only text parts" in message


@pytest.mark.parametrize(
    "message",
    [
        {"role": "user", "content": "hi", "api_base": "x"},
        {"role": "boss", "content": "hi"},
        {"role": "user", "content": None},
        {"role": "user", "content": "hi", "tool_calls": []},
        {"role": "user", "content": "hi", "tool_call_id": "1"},
        "hi",
    ],
)
def test_bad_messages_refused(message):
    refused("chat", {**CHAT, "messages": [message]})


@pytest.mark.parametrize("messages", [[], "hi", None])
def test_messages_must_be_a_list(messages):
    refused("chat", {**CHAT, "messages": messages})


@pytest.mark.parametrize(
    "tools",
    [
        [{"type": "mcp", "server_url": "litellm_proxy"}],
        [{"type": "function", "function": {"name": "f"}, "server_url": "x"}],
        [{"type": "function", "function": {"name": "f", "url": "http://x"}}],
        [{"type": "web_search"}],
        "f",
    ],
)
def test_only_function_tools(tools):
    refused("chat", {**CHAT, "tools": tools})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("n", 100), ("n", True), ("temperature", "hot"), ("stream", "yes"), ("stop", 5),
        ("stream_options", {"include_usage": True, "x": 1}), ("response_format", {"type": "xml"}),
        ("tool_choice", "always"), ("logit_bias", {"1": "x"}), ("max_tokens", 0), ("user", 5),
    ],
)
def test_bad_values_refused(field, value):
    refused("chat", {**CHAT, field: value})


def test_missing_required_fields_refused():
    assert "needs the field messages" in refused("chat", {"model": "local-model"})
    assert "needs the field" in refused("embedding", {"input": "x"})


def test_embeddings_and_completions():
    ok("embedding", {"model": "local-model", "input": ["a", "b"], "encoding_format": "float", "dimensions": 8})
    ok("embedding", {"model": "local-model", "input": [[1, 2], [3]]})
    ok("completion", {"model": "local-model", "prompt": "x", "max_tokens": 3, "echo": False})
    refused("embedding", {"model": "local-model", "input": []})
    refused("embedding", {"model": "local-model", "input": [{"type": "image"}]})
    refused("completion", {"model": "local-model", "prompt": "x", "messages": []})


def test_body_must_be_an_object():
    refused("chat", ["x"])


def test_list_limits():
    refused("embedding", {"model": "local-model", "input": ["x"] * 2049})
    ok("embedding", {"model": "local-model", "input": ["x"] * 2048})
    refused("completion", {"model": "local-model", "prompt": ["x"] * 2049})
    refused("chat", {**CHAT, "messages": [{"role": "user", "content": "x"}] * 1025})
    refused("chat", {**CHAT, "stop": ["a", "b", "c", "d", "e"]})


@pytest.mark.parametrize("field", ["max_tokens", "max_completion_tokens"])
def test_answer_limits_have_a_top(field):
    ok("chat", {**CHAT, field: 1_000_000})
    refused("chat", {**CHAT, field: 1_000_001})
    refused("chat", {**CHAT, field: int("1" + "0" * 4299)})


def test_both_answer_limits_together_accepted():
    ok("chat", {**CHAT, "max_tokens": 100000, "max_completion_tokens": 1})  # the larger is reserved (limits.py)
