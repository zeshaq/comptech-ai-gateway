"""A stand-in model server for tests: answers like an OpenAI-compatible server."""

import json
import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPLY = "comptech-stub-reply"
USAGE_WORD = "usage:"  # a message holding "usage:1000" makes the stub report 1000 total tokens


def reported_usage(request: dict) -> dict:
    import re
    found = re.search(r"usage:(\d+)", json.dumps(request.get("messages") or request.get("prompt") or request.get("input")))
    total = int(found.group(1)) if found else 5
    return {"prompt_tokens": total - 2 if total >= 2 else 0, "completion_tokens": min(2, total), "total_tokens": total}
# Redirect to a public address, or to another path on this private server (which would
# answer, so a followed redirect would show in the reply).
REDIRECTS = {
    "comptech-redirect-public": "http://203.0.113.9:8080/v1/chat/completions",
    "comptech-redirect-private": "http://stub:8000/v1/followed",
}
FOLLOWED = "comptech-redirect-was-followed"
# How many requests each path received, so tests can see what reached the model server.
COUNTS: Counter = Counter()
COUNTS_LOCK = threading.Lock()
SEEN_AUTHORIZATION: list = []  # every Authorization header received on model calls
JWKS_STATE = {"hang": False}  # the key set at /jwks is read from /signin/a.json
RECORDS: list = []  # the stub's HTTP record keeper: every entry it accepted, duplicates included
RECORD_POSTS: dict = {}  # how many times each idempotency key was posted
RECORDS_STATE = {"flaky": False}  # "records-flaky": the first POST of each entry answers 500
CHAT_STATE = {"fail": False, "slow": False, "echo_fail": False}  # "fail-chat": model calls answer 500; "slow-chat": they wait 6 s
# Other ways to fail (plan-no-litellm-name.md, point 1), set with /control/mode-<name>, cleared by /control/serve-chat:
# answer-400/401/404/429 (that status, with text naming the engine and an address), broken (200, not JSON),
# drop (close the connection with no answer), stream-break (a stream that stops after one chunk),
# stream-error (a stream with an error frame after one chunk), and answer-too-long (vLLM's own answer to a prompt
# too long for the model, word for word as vLLM 0.35.0 gave it on this server, 15 December 2026).
MODES = ("answer-400", "answer-401", "answer-404", "answer-429", "broken", "drop", "stream-break", "stream-error",
         "answer-too-long")
TOO_LONG = ("This model's maximum context length is 32768 tokens. However, your prompt contains at least 32769 input "
            "tokens, which exceeds this limit even without any output tokens. Please reduce the length of the input "
            "prompt. (parameter=input_tokens, value=32769)")
MODE = {"name": None}
# Every model call the stub received: its path, headers and body, so tests can see what the model server saw.
SEEN_REQUESTS: list = []


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send(200, {"ok": True})
        elif self.path == "/counts":
            with COUNTS_LOCK:
                self._send(200, dict(COUNTS))
        elif self.path == "/records-api":
            with COUNTS_LOCK:
                self._send(200, list(RECORDS))
        elif self.path == "/records-posts":
            with COUNTS_LOCK:
                self._send(200, dict(RECORD_POSTS))
        elif self.path == "/seen":
            with COUNTS_LOCK:
                self._send(200, list(SEEN_AUTHORIZATION))
        elif self.path == "/seen-requests":
            with COUNTS_LOCK:
                self._send(200, list(SEEN_REQUESTS))
        elif self.path == "/jwks":
            with COUNTS_LOCK:
                COUNTS["/jwks"] += 1
            if JWKS_STATE["hang"]:
                import time
                time.sleep(30)  # an issuer that does not answer
            with open("/signin/a.json", "rb") as f:
                self._send(200, json.loads(f.read()))
        elif self.path == "/v1/models":
            self._send(200, {"object": "list", "data": [{"id": "local-model", "object": "model"}]})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", 0))
        raw = self.rfile.read(length)
        request = json.loads(raw or b"{}")
        if self.path.startswith("/v1/"):
            with COUNTS_LOCK:
                SEEN_REQUESTS.append({"path": self.path, "headers": dict(self.headers.items()),
                                      "body": raw.decode("utf-8", "replace")})
        if self.path == "/records-api":
            if not (self.headers.get("authorization") or "").startswith("Bearer record-token-"):
                self._send(401, {"error": "no token"})
                return
            key = self.headers.get("idempotency-key")
            with COUNTS_LOCK:
                RECORD_POSTS[key] = RECORD_POSTS.get(key, 0) + 1
                first = RECORD_POSTS[key] == 1
            if RECORDS_STATE["flaky"] and first:
                self._send(500, {"error": "the stub keeper fails each entry once"})
                return
            with COUNTS_LOCK:
                RECORDS.append(request)
            self._send(201, {"ok": True})
            return
        with COUNTS_LOCK:
            COUNTS[self.path] += 1
            COUNTS["model:" + str(request.get("model"))] += 1  # which model a call asked for (step 5)
            if self.path.startswith("/v1/"):
                SEEN_AUTHORIZATION.append(self.headers.get("authorization", ""))
        if self.path.startswith("/control/"):
            if self.path in ("/control/hang-jwks", "/control/serve-jwks"):
                JWKS_STATE["hang"] = self.path == "/control/hang-jwks"
            if self.path.startswith("/control/mode-") and self.path.removeprefix("/control/mode-") in MODES:
                MODE["name"] = self.path.removeprefix("/control/mode-")
            if self.path in ("/control/fail-chat", "/control/slow-chat", "/control/echo-fail-chat", "/control/serve-chat"):
                MODE["name"] = None
                CHAT_STATE["fail"] = self.path == "/control/fail-chat"
                CHAT_STATE["slow"] = self.path == "/control/slow-chat"
                CHAT_STATE["echo_fail"] = self.path == "/control/echo-fail-chat"
            if self.path in ("/control/records-flaky", "/control/records-steady"):
                RECORDS_STATE["flaky"] = self.path == "/control/records-flaky"
            self._send(200, {"ok": True})
            return
        mode = MODE["name"] if self.path.startswith("/v1/") else None
        if mode == "answer-too-long":
            self._send(400, {"error": {"message": TOO_LONG, "type": "BadRequestError", "param": "input_tokens", "code": 400}})
            return
        if mode and mode.startswith("answer-"):
            status = int(mode.removeprefix("answer-"))
            self._send(status, {"error": {"message": f"litellm-like text from http://stub:8000 ({status})", "code": status}})
            return
        if mode == "broken":
            data = b"this is not json from http://stub:8000"
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if mode == "drop":
            self.close_connection = True
            self.connection.shutdown(2)
            return
        if mode in ("stream-break", "stream-error") and request.get("stream"):
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            chunk = {"id": "stub-1", "object": "chat.completion.chunk", "created": 0, "model": request.get("model"),
                     "choices": [{"index": 0, "delta": {"role": "assistant", "content": REPLY}, "finish_reason": None}]}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            if mode == "stream-error":
                self.wfile.write(b'data: {"error": {"message": "the model server broke at http://stub:8000"}}\n\n')
            self.wfile.flush()
            self.close_connection = True
            if mode == "stream-break":
                self.connection.shutdown(2)
            return
        if CHAT_STATE["echo_fail"] and self.path.startswith("/v1/"):
            # A model server whose error echoes the request, as validation errors do.
            self._send(500, {"error": {"message": "bad request: " + json.dumps(request), "upstream": "http://stub:8000"}})
            return
        if CHAT_STATE["fail"] and self.path.startswith("/v1/"):
            self._send(500, {"error": {"message": "the stub was told to fail"}})
            return
        if CHAT_STATE["slow"] and self.path.startswith("/v1/"):
            import time
            time.sleep(6)  # longer than the test's model timeout
        target = next((t for word, t in REDIRECTS.items() if word in json.dumps(request.get("messages"))), None)
        if self.path == "/v1/followed":
            self._send(200, {"id": "x", "object": "chat.completion", "created": 0, "model": "local-model",
                             "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": FOLLOWED}}]})
        elif self.path == "/v1/chat/completions" and target:
            # A model server (or something in front of it) that redirects elsewhere. A 307 would re-send the prompt.
            self.send_response(307)
            self.send_header("location", target)
            self.send_header("content-length", "0")
            self.end_headers()
        elif self.path == "/v1/chat/completions" and request.get("stream"):
            self._stream(request)
        elif self.path == "/v1/chat/completions":
            self._send(
                200,
                {
                    "id": "stub-1",
                    "object": "chat.completion",
                    "created": 0,
                    "model": request.get("model", "local-model"),
                    "choices": [
                        {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": REPLY}}
                    ],
                    "usage": reported_usage(request),
                },
            )
        elif self.path == "/v1/completions" and request.get("stream"):
            self._stream_completion(request)
        elif self.path == "/v1/completions":
            self._send(200, {"id": "stub-c", "object": "text_completion", "created": 0, "model": request.get("model"),
                             "choices": [{"index": 0, "text": REPLY, "finish_reason": "stop", "logprobs": None}],
                             "usage": reported_usage(request)})
        elif self.path == "/v1/embeddings":
            inputs = request.get("input")
            count = len(inputs) if isinstance(inputs, list) and inputs and not isinstance(inputs[0], int) else 1
            self._send(200, {"object": "list", "model": request.get("model"),
                             "data": [{"object": "embedding", "index": i, "embedding": [0.1, 0.2, 0.3]} for i in range(count)],
                             "usage": {"prompt_tokens": reported_usage(request)["total_tokens"], "total_tokens": reported_usage(request)["total_tokens"]}})
        else:
            self._send(404, {"error": "not found"})

    def _stream(self, request: dict) -> None:
        """Stream the reply with no usage numbers, as many OpenAI-style servers do by default.
        LiteLLM then counts tokens itself, which is when it would fetch a picture link."""
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        model = request.get("model", "local-model")
        for delta, finish in (({"role": "assistant", "content": REPLY}, None), ({}, "stop")):
            chunk = {"id": "stub-1", "object": "chat.completion.chunk", "created": 0, "model": model,
                     "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()
        self.close_connection = True

    def _stream_completion(self, request: dict) -> None:
        """A slow completions stream with no usage numbers, so a caller can leave half-way."""
        import time
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        try:
            for i in range(20):
                chunk = {"id": "stub-c", "object": "text_completion", "created": 0, "model": request.get("model"),
                         "choices": [{"index": 0, "text": f"{request.get('prompt')}-part{i} ", "finish_reason": None,
                                      "logprobs": None}]}
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                self.wfile.flush()
                time.sleep(0.2)
            self.wfile.write(b"data: [DONE]\n\n")
        except OSError:
            pass  # the gateway stopped reading
        self.close_connection = True

    def log_message(self, *args) -> None:
        pass


ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
