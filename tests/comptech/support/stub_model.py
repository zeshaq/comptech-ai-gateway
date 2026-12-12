"""A stand-in model server for tests: answers like an OpenAI-compatible server."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPLY = "comptech-stub-reply"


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
        elif self.path == "/v1/models":
            self._send(200, {"object": "list", "data": [{"id": "local-model", "object": "model"}]})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", 0))
        request = json.loads(self.rfile.read(length) or b"{}")
        if self.path == "/v1/chat/completions":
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

    def log_message(self, *args) -> None:
        pass


ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
