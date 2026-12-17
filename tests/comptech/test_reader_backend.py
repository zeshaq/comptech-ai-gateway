import asyncio
import ipaddress
import json
import re
import ssl
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Final

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from gateway.comptech.answers import ROWS
from gateway.comptech.reader_backend import ReaderBackend, ReaderFailure, ReaderSuccess, build_backend

MODEL: Final = "reader-" + "f" * 40
KEY: Final = "test-key-" + "k" * 32
REQUEST: Final = json.dumps({"model": MODEL, "messages": [{"role": "user", "content": "fixture"}]}).encode()
CONTENT: Final = '{"page":1,"copy_version":"original-v1","lines":[{"text":"কাগজ"}]}'
_MESSAGE: Final = {"role": "assistant", "content": CONTENT}
_CHOICE: Final = {"index": 0, "message": _MESSAGE, "finish_reason": "stop"}


@dataclass(frozen=True, slots=True)
class Certificate:
    pem: bytes
    sha256: str
    context: ssl.SSLContext
    certificate_path: Path
    key_path: Path


def issue_certificate(
    tmp_path: Path,
    *,
    address: str = "127.0.0.1",
    include_loopback: bool = False,
    ca: bool = False,
    expired: bool = False,
    leaf_key: ec.EllipticCurvePrivateKey | None = None,
    signer: ec.EllipticCurvePrivateKey | None = None,
) -> Certificate:
    now: Final = datetime.now(timezone.utc)
    key: Final = leaf_key or ec.generate_private_key(ec.SECP256R1())
    name: Final = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "reader-stand-in")])
    issuer: Final = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "test-authority")])
    addresses: Final = (address, "127.0.0.1") if include_loopback else (address,)
    cert: Final = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name if signer is None else issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(hours=2))
        .not_valid_after(now + timedelta(hours=-1 if expired else 1))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(ip)) for ip in addresses]),
                       critical=False)
        .sign(signer or key, hashes.SHA256())
    )
    pem: Final = cert.public_bytes(serialization.Encoding.PEM)
    sha256: Final = cert.fingerprint(hashes.SHA256()).hex()
    certificate_path: Final = tmp_path / f"{sha256}.pem"
    certificate_path.write_bytes(pem)
    with NamedTemporaryFile(dir=tmp_path, delete=False) as key_file:
        key_path: Final = Path(key_file.name)
        key_file.write(
            key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        )
    context: Final = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate_path, key_path)
    return Certificate(pem, sha256, context, certificate_path, key_path)


@asynccontextmanager
async def serve(
    certificate: Certificate,
    handler: Callable[[bytes, bytes], bytes],
    *,
    port: int = 0,
    disconnected: asyncio.Event | None = None,
) -> AsyncIterator[str]:
    async def respond(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            headers: Final = await reader.readuntil(b"\r\n\r\n")
            length: Final = re.search(rb"(?im)^content-length: ([0-9]+)\r?$", headers)
            body: Final = await reader.readexactly(int(length[1]) if length else 0)
            writer.write(handler(headers, body))
            await writer.drain()
            if disconnected is not None:
                with suppress(ConnectionError, ssl.SSLError):
                    await reader.read()
                disconnected.set()
        finally:
            writer.close()
            with suppress(ConnectionError, ssl.SSLError):
                await writer.wait_closed()

    async with await asyncio.start_server(respond, "127.0.0.1", port, ssl=certificate.context) as server:
        yield f"127.0.0.1:{server.sockets[0].getsockname()[1]}"


def _reply(body: bytes, status: int = 200, headers: bytes = b"Content-Type: application/json") -> bytes:
    start: Final = f"HTTP/1.1 {status} Result\r\nContent-Length: {len(body)}\r\n".encode()
    return start + headers + b"\r\nConnection: close\r\n\r\n" + body


def json_reply(payload: object, status: int = 200) -> bytes:
    return _reply(json.dumps(payload, ensure_ascii=False).encode(), status)


def _backend(certificate: Certificate, host: str) -> ReaderBackend:
    result: Final = build_backend(
        host=host, model=MODEL, api_key=KEY, certificate=certificate.pem, certificate_sha256=certificate.sha256
    )
    assert result is not None
    return result


def _models(*names: str) -> Mapping[str, object]:
    return {"object": "list", "data": [{"object": "model", "id": name} for name in names]}


def _completion() -> Mapping[str, object]:
    return {
        "model": MODEL,
        "object": "chat.completion",
        "id": "upstream-id",
        "created": 0,
        "choices": [_CHOICE],
        "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
    }


@pytest.fixture()
def certificate(tmp_path: Path) -> Certificate:
    return issue_certificate(tmp_path)


def test_private_calls_use_expected_identity_paths_and_bytes(
    certificate: Certificate, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key_log: Final = tmp_path / "keylog"
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:0")
    monkeypatch.setenv("SSLKEYLOGFILE", str(key_log))

    async def exercise() -> None:
        seen: Final = asyncio.Queue[tuple[bytes, bytes]]()

        def respond(headers: bytes, body: bytes) -> bytes:
            seen.put_nowait((headers, body))
            return json_reply(_models(MODEL) if headers.startswith(b"GET ") else _completion())

        async with serve(certificate, respond) as host:
            backend: Final = _backend(certificate, host)
            assert (backend.host, backend.model) == (host, MODEL)
            assert KEY not in repr(backend)
            assert await backend.ready()
            success: Final = await backend.complete(REQUEST)
            assert isinstance(success, ReaderSuccess)
            assert success == ReaderSuccess(CONTENT, 7, 3)
            assert success.total_tokens == 10
            assert CONTENT not in repr(success)
            for line, expected in ((b"GET /v1/models", b""), (b"POST /v1/chat/completions", REQUEST)):
                headers, saved = seen.get_nowait()
                assert headers.startswith(line + b" HTTP/1.1\r\n")
                assert b"Authorization: Bearer " + KEY.encode() + b"\r\n" in headers
                assert b"Accept-Encoding: identity\r\n" in headers
                assert saved == expected
            assert seen.empty()
            assert not key_log.exists()

    asyncio.run(exercise())


def test_certificate_is_checked_again_after_readiness_even_for_the_same_public_key(tmp_path: Path) -> None:
    signer: Final = ec.generate_private_key(ec.SECP256R1())
    key: Final = ec.generate_private_key(ec.SECP256R1())
    certificate: Final = issue_certificate(tmp_path, signer=signer, leaf_key=key)
    impostor: Final = issue_certificate(tmp_path, signer=signer, leaf_key=key)

    async def exercise() -> None:
        seen: Final = asyncio.Event()

        def unexpected(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            seen.set()
            writer.close()

        async with serve(certificate, lambda _headers, _body: json_reply(_models(MODEL))) as host:
            backend: Final = _backend(certificate, host)
            assert await backend.ready()
        port: Final = int(host.split(":")[1])
        async with await asyncio.start_server(unexpected, "127.0.0.1", port, ssl=impostor.context):
            assert not await backend.ready()
            failure: Final = await backend.complete(REQUEST, lambda: pytest.fail("Dispatch before TLS verification"))
            assert isinstance(failure, ReaderFailure)
            assert ROWS[failure.error_kind].status == 502
            assert not seen.is_set()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "host",
    ("127.0.0.1", "localhost:443", "127.0.0.1:0", "127.0.0.1:65536", "127.0.0.1:443/", "127.0.0.1@other:443"),
)
def test_only_a_literal_private_address_and_port_are_allowed(certificate: Certificate, host: str) -> None:
    assert build_backend(
        host=host, model=MODEL, api_key=KEY, certificate=certificate.pem, certificate_sha256=certificate.sha256
    ) is None


def test_deny_unapproved_private_server_configuration(certificate: Certificate, tmp_path: Path) -> None:
    def build(cert: Certificate, *, ip: str = "127.0.0.1", key: str = KEY) -> ReaderBackend | None:
        return build_backend(
            host=f"{ip}:443", model=MODEL, api_key=key, certificate=cert.pem, certificate_sha256=cert.sha256
        )

    assert build(issue_certificate(tmp_path, ca=True)) is None
    assert build(issue_certificate(tmp_path, expired=True)) is None
    assert build(issue_certificate(tmp_path, address="127.0.0.2")) is None
    assert build(issue_certificate(tmp_path, address="203.0.113.1"), ip="203.0.113.1") is None
    assert build(issue_certificate(tmp_path, address="169.254.169.254"), ip="169.254.169.254") is None
    assert build(certificate, key=KEY + "\r\ninjected: true") is None
    assert build(certificate, key="short") is None
    other: Final = issue_certificate(tmp_path)
    for pem in (b"broken", other.pem, certificate.pem + other.pem, certificate.pem + b"extra"):
        assert build_backend(
            host="127.0.0.1:443", model=MODEL, api_key=KEY, certificate=pem, certificate_sha256=certificate.sha256
        ) is None


@pytest.mark.parametrize("models", (
    _models(), _models("other"), _models(MODEL, "other"), {"error": "internal"},
    {"object": "list", "data": [{"object": "model", "id": MODEL, "model": "other"}]},
    {"object": "list", "data": [{"object": "model", "id": MODEL, "revision": "b" * 40}]},
))
def test_readiness_requires_the_single_approved_name(certificate: Certificate, models: object) -> None:
    async def exercise() -> None:
        async with serve(certificate, lambda _headers, _body: json_reply(models)) as host:
            assert not await _backend(certificate, host).ready()

    asyncio.run(exercise())


def _complete(certificate: Certificate, reply: bytes) -> ReaderSuccess | ReaderFailure:
    async def exercise() -> ReaderSuccess | ReaderFailure:
        async with serve(certificate, lambda _headers, _body: reply) as host:
            return await _backend(certificate, host).complete(REQUEST)

    return asyncio.run(exercise())


@pytest.mark.parametrize(
    "change",
    (
        {"model": "other"},
        {"object": "chat.completion.chunk"},
        {"id": " "},
        {"created": False},
        {"error": {"message": "private"}},
        {"system_fingerprint": {"error": "private"}},
        {"choices": []},
        {"choices": [_CHOICE, _CHOICE]},
        {"choices": [{**_CHOICE, "finish_reason": "length"}]},
        {"choices": [{**_CHOICE, "index": False}]},
        {"choices": [{**_CHOICE, "logprobs": {"error": "private"}}]},
        {"choices": [{**_CHOICE, "stop_reason": {"error": "private"}}]},
        {"usage": None},
        {"usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10, "image_tokens": 11}},
        {"usage": {"prompt_tokens": True, "completion_tokens": 3, "total_tokens": 4}},
        {"usage": {"prompt_tokens": 1.0, "completion_tokens": 3, "total_tokens": 4}},
        {"usage": {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 10}},
        {"usage": {"prompt_tokens": -1, "completion_tokens": 5, "total_tokens": 4}},
        {"usage": {"prompt_tokens": 2**31 - 1, "completion_tokens": 1, "total_tokens": 2**31}},
    ),
)
def test_unverified_success_never_exposes_raw_body(certificate: Certificate, change: Mapping[str, object]) -> None:
    assert _complete(certificate, json_reply({**_completion(), **change})) == ReaderFailure(200, "model_server_error")


@pytest.mark.parametrize(
    "change",
    (
        {"content": None},
        {"content": "  "},
        {"role": "user"},
        {"refusal": "private"},
        {"tool_calls": [{"id": "tool"}]},
        {"function_call": {"name": "tool"}},
        {"error": "private"},
    ),
)
def test_only_a_non_refused_text_choice_is_allowed(certificate: Certificate, change: Mapping[str, object]) -> None:
    reply: Final = {**_completion(), "choices": [{**_CHOICE, "message": {**_MESSAGE, **change}}]}
    assert _complete(certificate, json_reply(reply)) == ReaderFailure(200, "model_server_error")


def test_empty_tool_list_and_zero_counts_reach_the_ledger(certificate: Certificate) -> None:
    message: Final = {**_MESSAGE, "tool_calls": [], "refusal": None, "reasoning": None}
    reply: Final = {
        **_completion(),
        "system_fingerprint": None,
        "choices": [{**_CHOICE, "message": message, "logprobs": None, "stop_reason": None}],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }
    assert _complete(certificate, json_reply(reply)) == ReaderSuccess(CONTENT, 0, 0)


def test_reject_ambiguous_encoding_or_duplicate_reply_fields(certificate: Certificate) -> None:
    valid: Final = json.dumps(_completion()).encode()
    for reply in (
        _reply(valid, headers=b"Content-Type: text/event-stream"),
        _reply(valid, headers=b"Content-Type: application/json\r\nContent-Encoding: gzip"),
        _reply(valid, headers=b"Content-Type: application/json\r\nContent-Type: text/event-stream"),
        _reply(valid, headers=b"Content-Type: application/json\r\nX-Comptech-Model-Revision: other"),
        _reply(valid, headers=b"Content-Type: application/json\r\nTransfer-Encoding: chunked"),
        _reply(valid, headers=b"Content-Type: application/json\xa0;charset=utf-8"),
        _reply(valid + b"{}"),
        _reply(b'{"model": "other", ' + valid[1:]),
        _reply(valid.replace(b'"total_tokens": 10', b'"total_tokens": 8, "total_tokens": 10')),
        _reply(b"\xff"),
        _reply(valid + b" ")[:-1],
    ):
        assert _complete(certificate, reply) == ReaderFailure(200, "model_server_error")


def test_exact_size_limit_for_fixed_and_chunked_json(certificate: Certificate) -> None:
    def chunked(body: bytes) -> bytes:
        headers: Final = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n"
        chunks: Final = (body[:500], body[500:-1], body[-1:])
        return headers + b"".join(f"{len(part):x}\r\n".encode() + part + b"\r\n" for part in chunks) + b"0\r\n\r\n"

    exact: Final = json.dumps(_completion()).encode().ljust(256 * 1024)
    for response in (_reply, chunked):
        assert _complete(certificate, response(exact)) == ReaderSuccess(CONTENT, 7, 3)
        assert _complete(certificate, response(exact + b" ")) == ReaderFailure(200, "model_server_error")


@pytest.mark.parametrize("engine, public", [(400, 400), (401, 502), (429, 502), (503, 502), (504, 504)])
def test_safe_error_table_preserves_engine_status(certificate: Certificate, engine: int, public: int) -> None:
    result: Final = _complete(certificate, json_reply({"error": {"message": "private error"}}, engine))
    assert isinstance(result, ReaderFailure)
    assert result.engine_status == engine
    assert ROWS[result.error_kind].status == public
    assert "private error" not in repr(result)


def test_redirect_does_not_repeat_request(certificate: Certificate) -> None:
    async def exercise() -> None:
        seen: Final = asyncio.Queue[bytes]()

        def redirect(headers: bytes, body: bytes) -> bytes:
            seen.put_nowait(headers)
            return _reply(b"", 307, b"Location: /elsewhere")

        async with serve(certificate, redirect) as host:
            result: Final = await _backend(certificate, host).complete(REQUEST)
            assert result == ReaderFailure(307, "model_server_error")
            assert seen.qsize() == 1

    asyncio.run(exercise())


def test_client_input_cannot_override_destination_identity_or_headers(certificate: Certificate) -> None:
    async def exercise() -> None:
        seen: Final = asyncio.Event()

        def unexpected(headers: bytes, body: bytes) -> bytes:
            seen.set()
            return json_reply(_completion())

        async with serve(certificate, unexpected) as host:
            backend: Final = _backend(certificate, host)
            for body in (
                REQUEST.replace(MODEL.encode(), b"other"),
                b'{"model": "other", ' + REQUEST[1:],
                b'{"api_base": "https://127.0.0.2", ' + REQUEST[1:],
                b'{"extra_headers": {"Authorization": "other"}, ' + REQUEST[1:],
                b'{"stream": true, ' + REQUEST[1:],
                REQUEST.ljust(3_000_001),
            ):
                assert await backend.complete(body) == ReaderFailure(400, "call_not_accepted")
            assert not seen.is_set()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "partial",
    (
        b"Content-Length: 262145\r\n\r\n",
        b"Transfer-Encoding: chunked\r\n\r\n40001\r\n" + b" " * 262145 + b"\r\n",
    ),
    ids=("declared", "chunked"),
)
def test_reject_excess_bytes_before_waiting_for_body_end(certificate: Certificate, partial: bytes) -> None:
    async def exercise() -> None:
        disconnected: Final = asyncio.Event()
        reply: Final = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n" + partial
        async with asyncio.timeout(5), serve(certificate, lambda _h, _b: reply, disconnected=disconnected) as host:
            result: Final = await _backend(certificate, host).complete(REQUEST)
            assert result == ReaderFailure(200, "model_server_error")
            await disconnected.wait()

    asyncio.run(exercise())


def test_external_cancellation_closes_the_active_connection(certificate: Certificate) -> None:
    async def exercise() -> None:
        started: Final = asyncio.Event()
        disconnected: Final = asyncio.Event()

        def blocked(headers: bytes, body: bytes) -> bytes:
            started.set()
            return b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 200\r\n\r\n{"

        async with asyncio.timeout(5), serve(certificate, blocked, disconnected=disconnected) as host:
            task: Final = asyncio.create_task(_backend(certificate, host).complete(REQUEST))
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await disconnected.wait()

    asyncio.run(exercise())
