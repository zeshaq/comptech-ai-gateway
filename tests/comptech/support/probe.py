"""Send HTTP requests from inside the test network and print the answers as JSON.

Reads a JSON list of requests on stdin, so tokens never appear on a command line:
    [{"method": "POST", "url": "...", "body": "...", "token": "...", "headers": {...}}, ...]
Prints a JSON list of {"status", "body", "headers"}. Redirects are not followed.
A request with "websocket": true sends a websocket opening handshake over a raw
socket instead (urllib always sends "Connection: close", which defeats the upgrade).
"""

import base64
import json
import os
import socket
import ssl
import sys
import time
from typing import Final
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


def probe_opener() -> urllib.request.OpenerDirector:
    certificate: Final = os.environ.get("COMPTECH_GW_TEST_GATEWAY_CERT")
    if certificate is None:
        return urllib.request.build_opener(NoRedirect)
    context: Final = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.verify_flags = context.verify_flags | ssl.VERIFY_X509_PARTIAL_CHAIN
    context.load_verify_locations(cafile=certificate)
    return urllib.request.build_opener(
        NoRedirect, urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context),
    )


opener: Final = probe_opener()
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


def leave_after_dispatch(url: str, body: str, token: str) -> int:
    parts: Final = urllib.parse.urlsplit(url)
    data: Final = body.encode()
    lines: Final = [
        f"POST {parts.path} HTTP/1.1", f"Host: {parts.hostname}:{parts.port}", "Content-Type: application/json",
        f"Content-Length: {len(data)}", f"Authorization: Bearer {token}", "Connection: close",
    ]
    with socket.create_connection((parts.hostname, parts.port), timeout=30) as conn:
        conn.sendall(("\r\n".join(lines) + "\r\n\r\n").encode() + data)
        until: Final = time.monotonic() + 30
        while time.monotonic() < until:
            with opener.open("http://127.0.0.1:8000/counts", timeout=2) as counts:
                if json.load(counts).get(parts.path):
                    return 0
            time.sleep(0.05)
    return -1


for item in json.load(sys.stdin):
    if item.get("leave_after_dispatch"):
        left = leave_after_dispatch(item["url"], item["body"], item.get("token", ""))
        answers.append({"status": left, "body": "", "headers": {}})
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
