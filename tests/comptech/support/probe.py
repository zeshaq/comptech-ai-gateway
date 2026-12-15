"""Send HTTP requests from inside the test network and print the answers as JSON.

Reads a JSON list of requests on stdin, so tokens never appear on a command line:
    [{"method": "POST", "url": "...", "body": "...", "token": "...", "headers": {...}}, ...]
Prints a JSON list of {"status", "body", "headers"}. Redirects are not followed.
A request with "websocket": true sends a websocket opening handshake over a raw
socket instead (urllib always sends "Connection: close", which defeats the upgrade).
"""

import base64
import json
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request


def websocket_status(url: str, token: str) -> int:
    parts = urllib.parse.urlsplit(url)
    key = base64.b64encode(b"comptech-gw-test").decode()
    lines = [
        f"GET {parts.path} HTTP/1.1",
        f"Host: {parts.hostname}:{parts.port}",
        "Upgrade: websocket",
        "Connection: Upgrade",
        f"Sec-WebSocket-Key: {key}",
        "Sec-WebSocket-Version: 13",
    ]
    if token:
        lines.append(f"Authorization: Bearer {token}")
    with socket.create_connection((parts.hostname, parts.port), timeout=30) as conn:
        conn.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        first_line = conn.recv(4096).split(b"\r\n", 1)[0].decode()
    return int(first_line.split()[1])


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


opener = urllib.request.build_opener(NoRedirect)
answers = []
def leave_after_first_chunk(url: str, body: str, token: str) -> int:
    """POST a streaming call, read until the first chunk arrives, then hang up. Returns the status."""
    parts = urllib.parse.urlsplit(url)
    data = body.encode()
    lines = [
        f"POST {parts.path} HTTP/1.1", f"Host: {parts.hostname}:{parts.port}", "Content-Type: application/json",
        f"Content-Length: {len(data)}", f"Authorization: Bearer {token}", "Connection: close",
    ]
    with socket.create_connection((parts.hostname, parts.port), timeout=30) as conn:
        conn.sendall(("\r\n".join(lines) + "\r\n\r\n").encode() + data)
        received = b""
        while b"data:" not in received:
            more = conn.recv(4096)
            if not more:
                break
            received += more
    return int(received.split(b"\r\n", 1)[0].split()[1])


def leave_at_once(url: str, body: str, token: str) -> int:
    """POST a call and hang up straight away, before any answer. Returns 0."""
    parts = urllib.parse.urlsplit(url)
    data = body.encode()
    lines = [
        f"POST {parts.path} HTTP/1.1", f"Host: {parts.hostname}:{parts.port}", "Content-Type: application/json",
        f"Content-Length: {len(data)}", f"Authorization: Bearer {token}", "Connection: close",
    ]
    with socket.create_connection((parts.hostname, parts.port), timeout=30) as conn:
        conn.sendall(("\r\n".join(lines) + "\r\n\r\n").encode() + data)
    return 0


for item in json.load(sys.stdin):
    if item.get("leave_at_once"):
        answers.append({"status": leave_at_once(item["url"], item["body"], item.get("token", "")), "body": "", "headers": {}})
        continue
    if item.get("leave_after_first_chunk"):
        status = leave_after_first_chunk(item["url"], item["body"], item.get("token", ""))
        answers.append({"status": status, "body": "", "headers": {}})
        continue
    if item.get("websocket"):
        answers.append({"status": websocket_status(item["url"], item.get("token", "")), "body": "", "headers": {}})
        continue
    body = item.get("body")
    request = urllib.request.Request(item["url"], data=body.encode() if body is not None else None, method=item["method"])
    if body is not None:
        request.add_header("content-type", "application/json")
    if item.get("token"):
        request.add_header("authorization", f"Bearer {item['token']}")
    for name, value in (item.get("headers") or {}).items():
        request.add_header(name, value)
    try:
        with opener.open(request, timeout=60) as response:
            status, text, headers = response.status, response.read().decode(errors="replace"), dict(response.headers)
    except urllib.error.HTTPError as e:
        status, text, headers = e.code, e.read().decode(errors="replace"), dict(e.headers)
    except (urllib.error.URLError, OSError) as e:
        status, text, headers = -1, str(e), {}
    # Whole answers up to 1 MB: a streamed answer in Bangla (three bytes a letter, one chunk a letter) or vLLM's
    # counters are longer than the 4,000 characters once kept here, and a cut answer reads as a broken stream.
    answers.append({"status": status, "body": text[:1_000_000], "headers": {k.lower(): v for k, v in headers.items()}})
print(json.dumps(answers))
