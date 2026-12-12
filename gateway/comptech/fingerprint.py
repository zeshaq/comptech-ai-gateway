"""Fingerprints of prompts and answers (version 1): keyed hashes that can be matched, not read.

Definition (docs/comptech/plan-step-4.md):

- Key: HMAC-SHA256(platform key, "comptech-fp-v1|" + application + "|" + field), so one
  application's fingerprints cannot be tested against another's.
- Input: "comptech-fp-v1\\0" + field + "\\0" + the canonical JSON of the content (keys sorted,
  separators "," and ":", every non-ASCII character escaped).
- Prompt content: chat: messages, plus tools, tool_choice, response_format when present;
  completions: prompt and suffix; embeddings: input.
- Answer content: the choices LiteLLM assembled: for chat each choice's content, reasoning_content
  and tool_calls; for completions each choice's text (LiteLLM records a streamed completion in chat
  shape, so its message content is used when there is no text). Embeddings have no answer fingerprint.
- Written as "hmac-sha256:<key id>:<hex>".

Offline use, to match a text later:
    python -m gateway.comptech.fingerprint --key-env COMPTECH_GW_RECORD_KEY_PLATFORM_A --key-id k1 \\
        --application report-writer --field prompt --kind chat < body.json
"""

import argparse
import hashlib
import hmac
import json
import os
import sys
from typing import Final

VERSION: Final = "comptech-fp-v1"
PROMPT_FIELDS: Final = {
    "chat": ("messages", "tools", "tool_choice", "response_format"),
    "completion": ("prompt", "suffix"),
    "embedding": ("input",),
}


def canonical(content: object) -> bytes:
    return json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def derive_key(platform_key: bytes, application: str, field: str) -> bytes:
    return hmac.new(platform_key, f"{VERSION}|{application}|{field}".encode(), hashlib.sha256).digest()


def fingerprint(platform_key: bytes, key_id: str, application: str, field: str, content: object) -> str:
    key = derive_key(platform_key, application, field)
    digest = hmac.new(key, VERSION.encode() + b"\0" + field.encode() + b"\0" + canonical(content), hashlib.sha256)
    return f"hmac-sha256:{key_id}:{digest.hexdigest()}"


def prompt_content(kind: str, body: dict) -> dict:
    return {name: body[name] for name in PROMPT_FIELDS[kind] if name in body}


def answer_content(kind: str, response: object) -> list | None:
    """The answer's content from LiteLLM's record of the call (its ``response``), or None."""
    if kind == "embedding" or not isinstance(response, dict):
        return None
    choices = response.get("choices")
    if not isinstance(choices, list):
        return None
    out = []
    for choice in choices:
        if not isinstance(choice, dict):
            continue
        message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        if kind == "completion":
            text = choice.get("text")
            out.append({"text": text if text is not None else message.get("content")})
        else:
            out.append({"content": message.get("content"), "reasoning_content": message.get("reasoning_content"),
                        "tool_calls": message.get("tool_calls")})
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compute a Comptech gateway fingerprint from a JSON body or answer on stdin.")
    parser.add_argument("--key-env", required=True, help="the environment setting holding the platform's fingerprint key")
    parser.add_argument("--key-id", required=True)
    parser.add_argument("--application", required=True)
    parser.add_argument("--field", choices=("prompt", "answer"), required=True)
    parser.add_argument("--kind", choices=tuple(PROMPT_FIELDS), required=True)
    args = parser.parse_args(argv)
    key = os.environ.get(args.key_env, "")
    if len(key) < 32:
        print(f"{args.key_env} must hold the platform's key (at least 32 characters).", file=sys.stderr)
        return 2
    data = json.load(sys.stdin)
    content = prompt_content(args.kind, data) if args.field == "prompt" else answer_content(args.kind, data)
    print(fingerprint(key.encode(), args.key_id, args.application, args.field, content))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
