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
            "--sysctl", "net.ipv4.ip_forward=0",  # the gateway checks that it forwards nothing (step 6)
            "-e", "LITELLM_MASTER_KEY",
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
            "LITELLM_MASTER_KEY": self.master_key,
            "COMPTECH_GW_RECORD_KEY_PLATFORM_A": self.record_key,
            "COMPTECH_GW_RECORD_TOKEN_PLATFORM_A": "record-token-" + self.run_id + "x" * 8,
            **more_env,
        }, network_args=[])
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
COMPOSE_FILE = ROOT / "model-server" / "compose.yaml"
IDLE = "import signal\nsignal.pause()\n"  # a container that waits, to run probes in; not a timed wait


def network_subnet(network: str) -> ipaddress.IPv4Network:
    return ipaddress.ip_network(docker("network", "inspect", "-f", "{{range .IPAM.Config}}{{.Subnet}}{{end}}", network).stdout.strip())


def vllm_settings() -> dict:
    """The model service of model-server/compose.yaml, so that the GPU tests run vLLM exactly as the stack does."""
    import yaml

    return yaml.safe_load(COMPOSE_FILE.read_text())["services"]["model"]


class TwoNetworkStack(Stack):
    """The stack of model-server/compose.yaml, in test form.

    - "front": internal. The gateway and a caller container (``self.caller``) that sends every gateway call.
    - "models": internal and isolated. The gateway and the model server, nothing else.
    - The model server (the stub, or vLLM with model="vllm") is on "models" only, at a fixed address
      (``self.model_ip``) that the gateway's settings and the rules file name. No name server logger.
    - The key between the gateway and the model server is a random one, passed by name.
    """

    def __init__(self, image: str, *, model: str = "stub", weights_volume: str = "comptech-gw-weights", **kwargs) -> None:
        super().__init__(image, **kwargs)
        self.model = model
        self.weights_volume = weights_volume
        self.model_key = secrets.token_urlsafe(32)
        self.front_net = self.models_net = ""
        self.model_ip = self.gateway_front_ip = self.gateway_models_ip = ""
        self.model_container = ""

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
        self._start_gateway(
            ["--network", f"name={self.front_net},ip={self.gateway_front_ip}",
             "--network", f"name={self.models_net},ip={self.gateway_models_ip}"],
            f"http://{self.model_ip}:8000/v1", {"COMPTECH_GW_MODEL_API_KEY": self.model_key},
        )

    def _start_vllm(self, network_args: list[str]) -> str:
        """vLLM with the stack file's image, user, limits, settings and flags; the GPU through CDI."""
        service = vllm_settings()
        args = ["--user", service["user"], "--read-only", "--shm-size", service["shm_size"], "--memory", service["mem_limit"],
                "--cpus", str(service["cpus"]), "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true"]
        args += [a for tmpfs in service["tmpfs"] for a in ("--tmpfs", tmpfs)]
        args += [a for device in service["devices"] for a in ("--device", device)]
        for name, value in service["environment"].items():
            args += ["-e", "VLLM_API_KEY"] if name == "VLLM_API_KEY" else ["-e", f"{name}={value}"]
        args += ["-v", f"{self.weights_volume}:/weights:ro", "-v", f"{ROOT / 'model-server' / 'key_guard.py'}:/comptech/key_guard.py:ro"]
        name = self._run("model", args, service["command"], env={"VLLM_API_KEY": self.model_key}, network_args=network_args,
                         image=service["image"])
        return name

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


def server_snapshot() -> dict:
    """What must not change while the tests run: each datamesh- container's start time, by container ID, and
    Docker's own start time. Listing and reading only; nothing is changed."""
    ids = docker("ps", "-aq", "--no-trunc", "--filter", "name=^datamesh-").stdout.split()
    starts = {}
    if ids:
        out = docker("inspect", "-f", "{{.Id}} {{.Name}} {{.State.StartedAt}} {{.RestartCount}}", *ids, check=False).stdout
        starts = {line.split()[0]: tuple(line.split()[1:]) for line in out.splitlines() if line.strip()}
    daemon = subprocess.run(["systemctl", "show", "docker", "-p", "ActiveEnterTimestamp"], capture_output=True, text=True).stdout.strip()
    return {"containers": starts, "docker": daemon}


def restarted_since(before: dict) -> list[str]:
    """datamesh- containers that existed before and after and were started again in between; Docker itself if it
    restarted. Not counted, because they are DataMesh's own doing: a container its sessions created or removed
    meanwhile, and one that Docker restarted under its own restart policy after it failed (its restart count
    went up; one of DataMesh's lab containers does this every minute). A DataMesh session restarting its own
    container by hand during the run would still be reported here; the message names it, for a person to judge."""
    after = server_snapshot()
    changed = []
    for cid, (name, old, count) in before["containers"].items():
        if cid in after["containers"]:
            _, new, new_count = after["containers"][cid]
            if new != old and int(new_count) == int(count):
                changed.append(f"{name} started {old} then {new}")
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
    """Why the GPU tests cannot run here, or None when they can: the GPU through CDI, the weights volume and the
    vLLM image must all be present already. The tests never pull an image or download weights."""
    if "nvidia.com/gpu" not in docker("info", "-f", "{{json .CDISpecDirs}} {{json .DiscoveredDevices}}", check=False).stdout:
        return "needs the GPU through CDI (NVIDIA's container toolkit; plan-step-6.md, decision 2)"
    if docker("volume", "inspect", "comptech-gw-weights", check=False).returncode != 0:
        return "needs the weights volume comptech-gw-weights (plan-step-6.md, decision 1 and task 2)"
    if docker("image", "inspect", vllm_settings()["image"], check=False).returncode != 0:
        return "needs the vLLM image, pulled by its fingerprint (plan-step-6.md, task 3)"
    return None
