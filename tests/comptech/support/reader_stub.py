import json
import os
import re
import socket
import ssl
import sys
from contextlib import suppress
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Final


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object] | None:
    values: Final = dict(pairs)
    return values if len(values) == len(pairs) else None


def crop_digest(canonical: str, version: str) -> str:
    prefix, _, index = version.rsplit("-", 2)
    normalized: Final = canonical.replace(version, f"{prefix}-COPY-{index}")
    return sha256(normalized.encode()).hexdigest()


def _approved(data: bytes) -> tuple[str, bool] | None:
    message: Final = json.loads(data, object_pairs_hook=_unique)
    if CONTRACT["crops"] is None:
        return (CONTRACT["content"], False) if message == EXPECTED else None
    canonical: Final = json.dumps(message, sort_keys=True)
    versions: Final = re.findall(r"copy_version=(contrast-v1(?:-cw\d+)?-line-v1-[a-f0-9]{32}-\d+)", canonical)
    if len(versions) != 1:
        return None
    version, = versions
    reply: Final = CONTRACT["crops"].get(crop_digest(canonical, version))
    if not reply:
        return None
    return json.dumps({**reply, "copy_version": version}, ensure_ascii=False), version.endswith("-3")


def _client_hello(connection: ssl.SSLSocket | ssl.SSLObject, name: str | None, context: ssl.SSLContext) -> None:
    print("client hello", flush=True)


def _replacement(context: ssl.SSLContext, endpoint: tuple[str, int]) -> None:
    context.num_tickets = 0
    context.set_servername_callback(_client_hello)
    with socket.create_server(endpoint) as listener:
        print("listening", flush=True)
        peer, _ = listener.accept()
        with peer:
            peer.settimeout(10)
            try:
                channel: Final = context.wrap_socket(peer, server_side=True)
            except (ssl.SSLError, ConnectionResetError):
                print("TLS rejected", flush=True)
                return
            with channel:
                print("TLS accepted", flush=True)
                with suppress(ConnectionResetError):
                    if channel.recv(1):
                        print("application data received", flush=True)


class ReaderStub(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        print("unexpected", flush=True)

    def reply(self, event: str, result: object, *, fourth: bool = False) -> None:
        allowed: Final = {
            "host", "accept", "accept-encoding", "content-type", "content-length", "connection", "user-agent",
            "authorization",
        }
        if self.headers.get_all("Authorization") != [AUTH] or any(k.lower() not in allowed for k in self.headers):
            self.send_error(403)
            return
        pause: Final = Path("/tmp/hold-fourth")
        if fourth and pause.exists():
            pause.unlink()
            print("paused", flush=True)
            self.connection.settimeout(6)
            with suppress(ConnectionResetError):
                if self.rfile.read(1):
                    self.send_error(400)
                    return
            print("disconnected", flush=True)
            return
        print(event, flush=True)
        body: Final = json.dumps(result).encode()
        self.send_response_only(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path != "/v1/models":
            self.send_error(404)
            return
        self.reply("ready", {"object": "list", "data": [{"object": "model", "id": MODEL}]})

    def do_POST(self) -> None:
        data: Final = self.rfile.read(int(self.headers["Content-Length"]))
        approved: Final = _approved(data)
        if self.path != "/v1/chat/completions" or approved is None:
            self.send_error(400)
            return
        content, fourth = approved
        message: Final = {"role": "assistant", "content": content}
        self.reply("approved", {
            "object": "chat.completion", "id": "stub-id", "created": 1, "model": MODEL,
            "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
            "usage": CONTRACT["usage"],
        }, fourth=fourth)


if __name__ == "__main__":
    _, role, address, port, cert_file, key_file = sys.argv
    tls: Final = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert_file, key_file)
    if role == "replacement":
        _replacement(tls, (address, int(port)))
    else:
        CONTRACT: Final = json.loads(Path("contract.json").read_text())
        EXPECTED: Final = CONTRACT["expected"]
        MODEL: Final = EXPECTED["model"]
        AUTH: Final = "Bearer " + os.environ["COMPTECH_GW_MODEL_API_KEY"]
        with HTTPServer((address, int(port)), ReaderStub) as server:
            server.socket = tls.wrap_socket(server.socket, server_side=True)
            print("listening", flush=True)
            server.serve_forever()
