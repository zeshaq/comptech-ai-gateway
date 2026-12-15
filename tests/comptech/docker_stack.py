"""A gateway, a stub model server, a logging name server and a probe on an internal Docker network.

Rules from CLAUDE.md that this file keeps:
- every container and network name begins with ``comptech-gw-test-``;
- no host port is published;
- clean-up removes only the IDs this run created, never by name filter, never ``prune``;
- every wait polls for a condition with a deadline, never a fixed sleep;
- the master key never appears on a command line: it is passed by name
  (``-e COMPTECH_GW_MASTER_KEY``) through the docker client's environment, and the
  probe reads it on stdin.
"""

import ipaddress
import json
import re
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

from gateway.comptech.logs import OWN_PREFIXES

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


def create_internal_network(name: str, isolated: bool = False) -> str:
    """Create an internal network on a random free /28 inside TEST_SUBNET_POOL; return its ID.
    isolated: the server itself gets no address on it either (step 6, the models network)."""
    subnets = list(TEST_SUBNET_POOL.subnets(new_prefix=28))
    options = ["--ipv6=false"] + (["-o", "com.docker.network.bridge.gateway_mode_ipv4=isolated"] if isolated else [])
    last_error = ""
    for subnet in random.sample(subnets, k=min(20, len(subnets))):
        result = docker("network", "create", "--internal", *options, "--subnet", str(subnet), name, check=False)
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


# The engine's name, and its maker's (plan-no-litellm-name.md, point 3). The same two exceptions as logs.py's,
# and no other:
# - in a refusal to start ("Comptech AI Gateway will not start:" and its "- " lines), a setting an operator gave
#   (LITELLM_..., in capitals) may be named, so it can be removed;
# - the gateway's own security lines (logs.OWN_PREFIXES, written by logs.own_line) show a refused name or a
#   caller's name exactly.
_ENGINE_NAME = re.compile(r"litellm|berri|\[engine\]", re.IGNORECASE)
_OPERATOR_SETTING = re.compile(r"LITELLM_[A-Z_]+")
REFUSAL_HEADER = "Comptech AI Gateway will not start:"


def engine_name_lines(text: str) -> list[str]:
    """Lines of a gateway's log that show the engine's name, or that the last line of defence had to change."""
    shown, in_refusal = [], False
    for line in text.splitlines():
        if line.startswith(REFUSAL_HEADER):
            in_refusal = True
        elif not (in_refusal and line.startswith("- ")):
            in_refusal = False
        if line.startswith(OWN_PREFIXES):
            continue
        searched = _OPERATOR_SETTING.sub("", line) if in_refusal else line
        if _ENGINE_NAME.search(searched):
            shown.append(line)
    return shown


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
        forwarding_off: bool = True,
        expect_stop: bool = False,
    ) -> None:
        """command: uvicorn arguments in place of the image's CMD.
        witness: start the gateway under the test's own audit hook (WITNESS).
        expect_ready: when False, only wait until the gateway answers at all (a gateway
        that must refuse to serve).
        forwarding_off: start the gateway with --sysctl net.ipv4.ip_forward=0 (step 6).
        expect_stop: wait only until the gateway's container has stopped (a gateway that must refuse to start)."""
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
        self.forwarding_off = forwarding_off
        self.expect_stop = expect_stop
        self.gateway_args: list[str] = []  # more docker run settings for the gateway (TwoNetworkStack: the stack file's)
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
        self.caller = ""  # the container that calls the gateway: the stub here, a caller on the front network in step 6
        self.gateway_url = "http://gateway:4000"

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
        self.caller = self.stub
        wait_for(lambda: self.probe("GET", "http://127.0.0.1:8000/health")["status"] == 200, 60, "the stub model server")
        self._start_gateway(["--network", self.networks[0], "--network-alias", "gateway", "--dns", self._ip(self.dns)],
                            "http://stub:8000/v1", {"COMPTECH_GW_MODEL_API_KEY": "none"})

    def _start_gateway(self, network_args: list[str], api_base: str, more_env: Mapping[str, str]) -> None:
        """Start the gateway on these networks, calling the model at api_base; wait until it serves."""
        args = [
            *network_args,
            # A gateway on two networks checks that it forwards nothing (step 6).
            *(["--sysctl", "net.ipv4.ip_forward=0"] if self.forwarding_off else []),
            *self.gateway_args,
            "-e", "COMPTECH_GW_MASTER_KEY",
            "-e", f"COMPTECH_GW_MODEL_API_BASE={api_base}",
            "-e", "COMPTECH_GW_MODEL_API_KEY",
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
            "COMPTECH_GW_MASTER_KEY": self.master_key,
            "COMPTECH_GW_RECORD_KEY_PLATFORM_A": self.record_key,
            "COMPTECH_GW_RECORD_TOKEN_PLATFORM_A": "record-token-" + self.run_id + "x" * 8,
            **more_env,
        }, network_args=[])
        if self.expect_stop:
            wait_for(lambda: docker("inspect", "-f", "{{.State.Running}}", self.gateway, check=False).stdout.strip() != "true",
                     240, "the gateway to stop")
            return
        if not self.expect_ready:
            wait_for(lambda: self.gateway_call("GET", "/health/readiness")["status"] != -1, 240, "the gateway to answer")
            return
        wait_for(self._gateway_ready_or_dead, 240, "the gateway to start")
        if READY_LINE not in self.logs():
            raise RuntimeError("the gateway stopped during start-up:\n" + self.logs()[-4000:])
        wait_for(lambda: self.gateway_call("GET", "/health/readiness")["status"] == 200, 60, "the gateway to answer")

    def _run(self, role: str, args: list[str], command: list[str], env: Mapping[str, str] | None = None,
             network_args: list[str] | None = None, image: str | None = None) -> str:
        """Start a container. Its exact name is recorded first, so clean-up finds it even if docker run fails.
        network_args: where it is attached (the stack's first network when None; [] when args say)."""
        name = f"{self.prefix}-{role}"
        self.containers.append(name)
        network_args = ["--network", self.networks[0]] if network_args is None else network_args
        docker("run", "-d", "--name", name, *network_args, *args, image or self.image, *command, env=env)
        return name

    def _gateway_ready_or_dead(self) -> bool:
        if READY_LINE in self.logs():
            return True
        state = docker("inspect", "-f", "{{.State.Running}}", self.gateway, check=False).stdout.strip()
        return state != "true"

    def close(self) -> None:
        """Remove what this run created, by exact name or ID. Report anything that could not be removed.
        First, the gateway's whole log (both streams) must not show the engine's name: every image test that
        starts a gateway checks this (plan-no-litellm-name.md, point 3)."""
        failures = []
        if self.gateway:
            log = self.logs()
            shown = engine_name_lines(log)
            if not log.strip():
                failures.append("the gateway's log is empty, so the search for the engine's name proves nothing")
            if shown:
                failures.append("the gateway's log shows the engine's name: " + " | ".join(shown[:5]))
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
            raise RuntimeError("clean-up found problems: " + "; ".join(failures))

    # ----- use -----
    def logs(self) -> str:
        result = docker("logs", self.gateway, check=False)
        return result.stdout + result.stderr

    def probe_many(self, requests: list[dict], via: str | None = None) -> list[dict]:
        """Send requests from inside a container: the stub unless via names another."""
        result = docker("exec", "-i", via or self.stub, PYTHON, "/support/probe.py", stdin=json.dumps(requests), check=False)
        if result.returncode != 0:
            return [{"status": -1, "body": result.stderr[-2000:], "headers": {}} for _ in requests]
        return json.loads(result.stdout)

    def probe(self, method: str, url: str, body: object | None = None, token: str = "", headers: dict | None = None,
              via: str | None = None) -> dict:
        payload = json.dumps(body) if body is not None else None
        return self.probe_many([{"method": method, "url": url, "body": payload, "token": token, "headers": headers}], via=via)[0]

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
            "url": f"{self.gateway_url}{path}",
            "body": json.dumps(body) if body is not None else None,
            "token": self.token() if token is None else token,
            "headers": headers,
        }

    def gateway_call(
        self, method: str, path: str, body: object | None = None, token: str | None = None, headers: dict | None = None
    ) -> dict:
        return self.probe_many([self.gateway_request(method, path, body, token, headers)], via=self.caller)[0]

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

    def stub_seen_requests(self) -> list[dict]:
        """Every model call the stub received: path, headers and body (what the model server saw)."""
        return json.loads(self.probe("GET", "http://127.0.0.1:8000/seen-requests")["body"])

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


# ----- step 6: two networks, the model server reachable only through the gateway -----
ROOT = Path(__file__).resolve().parents[2]
MODEL_SERVER = ROOT / "model-server"
COMPOSE_FILE = MODEL_SERVER / "compose.yaml"
IDLE = "import signal\nsignal.pause()\n"  # a container that waits, to run probes in; not a timed wait


def network_subnet(network: str) -> ipaddress.IPv4Network:
    return ipaddress.ip_network(docker("network", "inspect", "-f", "{{range .IPAM.Config}}{{.Subnet}}{{end}}", network).stdout.strip())


def compose_service(name: str) -> dict:
    """One service of model-server/compose.yaml, so that the tests run the containers exactly as the stack does."""
    import yaml

    return yaml.safe_load(COMPOSE_FILE.read_text())["services"][name]


def vllm_settings() -> dict:
    return compose_service("model")


def hardened_args(service: dict) -> list[str]:
    """docker run settings for a service's user, file system, powers and limits, as the stack file sets them."""
    args = ["--cap-drop", "ALL", "--security-opt", "no-new-privileges:true"]
    if service.get("read_only"):
        args.append("--read-only")
    args += [a for tmpfs in service.get("tmpfs", []) for a in ("--tmpfs", tmpfs)]
    for key, flag in (("user", "--user"), ("shm_size", "--shm-size"), ("mem_limit", "--memory"), ("cpus", "--cpus"),
                      ("pids_limit", "--pids-limit")):
        if key in service:
            args += [flag, str(service[key])]
    return args


def server_addresses() -> dict[str, str]:
    """The server's own addresses that a container might try: docker0's, and its main one (reading only)."""
    found = {}
    docker0 = subprocess.run(["ip", "-4", "-o", "addr", "show", "docker0"], capture_output=True, text=True).stdout.split()
    if "inet" in docker0:
        found["docker0"] = docker0[docker0.index("inet") + 1].split("/")[0]
    route = subprocess.run(["ip", "-4", "route", "get", "1.1.1.1"], capture_output=True, text=True).stdout.split()
    if "src" in route:
        found["main"] = route[route.index("src") + 1]
    return found


def no_route(results: list[str]) -> bool:
    """True only when every attempt ended with no route, no such address family, a silent drop or a failed
    lookup. "refused" means a machine answered: there is a route, so it does not count."""
    return all(r == "timeout" or r.startswith(("unreachable:", "lookup failed:")) for r in results)


def vllm_run(weights_volume: str = "comptech-gw-weights") -> tuple[list[str], list[str], str]:
    """docker run settings, command and image for vLLM as the stack file runs it: its entry point (the key and
    weights check, then vllm serve), user, limits, settings and files, and the GPU through CDI. The key is
    passed by name (VLLM_API_KEY in the docker client's environment)."""
    service = vllm_settings()
    args = hardened_args(service)
    args += [a for device in service["devices"] for a in ("--device", device)]
    for name, value in service["environment"].items():
        args += ["-e", "VLLM_API_KEY"] if name == "VLLM_API_KEY" else ["-e", f"{name}={value}"]
    for volume in service["volumes"]:
        source, target, mode = volume.split(":")
        source = weights_volume if source == "comptech-gw-weights" else str(MODEL_SERVER / source.removeprefix("./"))
        args += ["-v", f"{source}:{target}:{mode}"]
    entrypoint = service["entrypoint"]
    args += ["--entrypoint", entrypoint[0]]
    return args, [*entrypoint[1:], *service["command"]], service["image"]


class TwoNetworkStack(Stack):
    """The stack of model-server/compose.yaml, in test form.

    - "front": internal. The gateway and a caller container (``self.caller``) that sends every gateway call.
    - "models": internal and isolated. The gateway and the model server, nothing else.
    - The model server (the stub, or vLLM with model="vllm") is on "models" only, at a fixed address
      (``self.model_ip``) that the gateway's settings and the rules file name. No name server logger.
    - The gateway runs with the stack file's settings: read-only, limits, and listening on its front address only.
    - The key between the gateway and the model server is a random one, passed by name.
    """

    def __init__(self, image: str, *, model: str = "stub", weights_volume: str = "comptech-gw-weights",
                 model_key: str | None = None, **kwargs) -> None:
        super().__init__(image, **kwargs)
        self.model = model
        self.weights_volume = weights_volume
        self.model_key = model_key if model_key is not None else secrets.token_urlsafe(32)
        self.front_net = self.models_net = ""
        self.model_ip = self.gateway_front_ip = self.gateway_models_ip = ""
        self.model_container = ""
        self.gateway_args = hardened_args(compose_service("gateway"))

    def _start(self) -> None:
        self.networks.append(create_internal_network(f"{self.prefix}-front"))
        self.networks.append(create_internal_network(f"{self.prefix}-models", isolated=True))
        self.front_net, self.models_net = self.networks
        front_hosts, model_hosts = list(network_subnet(self.front_net).hosts()), list(network_subnet(self.models_net).hosts())
        self.gateway_front_ip, self.gateway_models_ip, self.model_ip = str(front_hosts[9]), str(model_hosts[9]), str(model_hosts[10])
        self.signin_dir = make_signin_dir(self.signin_mode, limits=self.limits, record_mode=self.record_mode,
                                          keep_text=self.keep_text, model_host=f"{self.model_ip}:8000", models=self.models,
                                          issuer_changes=self.issuer_changes)
        self.records_dir = Path(tempfile.mkdtemp(prefix="comptech-gw-test-records-"))
        self.records_dir.chmod(0o733)
        on_models = ["--network", f"name={self.models_net},ip={self.model_ip}"]
        if self.model == "stub":
            self.stub = self._run("stub", ["-v", f"{SUPPORT}:/support:ro", "--entrypoint", PYTHON], ["/support/stub_model.py"],
                                  network_args=on_models)
            self.model_container = self.stub
            wait_for(lambda: self.probe("GET", "http://127.0.0.1:8000/health")["status"] == 200, 60, "the stub model server")
        else:
            self.model_container = self._start_vllm(on_models)
        self.caller = self._run("caller", ["-v", f"{SUPPORT}:/support:ro", "--entrypoint", PYTHON], ["-c", IDLE],
                                network_args=["--network", self.front_net])
        self.gateway_url = f"http://{self.gateway_front_ip}:4000"
        if not self.command:  # the stack file's command, with this run's front address
            self.command = [self.gateway_front_ip if part == "10.248.0.10" else part
                            for part in compose_service("gateway")["command"]]
        self._start_gateway(
            ["--network", f"name={self.front_net},ip={self.gateway_front_ip}",
             "--network", f"name={self.models_net},ip={self.gateway_models_ip}"],
            f"http://{self.model_ip}:8000/v1", {"COMPTECH_GW_MODEL_API_KEY": self.model_key},
        )

    def _start_vllm(self, network_args: list[str]) -> str:
        """vLLM as the stack file runs it (vllm_run). Returns at once; vLLM loads the model later."""
        args, command, image = vllm_run(self.weights_volume)
        return self._run("model", args, command, env={"VLLM_API_KEY": self.model_key}, network_args=network_args, image=image)

    # ----- use -----
    def connect_from(self, container: str, attempts: list) -> list[str]:
        """Try connections and lookups from a fresh process inside container (support/connect_probe.py)."""
        python = "python3" if container == self.model_container and self.model != "stub" else PYTHON
        script = (SUPPORT / "connect_probe.py").read_text()
        result = docker("exec", "-i", container, python, "-c", script, stdin=json.dumps(attempts), timeout=120)
        return json.loads(result.stdout)

    def inspect(self, container: str) -> dict:
        return json.loads(docker("inspect", container).stdout)[0]

    def network(self, network: str) -> dict:
        return json.loads(docker("network", "inspect", network).stdout)[0]

    def bridge_address(self, network: str) -> str:
        """The server's own address on a network: Docker's gateway address for it ("" when isolated)."""
        return docker("network", "inspect", "-f", "{{range .IPAM.Config}}{{.Gateway}}{{end}}", network).stdout.strip()

    def model_logs(self) -> str:
        """Both of the model server's output streams."""
        result = docker("logs", self.model_container, check=False)
        return result.stdout + result.stderr


class ComposeStack:
    """model-server/compose.yaml itself, started with docker compose: with the stub model server in vLLM's place
    (model="stub"), or with vLLM itself on the GPU (model="vllm").

    A second file (written here, for this run only) changes only what a test run must: every name (to
    comptech-gw-test-...), the two networks' ranges (free ones from the tests' pool), the fixed addresses that
    follow from them, and the gateway's rules file and records folder. With the stub, also the model service's
    image, entry point and files (the stub needs no GPU, weights or check). With vLLM, nothing else of the model
    service changes: its image, entry point and check, files, GPU through CDI, health check and settings are the
    stack file's own, and it reads the real weights volume (read-only, as the stack file mounts it). Everything
    else (internal and isolated networks, no published port, read-only, powers, limits, the gateway's command and
    forwarding setting) is the stack file's own.
    Secrets come from this process's environment by name, never a file; the stack's own .env is not read.
    Clean-up is "docker compose down" for this run's own project name, which removes that project's containers and
    networks only; no volume is made (both of the stack file's volumes are renamed and left unused).
    """

    def __init__(self, image: str, model: str = "stub", weights_volume: str = "comptech-gw-weights") -> None:
        self.image = image
        self.model_kind = model
        self.weights_volume = weights_volume
        self.run_id = uuid.uuid4().hex[:8]
        self.prefix = f"comptech-gw-test-{self.run_id}"
        self.master_key = secrets.token_urlsafe(32)
        self.model_key = secrets.token_urlsafe(32)
        self.record_key = secrets.token_urlsafe(32)
        self.folder = Path(tempfile.mkdtemp(prefix="comptech-gw-test-compose-"))
        self.signin_dir: Path | None = None
        self.records_dir: Path | None = None
        self.gateway, self.model, self.caller = f"{self.prefix}-gateway", f"{self.prefix}-model", f"{self.prefix}-caller"
        self.front_net, self.models_net = f"{self.prefix}-front", f"{self.prefix}-models"
        self.started = False

    def _env(self) -> dict[str, str]:
        return {**os.environ, "COMPTECH_GW_IMAGE": self.image, "COMPTECH_GW_MASTER_KEY": self.master_key,
                "COMPTECH_GW_MODEL_API_KEY": self.model_key, "COMPTECH_GW_RECORD_KEY_PLATFORM_A": self.record_key,
                "COMPTECH_GW_SIGNIN_DIR": str(self.signin_dir)}

    def compose(self, *args: str, check: bool = True, timeout: float = 600) -> subprocess.CompletedProcess:
        command = ["docker", "compose", "-p", self.prefix, "--env-file", str(self.folder / "empty.env"),
                   "-f", str(COMPOSE_FILE), "-f", str(self.folder / "test.yaml"), *args]
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, env=self._env())
        if check and result.returncode != 0:
            raise RuntimeError(f"docker compose {' '.join(args)} failed:\n{result.stderr[-4000:]}")
        return result

    def _free_subnets(self) -> tuple[ipaddress.IPv4Network, ipaddress.IPv4Network]:
        used = []
        for network in docker("network", "ls", "-q").stdout.split():
            subnets = docker("network", "inspect", "-f", "{{range .IPAM.Config}}{{.Subnet}} {{end}}", network, check=False).stdout.split()
            used += [ipaddress.ip_network(s) for s in subnets if "." in s]
        free = [s for s in TEST_SUBNET_POOL.subnets(new_prefix=28) if not any(s.overlaps(u) for u in used)]
        first, second = random.sample(free, k=2)
        return first, second

    def _override(self, front: ipaddress.IPv4Network, models: ipaddress.IPv4Network) -> str:
        """The second compose file. !override replaces a value of the stack file; !reset removes it."""
        import yaml

        class Tagged:
            def __init__(self, tag: str, value: object) -> None:
                self.tag, self.value = tag, value

        def represent(dumper: yaml.SafeDumper, data: Tagged):
            if isinstance(data.value, dict):
                return dumper.represent_mapping(data.tag, data.value)
            return dumper.represent_sequence(data.tag, data.value)

        class Dumper(yaml.SafeDumper):
            pass

        Dumper.add_representer(Tagged, represent)
        front_hosts, model_hosts = list(front.hosts()), list(models.hosts())
        self.gateway_front_ip, self.gateway_models_ip, self.model_ip = str(front_hosts[9]), str(model_hosts[9]), str(model_hosts[10])
        command = [self.gateway_front_ip if part == "10.248.0.10" else part for part in compose_service("gateway")["command"]]
        override = {
            "services": {
                "gateway": {
                    "container_name": self.gateway,
                    "env_file": Tagged("!reset", []),
                    "command": Tagged("!override", command),
                    "environment": {
                        "COMPTECH_GW_MASTER_KEY": "${COMPTECH_GW_MASTER_KEY}",
                        "COMPTECH_GW_RECORD_KEY_PLATFORM_A": "${COMPTECH_GW_RECORD_KEY_PLATFORM_A}",
                        "COMPTECH_GW_MODEL_API_BASE": f"http://{self.model_ip}:8000/v1",
                        "COMPTECH_GW_EGRESS_LOG": "all",
                    },
                    "volumes": Tagged("!override", [f"{self.signin_dir}:/signin:ro", f"{self.records_dir}:/records"]),
                    "networks": {"front": {"ipv4_address": self.gateway_front_ip},
                                 "models": {"ipv4_address": self.gateway_models_ip}},
                },
                "model": {
                    "container_name": self.model,
                    "image": self.image,
                    "entrypoint": Tagged("!override", [PYTHON, "/support/stub_model.py"]),
                    "command": Tagged("!reset", []),
                    "devices": Tagged("!reset", []),
                    "volumes": Tagged("!override", [f"{SUPPORT}:/support:ro"]),
                    "healthcheck": {"disable": True},
                    "networks": {"models": {"ipv4_address": self.model_ip}},
                } if self.model_kind == "stub" else {
                    "container_name": self.model,
                    "networks": {"models": {"ipv4_address": self.model_ip}},
                },
            },
            "networks": {
                "front": {"name": self.front_net, "ipam": Tagged("!override", {"config": [{"subnet": str(front)}]})},
                "models": {"name": self.models_net, "ipam": Tagged("!override", {"config": [{"subnet": str(models)}]})},
            },
            "volumes": {"comptech-gw-weights": {"name": f"{self.prefix}-weights-unused" if self.model_kind == "stub"
                                                else self.weights_volume},
                        "comptech-gw-records": {"name": f"{self.prefix}-records-unused"}},
        }
        return yaml.dump(override, Dumper=Dumper, sort_keys=False)

    def __enter__(self) -> "ComposeStack":
        try:
            self.signin_dir = make_signin_dir("file", model_host="MODEL_HOST_PLACEHOLDER")
            self.records_dir = Path(tempfile.mkdtemp(prefix="comptech-gw-test-records-"))
            self.records_dir.chmod(0o733)
            (self.folder / "empty.env").write_text("")
            front, models = self._free_subnets()
            (self.folder / "test.yaml").write_text(self._override(front, models))
            rules = self.signin_dir / "signin.yaml"
            rules.write_text(rules.read_text().replace("MODEL_HOST_PLACEHOLDER", f"{self.model_ip}:8000"))
            self.started = True
            self.compose("up", "-d", "--no-build", "--pull", "never")
            docker("run", "-d", "--name", self.caller, "--network", self.front_net, "-v", f"{SUPPORT}:/support:ro",
                   "--entrypoint", PYTHON, self.image, "-c", IDLE)
            wait_for(lambda: READY_LINE in self.logs() or self._gateway_stopped(), 240, "the gateway to start")
            if READY_LINE not in self.logs():
                raise RuntimeError("the gateway stopped during start-up:\n" + self.logs()[-4000:])
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def model_health(self) -> str:
        """The model service's state from its health check: starting, healthy or unhealthy."""
        return docker("inspect", "-f", "{{if .State.Health}}{{.State.Health.Status}}{{end}}", self.model, check=False).stdout.strip()

    def _gateway_stopped(self) -> bool:
        return docker("inspect", "-f", "{{.State.Running}}", self.gateway, check=False).stdout.strip() != "true"

    def logs(self) -> str:
        result = docker("logs", self.gateway, check=False)
        return result.stdout + result.stderr

    def close(self) -> None:
        failures = []
        if self.started:
            log = self.logs()
            shown = engine_name_lines(log)
            if not log.strip():
                failures.append("the gateway's log is empty, so the search for the engine's name proves nothing")
            if shown:
                failures.append("the gateway's log shows the engine's name: " + " | ".join(shown[:5]))
        result = docker("rm", "-f", self.caller, check=False)
        if result.returncode != 0 and "No such container" not in result.stderr:
            failures.append(f"container {self.caller}: {result.stderr.strip()}")
        if self.started:
            result = self.compose("down", "--timeout", "30", check=False)  # this project's containers and networks only
            if result.returncode != 0:
                failures.append(f"docker compose down: {result.stderr.strip()[-2000:]}")
        for path in (self.signin_dir, self.records_dir, self.folder):
            if path is not None:
                if path == self.records_dir:
                    path.chmod(0o733)
                shutil.rmtree(path, ignore_errors=True)
        if failures:
            raise RuntimeError("clean-up left things behind: " + "; ".join(failures))

    def connect_from(self, container: str, attempts: list) -> list[str]:
        script = (SUPPORT / "connect_probe.py").read_text()
        return json.loads(docker("exec", "-i", container, PYTHON, "-c", script, stdin=json.dumps(attempts), timeout=120).stdout)

    def call(self, token: str) -> dict:
        request = {"method": "POST", "url": f"http://{self.gateway_front_ip}:4000/v1/chat/completions",
                   "body": json.dumps({"model": "local-model", "messages": [{"role": "user", "content": "hello"}]}),
                   "token": token, "headers": None}
        result = docker("exec", "-i", self.caller, PYTHON, "/support/probe.py", stdin=json.dumps([request]), check=False)
        return json.loads(result.stdout)[0] if result.returncode == 0 else {"status": -1, "body": result.stderr}

    def token(self, app: str = "report-writer") -> str:
        from tests.comptech.tokens import make_token, rsa_key

        return make_token(rsa_key(STACK_KEY), "key-1", ISSUER, app=app)


def _started_seconds_ago(started_at: str) -> float:
    from datetime import datetime, timezone

    try:
        started = datetime.strptime(started_at[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return float("inf")
    return (datetime.now(timezone.utc) - started).total_seconds()


ALREADY_RESTARTING_SECONDS = 15 * 60


def server_snapshot() -> dict:
    """What must not change while the tests run: each datamesh- container's start time and restart count, by
    container ID, whether Docker was already restarting it then, and Docker's own start time. Listing and
    reading only; nothing is changed."""
    ids = docker("ps", "-aq", "--no-trunc", "--filter", "name=^datamesh-").stdout.split()
    starts = {}
    if ids:
        out = docker("inspect", "-f", "{{.Id}} {{.Name}} {{.State.StartedAt}} {{.RestartCount}} {{.State.Restarting}}", *ids,
                     check=False).stdout
        for line in out.splitlines():
            if not line.strip():
                continue
            cid, name, started, count, restarting = line.split()
            already = restarting == "true" or (int(count) > 0 and _started_seconds_ago(started) < ALREADY_RESTARTING_SECONDS)
            starts[cid] = (name, started, int(count), already)
    daemon = subprocess.run(["systemctl", "show", "docker", "-p", "ActiveEnterTimestamp"], capture_output=True, text=True).stdout.strip()
    return {"containers": starts, "docker": daemon}


def restarted_since(before: dict) -> list[str]:
    """datamesh- containers that existed before and after and were started again in between, and Docker itself
    if it restarted. One exception: a container that was already restarting under its own restart policy at the
    first snapshot (Docker was restarting it, or it had restarted within the last 15 minutes) may go on doing so.
    Any other restart is reported, by name, for a person to judge: even one by Docker's restart policy, since
    this run's load could have caused it."""
    after = server_snapshot()
    changed = []
    for cid, (name, old, count, already) in before["containers"].items():
        if cid in after["containers"]:
            _, new, new_count, _ = after["containers"][cid]
            if (new != old or new_count != count) and not already:
                changed.append(f"{name} started {old} then {new} (restarts {count} then {new_count})")
    if after["docker"] != before["docker"]:
        changed.append(f"Docker itself: {before['docker']} then {after['docker']}")
    return changed


def leftovers() -> list[str]:
    """comptech-gw-test- containers and networks still on the server (listing only)."""
    containers = docker("ps", "-a", "--format", "{{.Names}}", "--filter", "name=^comptech-gw-test-").stdout.split()
    networks = docker("network", "ls", "--format", "{{.Name}}", "--filter", "name=^comptech-gw-test-").stdout.split()
    return containers + networks


def probe_from(container: str, requests: list[dict], python: str = PYTHON) -> list[dict]:
    """support/probe.py run inside any container, read from the test's own copy (nothing is mounted)."""
    script = (SUPPORT / "probe.py").read_text()
    result = docker("exec", "-i", container, python, "-c", script, stdin=json.dumps(requests), timeout=300)
    return json.loads(result.stdout)


def gpu_ready() -> str | None:
    """Why the GPU tests cannot run here, or None when they can: the GPU through CDI, the lock file, the weights
    volume and the vLLM image must all be present already. The tests never pull an image or download weights."""
    if "nvidia.com/gpu" not in docker("info", "-f", "{{json .CDISpecDirs}} {{json .DiscoveredDevices}}", check=False).stdout:
        return "needs the GPU through CDI (NVIDIA's container toolkit; plan-step-6.md, decision 2)"
    if not (MODEL_SERVER / "weights.lock").is_file():
        return "needs model-server/weights.lock (plan-step-6.md, decision 1 and task 2)"
    if docker("volume", "inspect", "comptech-gw-weights", check=False).returncode != 0:
        return "needs the weights volume comptech-gw-weights (plan-step-6.md, decision 1 and task 2)"
    if docker("image", "inspect", vllm_settings()["image"], check=False).returncode != 0:
        return "needs the vLLM image, pulled by its fingerprint (plan-step-6.md, task 3)"
    return None
