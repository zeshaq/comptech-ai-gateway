"""Tests of the built image (plan points 1 to 4 and 6).

Run only when COMPTECH_GW_IMAGE names a built image, for example:
    COMPTECH_GW_IMAGE=comptech-gw:dev pytest tests/comptech
"""

import base64
import hashlib
import json
import os
import shutil
from pathlib import Path

import pytest

from tests.comptech.docker_stack import PYTHON, SUPPORT, Stack, docker

IMAGE = os.environ.get("COMPTECH_GW_IMAGE")
ROOT = Path(__file__).resolve().parents[2]

pytestmark = [
    pytest.mark.skipif(IMAGE is None, reason="set COMPTECH_GW_IMAGE to a built image"),
    pytest.mark.skipif(shutil.which("docker") is None, reason="needs the docker CLI"),
]

CHAT = {"model": "local-model", "messages": [{"role": "user", "content": "hello"}]}

ADMIN_PATHS = [
    "/key/generate", "/user/new", "/team/new", "/model/new", "/config/update", "/ui", "/ui/",
    "/docs", "/openapi.json", "/redoc", "/routes", "/health", "/health/test_connection", "/health/drain",
    "/health/readiness/details", "/health/license", "/mcp", "/mcp/", "/v1/mcp/server", "/langfuse/x",
    "/v1/a2a/x", "/scim/v2/Users", "/policies", "/guardrails/list", "/config_overrides",
    "/lazy/warm/scim", "/metrics", "/v1/files", "/v1/batches", "/openai/deployments/x/chat/completions",
    "/vllm/v1/chat/completions", "/v1/responses", "/v1/messages", "/sso/key/generate", "/spend/logs",
]

ENTERPRISE_NAMES = ("litellm_enterprise", "enterprise", "litellm.proxy.enterprise")


def run_in_image(*command: str, user: str | None = None, mount_support: bool = False) -> str:
    args = ["run", "--rm", "--network", "none", "--entrypoint", PYTHON]
    if user:
        args += ["--user", user]
    if mount_support:
        args += ["-v", f"{SUPPORT}:/support:ro"]
    return docker(*args, IMAGE, *command).stdout


@pytest.fixture(scope="module")
def stack():
    with Stack(IMAGE) as s:
        yield s


# ----- point 1: no enterprise code -----
# Files in enterprise/ too short to be code worth matching. Each is named, so a new
# one shows up as a test failure, not a silent skip. "from . import *" is also the
# whole of the MIT file litellm/integrations/__init__.py.
MIN_MATCH_BYTES = 64
KNOWN_SHORT_ENTERPRISE_FILES = {
    "enterprise/__init__.py",
    "enterprise/litellm_enterprise/proxy/__init__.py",
    "enterprise/litellm_enterprise/proxy/common_utils/__init__.py",
}


def test_no_enterprise_files():
    files = [p for p in (ROOT / "enterprise").rglob("*") if p.is_file() and not p.is_symlink()]
    short = {str(p.relative_to(ROOT)) for p in files if 0 < p.stat().st_size < MIN_MATCH_BYTES}
    assert short == KNOWN_SHORT_ENTERPRISE_FILES
    enterprise_hashes = {
        hashlib.sha256(p.read_bytes()).hexdigest() for p in files if p.stat().st_size >= MIN_MATCH_BYTES
    }
    assert len(enterprise_hashes) > 50, "the enterprise folder should be readable on the host"
    report = json.loads(run_in_image("/support/scan_image.py", user="0", mount_support=True))
    assert report["unreadable"] == []
    assert enterprise_hashes.isdisjoint(report["hashes"])
    assert report["enterprise_paths"] == []
    assert report["licence_hits"] == []


def test_enterprise_names_not_importable():
    code = (
        "import importlib.util, json\n"
        "out = {}\n"
        f"for n in {ENTERPRISE_NAMES!r}:\n"
        "    out[n] = importlib.util.find_spec(n) is not None\n"
        "print(json.dumps(out))\n"
    )
    found = json.loads(run_in_image("-c", code).strip().splitlines()[-1])
    assert found == {n: False for n in ENTERPRISE_NAMES}


# ----- point 2: no premium feature answers -----
def test_premium_is_false(stack):
    assert "comptech-gateway: premium_user=False" in stack.logs()


def test_refuses_to_start_with_empty_licence():
    result = docker(
        "run", "--rm", "--network", "none",
        "-e", "LITELLM_LICENSE=", "-e", "LITELLM_MASTER_KEY=" + "k" * 40,
        "-e", "PYTHONPATH=/audit:/app", "-v", f"{SUPPORT / 'audit'}:/audit:ro",
        IMAGE, check=False, timeout=120,
    )
    assert result.returncode == 2
    assert "Comptech AI Gateway will not start" in result.stderr
    assert "LITELLM_LICENSE is set" in result.stderr
    assert "getaddrinfo" not in result.stderr  # stopped before any network use


def test_refuses_to_start_without_master_key():
    result = docker("run", "--rm", "--network", "none", IMAGE, check=False, timeout=120)
    assert result.returncode == 2
    assert "LITELLM_MASTER_KEY must be set" in result.stderr


def test_jwt_sign_in_refused(tmp_path):
    config = tmp_path / "config.yaml"
    shipped = (ROOT / "gateway" / "comptech" / "config.yaml").read_text()
    config.write_text(shipped.replace("general_settings:\n", "general_settings:\n  enable_jwt_auth: true\n"))
    config.chmod(0o644)
    tmp_path.chmod(0o755)

    def b64(obj: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")

    token = f"{b64({'alg': 'RS256', 'typ': 'JWT'})}.{b64({'sub': 'app', 'aud': 'comptech-gw'})}.c2ln"
    with Stack(IMAGE, config=config) as s:
        answer = s.gateway_call("POST", "/v1/chat/completions", CHAT, token=token)
    assert answer["status"] == 403, answer
    assert "enterprise only" in answer["body"]


# ----- point 3: data plane only -----
def test_admin_routes_404(stack):
    for _ in range(2):  # twice: a feature loaded on first use must not answer the second time either
        for path in ADMIN_PATHS:
            for method in ("GET", "POST"):
                answer = stack.gateway_call(method, path, {} if method == "POST" else None)
                assert answer["status"] == 404, (method, path, answer)
                assert json.loads(answer["body"]) == {"detail": "Not Found"}


def test_route_table_is_the_allowlist(stack):
    from gateway.comptech.allowlist import COMPTECH_EXACT_PATHS

    line = next(l for l in stack.logs().splitlines() if "comptech-gateway: premium_user=False routes=" in l)
    routes = set(json.loads(line.split("routes=", 1)[1]))
    assert routes <= COMPTECH_EXACT_PATHS
    assert {"/v1/chat/completions", "/health/readiness"} <= routes


def test_no_key_401_and_wrong_key_refused(stack):
    answer = stack.gateway_call("POST", "/v1/chat/completions", CHAT, token="")
    assert answer["status"] == 401, answer
    # With no database, LiteLLM refuses a key that is not the master key with
    # 400 "No connected db." (litellm/proxy/auth/user_api_key_auth.py, the
    # prisma_client-is-None check). Step 2's own sign-in answers 401 instead.
    for token in ("wrong-" + "x" * 40, "sk-" + "x" * 40):
        answer = stack.gateway_call("POST", "/v1/chat/completions", CHAT, token=token)
        assert answer["status"] in (400, 401), answer
        assert "comptech-stub-reply" not in answer["body"]


# ----- point 4: offline -----
def test_serves_offline(stack):
    assert stack.gateway_call("GET", "/health/readiness")["status"] == 200
    answer = stack.gateway_call("POST", "/v1/chat/completions", CHAT)
    assert answer["status"] == 200, answer
    assert "comptech-stub-reply" in answer["body"]


def test_hosted_model_refused(stack):
    for model in ("openai/gpt-4o", "gpt-4o", "anthropic/claude-sonnet-5-5"):
        answer = stack.gateway_call("POST", "/v1/chat/completions", {**CHAT, "model": model})
        assert 400 <= answer["status"] < 500, (model, answer)


def test_no_outbound_attempts(stack):
    """Two independent records: the name server the gateway asks for outside names,
    and a Python audit hook that logs every socket connection."""
    stack.gateway_call("POST", "/v1/chat/completions", CHAT)
    stack.gateway_call("POST", "/v1/chat/completions", {**CHAT, "model": "openai/gpt-4o"})
    stub = f"('{stack.stub_ip()}', 8000)"
    connects = [l.split(" ", 1)[1] for l in stack.audit_lines() if l.startswith("connect ")]
    assert stub in connects, "the audit hook did not record the call to the stub"
    # A connection is a tuple (address, port, ...) or a unix socket path; only the stub is allowed.
    unexpected = [c for c in connects if c.startswith("(") and c != stub]
    assert unexpected == []
    lookups = [l for l in stack.audit_lines() if l.startswith("getaddrinfo ")]
    assert all(l.split(" ")[1] in ("'stub'", repr(stack.stub_ip())) for l in lookups), lookups
    assert stack.dns_queries() == []


def test_offline_settings_baked():
    env = json.loads(docker("image", "inspect", "-f", "{{json .Config.Env}}", IMAGE).stdout)
    values = dict(e.split("=", 1) for e in env)
    for name in (
        "LITELLM_OFFLINE_MODE", "LITELLM_LOCAL_MODEL_COST_MAP", "LITELLM_LOCAL_BLOG_POSTS",
        "LITELLM_DISABLE_LATEST_RELEASE_CHECK", "LITELLM_TELEMETRY_DISABLED",
        "LITELLM_DONT_SHOW_FEEDBACK_BOX", "LITELLM_DISABLE_LAZY_ROUTES",
    ):
        assert values.get(name) == "true", name
    assert "LITELLM_LICENSE" not in values


# ----- point 6: safe to run -----
def test_runs_as_nonroot():
    user = docker("image", "inspect", "-f", "{{.Config.User}}", IMAGE).stdout.strip()
    assert user == "65532:65532"


def test_runs_as_arbitrary_uid():
    with Stack(IMAGE, user="12345:0") as s:
        assert s.gateway_call("POST", "/v1/chat/completions", CHAT)["status"] == 200


def test_cleanup_removes_what_it_created():
    s = Stack(IMAGE)
    with s:
        created = list(s.containers), list(s.networks)
    for cid in created[0]:
        assert docker("container", "inspect", cid, check=False).returncode != 0
    for net in created[1]:
        assert docker("network", "inspect", net, check=False).returncode != 0
