import json
import os
import socket
import ssl
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Final


def _client_hello(connection: ssl.SSLSocket | ssl.SSLObject, name: str | None, context: ssl.SSLContext) -> None:
    print("client hello", flush=True)


def _replacement(context: ssl.SSLContext, endpoint: tuple[str, int]) -> None:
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
                if channel.recv(1):
                    print("application data received", flush=True)


class ReaderStub(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        print("unexpected", flush=True)

    def reply(self, event: str, result: object) -> None:
        if self.headers.get_all("Authorization") != [AUTH] or any(k.lower().startswith("x-") for k in self.headers):
            self.send_error(403)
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
        if self.path != "/v1/chat/completions" or json.loads(data) != EXPECTED:
            self.send_error(400)
            return
        message: Final = {"role": "assistant", "content": CONTRACT["content"]}
        self.reply("approved", {
            "object": "chat.completion", "id": "stub-id", "created": 1, "model": MODEL,
            "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
            "usage": CONTRACT["usage"],
        })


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
