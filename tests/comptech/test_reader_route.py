import asyncio
import base64
import json
import secrets
import ssl
import time
import zlib
from collections import deque
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Final, NamedTuple

import httpx
import pytest
from starlette.responses import Response
from starlette.types import Message, Receive, Scope, Send

from gateway.comptech import limits, records, signin
from gateway.comptech.answers import ROWS, error_body
from gateway.comptech.model_rules import ModelRules
from gateway.comptech.reader_backend import MAX_REPLY_BYTES, ReaderFailure, ReaderSuccess, build_backend
from gateway.comptech.reader_route import Admission, Denied, ReaderRoute
from gateway.comptech.request_filter import RequestFilter
from tests.comptech.test_reader_backend import issue_certificate, json_reply, serve
from tests.comptech.test_reader_body import payload, png, wire
from tests.comptech.test_reader_policy import APP, CALLER, MODEL, PROFILE, REVISION, reader_issuer, reader_rules
from tests.comptech.test_records import Clock, MemoryKeeper
from tests.comptech.tokens import ec_key, jwks, make_token, public_jwk

PATH: Final = "/v1/chat/completions"
CALL_HEADER: Final = "X-Comptech-Call-ID"
REV_HEADER: Final = "X-Comptech-Model-Revision"
DEADLINE: Final = "X-Comptech-Deadline-Ms"
EXAMPLE: Final = json.loads((Path(__file__).parent / "fixtures" / "reader-page.json").read_text())
TEXT: Final = json.dumps(EXAMPLE["evidence"], ensure_ascii=False)
PRINTED: Final = EXAMPLE["request"]
PAGE: Final = json.dumps(PRINTED).encode()
IMAGE: Final = base64.b64decode(PRINTED["messages"][0]["content"][1]["image_url"]["url"].split(",")[1])
ANSWER_MARKER: Final = EXAMPLE["evidence"]["lines"][0]["text"]
HASH: Final = sha256(IMAGE).hexdigest()
SOUTH: Final = {"installation": "south", "product": "archive", "feature": "other-feature"}
FIXTURES: Final = {"original-v1": [HASH]}


class Account(NamedTuple):
    label: str
    application: str
    profile: Mapping[str, object]


async def no_engine(scope: Scope, receive: Receive, send: Send) -> None:
    pytest.fail("The synthetic Reader request must never enter the text engine")


def response(changes: Mapping[str, object] | None = None) -> bytes:
    return json_reply({
        "model": MODEL, "object": "chat.completion", "id": "server-id", "created": 1,
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": TEXT}}],
        "usage": {"prompt_tokens": 8, "completion_tokens": 4, "total_tokens": 12},
        **(changes or {}),
    })


@dataclass(frozen=True, slots=True)
class Lab:
    client: httpx.AsyncClient
    app: RequestFilter
    platform: records.PlatformRecords
    calls: Sequence[tuple[bytes, bytes]]
    model_key: str
    token: str
    second: records.PlatformRecords
    south_token: str
    outage: Callable[[], AbstractAsyncContextManager[tuple[int, ssl.SSLContext]]]

    def headers(self, budget: int = 5000) -> Mapping[str, str]:
        return {
            "content-type": "application/json", "authorization": f"Bearer {self.token}",
            DEADLINE: str(time.time_ns() // 1_000_000 + budget),
        }

    def scope(self, budget: int = 5000) -> Scope:
        return {
            "type": "http", "scheme": "https", "path": PATH, "method": "POST",
            "headers": [(name.lower().encode(), value.encode()) for name, value in self.headers(budget).items()],
        }


class WaitingKeeper:
    def __init__(self) -> None:
        self.entries: tuple[Mapping[str, object], ...] = ()
        self.writing = asyncio.Queue[bool]()
        self.release = asyncio.Event()

    async def write(self, entries: Sequence[Mapping[str, object]]) -> None:
        self.entries = (*self.entries, *entries)
        if entries[0].get("phase") == "write_ahead":
            self.writing.put_nowait(True)
            await self.release.wait()

    async def close(self) -> None:
        self.release.set()


@asynccontextmanager
async def lab(
    tmp_path: Path, reply: Callable[[], bytes] = response, *, keeper: MemoryKeeper | WaitingKeeper | None = None,
    rpm: int = 50, tpm: int = 80_000, max_body: int = 3_000_000, fixtures: Mapping[str, Sequence[str]] = FIXTURES,
    disconnected: asyncio.Event | None = None,
    accounts: tuple[Account, Account] = (Account("north", APP, PROFILE), Account("south", APP, SOUTH)),
    clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time,
) -> AsyncIterator[Lab]:
    certificate: Final = issue_certificate(tmp_path)
    model_key: Final = secrets.token_hex(32)
    history: Final = deque[tuple[bytes, bytes]]()
    platform: Final = records.PlatformRecords(
        accounts[0].label, keeper or MemoryKeeper(), secrets.token_bytes(32), "k1", frozenset(), True, "start"
    )
    south: Final = records.PlatformRecords(
        accounts[1].label, MemoryKeeper(), secrets.token_bytes(32), "k1", frozenset(), True, "start"
    )

    def handle(headers: bytes, body: bytes) -> bytes:
        if headers.startswith(b"GET "):
            return json_reply({"object": "list", "data": [{"object": "model", "id": MODEL}]})
        history.append((headers, body))
        return reply()

    def registered(account: Account) -> tuple[Mapping[str, object], str]:
        label, application, binding = account
        key: Final = ec_key(label)
        signed: Final = tmp_path / f"{label}.json"
        signed.write_text(json.dumps(jwks(public_jwk(key, "one", "ES256"))))
        issuer: Final = reader_issuer(
            label=label,
            overrides={
                "jwks_file": str(signed),
                "applications": [application, "other"],
                "application_settings": {application: {
                    "model_kinds": ["own"], "models": [MODEL], "reader": {**binding, "fixtures": fixtures},
                }},
                "default_limits": {"requests_per_minute": rpm, "tokens_per_minute": tpm, "tokens_per_day": 240_000},
                "default_max_tokens": 2048,
            },
        )
        token: Final = make_token(
            key, "one", str(issuer["issuer"]), alg="ES256", app=application,
            claims={"typ": "Bearer", "service_account": True, "exp": int(time.time()) + 120},
        )
        return issuer, token

    async with AsyncExitStack() as listeners:
        host: Final = await listeners.enter_async_context(serve(certificate, handle, disconnected=disconnected))

        @asynccontextmanager
        async def outage() -> AsyncIterator[tuple[int, ssl.SSLContext]]:
            port: Final = int(host.partition(":")[2])
            await listeners.aclose()
            try:
                yield port, certificate.context
            finally:
                await listeners.enter_async_context(serve(certificate, handle, port=port, disconnected=disconnected))

        first, token = registered(accounts[0])
        second, other = registered(accounts[1])
        release: Final = {
            "revision": REVISION, "certificate_pem": certificate.pem.decode(), "certificate_sha256": certificate.sha256
        }
        rules: Final = {**reader_rules(host=host, release=release), "issuers": [first, second]}
        assert signin.settings_problems(rules, lambda _: None) == []
        auth: Final = signin.SignIn(signin.build_issuers(rules), master_key=secrets.token_hex(32))
        backend: Final = build_backend(
            host=host, model=MODEL, api_key=model_key,
            certificate=certificate.pem, certificate_sha256=certificate.sha256,
        )
        assert backend is not None and await backend.ready()
        if disconnected is not None:
            await asyncio.wait_for(disconnected.wait(), timeout=2)
            disconnected.clear()
        app: Final = RequestFilter(
            no_engine, rules=ModelRules(rules), signin=auth,
            limiter=limits.Limiter(auth.limits_for, clock=clock, wall=wall),
            ledger=records.Ledger({platform.label: platform, south.label: south}, clock=clock, wall=wall),
            reader_backend=backend, max_body_bytes=max_body,
        )
        app.ready = True
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://gateway.invalid", trust_env=False
        ) as client:
            yield Lab(client, app, platform, history, model_key, token, south, other, outage)


def test_one_page_one_charge_and_one_record_pair(tmp_path: Path) -> None:
    async def run() -> None:
        async with lab(tmp_path) as setup:
            answer: Final = await setup.client.post(PATH, headers=setup.headers(), content=PAGE)
            assert answer.status_code == 200 and len(setup.calls) == 1
            headers, body = setup.calls[0]
            assert b"Bearer " + setup.model_key.encode() in headers
            assert setup.token.encode() not in headers and b"x-comptech-" not in headers.lower()
            assert json.loads(body) == {
                "model": MODEL, "messages": PRINTED["messages"], "max_tokens": 2048,
                "response_format": {"type": "json_object"},
            }
            assert "server-id" not in answer.text and "x-request-id" not in answer.headers
            assert answer.json()["choices"][0]["message"]["content"] == TEXT
            assert answer.json()["usage"] == {"prompt_tokens": 8, "completion_tokens": 4, "total_tokens": 12}
            assert answer.headers[REV_HEADER] == REVISION
            await setup.platform.drain_once()
            start, final = setup.platform.keeper.entries
            assert [start["phase"], final["phase"]] == ["write_ahead", "final"]
            assert start["call"] == final["call"] and start["id"] != final["id"]
            assert start["gateway_call_id"] == answer.headers[CALL_HEADER] == final["gateway_call_id"]
            assert len(answer.headers[CALL_HEADER]) == 32 and answer.headers[CALL_HEADER] != answer.json()["id"]
            assert start["reserved_tokens"] == (len(PAGE) + 1) // 2 + 2048
            assert start["expected_model_revision"] == final["model_revision"] == REVISION
            assert final["total_tokens"] == final["charged_day_tokens"] == final["charged_minute_tokens"] == 12
            for row in (start, final):
                assert row["caller"] == CALLER and row["model_kind"] == "own" and row["model"] == MODEL
                assert row.items() >= PRINTED["metadata"].items()
                stored: Final = json.dumps(row)
                for marker in ("Transcribe printed", "base64", ANSWER_MARKER, setup.token, setup.model_key):
                    assert marker not in stored

    asyncio.run(run())


@pytest.mark.parametrize(
    "mismatch",
    (
        {"model": "other"},
        {"error": "private"},
        {"choices": []},
        {"usage": {}},
        pytest.param({"choices": [{"index": 0, "message": {"role": "assistant", "content": TEXT}}]}, id="no-finish"),
        pytest.param(
            {"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": TEXT}}]}, id="no-index"
        ),
        pytest.param(
            {"choices": [{"index": 4, "finish_reason": "stop", "message": {"role": "assistant", "content": TEXT}}]},
            id="wrong-index",
        ),
        pytest.param({"choices": [{"index": 0, "finish_reason": "stop", "message": {"content": TEXT}}]}, id="no-role"),
    ),
)
def test_bad_response_never_leaks_a_partial_success(tmp_path: Path, mismatch: Mapping[str, object]) -> None:
    async def run() -> None:
        async with lab(tmp_path, lambda: response(mismatch)) as setup:
            result: Final = await setup.client.post(
                PATH, headers=setup.headers(), content=PAGE
            )
            assert result.status_code == 502 and len(setup.calls) == 1
            assert CALL_HEADER in result.headers and REV_HEADER not in result.headers
            assert result.json() == json.loads(error_body(ROWS["model_server_error"]))
            await setup.platform.drain_once()
            start, final = setup.platform.keeper.entries
            assert start["gateway_call_id"] == result.headers[CALL_HEADER] == final["gateway_call_id"]
            assert final["status"] == 502 and final["engine_status"] == 200
            assert final["model_revision"] is None and final["charged_day_tokens"] == start["reserved_tokens"]

    asyncio.run(run())


def test_bound_applies_to_public_envelope_even_after_verified_usage(tmp_path: Path) -> None:
    def reply() -> bytes:
        def envelope(text: str) -> bytes:
            message: Final = {"role": "assistant", "content": text}
            return response({"id": "x", "choices": [{"index": 0, "finish_reason": "stop", "message": message}]})

        overhead: Final = len(envelope("").partition(b"\r\n\r\n")[2])
        return envelope("p" * (MAX_REPLY_BYTES - overhead))

    async def run() -> None:
        async with lab(tmp_path, reply) as setup:
            result: Final = await setup.client.post(PATH, headers=setup.headers(), content=PAGE)
            assert result.status_code == 502 and "p" * 32 not in result.text
            assert REV_HEADER not in result.headers
            await setup.platform.drain_once()
            start, final = setup.platform.keeper.entries
            assert start["gateway_call_id"] == result.headers[CALL_HEADER] == final["gateway_call_id"]
            assert final["status"] == 502 and final["outcome"] == "model_failed"
            assert final["charged_day_tokens"] == final["charged_minute_tokens"] == final["total_tokens"] == 12

    asyncio.run(run())


@pytest.mark.parametrize(("upstream", "public", "outcome"), [(499, 502, "model_refused"), (504, 504, "timed_out")])
def test_server_status_is_distinct_from_caller_cancellation(
    tmp_path: Path, upstream: int, public: int, outcome: str,
) -> None:
    async def run() -> None:
        async with lab(tmp_path, lambda: json_reply({"error": "private-canary"}, upstream)) as setup:
            result: Final = await setup.client.post(PATH, headers=setup.headers(), content=PAGE)
            assert result.status_code == public and "private-canary" not in result.text
            await setup.platform.drain_once()
            start, final = setup.platform.keeper.entries
            assert final["engine_status"] == upstream and final["status"] == public
            assert final["outcome"] == outcome and final["model_revision"] is None
            assert final["charged_day_tokens"] == final["charged_minute_tokens"] == start["reserved_tokens"]

    asyncio.run(run())


@pytest.mark.parametrize("failure", ["replacement", "deadline", "cancel"])
def test_stalled_tls_or_changed_certificate_refunds_before_dispatch(tmp_path: Path, failure: str) -> None:
    async def run() -> None:
        hello: Final = asyncio.Event()
        closed: Final = asyncio.Event()

        async def hold(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                async with asyncio.timeout(2):
                    await reader.readexactly(1)
                    hello.set()
                    await reader.read()
                closed.set()
            except TimeoutError:
                return
            finally:
                writer.close()

        other: Final = issue_certificate(tmp_path).context if failure == "replacement" else None
        async with asyncio.timeout(5), lab(tmp_path, rpm=1, tpm=6000) as setup:
            async with setup.outage() as (port, _), await asyncio.start_server(hold, "127.0.0.1", port, ssl=other):
                headers: Final = setup.headers(500 if failure == "deadline" else 5000)
                task: Final = asyncio.create_task(setup.client.post(PATH, headers=headers, content=PAGE))
                if failure == "cancel":
                    await hello.wait()
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task
                else:
                    failed: Final = await task
                    assert failed.status_code == (502 if failure == "replacement" else 408)
                    assert CALL_HEADER in failed.headers and REV_HEADER not in failed.headers
                if failure != "replacement":
                    await asyncio.wait_for(closed.wait(), 1)
                assert hello.is_set() == (failure != "replacement")
            await setup.platform.drain_once()
            start, final = setup.platform.keeper.entries
            assert not setup.calls and start["gateway_call_id"] == final["gateway_call_id"]
            assert final["outcome"] == "refused" and final["engine_status"] is None
            assert final["status"] == {"replacement": 502, "deadline": 408, "cancel": 499}[failure]
            assert final["charged_minute_tokens"] == final["charged_day_tokens"] == 0
            retry: Final = await setup.client.post(PATH, headers=setup.headers(), content=PAGE)
            assert retry.status_code == 200 and len(setup.calls) == 1
            assert retry.headers[CALL_HEADER] != final["gateway_call_id"]

    asyncio.run(run())


def test_encrypted_exact_routes_and_expiry_before_body(tmp_path: Path) -> None:
    async def run() -> None:
        async with lab(tmp_path, rpm=1) as setup:
            async def unread() -> bytes:
                pytest.fail("Header refusals must precede the first body read")

            async def request_body() -> AsyncIterator[bytes]:
                yield await unread()

            for route, code in (("/chat/completions", 403), ("/v1/completions", 403), ("/v1%2Fchat/completions", 403)):
                denied: Final = await setup.client.post(route, headers=setup.headers(), content=request_body())
                assert denied.status_code == code and CALL_HEADER not in denied.headers
            for path in ("/v1/models", "/models"):
                listed: Final = await setup.client.get("http://gateway.invalid" + path, headers=setup.headers())
                assert listed.status_code == 403
            baseline: Final = setup.headers()
            for extra, expected in (
                ({DEADLINE: ""}, 400), ({DEADLINE: "1"}, 408), ({DEADLINE: "9" * 14}, 400),
                ({"X-Test-Caller": "other"}, 400), ({CALL_HEADER: "a" * 32}, 400), ({REV_HEADER: REVISION}, 400),
                ({"content-encoding": "gzip"}, 415), ({"content-type": "application/octet-stream"}, 415),
                ({"content-type": "application/json; charset=utf-16"}, 415),
                ({"content-type": "application/json; charset=utf-8; charset=utf-8"}, 415),
                ({"content-type": "application/json; extra=1, text/html"}, 415),
                ({"content-type": "application/json; broken"}, 415), ({"content-encoding": ""}, 415),
                ({"authorization": "Bearer untrusted"}, 401), ({"content-length": "9" * 5000}, 413),
            ):
                answer: Final = await setup.client.post(PATH, headers={**baseline, **extra}, content=request_body())
                assert answer.status_code == expected and CALL_HEADER not in answer.headers
            duplicated: Final = [*baseline.items(), (DEADLINE, baseline[DEADLINE])]
            assert (await setup.client.post(PATH, headers=duplicated, content=request_body())).status_code == 400
            assert not setup.calls
            utf8: Final = {**setup.headers(), "content-type": 'Application/JSON; charset="UTF-8"'}
            assert (await setup.client.post(PATH, headers=utf8, content=PAGE)).status_code == 200

    asyncio.run(run())


def test_boundaries_count_received_bytes_including_chunked_calls(tmp_path: Path) -> None:
    async def chunks(size: int) -> AsyncIterator[bytes]:
        yield PAGE[:100]
        yield PAGE[100:] + b" " * size

    async def run() -> None:
        async with lab(tmp_path, max_body=len(PAGE) + 1, rpm=1) as setup:
            for data in (PAGE + b"  ", chunks(2)):
                answer: Final = await setup.client.post(PATH, headers=setup.headers(), content=data)
                assert answer.status_code == 413
            allowed: Final = await setup.client.post(PATH, headers=setup.headers(), content=chunks(1))
            assert allowed.status_code == 200 and len(setup.calls) == 1
            limited: Final = await setup.client.post(PATH, headers=setup.headers(), content=chunks(0))
            assert limited.status_code == 429 and int(limited.headers["retry-after"]) > 0
            await setup.platform.drain_once()
            [start] = (row for row in setup.platform.keeper.entries if row.get("phase") == "write_ahead")
            assert start["reserved_tokens"] == (len(PAGE) + 2) // 2 + 2048
        async with lab(tmp_path, tpm=2048) as low:
            rejected: Final = await low.client.post(PATH, headers=low.headers(), content=PAGE)
            assert rejected.status_code == 429 and "retry-after" not in rejected.headers and not low.calls

    asyncio.run(run())


def test_each_reader_application_keeps_unreported_charges_until_utc_midnight(tmp_path: Path) -> None:
    accounts: Final = (
        Account(
            "digidoc-north", "reader-aix-020", {"installation": "north", "product": "digidoc", "feature": "AIX-020"},
        ),
        Account(
            "datamesh-south", "reader-aix-021", {"installation": "south", "product": "DataMesh", "feature": "AIX-021"},
        ),
    )
    clock: Final = Clock()
    clock.now = 59.0
    midnight: Final = clock() + 3 * 60 + 1

    async def run() -> None:
        async with lab(
            tmp_path, lambda: response({"usage": {}}), accounts=accounts, rpm=10,
            clock=clock, wall=lambda: 86_400 + clock() - midnight,
        ) as setup:
            async def post(token: str, body: bytes, status: int, retry: str | None = None) -> None:
                before: Final = len(setup.calls)
                headers: Final = {**setup.headers(), "authorization": "Bearer " + token}
                result: Final = await setup.client.post(PATH, headers=headers, content=body)
                assert result.status_code == status
                assert result.headers.get("retry-after") == retry
                assert (CALL_HEADER in result.headers) == (status == 502)
                assert len(setup.calls) == before + (status == 502)

            pages: Final = tuple(
                json.dumps({**PRINTED, "metadata": {**PRINTED["metadata"], **account.profile}}).encode()
                for account in accounts
            )
            callers: Final = tuple(zip((setup.token, setup.south_token), pages, strict=True))
            for token, page in callers:
                await post(token, page.ljust(2 * (80_000 - 2048) + 1), 429)
                for _ in range(10):
                    await post(token, page, 502)
                await post(token, page, 429, "60")

            for partial in (False, True):
                clock.now += 60
                for token, page in callers:
                    if partial:
                        await post(token, page, 502)
                    spent: Final = (len(page) + 1) // 2 + 2048 if partial else 0
                    full: Final = page.ljust(2 * (80_000 - spent - 2048))
                    if partial:
                        await post(token, full + b" ", 429, "60")
                    await post(token, full, 502)
                    await post(token, page, 429, "60")

            clock.now += 60
            for (token, page), platform, account in zip(
                callers, (setup.platform, setup.second), accounts, strict=True,
            ):
                reserved: Final = (len(page) + 1) // 2 + 2048
                left: Final = 240_000 - 2 * 80_000 - 10 * reserved
                exact: Final = page.ljust(2 * (left - 2048))
                await post(token, exact + b" ", 429, "1")
                await post(token, exact, 502)
                await post(token, page, 429, "1")
                await platform.drain_once()
                finals: Final = tuple(row for row in platform.keeper.entries if row.get("phase") == "final")
                assert {row["caller"] for row in finals} == {f"{account.label}/{account.application}"}
                assert {row["reason"] for row in finals if row["status"] == 429} == {
                    "requests_per_minute", "tokens_per_minute", "tokens_per_day",
                }
                charges: Final = (reserved,) * 10 + (80_000, reserved, 80_000 - reserved, left)
                for field in ("charged_day_tokens", "charged_minute_tokens"):
                    assert tuple(row[field] for row in finals if "call" in row) == charges

            clock.now += 1
            for token, page in callers:
                await post(token, page.ljust(2 * (80_000 - 2048)), 429, "59")
                await post(token, page, 502)

    asyncio.run(run())


@pytest.mark.parametrize("interrupt", ["disconnect", "deadline", "read_error", "cancel"])
def test_interrupted_upload_never_spends_a_request_or_gets_a_receipt(tmp_path: Path, interrupt: str) -> None:
    async def run() -> None:
        async with asyncio.timeout(5), lab(tmp_path, rpm=1) as setup:
            started: Final = asyncio.Event()
            sent: Final = asyncio.Queue[Message]()

            async def receive() -> Message:
                if not started.is_set():
                    started.set()
                    return {"type": "http.request", "body": PAGE[:64], "more_body": True}
                if interrupt == "read_error":
                    raise OSError("private-canary")
                if interrupt in ("deadline", "cancel"):
                    await asyncio.Event().wait()
                return {"type": "http.disconnect"}

            scope: Final = setup.scope(250 if interrupt == "deadline" else 5000)
            task: Final = asyncio.create_task(setup.app(scope, receive, sent.put))
            if interrupt == "cancel":
                await started.wait()
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                await task
            assert started.is_set() and not setup.calls
            if interrupt == "deadline":
                head: Final = sent.get_nowait()
                assert head["status"] == 408 and CALL_HEADER.lower().encode() not in dict(head["headers"])
            else:
                assert sent.empty()
            await setup.platform.drain_once()
            [refusal] = setup.platform.keeper.entries
            assert refusal["status"] == (408 if interrupt == "deadline" else 499)
            assert "gateway_call_id" not in refusal and "private-canary" not in json.dumps(refusal)
            assert (await setup.client.post(PATH, headers=setup.headers(), content=PAGE)).status_code == 200

    asyncio.run(run())


@pytest.mark.parametrize("interrupt", ["disconnect", "deadline", "cancel"])
def test_interrupted_keeper_has_one_refund_and_no_dispatch(tmp_path: Path, interrupt: str) -> None:
    async def run() -> None:
        keeper: Final = WaitingKeeper()
        reservation: Final = (len(PAGE) + 1) // 2 + 2048
        async with asyncio.timeout(5), lab(tmp_path, keeper=keeper, rpm=1, tpm=reservation) as setup:
            incoming: Final = asyncio.Queue[dict[str, object]]()
            incoming.put_nowait({"type": "http.request", "body": PAGE})
            sent: Final = asyncio.Queue[dict[str, object]]()
            scope: Final = setup.scope(350 if interrupt == "deadline" else 5000)
            task: Final = asyncio.create_task(setup.app(scope, incoming.get, sent.put))
            await keeper.writing.get()
            if interrupt == "cancel":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                if interrupt == "disconnect":
                    incoming.put_nowait({"type": "http.disconnect"})
                await task
            if interrupt == "deadline":
                assert sent.get_nowait()["status"] == 408
            else:
                assert sent.empty()
            assert not setup.calls
            keeper.release.set()
            await setup.platform.drain_once()
            start, final = keeper.entries
            assert start["gateway_call_id"] == final["gateway_call_id"]
            assert final["outcome"] == "refused" and final["engine_status"] is None
            assert final["charged_minute_tokens"] == final["charged_day_tokens"] == 0
            assert final["status"] == (408 if interrupt == "deadline" else 499)
            assert (await setup.client.post(PATH, headers=setup.headers(), content=PAGE)).status_code == 200
            assert len(setup.calls) == 1

    asyncio.run(run())


def test_disconnect_queued_before_write_is_a_folded_refusal(tmp_path: Path) -> None:
    async def run() -> None:
        async with lab(tmp_path, rpm=1) as setup:
            incoming: Final = asyncio.Queue[dict[str, object]]()
            sent: Final = asyncio.Queue[dict[str, object]]()
            incoming.put_nowait({"type": "http.request", "body": PAGE})
            incoming.put_nowait({"type": "http.disconnect"})
            await setup.app(setup.scope(), incoming.get, sent.put)
            assert sent.empty() and not setup.calls
            await setup.platform.drain_once()
            [refusal] = setup.platform.keeper.entries
            assert refusal["outcome"] == "refused" and refusal["status"] == 499
            assert "gateway_call_id" not in refusal and "call" not in refusal
            assert (await setup.client.post(PATH, headers=setup.headers(), content=PAGE)).status_code == 200

    asyncio.run(run())


def test_stalled_issuer_cannot_occupy_another_issuers_slots(tmp_path: Path) -> None:
    async def run() -> None:
        keeper: Final = WaitingKeeper()
        async with asyncio.timeout(5), lab(tmp_path, keeper=keeper) as setup:
            waiting: Final = tuple(
                asyncio.create_task(setup.client.post(PATH, headers=setup.headers(), content=PAGE)) for _ in range(2)
            )
            await keeper.writing.get()
            await keeper.writing.get()
            assert (await setup.client.post(PATH, headers=setup.headers(), content=PAGE)).status_code == 503
            headers: Final = {**setup.headers(), "authorization": "Bearer " + setup.south_token}
            rejected: Final = await setup.client.post(PATH, headers=headers, content=PAGE)
            assert rejected.status_code == 403 and not setup.calls
            page: Final = json.loads(PAGE)
            south: Final = {**page, "metadata": {**page["metadata"], **SOUTH}}
            answer: Final = await setup.client.post(PATH, headers=headers, content=wire(south))
            assert answer.status_code == 200 and len(setup.calls) == 1
            await setup.second.drain_once()
            start, end = (row for row in setup.second.keeper.entries if "call" in row)
            assert start["gateway_call_id"] == answer.headers[CALL_HEADER] == end["gateway_call_id"]
            assert start["caller"] == end["caller"] == "south/" + APP
            assert end["charged_day_tokens"] == 12
            for task in waiting:
                task.cancel()
            await asyncio.gather(*waiting, return_exceptions=True)
            keeper.release.set()
            await setup.platform.drain_once()
            north: Final = tuple(row for row in keeper.entries if "call" in row)
            assert len(north) == 4 and len({row["gateway_call_id"] for row in north}) == 2
            assert all(
                row["caller"] == CALLER and row["gateway_call_id"] != answer.headers[CALL_HEADER] for row in north
            )
            assert all(row["charged_day_tokens"] == 0 for row in north if row["phase"] == "final")

    asyncio.run(run())


def test_inference_taken_during_write_refunds_the_recorded_call(tmp_path: Path) -> None:
    async def run() -> None:
        keeper: Final = WaitingKeeper()
        accepted: Final = asyncio.Event()
        closed: Final = asyncio.Event()

        def stall_once() -> bytes:
            if accepted.is_set():
                return response()
            accepted.set()
            return b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\n{"

        options: Final = lab(tmp_path, stall_once, keeper=keeper, rpm=1, tpm=6000, disconnected=closed)
        async with asyncio.timeout(5), options as setup:
            waiting: Final = asyncio.create_task(setup.client.post(PATH, headers=setup.headers(), content=PAGE))
            await keeper.writing.get()
            headers: Final = {**setup.headers(), "authorization": "Bearer " + setup.south_token}
            south: Final = wire({**PRINTED, "metadata": {**PRINTED["metadata"], **SOUTH}})
            other: Final = asyncio.create_task(setup.client.post(PATH, headers=headers, content=south))
            await accepted.wait()
            keeper.release.set()
            denied: Final = await waiting
            assert denied.status_code == 503 and REV_HEADER not in denied.headers and len(setup.calls) == 1
            await setup.platform.drain_once()
            start, final = keeper.entries
            assert start["gateway_call_id"] == final["gateway_call_id"] == denied.headers[CALL_HEADER]
            assert final["outcome"] == "refused" and final["status"] == 503 and final["engine_status"] is None
            assert final["charged_day_tokens"] == final["charged_minute_tokens"] == 0
            other.cancel()
            with pytest.raises(asyncio.CancelledError):
                await other
            await closed.wait()
            assert (await setup.client.post(PATH, headers=setup.headers(), content=PAGE)).status_code == 200

    asyncio.run(run())


@pytest.mark.parametrize("stage", ["write", "handshake"])
def test_stop_while_connecting_never_exposes_the_model_key_or_body(tmp_path: Path, stage: str) -> None:
    async def run() -> None:
        keeper: Final = WaitingKeeper()
        hello: Final = asyncio.Event()
        observed: Final = asyncio.Queue[int]()

        def stop(peer: ssl.SSLObject, name: str | None, context: ssl.SSLContext) -> None:
            hello.set()
            setup.app.stop_serving("lost worker")

        async def read(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                observed.put_nowait(len(await asyncio.wait_for(reader.read(1), 1)))
            except ConnectionError:
                observed.put_nowait(0)
            finally:
                writer.close()

        async with asyncio.timeout(5), lab(tmp_path, keeper=keeper) as setup, setup.outage() as (port, tls):
            tls.sni_callback = stop
            async with await asyncio.start_server(read, "127.0.0.1", port, ssl=tls):
                pending: Final = asyncio.create_task(setup.client.post(PATH, headers=setup.headers(), content=PAGE))
                await keeper.writing.get()
                if stage == "write":
                    setup.app.stop_serving("lost worker")
                keeper.release.set()
                answer: Final = await pending
                assert hello.is_set() == (stage == "handshake")
                if stage == "handshake":
                    assert await observed.get() == 0
                assert answer.status_code == 503 and REV_HEADER not in answer.headers
                await setup.platform.drain_once()
                start, final = keeper.entries
                assert start["gateway_call_id"] == answer.headers[CALL_HEADER] == final["gateway_call_id"]
                assert final["status"] == 503 and final["outcome"] == "refused"
                assert final["charged_minute_tokens"] == final["charged_day_tokens"] == 0

    asyncio.run(run())


def test_stop_while_a_page_is_in_flight_withholds_success(tmp_path: Path) -> None:
    async def run() -> None:
        def reply() -> bytes:
            setup.app.stop_serving("lost worker")
            return response()

        async with asyncio.timeout(5), lab(tmp_path, reply) as setup:
            answer: Final = await setup.client.post(PATH, headers=setup.headers(), content=PAGE)
            assert answer.status_code == 503 and REV_HEADER not in answer.headers and ANSWER_MARKER not in answer.text
            await setup.platform.drain_once()
            start, final = setup.platform.keeper.entries
            assert start["gateway_call_id"] == answer.headers[CALL_HEADER] == final["gateway_call_id"]
            assert len(setup.calls) == 1 and final["outcome"] == "gateway_stopped" and final["status"] == 503
            assert final["charged_minute_tokens"] == final["charged_day_tokens"] == final["total_tokens"] == 12

    asyncio.run(run())


@pytest.mark.parametrize("stage", ["headers", "body", "cancel", "stop", "deadline"])
def test_interrupted_delivery_keeps_usage_and_never_records_success(tmp_path: Path, stage: str) -> None:
    async def run() -> None:
        async with asyncio.timeout(5), lab(tmp_path, rpm=1) as setup:
            uploaded: Final = asyncio.Queue[Message]()
            uploaded.put_nowait({"type": "http.request", "body": PAGE})
            started: Final = asyncio.Event()
            bodies: Final = asyncio.Queue[bytes]()

            async def send(message: Message) -> None:
                if message["type"] == "http.response.start":
                    assert message["status"] == 200
                    started.set()
                    if stage == "headers":
                        raise OSError("private-canary")
                    if stage == "stop":
                        setup.app.stop_serving("lost worker")
                    if stage in ("cancel", "deadline"):
                        await asyncio.Event().wait()
                    return
                if stage == "body":
                    raise OSError("private-canary")
                bodies.put_nowait(message["body"])

            scope: Final = setup.scope(600 if stage == "deadline" else 5000)
            pending: Final = asyncio.create_task(setup.app(scope, uploaded.get, send))
            await started.wait()
            if stage == "cancel":
                pending.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await pending
            else:
                await pending
            assert bodies.empty() and len(setup.calls) == 1
            await setup.platform.drain_once()
            start, final = setup.platform.keeper.entries
            assert start["gateway_call_id"] == final["gateway_call_id"] and final["model_revision"] == REVISION
            assert final["engine_status"] == 200 and "private-canary" not in json.dumps(final)
            assert final["charged_minute_tokens"] == final["charged_day_tokens"] == final["total_tokens"] == 12
            if stage in ("headers", "body", "cancel"):
                assert final["outcome"] == "caller_left" and final["status"] == 499
                assert (await setup.client.post(PATH, headers=setup.headers(), content=PAGE)).status_code == 429
            else:
                assert final["outcome"] == ("gateway_stopped" if stage == "stop" else "timed_out")

    asyncio.run(run())


@pytest.mark.parametrize("interrupt", ["disconnect", "cancel", "deadline"])
def test_interrupt_after_dispatch_closes_tls_and_preserves_estimate(tmp_path: Path, interrupt: str) -> None:
    async def run() -> None:
        accepted: Final = asyncio.Event()
        closed: Final = asyncio.Event()

        def stall() -> bytes:
            accepted.set()
            return b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\n{"

        async with asyncio.timeout(5), lab(tmp_path, stall, disconnected=closed) as setup:
            incoming: Final = asyncio.Queue[Message]()
            sent: Final = asyncio.Queue[Message]()
            incoming.put_nowait({"type": "http.request", "body": PAGE})
            scope: Final = setup.scope(600 if interrupt == "deadline" else 5000)
            task: Final = asyncio.create_task(setup.app(scope, incoming.get, sent.put))
            await accepted.wait()
            if interrupt == "cancel":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                if interrupt == "disconnect":
                    assert (await setup.client.post(PATH, headers=setup.headers(), content=PAGE)).status_code == 503
                    incoming.put_nowait({"type": "http.disconnect"})
                await task
            await closed.wait()
            assert len(setup.calls) == 1
            await setup.platform.drain_once()
            start, final = (row for row in setup.platform.keeper.entries if "call" in row)
            assert start["gateway_call_id"] == final["gateway_call_id"]
            assert final["charged_minute_tokens"] == final["charged_day_tokens"] == start["reserved_tokens"]
            assert final["model_revision"] is None and final["total_tokens"] is None
            if interrupt == "deadline":
                head: Final = sent.get_nowait()
                assert head["status"] == final["status"] == 504 and final["engine_status"] == 408
                headers: Final = dict(head["headers"])
                assert headers[CALL_HEADER.lower().encode()].decode() == final["gateway_call_id"]
                assert REV_HEADER.lower().encode() not in headers
            else:
                assert final["outcome"] == "caller_left" and final["status"] == 499 and sent.empty()

    asyncio.run(run())


@pytest.mark.parametrize("event", [
    "finished_on_disconnect", "finished_after_deadline", "unexpected_error", "minute_elapsed", "late_dispatch",
])
def test_usage_and_dispatch_survive_completion_races(event: str) -> None:
    async def run() -> None:
        platform: Final = records.PlatformRecords(
            "north", MemoryKeeper(), secrets.token_bytes(32), "k1", frozenset(), True, "start"
        )
        ledger: Final = records.Ledger({"north": platform})
        minute_elapsed: Final = asyncio.Event()
        budget: Final = limits.Limiter(
            lambda _: limits.Limits(1, 10_000, 10_000), clock=lambda: 60.0 if minute_elapsed.is_set() else 0.0,
        )
        issuer: Final = reader_issuer(reader={**PROFILE, "fixtures": FIXTURES})
        policy: Final = ModelRules(reader_rules(issuer=issuer)).reader
        assert policy is not None
        signal: Final = asyncio.Event()
        sent: Final = asyncio.Event()
        short: Final = event in ("finished_after_deadline", "late_dispatch")
        deadline: Final = asyncio.get_running_loop().time() + (0.25 if short else 2)
        ticket: Final = Admission(CALLER, policy.grants[CALLER], deadline, 2048)

        async def receive() -> Message:
            await signal.wait()
            return {"type": "http.disconnect"}

        async def read() -> bytes:
            return PAGE

        async def backend(
            body: bytes, can_send: Callable[[], bool], begin: Callable[[], None],
        ) -> ReaderSuccess | ReaderFailure:
            if event == "late_dispatch":
                time.sleep(max(0, deadline - asyncio.get_running_loop().time()) + 0.002)
            if not can_send():
                return ReaderFailure(408, "model_server_timeout")
            assert json.loads(body)["model"] == MODEL
            begin()
            assert sent.is_set()
            if event == "unexpected_error":
                raise RuntimeError("private-canary")
            if event == "minute_elapsed":
                minute_elapsed.set()
                signal.set()
            elif event == "finished_after_deadline":
                time.sleep(max(0, deadline - asyncio.get_running_loop().time()) + 0.002)
            else:
                signal.set()
            return ReaderSuccess(TEXT, 8, 4)

        route: Final = ReaderRoute(policy, backend, budget, ledger, serving=lambda: True)
        result: Final = await route.handle(ticket, receive, read, sent.set)
        assert budget.open_count() == 0
        await platform.drain_once()
        start, final = platform.keeper.entries
        if event == "late_dispatch":
            assert isinstance(result, Denied) and result.status == final["status"] == 408
            assert not sent.is_set() and final["outcome"] == "refused" and final["engine_status"] is None
            assert final["charged_day_tokens"] == final["charged_minute_tokens"] == 0
            budget.reserve(CALLER, 10_000)
        elif event == "unexpected_error":
            assert isinstance(result, Response) and result.status_code == 502
            assert final["engine_status"] is None and b"private-canary" not in result.body
            assert final["charged_day_tokens"] == start["reserved_tokens"]
        elif event == "minute_elapsed":
            assert result is None and final["status"] == 499
            assert final["charged_minute_tokens"] == start["reserved_tokens"]
            assert final["charged_day_tokens"] == final["total_tokens"] == 12
            assert final["gateway_call_id"] == start["gateway_call_id"] and final["model_revision"] == REVISION
        else:
            assert final["charged_day_tokens"] == final["charged_minute_tokens"] == final["total_tokens"] == 12
            budget.reserve(CALLER, 9988)
            if event == "finished_on_disconnect":
                assert result is None and final["status"] == 499
            else:
                assert isinstance(result, Response) and result.status_code == final["status"] == 504
                assert REV_HEADER not in result.headers

    asyncio.run(run())


def test_line_crops_have_separate_receipts_and_equal_length_images_are_distinct(tmp_path: Path) -> None:
    async def run() -> None:
        prefix: Final = "contrast-v1-cw90-line-v1-"
        images: Final = tuple(png(50, 12, compressed=zlib.compress((b"\0" + bytes([n]) * 50) * 12, 0)) for n in (1, 2))
        assert len(images[0]) == len(images[1])
        fixtures: Final = {prefix + str(i): [sha256(img).hexdigest()] for i, img in enumerate(images)}
        versions: Final = tuple(f"{prefix}{'a' * 32}-{i}" for i in (0, 1))
        replies: Final = iter(versions)

        def reply() -> bytes:
            word: Final = {"text": "Crop", "script": "Latin", "bounds": [1, 1, 40, 11], "confidence": 0.7}
            record: Final = {"page": 1, "copy_version": next(replies), "lines": [{**word, "words": [word]}]}
            message: Final = {"role": "assistant", "content": json.dumps(record)}
            return response({"choices": [{"index": 0, "finish_reason": "stop", "message": message}]})

        async with lab(tmp_path, reply, fixtures=fixtures) as setup:
            headers: Final = setup.headers()
            swapped: Final = wire(payload(images[1], versions[0], model=MODEL, line_index=0))
            assert (await setup.client.post(PATH, headers=headers, content=swapped)).status_code == 400
            for i, version in enumerate(versions):
                data: Final = payload(images[i], version, model=MODEL, line_index=i)
                answer: Final = await setup.client.post(PATH, headers=headers, content=wire(data))
                assert answer.status_code == 200 and answer.headers[REV_HEADER] == REVISION
                assert json.loads(answer.json()["choices"][0]["message"]["content"])["copy_version"] == version
                assert json.loads(setup.calls[i][1])["messages"] == data["messages"]
                await setup.platform.drain_once()
                start, final = (
                    row for row in setup.platform.keeper.entries
                    if row.get("gateway_call_id") == answer.headers[CALL_HEADER]
                )
                assert start["line_index"] == final["line_index"] == i
                assert start["gateway_call_id"] == final["gateway_call_id"] == answer.headers[CALL_HEADER]
            finals: Final = tuple(row for row in setup.platform.keeper.entries if row.get("outcome") == "answered")
            assert len(finals) == len(setup.calls) == 2
            assert sum(row["charged_day_tokens"] for row in finals) == 24
            for field in ("gateway_call_id", "copy_version", "prompt_fingerprint"):
                assert finals[0][field] != finals[1][field]
            for field in ("call_id", "correlation_id", "model_revision"):
                assert finals[0][field] == finals[1][field]

    asyncio.run(run())


def test_bad_request_and_forbidden_model_have_separate_refusal_counts(tmp_path: Path) -> None:
    async def run() -> None:
        async with lab(tmp_path) as setup:
            for body, expected in ((b"{}", 400), (wire({**PRINTED, "model": "other"}), 403)):
                answer: Final = await setup.client.post(PATH, headers=setup.headers(), content=body)
                assert answer.status_code == expected and CALL_HEADER not in answer.headers
            await setup.platform.drain_once()
            assert [row["status"] for row in setup.platform.keeper.entries] == [400, 403]
            assert not setup.calls

    asyncio.run(run())


def test_keeper_outage_refuses_before_sending_and_recovery_refunds_quota(tmp_path: Path) -> None:
    async def run() -> None:
        keeper: Final = MemoryKeeper()
        keeper.down = True
        async with lab(tmp_path, keeper=keeper, rpm=1) as setup:
            for _ in range(2):
                denied: Final = await setup.client.post(PATH, headers=setup.headers(), content=PAGE)
                assert denied.status_code == 503 and CALL_HEADER not in denied.headers and not setup.calls
            keeper.down = False
            await setup.platform.drain_once()
            [cancelled] = (row for row in keeper.entries if "call" in row)
            assert cancelled["outcome"] == "refused" and cancelled["charged_day_tokens"] == 0
            assert cancelled["engine_status"] is None
            assert (await setup.client.post(PATH, headers=setup.headers(), content=PAGE)).status_code == 200
            assert len(setup.calls) == 1

    asyncio.run(run())
