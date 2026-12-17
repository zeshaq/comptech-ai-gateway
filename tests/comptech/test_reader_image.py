import base64
import json
import os
import re
import secrets
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
from itertools import chain
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Final

import pytest
import yaml

from gateway.comptech import fingerprint as fp
from gateway.comptech.answers import ROWS, error_body
from gateway.comptech.egress import SELF_TEST_ADDRESSES, SELF_TEST_PORT
from tests.comptech.docker_stack import (
    IDLE,
    PYTHON,
    READY_LINE,
    SUPPORT,
    WITNESS,
    compose_service,
    create_internal_network,
    docker,
    engine_name_lines,
    hardened_args,
    network_subnet,
    new_name,
    no_route,
    probe_from,
    wait_for,
)
from tests.comptech.signed_reader import PAGES, USAGE, Attempt, Hold, Trial, check_recovery, export_reader
from tests.comptech.test_reader_backend import Certificate, issue_certificate
from tests.comptech.test_reader_body import payload, png, wire
from tests.comptech.test_reader_policy import APP, CALLER, MODEL, PROFILE, REVISION, reader_issuer, reader_settings
from tests.comptech.test_reader_route import (
    ANSWER_MARKER, CALL_HEADER, DEADLINE, HASH, IMAGE, PAGE, PATH, PRINTED, REV_HEADER, SOUTH, TEXT,
)
from tests.comptech.tokens import ec_key, jwks, make_token, public_jwk, record_key_env, write_signin

GATEWAY_IMAGE: Final = os.environ.get("COMPTECH_GW_IMAGE", "")
pytestmark: Final = [
    pytest.mark.skipif(not GATEWAY_IMAGE, reason="set COMPTECH_GW_IMAGE to a built image"),
    pytest.mark.skipif(shutil.which("docker") is None, reason="needs the docker CLI"),
]
READER_REPO: Final = os.environ.get("COMPTECH_GW_READER_REPO", "")
ISSUERS: Final = ("north", "south")


def _network(resources: ExitStack, role: str) -> tuple[str, str]:
    network: Final = create_internal_network(new_name(role), isolated=True)
    resources.callback(docker, "network", "rm", network)
    config: Final = json.loads(docker("network", "inspect", network).stdout)[0]
    assert config["Internal"] and not config["EnableIPv6"]
    assert config["Options"]["com.docker.network.bridge.gateway_mode_ipv4"] == "isolated"
    target: Final = str(network_subnet(network)[10])
    bridge: Final = "br-" + config["Id"][:12]
    addresses: Final = subprocess.run(
        ["ip", "-4", "-o", "addr", "show", "dev", bridge], capture_output=True, text=True, check=True,
    )
    route: Final = subprocess.run(["ip", "-4", "route", "get", target], capture_output=True, text=True)
    assert not addresses.stdout and bridge not in route.stdout.split()
    return network, target


def _start(
    resources: ExitStack, role: str, args: tuple[str, ...], command: tuple[str, ...],
    env: Mapping[str, str] | None = None,
) -> str:
    container: Final = docker(
        "create", "--pull=never", "--name", new_name(role), *hardened_args(compose_service("gateway")),
        *args, "--", GATEWAY_IMAGE, *command, env=env,
    ).stdout.strip()
    resources.callback(docker, "rm", "-f", container)
    docker("start", container)
    ports: Final = docker("inspect", "-f", "{{json .NetworkSettings.Ports}}", container).stdout
    assert not any((json.loads(ports) or {}).values())
    return container


def _logs(container: str) -> str:
    log: Final = docker("logs", container)
    return log.stdout + log.stderr


def _cert(directory: Path, address: str, *, include_loopback: bool = False) -> Certificate:
    directory.mkdir()
    directory.chmod(0o755)
    certificate: Final = issue_certificate(directory, address=address, include_loopback=include_loopback)
    certificate.certificate_path.chmod(0o444)
    certificate.key_path.chmod(0o444)
    return certificate


def _policy(
    directory: Path, host: str, certificate: Certificate, enabled: tuple[str, ...],
) -> Callable[[str, str], str]:
    keys: Final = {label: ec_key(str(directory / label)) for label in ISSUERS}
    issuers: Final = {
        label: reader_issuer(
            label=label, reader={**profile, "fixtures": {"original-v1": [HASH]}},
            overrides={
                "default_limits": {"requests_per_minute": 3, "tokens_per_minute": 80_000, "tokens_per_day": 240_000},
                "default_max_tokens": 2048,
                **({} if label in enabled else {"application_settings": {APP: {"model_kinds": []}}}),
            },
        )
        for label, profile in (("north", PROFILE), ("south", SOUTH))
    }
    release: Final = {
        "revision": REVISION, "certificate_pem": certificate.pem.decode(), "certificate_sha256": certificate.sha256,
    }
    write_signin(
        directory, [dict(issuer) for issuer in issuers.values()],
        {f"{label}.json": jwks(public_jwk(key, "one", "ES256")) for label, key in keys.items()},
        models={MODEL: {"kind": "own", "host": host, "reader": release}},
    )

    def token(label: str, app: str) -> str:
        return make_token(
            keys[label], "one", str(issuers[label]["issuer"]), alg="ES256", app=app,
            claims={"typ": "Bearer", "service_account": True, "exp": int(time.time()) + 120},
        )

    return token


def _stand_in(
    resources: ExitStack, network: str, address: str, port: int, certificate: Certificate, api_key: str | None = None,
    *, crops: Mapping[str, object] | None = None,
) -> str:
    folder: Final = certificate.key_path.parent
    if api_key is not None:
        contract: Final = folder / "contract.json"
        contract.write_text(json.dumps({
            "expected": {
                "model": MODEL, "messages": PRINTED["messages"], "max_tokens": 2048,
                "response_format": {"type": "json_object"},
            },
            "content": TEXT, "usage": USAGE, "crops": crops,
        }))
        contract.chmod(0o444)
    role: Final = "model" if api_key is not None else "replacement"
    command: Final = (
        "/stub.py", role, address, str(port), certificate.certificate_path.name, certificate.key_path.name,
    )
    server: Final = _start(resources, role, (
        "--network", f"name={network},ip={address}", "--entrypoint", PYTHON, "--workdir", "/model",
        "-v", f"{folder}:/model:ro", "-v", f"{SUPPORT}/reader_stub.py:/stub.py:ro",
        *(("-e", "COMPTECH_GW_MODEL_API_KEY") if api_key is not None else ()),
    ), command, {"COMPTECH_GW_MODEL_API_KEY": api_key} if api_key is not None else None)
    wait_for(lambda: "listening" in _logs(server), 30, "the HTTPS stand-in")
    return server


def _isolated(container: str, *targets: tuple[str, int]) -> None:
    probe: Final = (SUPPORT / "connect_probe.py").read_text()
    attempt: Final = docker("exec", "-i", container, PYTHON, "-c", probe, stdin=json.dumps(targets))
    outcomes: Final = json.loads(attempt.stdout)
    assert len(outcomes) == len(targets) and no_route(outcomes)


def _egress(logs: str, address: str, model_ip: str, connections: int) -> None:
    lines: Final = logs.splitlines()
    allowed: Final = tuple(line for line in lines if line.startswith("comptech-egress: allowed "))
    assert allowed == (f"comptech-egress: allowed connect '{model_ip}' 8443",) * connections
    assert f"comptech-egress: narrowed to {model_ip}:8443; loopback" in lines
    witness: Final = tuple(line.split("comptech-witness: ", 1)[1] for line in lines if "comptech-witness: " in line)
    sends: Final = tuple(
        line for line in witness if line.startswith(("socket.connect ", "socket.sendto ", "socket.sendmsg "))
    )
    test: Final = f"socket.connect family=2 ('{SELF_TEST_ADDRESSES[0]}', {SELF_TEST_PORT})"
    assert sends == (test,) + (f"socket.connect family=2 ('{model_ip}', 8443)",) * connections
    for event in witness:
        assert not event.startswith(("socket.gethostbyaddr ", "socket.getnameinfo "))
        if event.startswith(("socket.getaddrinfo ", "socket.gethostbyname ")):
            assert event.split()[1] in {repr(address), repr(model_ip)}


def _request(url: str, token: str) -> Mapping[str, object]:
    return {
        "method": "POST", "url": url + PATH, "body": PAGE.decode(), "token": token,
        "headers": {DEADLINE: str(time.time_ns() // 1_000_000 + 10_000)},
    }


def _exercise(caller: str, url: str, token: str, other: str) -> tuple[str, str]:
    request: Final = dict(_request(url, token))
    *denied, answer = probe_from(caller, [
        {**request, "token": ""},
        {**request, "token": other},
        {**request, "headers": {}},
        {**request, "headers": {DEADLINE: "1"}},
        {**request, "body": wire(payload(png(51, 12), model=MODEL)).decode()},
        {**request, "body": wire({**PRINTED, "model": "unapproved-canary"}).decode()},
        request,
    ])
    assert [reply["status"] for reply in denied] == [401, 403, 400, 408, 400, 403]
    assert answer["status"] == 200
    assert answer["headers"][REV_HEADER.lower()] == REVISION
    call: Final = answer["headers"][CALL_HEADER.lower()]
    assert re.fullmatch("[a-f0-9]{32}", call)
    body: Final = json.loads(answer["body"])
    assert body["choices"][0]["message"] == {"role": "assistant", "content": TEXT}
    assert body["model"] == MODEL and body["usage"] == USAGE
    assert "stub-id" not in answer["body"] and call != body["id"]
    return call, json.dumps(denied)


def _rejected_handshake(server: str) -> None:
    assert docker("wait", server, timeout=15).stdout.strip() == "0"
    first, *handshake, last = _logs(server).splitlines()
    assert first == "listening" and set(handshake) == {"client hello"} and last == "TLS rejected"


def _records(gateway: str, call: str, failed: str) -> str:
    def read() -> str:
        return docker("exec", gateway, "cat", "/records/north.jsonl").stdout

    wait_for(lambda: any(json.loads(line).get("status") == 502 for line in read().splitlines()),
             30, "the failed Reader final record")
    saved: Final = read()
    entries: Final = tuple(json.loads(line) for line in saved.splitlines())
    assert entries[0]["entry"] == "gateway_started" and entries[0]["keep_text"] == []
    assert {entry["status"] for entry in entries if entry.get("outcome") == "refused"} >= {400, 403, 408}
    attempts: Final = tuple(entry for entry in entries if "call" in entry)
    assert len(attempts) == 4
    start, final = (entry for entry in attempts if entry["gateway_call_id"] == call)
    retry, failure = (entry for entry in attempts if entry["gateway_call_id"] == failed)
    for first, last in ((start, final), (retry, failure)):
        assert first["phase"] == "write_ahead" and last["phase"] == "final"
        assert first["call"] == last["call"] and first["id"] != last["id"]
    assert start["call"] != retry["call"] and failure["status"] == 502
    assert failure["model_revision"] is None and failure["error_kind"] == "model_server_unavailable"
    assert failure["charged_day_tokens"] == failure["charged_minute_tokens"] == 0
    assert failure["engine_status"] is None and failure["outcome"] == "refused"
    metadata: Final = PRINTED["metadata"]
    assert isinstance(metadata, Mapping)
    for row in attempts:
        assert row["caller"] == CALLER
        assert row["model"] == MODEL and row["model_kind"] == "own"
        assert row.items() >= metadata.items()
    assert start["expected_model_revision"] == final["model_revision"] == REVISION
    assert start["reserved_tokens"] == (len(PAGE) + 1) // 2 + 2048
    assert final["status"] == 200 and final.items() >= USAGE.items()
    assert final["charged_minute_tokens"] == final["charged_day_tokens"] == USAGE["total_tokens"]
    return saved


def _prepare(root: Path, host: str, labels: tuple[str, ...] = ISSUERS) -> Mapping[str, str]:
    config: Final = root / "signin" / "config.yaml"
    config.write_text(yaml.safe_dump(reader_settings(host)))
    config.chmod(0o444)
    (root / "records").mkdir()
    (root / "records").chmod(0o733)
    return {
        "COMPTECH_GW_MASTER_KEY": secrets.token_hex(32), "COMPTECH_GW_MODEL_API_KEY": secrets.token_hex(32),
        **{record_key_env(label): secrets.token_hex(32) for label in labels},
    }


def _gateway(
    resources: ExitStack, front: str, back: str, address: str, gateway_tls: Certificate,
    keys: Mapping[str, str], caller: str,
) -> str:
    root: Final = gateway_tls.certificate_path.parent.parent
    gateway: Final = _start(resources, "gateway", (
        "--network", f"name={front},ip={address}", "--network", f"name={back},ip={network_subnet(back)[11]}",
        "--sysctl", "net.ipv4.ip_forward=0", "-v", f"{root}/signin:/signin:ro", "-v", f"{root}/records:/records",
        "-e", "CONFIG_FILE_PATH=/signin/config.yaml", "-e", "COMPTECH_GW_SIGNIN_FILE=/signin/signin.yaml",
        *chain.from_iterable(("-e", name) for name in keys), "-e", "COMPTECH_GW_EGRESS_LOG=all", "--entrypoint", PYTHON,
    ), (
        "-c", WITNESS, "--host", address, "--port", "4000", "--loop", "asyncio", "--no-proxy-headers",
        "--ssl-keyfile", f"/signin/{gateway_tls.key_path.name}",
        "--ssl-certfile", f"/signin/{gateway_tls.certificate_path.name}",
    ), keys)
    wait_for(
        lambda: READY_LINE in _logs(gateway)
        or docker("inspect", "-f", "{{.State.Running}}", gateway).stdout.strip() != "true",
        240, "gateway startup",
    )
    assert READY_LINE in _logs(gateway)
    url: Final = f"https://{address}:4000"
    health: Final = {"url": url + "/health/readiness", "method": "GET"}
    wait_for(lambda: probe_from(caller, [health])[0]["status"] == 200, 30, "gateway readiness over HTTPS")
    return gateway


def test_reader_image_authenticates_one_approved_page_without_exposing_it() -> None:
    with TemporaryDirectory(prefix="comptech-gw-test-reader-") as temp, ExitStack() as resources:
        root: Final = Path(temp)
        front, address = _network(resources, "front")
        back, model_ip = _network(resources, "models")
        gateway_tls: Final = _cert(root / "signin", address)
        model_tls: Final = _cert(root / "model", model_ip)
        replacement_tls: Final = _cert(root / "wrong-front", address)
        keys: Final = _prepare(root, f"{model_ip}:8443")
        sign: Final = _policy(root / "signin", f"{model_ip}:8443", model_tls, ("north",))
        model_scope: Final = resources.enter_context(ExitStack())
        model: Final = _stand_in(model_scope, back, model_ip, 8443, model_tls, keys["COMPTECH_GW_MODEL_API_KEY"])
        caller: Final = _start(resources, "caller", (
            "--network", front, "--entrypoint", PYTHON, "-v", f"{gateway_tls.certificate_path}:/front.pem:ro",
            "-v", f"{replacement_tls.certificate_path}:/untrusted.pem:ro",
            "-e", "SSL_CERT_FILE=/untrusted.pem", "-e", "COMPTECH_GW_TEST_GATEWAY_CERT=/front.pem",
        ), ("-c", IDLE))
        gateway_scope: Final = resources.enter_context(ExitStack())
        gateway: Final = _gateway(gateway_scope, front, back, address, gateway_tls, keys, caller)
        url: Final = f"https://{address}:4000"
        _isolated(caller, (model_ip, 8443))
        unrelated, _ = _network(resources, "unrelated")
        peer: Final = _start(resources, "peer", ("--network", unrelated, "--entrypoint", PYTHON), ("-c", IDLE))
        _isolated(peer, (address, 4000), (model_ip, 8443))
        assert _logs(model).splitlines() == ["listening", "ready"]
        token, other = sign("north", APP), sign("north", "other")
        call, errors = _exercise(caller, url, token, other)
        assert _logs(model).splitlines() == ["listening", "ready", "approved"]
        model_scope.close()

        fake_model: Final = _stand_in(resources, back, model_ip, 8443, _cert(root / "wrong-model", model_ip))
        failure: Final = probe_from(caller, [dict(_request(url, token))])[0]
        assert failure["status"] == 502 and REV_HEADER.lower() not in failure["headers"]
        assert json.loads(failure["body"]) == json.loads(error_body(ROWS["model_server_unavailable"]))
        failed: Final = failure["headers"][CALL_HEADER.lower()]
        assert re.fullmatch("[a-f0-9]{32}", failed) and failed != call
        _rejected_handshake(fake_model)
        records: Final = _records(gateway, call, failed)
        docker("stop", "-t", "60", gateway)
        logs: Final = _logs(gateway)
        gateway_scope.close()
        fake_front: Final = _stand_in(resources, front, address, 4000, replacement_tls)
        refused: Final = probe_from(caller, [dict(_request(url, token))])[0]
        assert refused["status"] == -1 and "CERTIFICATE_VERIFY_FAILED" in refused["body"]
        _rejected_handshake(fake_front)
        _egress(logs, address, model_ip, connections=3)
        assert not engine_name_lines(logs)
        sensitive: Final = (
            "Transcribe printed", "base64", base64.b64encode(IMAGE).decode(), ANSWER_MARKER, "unapproved-canary",
            "PRIVATE KEY", token, other, *keys.values(),
        )
        exposed: Final = logs + records + errors + json.dumps([failure, refused])
        if any(marker in exposed for marker in sensitive):
            pytest.fail("Reader content or a credential reached the logs, records or denials")


@dataclass(frozen=True, slots=True)
class Access:
    label: str
    trace: str
    correlation: str
    receipt: str | None


def _check_file(
    observer: str, own: Access, other: Access, key: str, markers: tuple[str, ...],
) -> str:
    saved: Final = docker("exec", observer, "cat", f"/records/{own.label}.jsonl").stdout
    if any(value in saved for value in (*markers, other.trace, other.correlation, other.receipt) if value):
        pytest.fail("Reader content, another issuer's trace or a credential reached the record keeper")
    entries: Final = tuple(json.loads(line) for line in saved.splitlines())
    assert all(row["platform"] == own.label for row in entries)
    assert entries[-1]["entry"] == "gateway_stopped" and entries[-1]["waiting_left"] == 0
    startup: Final = entries[-1]["start_up_id"]
    assert isinstance(startup, str) and startup
    rows: Final = tuple(row for row in entries if row["start_up_id"] == startup)
    assert rows[0]["entry"] == "gateway_started"
    assert all(row["caller"] == f"{own.label}/{APP}" for row in rows if row["entry"] == "call")
    refused, = (row for row in rows if row.get("outcome") == "refused")
    assert refused["status"] == 403 and "gateway_call_id" not in refused
    accepted: Final = tuple(row for row in rows if "call" in row)
    if own.receipt is None:
        assert refused["reason"] == "no_models_allowed" and not accepted
        return startup
    assert refused["reason"] == "reader_not_allowed"
    start, final = accepted
    assert (start["phase"], final["phase"]) == ("write_ahead", "final")
    assert start["gateway_call_id"] == final["gateway_call_id"] == own.receipt
    assert start["call_id"] == final["call_id"] == own.trace
    assert start["correlation_id"] == final["correlation_id"] == own.correlation
    assert start["call"] == final["call"] and start["id"] != final["id"]
    assert start["expected_model_revision"] == final["model_revision"] == REVISION
    assert final["status"] == 200 and final["outcome"] == "answered"
    assert final["charged_minute_tokens"] == final["charged_day_tokens"] == USAGE["total_tokens"]
    expected: Final = fp.fingerprint(key.encode(), "k1", APP, "prompt", fp.prompt_content("chat", PRINTED))
    assert start["prompt_fingerprint"] == final["prompt_fingerprint"] == expected
    return startup


def _check_access(
    caller: str, url: str, label: str, token: str, enabled: bool, markers: tuple[str, ...],
) -> Access:
    trace: Final = secrets.token_hex(16)
    correlation: Final = secrets.token_hex(16)

    def page(south: bool) -> str:
        fields: Final = {**PRINTED["metadata"], "call_id": trace, "correlation_id": correlation}
        return json.dumps({**PRINTED, "metadata": {**fields, **(SOUTH if south else {})}})

    body: Final = page(label == "south")
    request: Final = {**_request(url, token), "body": body}
    denied: Final = (
        {**request, "body": page(label == "north")} if enabled else
        {
            **request, "body": None,
            "headers": {
                "Content-Type": "application/json", "Content-Length": str(len(body)),
                "Expect": "100-continue", DEADLINE: str(time.time_ns() // 1_000_000 + 2_000),
            },
        }
    )
    listing, refusal, *answers = probe_from(caller, [
        {"method": "GET", "url": url + "/v1/models", "token": token}, denied, *([request] if enabled else []),
    ])
    assert listing["status"] == 200
    assert [m["id"] for m in json.loads(listing["body"])["data"]] == ([MODEL] if enabled else [])
    assert refusal["status"] == 403
    assert CALL_HEADER.lower() not in refusal["headers"] and REV_HEADER.lower() not in refusal["headers"]
    public: Final = json.dumps([listing, refusal])
    if any(marker in public for marker in markers):
        pytest.fail("Reader content or a credential reached a listing or denial")
    if not enabled:
        return Access(label, trace, correlation, None)
    answer, = answers
    assert answer["status"] == 200 and answer["headers"][REV_HEADER.lower()] == REVISION
    assert json.loads(answer["body"])["usage"] == USAGE
    receipt: Final = answer["headers"][CALL_HEADER.lower()]
    assert re.fullmatch("[a-f0-9]{32}", receipt)
    return Access(label, trace, correlation, receipt)


def test_reader_revokes_each_issuer_independently_across_restarts() -> None:
    with TemporaryDirectory(prefix="comptech-gw-test-reader-") as temp, ExitStack() as resources:
        root: Final = Path(temp)
        front, address = _network(resources, "front")
        back, model_ip = _network(resources, "models")
        tls: Final = _cert(root / "signin", address)
        model_tls: Final = _cert(root / "model", model_ip)
        host: Final = f"{model_ip}:8443"
        keys: Final = _prepare(root, host)
        model: Final = _stand_in(resources, back, model_ip, 8443, model_tls, keys["COMPTECH_GW_MODEL_API_KEY"])
        caller: Final = _start(resources, "caller", (
            "--network", front, "--entrypoint", PYTHON, "-v", f"{tls.certificate_path}:/front.pem:ro",
            "-e", "COMPTECH_GW_TEST_GATEWAY_CERT=/front.pem",
        ), ("-c", IDLE))
        observer: Final = _start(resources, "observer", (
            "--network", "none", "--entrypoint", PYTHON, "-v", f"{root}/records:/records:ro",
        ), ("-c", IDLE))
        url: Final = f"https://{address}:4000"

        def exercise(enabled: tuple[str, ...]) -> tuple[str, Access, Access]:
            sign: Final = _policy(root / "signin", host, model_tls, enabled)
            before: Final = _logs(model).splitlines()
            with ExitStack() as boot:
                gateway: Final = _gateway(boot, front, back, address, tls, keys, caller)
                tokens: Final = {label: sign(label, APP) for label in ISSUERS}
                markers: Final = (
                    "Transcribe printed", "base64", ANSWER_MARKER, "PRIVATE KEY", *tokens.values(), *keys.values(),
                    base64.b64encode(IMAGE).decode(),
                )
                first, second = (
                    _check_access(caller, url, label, tokens[label], label in enabled, markers)
                    for label in ISSUERS
                )
                docker("stop", "-t", "60", gateway)
                logs: Final = _logs(gateway)
                if any(marker in logs for marker in markers):
                    pytest.fail("Reader content or a credential reached the gateway logs")
                _egress(logs, address, model_ip, connections=1 + len(enabled))
                assert _logs(model).splitlines() == [*before, "ready", *(["approved"] * len(enabled))]
                startup: Final = _check_file(observer, first, second, keys[record_key_env(first.label)], markers)
                assert startup == _check_file(observer, second, first, keys[record_key_env(second.label)], markers)
                return startup, first, second

        both, north, south, neither = (exercise(grants) for grants in (ISSUERS, ("north",), ("south",), ()))
        assert len({boot[0] for boot in (both, north, south, neither)}) == 4
        assert len({both[1].receipt, both[2].receipt, north[1].receipt, south[2].receipt}) == 4


def _wrong_leaf(trial: Trial, front: str, address: str, fake: Certificate) -> None:
    for trust in (trial.tls, fake):
        with ExitStack() as boot:
            endpoint: Final = _stand_in(boot, front, address, 4000, fake)
            trial.read(trial.accounts[0], PAGES[0], mode="tls", trust=trust)
            if trust == trial.tls:
                _rejected_handshake(endpoint)
            else:
                assert docker("wait", endpoint, timeout=15).stdout.strip() == "0", _logs(endpoint)
                first, *handshake, last = _logs(endpoint).splitlines()
                assert first == "listening" and set(handshake) == {"client hello"} and last == "TLS accepted"


def _files(observer: str, trial: Trial) -> tuple[str, ...]:
    return tuple(docker("exec", observer, "cat", f"/records/{a.label}.jsonl").stdout for a in trial.accounts)


def _window(observer: str, trial: Trial) -> None:
    rows: Final = chain.from_iterable(saved.splitlines() for saved in _files(observer, trial))
    starts: Final = (json.loads(line) for line in rows)
    last: Final = max(datetime.fromisoformat(r["started"]) for r in starts if r.get("phase") == "write_ahead")
    wait_for(lambda: time.time() >= last.timestamp() + 60, 70, "all recorded requests to leave the rolling minute")


def _signed_pages(trial: Trial, model: str, observer: str) -> tuple[Attempt, ...]:
    north, south = trial.accounts
    for account in trial.accounts:
        for control in ("audience", "service", "identity"):
            trial.read(account, PAGES[0], mode=control)
        for page in PAGES:
            trial.read(account, page, mode="preflight")
    assert _logs(model).splitlines() == ["listening", "ready"]

    first: Final = tuple((
        trial.read(a, "en-walk"), trial.read(a, "bn-festival"),
        trial.read(a, "mixed-birds", mode="refused", completed=2),
    ) for a in trial.accounts)
    _window(observer, trial)
    second: Final = tuple(chain.from_iterable((
        trial.read(a, "mixed-birds", retry=refused), trial.read(a, "mixed-club"),
    ) for a, (_, _, refused) in zip(trial.accounts, first, strict=True)))
    _window(observer, trial)
    third: Final = tuple(chain.from_iterable((
        trial.read(a, "en-kite"), trial.read(a, "bn-faded"),
    ) for a in trial.accounts))
    _window(observer, trial)
    hold: Final = Hold(model, observer)
    cancelled: Final = trial.read(north, "mixed-birds", mode="cancel", hold=hold)
    expired: Final = trial.read(south, "en-kite", mode="deadline", hold=hold, completed=3)
    resumed: Final = trial.read(south, "en-kite", retry=expired)
    retried: Final = trial.read(north, "mixed-birds", retry=cancelled)
    return (*chain.from_iterable(first), *second, *third, cancelled, expired, resumed, retried)


@pytest.mark.skipif(not READER_REPO, reason="set COMPTECH_GW_READER_REPO to the local Reader repository")
def test_signed_reader_line_budgets_and_receipt_recovery() -> None:
    with TemporaryDirectory(prefix="comptech-gw-test-signed-") as temp, ExitStack() as resources:
        root: Final = Path(temp)
        export_reader(READER_REPO, root / "reader")
        front, address = _network(resources, "front")
        back, model_ip = _network(resources, "models")
        tls: Final = _cert(root / "signin", address, include_loopback=True)
        model_tls: Final = _cert(root / "model", model_ip)
        host: Final = f"{model_ip}:8443"
        caller: Final = _start(resources, "reader", (
            "--network", front, "--entrypoint", PYTHON, "-v", f"{tls.certificate_path}:/front.pem:ro",
            "-e", "COMPTECH_GW_TEST_GATEWAY_CERT=/front.pem", "-e", f"TEST_GATEWAY_IP={address}",
            "-v", f"{root}/reader:/reader:ro", "-w", "/reader",
        ), ("-c", IDLE))
        trial: Final = Trial.load(caller, tls)
        north, south = trial.accounts
        keys: Final = _prepare(root, host, (north.label, south.label))
        model: Final = _stand_in(
            resources, back, model_ip, 8443, model_tls, keys["COMPTECH_GW_MODEL_API_KEY"], crops=trial.crops(),
        )
        observer: Final = _start(resources, "observer", (
            "--network", "none", "--entrypoint", PYTHON, "-v", f"{root}/records:/records:ro",
        ), ("-c", IDLE))
        _isolated(caller, (model_ip, 8443))
        _wrong_leaf(trial, front, address, _cert(root / "impostor", address, include_loopback=True))
        trial.policy(host, model_tls, open_grants=True)
        with ExitStack() as boot:
            gateway: Final = _gateway(boot, front, back, address, tls, keys, caller)
            attempts: Final = _signed_pages(trial, model, observer)
            docker("stop", "-t", "60", gateway)
            logs: Final = _logs(gateway)
            _egress(logs, address, model_ip, connections=1 + sum(a.dispatched for a in attempts))
        saved: Final = _files(observer, trial)
        trial.policy(host, model_tls, open_grants=False)
        with ExitStack() as closed:
            restarted: Final = _gateway(closed, front, back, address, tls, keys, caller)
            for account in trial.accounts:
                trial.read(account, PAGES[0], mode="revoked")
            docker("stop", "-t", "60", restarted)
            after: Final = _logs(restarted)
            _egress(after, address, model_ip, connections=1)
        events: Final = _logs(model)
        check_recovery(trial, attempts, keys, saved, _files(observer, trial), logs + after + events + _logs(caller))
        expected: Final = chain.from_iterable(a.model_events() for a in attempts)
        assert events.splitlines() == ["listening", "ready", *expected, "ready"]
