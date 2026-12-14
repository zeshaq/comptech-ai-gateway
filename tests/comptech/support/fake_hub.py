"""A local stand-in for Hugging Face, for the tests of model-server/make_lock.py and fetch_weights.py.

It serves one model repository at one revision, the way Hugging Face does (checked on 15 December 2026):
- /api/models/<repo>/revision/<rev>: the model's record (its revision, sign-up, licence tag);
- /api/models/<repo>/tree/<rev>?recursive=true: its files, with git's code (SHA-1) for each, and for large
  files their SHA-256 under "lfs";
- /<repo>/resolve/<rev>/<name>: a redirect, carrying X-Repo-Commit: small files to /cache/ on the same
  host (307), large files to another host name (302), here "localhost".
Each answer can be changed by a test, to stand for a fault or an attack.
"""

import hashlib
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPO = "example/tiny-model"
REVISION = "0123456789abcdef0123456789abcdef01234567"


def git_blob_sha1(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


class FakeHub:
    def __init__(self, files: dict[str, bytes], large: set[str], page_licence: str = "apache-2.0") -> None:
        self.files = dict(files)
        self.large = set(large)
        self.page_licence = page_licence
        self.record_sha = REVISION  # the revision the record says it is
        self.commit_header: str | None = REVISION  # X-Repo-Commit on resolve answers; None leaves it out
        self.served: dict[str, bytes] = {}  # what is actually sent, when it differs from the record
        self.large_location: str | None = None  # where large files are redirected; None: localhost on this port
        self.requests: list[str] = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.port = self.server.server_address[1]
        self.source = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)

    def __enter__(self) -> "FakeHub":
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.server.shutdown()
        self.server.server_close()

    def tree(self) -> list[dict]:
        out = []
        for name, data in sorted(self.files.items()):
            item = {"type": "file", "path": name, "size": len(data), "oid": git_blob_sha1(data)}
            if name in self.large:
                pointer = f"version https://git-lfs.github.com/spec/v1\noid sha256:{hashlib.sha256(data).hexdigest()}\nsize {len(data)}\n".encode()
                item["oid"] = git_blob_sha1(pointer)
                item["lfs"] = {"oid": hashlib.sha256(data).hexdigest(), "size": len(data), "pointerSize": len(pointer)}
            out.append(item)
        return out

    def _handler(self):
        hub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def _send(self, status: int, body: bytes = b"", headers: dict | None = None) -> None:
                self.send_response(status)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                hub.requests.append(self.path)
                path = urllib.parse.urlsplit(self.path).path
                if path == f"/api/models/{REPO}/revision/{REVISION}":
                    record = {"sha": hub.record_sha, "gated": False, "private": False, "cardData": {"license": hub.page_licence}}
                    return self._send(200, json.dumps(record).encode(), {"Content-Type": "application/json"})
                if path == f"/api/models/{REPO}/tree/{REVISION}":
                    return self._send(200, json.dumps(hub.tree()).encode(), {"Content-Type": "application/json"})
                prefix = f"/{REPO}/resolve/{REVISION}/"
                if path.startswith(prefix):
                    name = urllib.parse.unquote(path[len(prefix):])
                    if name not in hub.files:
                        return self._send(404)
                    headers = {"X-Repo-Commit": hub.commit_header} if hub.commit_header else {}
                    if name in hub.large:
                        location = hub.large_location or f"http://localhost:{hub.port}/cdn/{urllib.parse.quote(name)}"
                        return self._send(302, b"", {**headers, "Location": location})
                    return self._send(307, b"", {**headers, "Location": f"/cache/{urllib.parse.quote(name)}"})
                for start in ("/cache/", "/cdn/"):
                    if path.startswith(start):
                        name = urllib.parse.unquote(path[len(start):])
                        if name in hub.files:
                            return self._send(200, hub.served.get(name, hub.files[name]))
                return self._send(404)

        return Handler
