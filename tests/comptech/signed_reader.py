import json
import re
import secrets
import subprocess
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from hashlib import sha256
from itertools import chain
from pathlib import Path
from typing import Final, Literal

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from gateway.comptech import fingerprint as fp
from tests.comptech.docker_stack import PYTHON, SUPPORT, docker, wait_for
from tests.comptech.support.reader_stub import crop_digest
from tests.comptech.test_reader_backend import Certificate
from tests.comptech.test_reader_policy import MODEL, REVISION, reader_issuer
from tests.comptech.tokens import jwks, public_jwk, record_key_env, write_signin

REV: Final = "a600ef3062d30e434b1e46a37263ea1dcc478d2d"
TREE: Final = "9184d82a6a08248f99cf9a24cac51c67a5dab07329129601dbe2594882f7190f"
PAGES: Final = ("en-walk", "bn-festival", "mixed-birds", "mixed-club", "en-kite", "bn-faded")
FILES: Final = (
    *(f"reader/{name}.py" for name in (
        "__init__", "_native", "_pdf", "document_lab", "documents", "engine", "gateway", "geometry", "layout", "png",
        "scan",
    )),
    *(f"bench/bridge/{name}.py" for name in ("__init__", "client", "contract", "lab", "line_inputs")),
    "bench/bridge/line_inputs.json", "bench/bridge/stand_in_words.json", "tests/fixtures/request.json",
    "bench/line_pages/check.py", "bench/line_pages/manifest.json", *(f"bench/line_pages/{name}.png" for name in PAGES),
)
USAGE: Final = {"prompt_tokens": 8, "completion_tokens": 4, "total_tokens": 12}
Mode = Literal[
    "page", "tls", "audience", "identity", "service", "preflight", "refused", "revoked", "cancel", "deadline",
]


def export_reader(repo: str, target: Path) -> None:
    blobs: Final = {
        name: subprocess.check_output(
            ("git", "--no-replace-objects", "-C", repo, "cat-file", "blob", f"{REV}:{name}"),
            env={"GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""}, timeout=10,
        ) for name in sorted(FILES)
    }
    digest: Final = sha256(b"".join(name.encode() + b"\0" + sha256(body).digest() for name, body in blobs.items()))
    if digest.hexdigest() != TREE:
        pytest.fail("The signed Reader export differs from the reviewed revision")
    target.mkdir()
    target.chmod(0o755)
    for name, data in blobs.items():
        path: Final = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(0o444)
    for directory in target.rglob("*"):
        if directory.is_dir():
            directory.chmod(0o755)


@dataclass(frozen=True, slots=True, repr=False)
class Crop:
    version: str
    messages: list[dict[str, object]]
    reserved: int
    answer: Mapping[str, object]

    def digest(self) -> str:
        body: Final = {
            "model": MODEL, "messages": self.messages, "max_tokens": 2048, "response_format": {"type": "json_object"},
        }
        return crop_digest(json.dumps(body, sort_keys=True), self.version)


def _key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


@dataclass(frozen=True, slots=True, repr=False)
class Account:
    label: str
    caller: Mapping[str, str | bool]
    service: Mapping[str, str | bool]
    pages: Mapping[str, tuple[Crop, ...]]
    caller_key: ec.EllipticCurvePrivateKey = field(default_factory=_key)
    service_key: ec.EllipticCurvePrivateKey = field(default_factory=_key)

    @property
    def application(self) -> str:
        return str(self.service["azp"])

    @property
    def identity(self) -> Mapping[str, str | bool]:
        return {k: self.service[k] for k in ("installation", "product", "feature")}

    def issuer(self, grants: Mapping[str, list[str]]) -> Mapping[str, object]:
        fixtures: Final = {version: list(images) for version, images in grants.items()}
        grant: Final = {
            "model_kinds": ["own"], "models": [MODEL], "reader": {**self.identity, "fixtures": fixtures},
        } if grants else {"model_kinds": []}
        return reader_issuer(label=self.label, overrides={
            "issuer": self.service["iss"], "applications": [self.application],
            "default_limits": {"requests_per_minute": 10, "tokens_per_minute": 80_000, "tokens_per_day": 240_000},
            "default_max_tokens": 2048, "application_settings": {self.application: grant},
        })

    def sign(self, *, service: bool, wrong_audience: bool = False) -> str:
        now: Final = int(time.time())
        claims: Final = self.service if service else self.caller
        audience: Final = (self.caller if service else self.service)["aud"] if wrong_audience else claims["aud"]
        return jwt.encode(
            {**claims, "aud": audience, "iat": now, "nbf": now, "exp": now + 120},
            self.service_key if service else self.caller_key, algorithm="ES256", headers={"kid": self.label},
        )

    def binding(self, *, wrong_audience: bool) -> Mapping[str, object]:
        return {
            "service": self.sign(service=True, wrong_audience=wrong_audience),
            "caller_key": public_jwk(self.caller_key, self.label, "ES256"),
            "service_key": public_jwk(self.service_key, self.label, "ES256"),
        }


@dataclass(frozen=True, slots=True)
class Hold:
    model: str
    observer: str

    def pending(self, options: Mapping[str, object]) -> str:
        saved: Final = docker("exec", self.observer, "cat", f"/records/{options['label']}.jsonl").stdout
        rows: Final = (json.loads(line) for line in saved.splitlines())
        trace: Final = options["trace"]
        assert isinstance(trace, Mapping)
        fourth, = (row for row in rows if row.get("line_index") == 3 and row.items() >= trace.items())
        assert fourth["phase"] == "write_ahead"
        return fourth["gateway_call_id"]


def _execute(caller: str, options: Mapping[str, object], hold: Hold | None = None) -> tuple[str, str | None]:
    command: Final = ("exec", "-i", caller, PYTHON, "-E", "-B", "-c", (SUPPORT / "reader_client.py").read_text())
    request: Final = json.dumps(options) + "\n"
    if hold is None:
        result: Final = docker(*command, stdin=request, timeout=30)
        if result.stderr:
            pytest.fail("Unexpected output on Reader stderr")
        return result.stdout, None
    docker("exec", hold.model, "touch", "/tmp/hold-fourth")

    def event() -> str:
        return docker("logs", "--tail", "1", hold.model).stdout.strip()

    with subprocess.Popen(
        ["docker", *command], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) as process:
        assert process.stdin is not None
        process.stdin.write(request)
        process.stdin.flush()
        wait_for(lambda: event() == "paused", 5, "fourth crop dispatch")
        pending: Final = hold.pending(options)
        output, errors = process.communicate("!" if options["mode"] == "cancel" else None, timeout=8)
        if process.returncode or errors:
            pytest.fail("The interrupted Reader call failed or wrote to stderr")
        wait_for(lambda: event() == "disconnected", 5, "model disconnect")
        return output, pending


@dataclass(frozen=True, slots=True)
class Attempt:
    label: str
    name: str
    trace: Mapping[str, str]
    receipts: tuple[str, ...]
    versions: tuple[str, ...]
    dispatched: int
    mode: Mode
    pending: str | None

    def model_events(self) -> tuple[str, ...]:
        if self.pending:
            return ("approved",) * (self.dispatched - 1) + ("paused", "disconnected")
        return ("approved",) * self.dispatched


@dataclass(frozen=True, slots=True, repr=False)
class Trial:
    caller: str
    tls: Certificate
    grants: Mapping[str, list[str]]
    accounts: tuple[Account, ...]

    @classmethod
    def load(cls, caller: str, tls: Certificate) -> "Trial":
        raw, _ = _execute(caller, {"mode": "catalog"})
        catalog: Final = json.loads(raw)
        accounts: Final = tuple(
            Account(label, item["caller"], item["service"], {
                name: tuple(Crop(**crop) for crop in page) for name, page in item["pages"].items()
            }) for label, item in catalog["accounts"].items()
        )
        assert len(accounts) == 2 and all(set(a.pages) == set(PAGES) for a in accounts)
        return cls(caller, tls, catalog["grants"], accounts)

    def policy(self, host: str, model: Certificate, *, open_grants: bool) -> None:
        release: Final = {
            "revision": REVISION, "certificate_pem": model.pem.decode(), "certificate_sha256": model.sha256,
        }
        write_signin(
            self.tls.certificate_path.parent,
            [dict(a.issuer(self.grants if open_grants else {})) for a in self.accounts],
            {f"{a.label}.json": jwks(public_jwk(a.service_key, a.label, "ES256")) for a in self.accounts},
            models={MODEL: {"kind": "own", "host": host, "reader": release}},
        )

    def crops(self) -> Mapping[str, object]:
        return {crop.digest(): crop.answer for crop in chain.from_iterable(self.accounts[0].pages.values())}

    def read(
        self, account: Account, name: str, *, mode: Mode = "page", trust: Certificate | None = None,
        retry: Attempt | None = None, hold: Hold | None = None, completed: int = 0,
    ) -> Attempt:
        trace: Final = {
            "call_id": secrets.token_hex(16),
            "correlation_id": retry.trace["correlation_id"] if retry else secrets.token_hex(16),
        }
        signer: Final = next(a for a in self.accounts if a != account) if mode == "identity" else account
        options: Final = {
            "mode": mode, "label": account.label, "name": name, "trace": trace,
            "trust": (trust or self.tls).pem.decode(), "pin": self.tls.sha256,
            "accounts": {a.label: a.binding(wrong_audience=mode == "service") for a in self.accounts},
            "token": signer.sign(service=False, wrong_audience=mode == "audience"),
        }
        output, pending = _execute(self.caller, options, hold)
        response: Final = json.loads(output)
        result: Final = response["result"]
        count: Final = len(account.pages[name]) if mode == "page" else completed
        if mode == "cancel":
            assert result == {"status": "cancelled"} and response["connections"] == 4
            return Attempt(account.label, name, trace, (), (), 4, mode, pending)
        if mode == "page":
            assert result["status"] == "success", result.get("code")
            assert result["model"] == MODEL and result["model_version"] == REVISION
            assert result["usage"] == {k: n * count for k, n in USAGE.items()}
            assert len(result["line_crops"]) == count
            assert response["connections"] == count
        elif mode == "deadline":
            assert result["status"] == "failure" and result["code"] in ("timeout", "gateway_refused")
            assert response["connections"] == 4
        else:
            code, connections = {
                "tls": ("gateway_unavailable", 1), "audience": ("unauthorized", 0),
                "identity": ("identity_conflict", 0), "service": ("service_identity", 0),
                "preflight": ("page_limit", 0), "refused": ("gateway_refused", count + 1),
                "revoked": ("gateway_refused", 1),
            }[mode]
            assert result["status"] == "failure" and result["code"] == code
            assert response["connections"] == connections
        if mode in ("page", "refused", "revoked", "deadline"):
            assert result.items() >= trace.items()
        calls: Final = result["gateway_calls"]
        if mode == "deadline" and result["code"] == "gateway_refused":
            assert len(calls) == 4
        if mode == "deadline" and len(calls) == 4:
            assert set(calls[-1]) == {"gateway_call_id", "line_index"} and calls[-1]["line_index"] == 3
        else:
            assert len(calls) == count
        for index, item in enumerate(calls[:count]):
            assert item == {
                "gateway_call_id": item["gateway_call_id"], "line_index": index, "usage": USAGE,
                "model_version": REVISION,
            }
        return Attempt(
            account.label, name, trace, tuple(item["gateway_call_id"] for item in calls),
            tuple(line["crop_version"] for line in result.get("line_crops", ())), 4 if mode == "deadline" else count,
            mode, pending,
        )


def _check_attempt(
    account: Account, attempt: Attempt, rows: tuple[Mapping[str, object], ...], key: str,
) -> None:
    starts: Final = tuple(r for r in rows if r.get("phase") == "write_ahead")
    assert len(rows) == 2 * len(starts) == 2 * attempt.dispatched
    versions: Final = tuple(str(r["copy_version"]) for r in starts)
    assert len({version.rsplit("-", 1)[0] for version in versions}) == 1
    if attempt.versions:
        assert versions == attempt.versions
    for index, start in enumerate(starts):
        crop: Final = account.pages[attempt.name][index]
        version: Final = versions[index]
        prefix, _, ordinal = crop.version.rsplit("-", 2)
        assert re.fullmatch(f"{prefix}-[a-f0-9]{{32}}-{ordinal}", version)
        call: Final = str(start["gateway_call_id"])
        assert re.fullmatch("[a-f0-9]{32}", call)
        if index < len(attempt.receipts):
            assert attempt.receipts[index] == call
        first, final = (row for row in rows if row["gateway_call_id"] == call)
        assert first == start and final["phase"] == "final" and start["call"] == final["call"]
        assert not {"charged_day_tokens", "charged_minute_tokens"} & start.keys()
        expected: Final = {
            **attempt.trace, **account.identity, "caller": f"{account.label}/{account.application}",
            "model": MODEL, "model_kind": "own", "expected_model_revision": REVISION, "line_index": index,
            "copy_version": version, "reserved_tokens": crop.reserved, "reader_version": "lab-3",
            "sensitivity": "synthetic", "model_policy": "offline", "fingerprint_key_id": "k1",
        }
        prompt: Final = {
            "messages": json.loads(json.dumps(crop.messages).replace(crop.version, version)),
            "response_format": {"type": "json_object"},
        }
        fingerprint: Final = fp.fingerprint(key.encode(), "k1", account.application, "prompt", prompt)
        for row in (start, final):
            assert row.items() >= expected.items()
            assert row["prompt_fingerprint"] == fingerprint
            assert "prompt_text" not in row and "answer_text" not in row
        if attempt.mode in ("deadline", "cancel") and index == 3:
            assert call == attempt.pending
            outcome: Final = (final["status"], final["engine_status"], final["outcome"], final["error_kind"])
            if attempt.mode == "deadline" and final["status"] == 504:
                assert outcome == (504, 408, "timed_out", "model_server_timeout")
            else:
                assert outcome == (499, 499, "caller_left", None)
                assert len(attempt.receipts) < 4
            assert all(final[name] is None for name in (*USAGE, "answer_fingerprint", "model_revision"))
            assert final["charged_day_tokens"] == final["charged_minute_tokens"] == crop.reserved
            continue
        assert final["status"] == final["engine_status"] == 200
        assert final["outcome"] == "answered" and final["error_kind"] is None
        assert final["model_revision"] == REVISION and final.items() >= USAGE.items()
        assert final["charged_day_tokens"] == final["charged_minute_tokens"] == USAGE["total_tokens"]
        content: Final = json.dumps({**crop.answer, "copy_version": version}, ensure_ascii=False)
        answer: Final = fp.answer_content("chat", {"choices": [{"message": {"content": content}}]})
        assert final["answer_fingerprint"] == fp.fingerprint(key.encode(), "k1", account.application, "answer", answer)


def _records(saved: str, account: Account, *, revoked: bool) -> tuple[Mapping[str, object], ...]:
    rows: Final = tuple(json.loads(line) for line in saved.splitlines())
    assert all(row["platform"] == account.label for row in rows)
    caller: Final = f"{account.label}/{account.application}"
    assert all(row.get("caller") == caller for row in rows if row["entry"] in ("event", "call"))
    assert len({row["start_up_id"] for row in rows}) == 1
    assert rows[0]["entry"] == "gateway_started" and rows[0]["keep_text"] == []
    assert rows[-1]["entry"] == "gateway_stopped" and rows[-1]["waiting_left"] == 0
    refusal, = (row for row in rows if row.get("outcome") == "refused")
    expected: Final = (403, "no_models_allowed") if revoked else (429, "requests_per_minute")
    assert (refusal["status"], refusal["reason"]) == expected and refusal["folded"] == 0
    charges: Final = {"gateway_call_id", "call", "charged_day_tokens", "charged_minute_tokens", "reserved_tokens"}
    assert not charges & refusal.keys()
    events: Final = tuple(row for row in rows if row["entry"] == "event")
    if revoked:
        assert not events and not any("call" in row for row in rows)
        return rows
    assert len(events) == 2
    limited, = (row for row in events if row["type"] == "limit_refused")
    unresolved, = (row for row in events if row["type"] == "usage_unreported")
    assert limited["limit"] == "requests_per_minute" and limited["limit_value"] == 10
    assert limited["folded"] == 0 and 1 <= limited["retry_after_seconds"] <= 60
    assert unresolved["calls"] == 1
    return rows


def check_recovery(
    trial: Trial, attempts: tuple[Attempt, ...], keys: Mapping[str, str],
    saved: tuple[str, ...], reopened: tuple[str, ...], logs: str,
) -> None:
    exposed: Final = logs + "".join(reopened)
    markers: Final = ("Transcribe printed", "base64", "iVBORw0KGgo", "PRIVATE KEY", *keys.values())
    if any(marker in exposed for marker in markers):
        pytest.fail("Reader content or credentials reached logs or records")
    if re.search(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", exposed):
        pytest.fail("A signed token reached logs or records")
    for crop in chain.from_iterable(trial.accounts[0].pages.values()):
        lines: Final = crop.answer["lines"]
        assert isinstance(lines, list)
        text: Final = lines[0]["text"]
        escaped: Final = json.dumps(text)[1:-1]
        if any(marker in exposed for marker in (text, escaped, json.dumps(escaped)[1:-1])):
            pytest.fail("A scripted line or image reached logs or records")
    assert len({attempt.trace["call_id"] for attempt in attempts}) == len(attempts)
    for account, previous, current in zip(trial.accounts, saved, reopened, strict=True):
        assert current.startswith(previous)
        original: Final = _records(previous, account, revoked=False)
        restart: Final = _records(current[len(previous):], account, revoked=True)
        assert original[0]["start_up_id"] != restart[0]["start_up_id"]
        own: Final = tuple(a for a in attempts if a.label == account.label)
        for attempt in own:
            matching: Final = tuple(row for row in original if row.get("call_id") == attempt.trace["call_id"])
            _check_attempt(account, attempt, matching, keys[record_key_env(account.label)])
        assert sum("call" in row for row in original) == 2 * sum(a.dispatched for a in own)
    rows: Final = tuple(json.loads(line) for line in chain.from_iterable(text.splitlines() for text in reopened))
    assert len({row["id"] for row in rows}) == len(rows)
    assert len({row["start_up_id"] for row in rows}) == 2
    starts: Final = tuple(row for row in rows if row.get("phase") == "write_ahead")
    assert len({(r["platform"], r["call"]) for r in starts}) == len(starts)
    assert len({r["gateway_call_id"] for r in starts}) == len({r["copy_version"] for r in starts}) == len(starts)
    assert len({r["start_up_id"] for r in starts}) == 1
