"""A gateway, a stub model server, a logging name server and a probe on an internal Docker network.

Rules from CLAUDE.md that this file keeps:
- every container and network name begins with ``comptech-gw-test-``;
- no host port is published;
- clean-up removes only the IDs this run created, never by name filter, never ``prune``;
- every wait polls for a condition with a deadline, never a fixed sleep;
- the master key never appears on a command line: it is passed by name
  (``-e LITELLM_MASTER_KEY``) through the docker client's environment, and the
  probe reads it on stdin.
"""

import ipaddress
import json
import os
import random
import secrets
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path

SUPPORT = Path(__file__).resolve().parent / "support"
ISSUER = "https://idp.test.svc/realms/main"  # compared with tokens' iss, never fetched
STACK_KEY = "stack"  # tests.comptech.tokens.rsa_key name for the stack's issuer
READY_LINE = "Application startup complete"
PYTHON = "/app/.venv/bin/python"
CANARY = "comptech-gw-canary.invalid"
# An independent witness: an audit hook of the test's own, added before uvicorn and the
# gateway load, that logs every socket event. It does not rely on the gateway's own
# connection check (egress.py), so that check's blind spots are not the test's.
WITNESS = """
import sys
def witness(event, args):
    if event.startswith("socket.") and event not in ("socket.__new__", "socket.bind"):
        shown = []
        for a in args:
            if hasattr(a, "family"):
                shown.append("family=" + str(int(a.family)))
            else:
                shown.append(repr(a))
        print("comptech-witness: " + event + " " + " ".join(shown), file=sys.stderr, flush=True)
sys.addaudithook(witness)
from uvicorn.main import main
main(["gateway.comptech.main:app"] + sys.argv[1:])
"""
# Docker's default address pools are used up on this shared server, so each test
# network names its own small range. 10.247.0.0/16 is kept for this repository's
# tests; nothing else on the server used it when this was written (12 Dec 2026).
TEST_SUBNET_POOL = ipaddress.ip_network(os.environ.get("COMPTECH_GW_TEST_SUBNET_POOL", "10.247.0.0/16"))


def docker(
    *args: str,
    check: bool = True,
    timeout: float = 300,
    stdin: str | None = None,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        check=check,
        timeout=timeout,
        input=stdin,
        env={**os.environ, **env} if env else None,
    )


def new_name(role: str) -> str:
    return f"comptech-gw-test-{uuid.uuid4().hex[:8]}-{role}"


def create_internal_network(name: str) -> str:
    """Create an internal network on a random free /28 inside TEST_SUBNET_POOL; return its ID."""
    subnets = list(TEST_SUBNET_POOL.subnets(new_prefix=28))
    last_error = ""
    for subnet in random.sample(subnets, k=min(20, len(subnets))):
        result = docker("network", "create", "--internal", "--subnet", str(subnet), name, check=False)
        if result.returncode == 0:
            return result.stdout.strip()
        last_error = result.stderr.strip()
        if "overlap" not in last_error.lower():
            break
    raise RuntimeError(f"could not create the test network {name}: {last_error}")


def wait_for(condition: Callable[[], bool], deadline_seconds: float, what: str) -> None:
    deadline = time.monotonic() + deadline_seconds
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.25)
    raise TimeoutError(f"timed out waiting for {what}")


def make_signin_dir(mode: str = "file", applications=("report-writer", "sql-helper"), limits: dict | None = None,
                    record_mode: str = "file", keep_text: tuple = (), model_host: str = "stub:8000",
                    models: dict | None = None, issuer_changes: dict | None = None) -> Path:
    """A temporary folder holding the stack's key set and sign-in file, to mount at /signin.

    mode "file": keys from /signin/a.json. mode "url": keys from the stub at http://stub:8000/jwks."""
    from tests.comptech.tokens import issuer_entry, jwks, public_jwk, rsa_key, write_signin

    directory = Path(tempfile.mkdtemp(prefix="comptech-gw-test-signin-"))
    entry = issuer_entry("platform-a", ISSUER, "/signin/a.json", applications=list(applications))
    if limits:
        entry["default_limits"] = {**entry["default_limits"], **limits}
    if record_mode == "http":
        entry["record"] = {"url": "http://stub:8000/records-api", "allow_plain_http": True,
                           "token_env": "COMPTECH_GW_RECORD_TOKEN_PLATFORM_A",
                           "key_env": entry["record"]["key_env"], "key_id": "k1"}
    if keep_text:
        entry["application_settings"] = {app: {"keep_text": True} for app in keep_text}
    if mode == "url":
        entry.pop("jwks_file")
        entry.update(jwks_url="http://stub:8000/jwks", allow_plain_http=True)
    entry.update(issuer_changes or {})
    from tests.comptech.tokens import models_section

    write_signin(directory, [entry], {"a.json": jwks(public_jwk(rsa_key(STACK_KEY), "key-1"))},
                 models=models if models is not None else models_section(model_host))
    return directory


def run_once(
    image: str,
    args: list[str],
    command: list[str],
    *,
    timeout: float = 180,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess:
    """Run a named container to the end, wait for it, return its exit code and output, and always remove it."""
    name = new_name("once")
    cid = ""
    try:
        cid = docker("run", "-d", "--name", name, *args, image, *command, env=env).stdout.strip()
        code = docker("wait", cid, timeout=timeout).stdout.strip()
        logs = docker("logs", cid, check=False)
        return subprocess.CompletedProcess(["docker", "run", name], int(code), logs.stdout, logs.stderr)
    finally:
        docker("rm", "-f", cid or name, check=False)


class Stack:
    def __init__(
        self,
        image: str,
        *,
        user: str | None = None,
        config: Path | None = None,
        extra_env: dict[str, str] | None = None,
        command: list[str] | None = None,
        witness: bool = False,
        expect_ready: bool = True,
        signin_mode: str = "file",
        limits: dict | None = None,
        record_mode: str = "file",
        keep_text: tuple = (),
        models: dict | None = None,
        issuer_changes: dict | None = None,
    ) -> None:
        """command: uvicorn arguments in place of the image's CMD.
        witness: start the gateway under the test's own audit hook (WITNESS).
        expect_ready: when False, only wait until the gateway answers at all (a gateway
        that must refuse to serve)."""
        self.image = image
        self.command = command or []
        self.witness = witness
        self.expect_ready = expect_ready
        self.signin_mode = signin_mode
        self.limits = limits
        self.record_mode = record_mode
        self.keep_text = keep_text
        self.models = models  # the rules file's models section (step 5); local-model on host stub when None
        self.issuer_changes = issuer_changes
        self.record_key = secrets.token_urlsafe(32)
        self.records_dir: Path | None = None  # mounted at /records, writable
        self.signin_dir: Path | None = None  # made when the stack starts, removed when it closes
        self.user = user
        self.config = config
        self.extra_env = extra_env or {}
        self.run_id = uuid.uuid4().hex[:8]
        self.prefix = f"comptech-gw-test-{self.run_id}"
        self.master_key = secrets.token_urlsafe(32)
        self.containers: list[str] = []
        self.networks: list[str] = []
        self.stub = ""
        self.dns = ""
        self.gateway = ""

    # ----- life cycle -----
    def __enter__(self) -> "Stack":
        try:
            self._start()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _start(self) -> None:
        self.signin_dir = make_signin_dir(self.signin_mode, limits=self.limits, record_mode=self.record_mode,
                                          keep_text=self.keep_text, models=self.models,
                                          issuer_changes=self.issuer_changes)
        self.records_dir = Path(tempfile.mkdtemp(prefix="comptech-gw-test-records-"))
        self.records_dir.chmod(0o733)  # the gateway's user can write; listing is not needed
        self.networks.append(create_internal_network(f"{self.prefix}-net"))
        self.stub = self._run(
            "stub",
            # "relay": a second name for the stub, standing in for a relay to a hosted model (step 5).
            ["--network-alias", "stub", "--network-alias", "relay", "-v", f"{SUPPORT}:/support:ro", "-v", f"{self.signin_dir}:/signin:ro",
             "--entrypoint", PYTHON],
            ["/support/stub_model.py"],
        )
        self.dns = self._run(
            "dns",
            ["--user", "0", "-v", f"{SUPPORT}:/support:ro", "--entrypoint", PYTHON],
            ["/support/dns_logger.py"],
        )
        wait_for(lambda: "dns-logger: ready" in docker("logs", self.dns, check=False).stdout, 60, "the name-server logger")
        wait_for(lambda: self.probe("GET", "http://127.0.0.1:8000/health")["status"] == 200, 60, "the stub model server")
        args = [
            "--network-alias", "gateway",
            "--dns", self._ip(self.dns),
            "-e", "LITELLM_MASTER_KEY",
            "-e", "COMPTECH_GW_MODEL_API_BASE=http://stub:8000/v1",
            "-e", "COMPTECH_GW_MODEL_API_KEY=none",
            "-e", "COMPTECH_GW_EGRESS_LOG=all",
            "-e", "COMPTECH_GW_SIGNIN_FILE=/signin/signin.yaml",
            "-v", f"{self.signin_dir}:/signin:ro",
            "-e", "COMPTECH_GW_RECORD_KEY_PLATFORM_A",
            "-e", "COMPTECH_GW_RECORD_TOKEN_PLATFORM_A",
            "-v", f"{self.records_dir}:/records",
        ]
        if self.user:
            args += ["--user", self.user]
        if self.config:
            args += ["-v", f"{self.config}:/config/config.yaml:ro", "-e", "CONFIG_FILE_PATH=/config/config.yaml"]
        for name, value in self.extra_env.items():
            args += ["-e", f"{name}={value}"]
        command = list(self.command)  # empty: the image's own CMD
        if self.witness:
            args += ["--entrypoint", PYTHON]
            command = ["-c", WITNESS, *(command or ["--host", "0.0.0.0", "--port", "4000", "--loop", "asyncio"])]
        self.gateway = self._run("gw", args, command, env={
            "LITELLM_MASTER_KEY": self.master_key,
            "COMPTECH_GW_RECORD_KEY_PLATFORM_A": self.record_key,
            "COMPTECH_GW_RECORD_TOKEN_PLATFORM_A": "record-token-" + self.run_id + "x" * 8,
        })
        if not self.expect_ready:
            wait_for(lambda: self.gateway_call("GET", "/health/readiness")["status"] != -1, 240, "the gateway to answer")
            return
        wait_for(self._gateway_ready_or_dead, 240, "the gateway to start")
        if READY_LINE not in self.logs():
            raise RuntimeError("the gateway stopped during start-up:\n" + self.logs()[-4000:])
        wait_for(lambda: self.gateway_call("GET", "/health/readiness")["status"] == 200, 60, "the gateway to answer")

    def _run(self, role: str, args: list[str], command: list[str], env: Mapping[str, str] | None = None) -> str:
        """Start a container. Its exact name is recorded first, so clean-up finds it even if docker run fails."""
        name = f"{self.prefix}-{role}"
        self.containers.append(name)
        docker("run", "-d", "--name", name, "--network", self.networks[0], *args, self.image, *command, env=env)
        return name

    def _gateway_ready_or_dead(self) -> bool:
        if READY_LINE in self.logs():
            return True
        state = docker("inspect", "-f", "{{.State.Running}}", self.gateway, check=False).stdout.strip()
        return state != "true"

    def close(self) -> None:
        """Remove what this run created, by exact name or ID. Report anything that could not be removed."""
        failures = []
        for name in reversed(self.containers):  # exact names, never a filter
            result = docker("rm", "-f", name, check=False)
            if result.returncode != 0 and "No such container" not in result.stderr:
                failures.append(f"container {name}: {result.stderr.strip()}")
        for net in self.networks:
            result = docker("network", "rm", net, check=False)
            if result.returncode != 0 and "not found" not in result.stderr:
                failures.append(f"network {net}: {result.stderr.strip()}")
        if self.signin_dir is not None:
            shutil.rmtree(self.signin_dir, ignore_errors=True)
        if self.records_dir is not None:
            self.records_dir.chmod(0o733)
            shutil.rmtree(self.records_dir, ignore_errors=True)
        if failures:
            raise RuntimeError("clean-up left things behind: " + "; ".join(failures))

    # ----- use -----
    def logs(self) -> str:
        result = docker("logs", self.gateway, check=False)
        return result.stdout + result.stderr

    def probe_many(self, requests: list[dict]) -> list[dict]:
        result = docker("exec", "-i", self.stub, PYTHON, "/support/probe.py", stdin=json.dumps(requests), check=False)
        if result.returncode != 0:
            return [{"status": -1, "body": result.stderr[-2000:], "headers": {}} for _ in requests]
        return json.loads(result.stdout)

    def probe(self, method: str, url: str, body: object | None = None, token: str = "", headers: dict | None = None) -> dict:
        payload = json.dumps(body) if body is not None else None
        return self.probe_many([{"method": method, "url": url, "body": payload, "token": token, "headers": headers}])[0]

    def token(self, app: str = "report-writer", **kwargs) -> str:
        """A valid token from the stack's own issuer (see tests.comptech.tokens.make_token)."""
        from tests.comptech.tokens import make_token, rsa_key

        return make_token(rsa_key(STACK_KEY), kwargs.pop("kid", "key-1"), ISSUER, app=app, **kwargs)

    def gateway_request(
        self, method: str, path: str, body: object | None = None, token: str | None = None, headers: dict | None = None
    ) -> dict:
        """One request for probe_many(): a valid application token unless another token is given."""
        return {
            "method": method,
            "url": f"http://gateway:4000{path}",
            "body": json.dumps(body) if body is not None else None,
            "token": self.token() if token is None else token,
            "headers": headers,
        }

    def gateway_call(
        self, method: str, path: str, body: object | None = None, token: str | None = None, headers: dict | None = None
    ) -> dict:
        return self.probe_many([self.gateway_request(method, path, body, token, headers)])[0]

    @staticmethod
    def _ip(container: str) -> str:
        fmt = "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}"
        return docker("inspect", "-f", fmt, container).stdout.strip()

    def stub_ip(self) -> str:
        return self._ip(self.stub)

    def dns_queries(self) -> list[str]:
        """Names the gateway asked for that Docker's own name server could not answer."""
        out = docker("logs", self.dns, check=False).stdout
        return [l.split("dns-query: ", 1)[1] for l in out.splitlines() if l.startswith("dns-query: ")]

    def send_canary(self) -> None:
        """Look up a made-up name from the gateway container and wait until the logger has seen it.

        Proves the logger was alive and that Docker passes unknown names on to it."""
        code = f"import socket\ntry:\n    socket.getaddrinfo({CANARY!r}, 80)\nexcept OSError:\n    pass\n"
        docker("exec", self.gateway, PYTHON, "-c", code, check=False)
        wait_for(lambda: CANARY in self.dns_queries(), 30, "the canary lookup to reach the name-server logger")

    def stub_counts(self) -> dict[str, int]:
        """How many requests each path of the stub model server has received."""
        return json.loads(self.probe("GET", "http://127.0.0.1:8000/counts")["body"])

    def record_entries(self) -> list[dict]:
        """Every entry the file keeper wrote for platform-a, or the stub's HTTP keeper stored."""
        if self.record_mode == "http":
            return json.loads(self.probe("GET", "http://127.0.0.1:8000/records-api")["body"])
        # The file is private to the gateway's user (mode 0600): read it as that user, through the running
        # gateway, or through a short-lived container once the gateway has stopped.
        running = docker("inspect", "-f", "{{.State.Running}}", self.gateway, check=False).stdout.strip() == "true"
        if running:
            result = docker("exec", self.gateway, "cat", "/records/platform-a.jsonl", check=False)
        else:
            result = run_once(self.image, ["--network", "none", "--user", "65532", "-v", f"{self.records_dir}:/records:ro",
                                           "--entrypoint", "cat"], ["/records/platform-a.jsonl"], timeout=60)
        if result.returncode != 0:
            return []
        return [json.loads(line) for line in result.stdout.splitlines() if line.strip()]

    def stub_seen_authorization(self) -> list[str]:
        """Every Authorization header the stub model server has received."""
        return json.loads(self.probe("GET", "http://127.0.0.1:8000/seen")["body"])

    def stub_control(self, setting: str) -> None:
        """Change the stub: "hang-jwks"/"serve-jwks" for /jwks; "fail-chat"/"slow-chat"/"echo-fail-chat"/"serve-chat" for model calls;
        "records-flaky"/"records-steady" for the stub's HTTP record keeper."""
        assert self.probe("POST", f"http://127.0.0.1:8000/control/{setting}", {})["status"] == 200

    def wait_until_serving(self) -> None:
        """LiteLLM pauses a model for a few seconds after it fails; wait until a plain call works again."""
        chat = {"model": "local-model", "messages": [{"role": "user", "content": "hello"}]}
        wait_for(lambda: self.gateway_call("POST", "/v1/chat/completions", chat)["status"] == 200, 60, "the model to serve again")

    def witness_lines(self) -> list[str]:
        """The test's own record of every socket event (WITNESS)."""
        return [l.split("comptech-witness: ", 1)[1] for l in self.logs().splitlines() if "comptech-witness: " in l]

    def egress_lines(self) -> list[str]:
        """The gateway's own connection record (gateway/comptech/egress.py, COMPTECH_GW_EGRESS_LOG=all)."""
        return [l.split("comptech-egress: ", 1)[1] for l in self.logs().splitlines() if "comptech-egress: " in l]
