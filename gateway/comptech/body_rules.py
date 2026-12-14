"""What the body of a model call may contain: an allow-list, field by field, value by value.

The request filter (request_filter.py) runs these rules on every model call
before LiteLLM sees it, then hands LiteLLM a fresh copy of exactly what was
checked. Anything not described here is refused with a plain sentence.

Why values matter, not only field names (found by Fable's reviews):
- a picture link inside ``messages`` makes LiteLLM download it to count tokens;
- ``model`` may name several models at once ("a,b,c"), another provider
  ("openai/x"), or an agent ("a2a/x"), so it must be exactly one of the models this
  application may call: the model rules decide that (model_rules.py), not this file;
- a tool of type ``mcp`` enters LiteLLM's MCP code.

Pictures, audio and files are refused until a caller needs them; adding one is a
change here, with a test.
"""

from collections.abc import Callable, Collection, Mapping
from typing import Final


class BodyError(ValueError):
    """A body the gateway refuses. The message is shown to the caller."""


ROLES: Final = frozenset({"system", "developer", "user", "assistant", "tool"})
MESSAGE_KEYS: Final = frozenset({"role", "content", "name", "tool_calls", "tool_call_id"})
TOOL_CHOICE_WORDS: Final = frozenset({"none", "auto", "required"})
RESPONSE_FORMATS: Final = frozenset({"text", "json_object", "json_schema"})
ENCODING_FORMATS: Final = frozenset({"float", "base64"})
MAX_LIST_ITEMS: Final = 2048  # OpenAI's own limit for embedding inputs
MAX_MESSAGES: Final = 1024
MAX_ANSWER_TOKENS: Final = 1_000_000


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise BodyError(message)


def _only_keys(obj: object, allowed: Collection[str], where: str) -> Mapping[str, object]:
    _require(isinstance(obj, dict), f"{where} must be an object.")
    assert isinstance(obj, dict)
    extra = sorted(set(obj) - set(allowed))
    _require(not extra, f"{where} has fields this gateway does not accept: {', '.join(map(str, extra))}.")
    return obj


def _string_or_strings(value: object, where: str, limit: int = MAX_LIST_ITEMS) -> None:
    ok = isinstance(value, str) or (
        isinstance(value, list) and 0 < len(value) <= limit and all(isinstance(v, str) for v in value)
    )
    _require(ok, f"{where} must be text or a list of at most {limit} texts.")


def _text_content(content: object, where: str, allow_none: bool) -> None:
    """Message content: text, or a list of text parts. No pictures, audio or files."""
    if content is None:
        _require(allow_none, f"{where} must not be empty.")
        return
    if isinstance(content, str):
        return
    _require(isinstance(content, list), f"{where} must be text or a list of text parts.")
    assert isinstance(content, list)
    for part in content:
        _require(
            isinstance(part, dict) and part.get("type") == "text",
            f"{where} may hold only text parts. Pictures, audio and files are not accepted by this gateway.",
        )
        _only_keys(part, {"type", "text"}, f"A part of {where}")
        _require(isinstance(part.get("text"), str), f"A text part of {where} must hold text.")


def _tool_calls(value: object, where: str) -> None:
    _require(isinstance(value, list), f"{where} must be a list.")
    assert isinstance(value, list)
    for call in value:
        call = _only_keys(call, {"id", "type", "function"}, f"A tool call in {where}")
        _require(call.get("type") == "function", "Only tool calls of type 'function' are accepted.")
        function = _only_keys(call.get("function"), {"name", "arguments"}, "A tool call's function")
        _require(isinstance(function.get("name"), str), "A tool call's function needs a name.")
        _require(isinstance(function.get("arguments", ""), str), "A tool call's arguments must be text.")
        _require(isinstance(call.get("id", ""), str), "A tool call's id must be text.")


def _messages(value: object) -> None:
    _require(
        isinstance(value, list) and 0 < len(value) <= MAX_MESSAGES, f"messages must be a list of 1 to {MAX_MESSAGES} messages."
    )
    assert isinstance(value, list)
    for i, message in enumerate(value):
        where = f"messages[{i}]"
        message = _only_keys(message, MESSAGE_KEYS, where)
        role = message.get("role")
        _require(role in ROLES, f"{where}.role must be one of: {', '.join(sorted(ROLES))}.")
        _text_content(message.get("content"), f"{where}.content", allow_none=role == "assistant")
        if "name" in message:
            _require(isinstance(message["name"], str), f"{where}.name must be text.")
        if "tool_calls" in message:
            _require(role == "assistant", f"{where}.tool_calls is only for the assistant.")
            _tool_calls(message["tool_calls"], f"{where}.tool_calls")
        if "tool_call_id" in message:
            _require(role == "tool", f"{where}.tool_call_id is only for tool messages.")
            _require(isinstance(message["tool_call_id"], str), f"{where}.tool_call_id must be text.")


def _tools(value: object) -> None:
    _require(isinstance(value, list), "tools must be a list.")
    assert isinstance(value, list)
    for tool in value:
        tool = _only_keys(tool, {"type", "function"}, "A tool")
        _require(tool.get("type") == "function", "Only tools of type 'function' are accepted.")
        function = _only_keys(tool.get("function"), {"name", "description", "parameters", "strict"}, "A tool's function")
        _require(isinstance(function.get("name"), str), "A tool's function needs a name.")
        _require(isinstance(function.get("description", ""), str), "A tool's description must be text.")
        _require(isinstance(function.get("parameters", {}), dict), "A tool's parameters must be an object.")
        _require(isinstance(function.get("strict", False), bool), "A tool's strict flag must be true or false.")


def _tool_choice(value: object) -> None:
    if isinstance(value, str):
        _require(value in TOOL_CHOICE_WORDS, "tool_choice must be 'none', 'auto', 'required' or a function.")
        return
    choice = _only_keys(value, {"type", "function"}, "tool_choice")
    _require(choice.get("type") == "function", "tool_choice must name a function.")
    function = _only_keys(choice.get("function"), {"name"}, "tool_choice.function")
    _require(isinstance(function.get("name"), str), "tool_choice.function needs a name.")


def _response_format(value: object) -> None:
    fmt = _only_keys(value, {"type", "json_schema"}, "response_format")
    _require(fmt.get("type") in RESPONSE_FORMATS, "response_format.type must be text, json_object or json_schema.")
    if "json_schema" in fmt:
        _require(fmt.get("type") == "json_schema", "response_format.json_schema needs type json_schema.")
        _require(isinstance(fmt["json_schema"], dict), "response_format.json_schema must be an object.")


def _stream_options(value: object) -> None:
    options = _only_keys(value, {"include_usage"}, "stream_options")
    _require(isinstance(options.get("include_usage", False), bool), "stream_options.include_usage must be true or false.")


def _logit_bias(value: object) -> None:
    ok = isinstance(value, dict) and all(isinstance(k, str) and _is_number(v) for k, v in value.items())
    _require(ok, "logit_bias must map token numbers to numbers.")


def _embedding_input(value: object) -> None:
    def tokens(v: object) -> bool:
        return isinstance(v, list) and len(v) > 0 and all(_is_int(t) for t in v)

    ok = (
        isinstance(value, str)
        or tokens(value)
        or (
            isinstance(value, list)
            and 0 < len(value) <= MAX_LIST_ITEMS
            and (all(isinstance(v, str) for v in value) or all(tokens(v) for v in value))
        )
    )
    _require(ok, f"input must be text, a list of at most {MAX_LIST_ITEMS} texts, or token numbers.")


def _kind(check: Callable[[object], bool], message: str) -> Callable[[object], None]:
    def rule(value: object) -> None:
        _require(check(value), message)

    return rule


_SHARED: Final[Mapping[str, Callable[[object], None]]] = {
    "temperature": _kind(_is_number, "temperature must be a number."),
    "top_p": _kind(_is_number, "top_p must be a number."),
    "n": _kind(lambda v: _is_int(v) and 1 <= v <= 16, "n must be a whole number from 1 to 16."),
    "stream": _kind(lambda v: isinstance(v, bool), "stream must be true or false."),
    "stream_options": _stream_options,
    "stop": lambda v: _string_or_strings(v, "stop", limit=4),
    "max_tokens": _kind(lambda v: _is_int(v) and 0 < v <= MAX_ANSWER_TOKENS, "max_tokens must be a whole number from 1 to 1000000."),
    "presence_penalty": _kind(_is_number, "presence_penalty must be a number."),
    "frequency_penalty": _kind(_is_number, "frequency_penalty must be a number."),
    "logit_bias": _logit_bias,
    "user": _kind(lambda v: isinstance(v, str), "user must be text."),
    "seed": _kind(_is_int, "seed must be a whole number."),
}

CHAT_RULES: Final[Mapping[str, Callable[[object], None]]] = {
    **_SHARED,
    "messages": _messages,
    "max_completion_tokens": _kind(
        lambda v: _is_int(v) and 0 < v <= MAX_ANSWER_TOKENS, "max_completion_tokens must be a whole number from 1 to 1000000."
    ),
    "logprobs": _kind(lambda v: isinstance(v, bool), "logprobs must be true or false."),
    "top_logprobs": _kind(lambda v: _is_int(v) and 0 <= v <= 20, "top_logprobs must be a whole number from 0 to 20."),
    "response_format": _response_format,
    "tools": _tools,
    "tool_choice": _tool_choice,
    "parallel_tool_calls": _kind(lambda v: isinstance(v, bool), "parallel_tool_calls must be true or false."),
}

COMPLETION_RULES: Final[Mapping[str, Callable[[object], None]]] = {
    **_SHARED,
    "prompt": lambda v: _string_or_strings(v, "prompt"),
    "suffix": _kind(lambda v: isinstance(v, str), "suffix must be text."),
    "logprobs": _kind(lambda v: _is_int(v) and 0 <= v <= 5, "logprobs must be a whole number from 0 to 5."),
    "echo": _kind(lambda v: isinstance(v, bool), "echo must be true or false."),
    "best_of": _kind(lambda v: _is_int(v) and 1 <= v <= 16, "best_of must be a whole number from 1 to 16."),
}

EMBEDDING_RULES: Final[Mapping[str, Callable[[object], None]]] = {
    "input": _embedding_input,
    "encoding_format": _kind(lambda v: v in ENCODING_FORMATS, "encoding_format must be float or base64."),
    "dimensions": _kind(lambda v: _is_int(v) and v > 0, "dimensions must be a positive whole number."),
    "user": _kind(lambda v: isinstance(v, str), "user must be text."),
}

REQUIRED: Final[Mapping[str, tuple[str, ...]]] = {
    "chat": ("model", "messages"),
    "completion": ("model", "prompt"),
    "embedding": ("model", "input"),
}
RULES: Final[Mapping[str, Mapping[str, Callable[[object], None]]]] = {
    "chat": CHAT_RULES,
    "completion": COMPLETION_RULES,
    "embedding": EMBEDDING_RULES,
}


def check_body(kind: str, body: object) -> None:
    """Raise BodyError unless ``body`` is a call of this kind that this gateway accepts.

    ``model`` must be text here; whether this caller may call that model is the model rules'
    decision (model_rules.py), so this message names no model."""
    rules = RULES[kind]
    data = _only_keys(body, {"model", *rules}, "The request body")
    for name in REQUIRED[kind]:
        _require(name in data, f"The request body needs the field {name}.")
    model = data["model"]
    _require(isinstance(model, str) and model != "", "model must be text naming a model; GET /v1/models lists them.")
    for name, value in data.items():
        if name != "model":
            rules[name](value)

