"""A stand-in model server for tests: answers like an OpenAI-compatible server."""

import json
import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPLY = "comptech-stub-reply"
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
        elif self.path == "/seen":
            with COUNTS_LOCK:
                self._send(200, list(SEEN_AUTHORIZATION))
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
        request = json.loads(self.rfile.read(length) or b"{}")
        with COUNTS_LOCK:
            COUNTS[self.path] += 1
            if self.path.startswith("/v1/"):
                SEEN_AUTHORIZATION.append(self.headers.get("authorization", ""))
        if self.path.startswith("/control/"):
            JWKS_STATE["hang"] = self.path == "/control/hang-jwks"
            self._send(200, {"ok": True})
            return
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
                    "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
                },
            )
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

    def log_message(self, *args) -> None:
        pass


ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
