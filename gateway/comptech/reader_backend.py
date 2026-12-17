import asyncio
import io
import ipaddress
import re
import ssl
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from typing import Final

import httpcore
import httpx
from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.serialization import Encoding

from gateway.comptech import model_rules
from gateway.comptech.answers import row_for
from gateway.comptech.egress import address_allowed
from gateway.comptech.engine_settings import USER_AGENT
from gateway.comptech.reader_body import MAX_BODY_BYTES, decode_reader_json, reader_json_media

MAX_REPLY_BYTES: Final = 256 * 1024
_REQUEST_KEYS: Final = frozenset({"model", "messages", "response_format", "max_tokens"})


@dataclass(frozen=True, slots=True)
class ReaderSuccess:
    content: str = field(repr=False)
    prompt_tokens: int
    completion_tokens: int

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass(frozen=True, slots=True)
class ReaderFailure:
    engine_status: int | None
    error_kind: str


_INVALID_REPLY: Final = ReaderFailure(200, "model_server_error")


def _content(choices: object) -> str | None:
    match choices:
        case [{"index": index, "finish_reason": "stop", "message": message, **extra}]:
            if type(index) is not int or index != 0 or extra.keys() - {"logprobs", "stop_reason"}:
                return None
            stop_reason: Final = extra.get("stop_reason")
            if extra.get("logprobs") is not None or (stop_reason is not None and type(stop_reason) not in (int, str)):
                return None
        case _:
            return None
    match message:
        case {"role": "assistant", "content": str(text), **other}:
            if not text.strip() or other.get("tool_calls") not in (None, []):
                return None
            if other.keys() - {"tool_calls", "refusal", "function_call", "reasoning", "reasoning_content"}:
                return None
            return text if all(v is None for k, v in other.items() if k != "tool_calls") else None
        case _:
            return None


def _completion(data: Mapping[str, object], model: str) -> ReaderSuccess | ReaderFailure:
    match data:
        case {
            "object": "chat.completion",
            "model": served,
            "id": str(identifier),
            "created": created,
            "choices": choices,
            "usage": {
                "prompt_tokens": int(prompt),
                "completion_tokens": int(output),
                "total_tokens": int(total),
            } as usage,
            **extra,
        }:
            if served != model or not identifier.strip() or type(created) is not int or created < 0:
                return _INVALID_REPLY
        case _:
            return _INVALID_REPLY
    if extra.keys() - {"system_fingerprint", "service_tier"} or len(usage) != 3:
        return _INVALID_REPLY
    if any(value is not None and not isinstance(value, str) for value in extra.values()):
        return _INVALID_REPLY
    if not all(type(count) is int and 0 <= count < 2**31 for count in (prompt, output, total)):
        return _INVALID_REPLY
    content: Final = _content(choices)
    if content is None or prompt + output != total:
        return _INVALID_REPLY
    return ReaderSuccess(content, prompt, output)


def _acceptable_headers(headers: httpx.Headers) -> bool:
    if not reader_json_media(headers.get("content-type"), headers.get("content-encoding")):
        return False
    if any(name.startswith("x-comptech-") for name in headers):
        return False
    length: Final = headers.get("content-length")
    if "transfer-encoding" in headers:
        return length is None and headers["transfer-encoding"].lower() == "chunked"
    return length is None or bool(re.fullmatch("[0-9]{1,10}", length) and int(length) <= MAX_REPLY_BYTES)


async def _read(response: httpx.Response) -> Mapping[str, object] | ReaderFailure:
    if response.status_code != 200:
        return ReaderFailure(response.status_code, row_for(response.status_code, "").kind)
    if not _acceptable_headers(response.headers):
        return _INVALID_REPLY
    buffer: Final = io.BytesIO()
    try:
        async for chunk in response.aiter_raw():
            if buffer.tell() + len(chunk) > MAX_REPLY_BYTES:
                return _INVALID_REPLY
            buffer.write(chunk)
    except (httpx.RemoteProtocolError, httpx.ReadError):
        return _INVALID_REPLY
    data: Final = await asyncio.to_thread(decode_reader_json, buffer.getvalue())
    return data or _INVALID_REPLY


@dataclass(frozen=True, slots=True)
class ReaderBackend:
    host: str
    model: str
    _api_key: str = field(repr=False)
    _tls: ssl.SSLContext = field(repr=False)

    async def ready(self) -> bool:
        match await self._request(None):
            case {"object": "list", "data": [{"object": "model", "id": name} as entry]} as reply:
                return len(reply) == len(entry) == 2 and name == self.model
            case _:
                return False

    async def complete(
        self, body: bytes, can_send: Callable[[], bool] | None = None,
        on_dispatch: Callable[[], None] | None = None,
    ) -> ReaderSuccess | ReaderFailure:
        if len(body) > MAX_BODY_BYTES:
            return ReaderFailure(400, "call_not_accepted")
        request: Final = await asyncio.to_thread(decode_reader_json, body)
        if request is None or request.get("model") != self.model or request.keys() - _REQUEST_KEYS:
            return ReaderFailure(400, "call_not_accepted")
        result: Final = await self._request(body, can_send, on_dispatch)
        return result if isinstance(result, ReaderFailure) else _completion(result, self.model)

    async def _request(
        self, body: bytes | None, can_send: Callable[[], bool] | None = None,
        on_dispatch: Callable[[], None] | None = None,
    ) -> Mapping[str, object] | ReaderFailure:
        handshake: Final = AsyncExitStack()

        async def track_handshake(event: str, info: Mapping[str, object]) -> None:
            if event == "connection.connect_tcp.complete":
                stream: Final = info.get("return_value")
                if isinstance(stream, httpcore.AsyncNetworkStream):
                    handshake.push_async_callback(stream.aclose)
            elif event == "connection.start_tls.complete":
                if can_send is not None and not can_send():
                    await handshake.aclose()
                else:
                    handshake.pop_all()

        async def page() -> AsyncIterator[bytes]:
            if body is None or (can_send is not None and not can_send()):
                return
            if on_dispatch is not None:
                on_dispatch()
            yield body

        method, path = ("GET", "models") if body is None else ("POST", "chat/completions")
        headers: Final = {
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._api_key}",
            "User-Agent": USER_AGENT,
            **({"Content-Length": str(len(body))} if body is not None else {}),
        }
        timeout: Final = 5.0 if body is None else 30.0
        try:
            async with (
                asyncio.timeout(timeout),
                handshake,
                httpx.AsyncClient(verify=self._tls, timeout=timeout, trust_env=False, follow_redirects=False) as client,
                client.stream(
                    method, f"https://{self.host}/v1/{path}", headers=headers, content=None if body is None else page(),
                    extensions={"trace": track_handshake},
                ) as response,
            ):
                return await _read(response)
        except (TimeoutError, httpx.TimeoutException):
            return ReaderFailure(408, "model_server_timeout")
        except (OSError, ValueError, httpx.HTTPError, httpx.InvalidURL):
            return ReaderFailure(502, "model_server_unavailable")


def build_backend(
    *, host: str, model: str, api_key: str, certificate: bytes, certificate_sha256: str
) -> ReaderBackend | None:
    address, _, port = host.partition(":")
    if not address_allowed(address) or not re.fullmatch("[1-9][0-9]{0,4}", port) or int(port) > 65535:
        return None
    if not model_rules.MODEL_NAME.fullmatch(model) or not re.fullmatch("[!-~]{32,}", api_key):
        return None
    try:
        cert: Final = x509.load_pem_x509_certificate(certificate)
        der: Final = cert.public_bytes(Encoding.DER)
        if certificate.strip().replace(b"\r\n", b"\n") != cert.public_bytes(Encoding.PEM).strip():
            return None
        if sha256(der).hexdigest() != certificate_sha256:
            return None
        if cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca:
            return None
        names: Final = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        if ipaddress.IPv4Address(address) not in names.get_values_for_type(x509.IPAddress):
            return None
        if not cert.not_valid_before_utc <= datetime.now(timezone.utc) < cert.not_valid_after_utc:
            return None
        context: Final = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.verify_flags = context.verify_flags | ssl.VERIFY_X509_PARTIAL_CHAIN
        context.load_verify_locations(cadata=der)
    except (
        ValueError, OSError, UnsupportedAlgorithm, x509.ExtensionNotFound, x509.DuplicateExtension,
        x509.UnsupportedGeneralNameType, x509.InvalidVersion,
    ):
        return None
    return ReaderBackend(host, model, api_key, context)
