"""Tests of the built image (plan points 1 to 6).

Run only when COMPTECH_GW_IMAGE names a built image, for example:
    COMPTECH_GW_IMAGE=comptech-gw:dev pytest tests/comptech

Tests that use the shared ``stack`` run in file order, and
test_no_outbound_attempts comes last among them: it checks every call made before it.
"""

import base64
import tempfile
import hashlib
import json
import os
import shutil
from pathlib import Path

import pytest

import shutil as _shutil
import time

from tests.comptech.docker_stack import CANARY, ISSUER, PYTHON, SUPPORT, Stack, docker, make_signin_dir, run_once

IMAGE = os.environ.get("COMPTECH_GW_IMAGE")
ROOT = Path(__file__).resolve().parents[2]

pytestmark = [
    pytest.mark.skipif(IMAGE is None, reason="set COMPTECH_GW_IMAGE to a built image"),
    pytest.mark.skipif(shutil.which("docker") is None, reason="needs the docker CLI"),
]

CHAT = {"model": "local-model", "messages": [{"role": "user", "content": "hello"}]}
STUB_REPLY = "comptech-stub-reply"

ADMIN_PATHS = [
    "/key/generate", "/user/new", "/team/new", "/model/new", "/config/update", "/ui", "/ui/",
    "/docs", "/openapi.json", "/redoc", "/routes", "/health", "/health/test_connection", "/health/drain",
    "/health/readiness/details", "/health/license", "/mcp", "/mcp/", "/v1/mcp/server", "/langfuse/x",
    "/v1/a2a/x", "/scim/v2/Users", "/policies", "/guardrails/list", "/config_overrides",
    "/lazy/warm/scim", "/metrics", "/v1/files", "/v1/batches", "/openai/deployments/x/chat/completions",
    "/vllm/v1/chat/completions", "/v1/responses", "/v1/messages", "/sso/key/generate", "/spend/logs",
    "/v1/models/", "/v1/chat/completions/", "/v1/realtime",
]

ENTERPRISE_NAMES = ("litellm_enterprise", "enterprise", "litellm.proxy.enterprise")

# Files in enterprise/ too short to be code worth matching. Each is named, so a new
# one shows up as a test failure, not a silent skip. "from . import *" is also the
# whole of the MIT file litellm/integrations/__init__.py.
MIN_MATCH_BYTES = 64
KNOWN_SHORT_ENTERPRISE_FILES = {
    "enterprise/__init__.py",
    "enterprise/litellm_enterprise/proxy/__init__.py",
    "enterprise/litellm_enterprise/proxy/common_utils/__init__.py",
}

# A start-up environment the guard accepts with no network, apart from the master key (passed by
# name). The model address is a literal, so nothing needs resolving and each refusal below is
# caused by the one change it makes, not by a name that cannot resolve.
GOOD_ENV = {
    "COMPTECH_GW_MODEL_API_BASE": "http://10.247.0.2:8000/v1",
    "COMPTECH_GW_MODEL_API_KEY": "none",
    "COMPTECH_GW_SIGNIN_FILE": "/signin/signin.yaml",
    "COMPTECH_GW_RECORD_KEY_PLATFORM_A": "r" * 40,
}
TEST_KEY = "k" * 40


def python_in_image(*command: str, user: str | None = None) -> str:
    args = ["--network", "none", "--entrypoint", PYTHON, "-v", f"{SUPPORT}:/support:ro"]
    if user:
        args += ["--user", user]
    result = run_once(IMAGE, args, list(command))
    assert result.returncode == 0, result.stderr[-2000:]
    return result.stdout


def start_and_expect_refusal(env: dict[str, str | None], extra_args: list[str] | None = None,
                             records_volume: bool = True, issuer_changes: dict | None = None) -> str:
    """Start the gateway with this environment; it must stop with exit code 2 before any network use."""
    merged = {**GOOD_ENV, "COMPTECH_GW_MASTER_KEY": TEST_KEY, "COMPTECH_GW_EGRESS_LOG": "all", **env}
    signin_dir = make_signin_dir(model_host="10.247.0.2:8000", issuer_changes=issuer_changes)
    records_dir = tempfile.mkdtemp(prefix="comptech-gw-test-records-")
    os.chmod(records_dir, 0o733)
    args = ["--network", "none", "--sysctl", "net.ipv4.ip_forward=0", "-v", f"{signin_dir}:/signin:ro"]
    if records_volume:
        args += ["-v", f"{records_dir}:/records"]
    passed = {}
    for name, value in merged.items():
        if value is not None:
            args += ["-e", name]
            passed[name] = value
    try:
        result = run_once(IMAGE, args + (extra_args or []), [], env=passed, timeout=120)
    finally:
        _shutil.rmtree(signin_dir, ignore_errors=True)
        _shutil.rmtree(records_dir, ignore_errors=True)
    assert result.returncode == 2, result.stdout[-1000:] + result.stderr[-2000:]
    assert "Comptech AI Gateway will not start" in result.stderr
    assert "comptech-egress:" not in result.stderr  # no connection was even tried
    return result.stderr


@pytest.fixture(scope="module")
def stack():
    with Stack(IMAGE, witness=True) as s:
        yield s


# ----- point 1: no enterprise code, nothing extra -----
def test_no_enterprise_files():
    files = [p for p in (ROOT / "enterprise").rglob("*") if p.is_file() and not p.is_symlink()]
    short = {str(p.relative_to(ROOT)) for p in files if 0 < p.stat().st_size < MIN_MATCH_BYTES}
    assert short == KNOWN_SHORT_ENTERPRISE_FILES
    enterprise_hashes = {
        hashlib.sha256(p.read_bytes()).hexdigest() for p in files if p.stat().st_size >= MIN_MATCH_BYTES
    }
    assert len(enterprise_hashes) > 50, "the enterprise folder should be readable on the host"
    report = json.loads(python_in_image("/support/scan_image.py", user="0"))
    assert report["unreadable"] == []
    assert enterprise_hashes.isdisjoint(report["hashes"])
    assert report["enterprise_paths"] == []
    assert report["licence_hits"] == []


def test_licence_notice_in_image():
    """LiteLLM's MIT licence and our notice are in the image, byte for byte (the MIT licence requires it)."""
    code = ("import hashlib, json\n"
            "print(json.dumps({n: hashlib.sha256(open('/app/' + n, 'rb').read()).hexdigest() for n in ('LICENSE', 'NOTICE')}))\n")
    found = json.loads(python_in_image("-c", code).strip().splitlines()[-1])
    expected = {n: hashlib.sha256((ROOT / n).read_bytes()).hexdigest() for n in ("LICENSE", "NOTICE")}
    assert found == expected
    assert b"Copyright (c) 2023 Berri AI" in (ROOT / "LICENSE").read_bytes()


def test_enterprise_names_not_importable():
    code = (
        "import importlib.util, json\n"
        f"print(json.dumps({{n: importlib.util.find_spec(n) is not None for n in {ENTERPRISE_NAMES!r}}}))\n"
    )
    found = json.loads(python_in_image("-c", code).strip().splitlines()[-1])
    assert found == {n: False for n in ENTERPRISE_NAMES}


def test_unneeded_contents_absent():
    code = (
        "import glob, importlib.util, json, os\n"
        "print(json.dumps({\n"
        "  'psycopg': importlib.util.find_spec('psycopg') is not None,\n"
        "  'pyroscope': importlib.util.find_spec('pyroscope') is not None,\n"
        "  'uvloop': importlib.util.find_spec('uvloop') is not None,\n"
        "  'granian': importlib.util.find_spec('granian') is not None,\n"
        "  'sample_settings': glob.glob('/app/litellm/proxy/*.yaml') + glob.glob('/app/litellm/proxy/example_config_yaml'),\n"
        "  'screens': os.path.exists('/app/litellm/proxy/_experimental/out'),\n"
        "}))\n"
    )
    found = json.loads(python_in_image("-c", code).strip().splitlines()[-1])
    assert found == {"psycopg": False, "pyroscope": False, "uvloop": False, "granian": False, "sample_settings": [], "screens": False}


def test_image_packages_match_committed_list():
    listed = python_in_image("/support/list_packages.py", user="0")
    assert listed == (ROOT / "gateway" / "comptech" / "image-packages.txt").read_text()


# ----- point 2: no premium feature answers; the guard refuses -----
def test_premium_is_false(stack):
    assert "comptech-gateway: premium_user=False" in stack.logs()


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"LITELLM_LICENSE": ""}, "LITELLM_LICENSE is set"),
        ({"LITELLM_SECRET_AWS_KMS_LITELLM_LICENSE": "x"}, "LITELLM_SECRET_AWS_KMS_LITELLM_LICENSE is set"),
        ({"COMPTECH_GW_MASTER_KEY": None}, "COMPTECH_GW_MASTER_KEY must be set"),
        ({"COMPTECH_GW_MODEL_API_BASE": None}, "has no address"),
        ({"CONFIG_FILE_PATH": "/app/gateway/comptech/README.md"}, "must end in .yaml or .yml"),
        # The engine's own settings are set inside the gateway: given from outside, even with the right value,
        # they stop it (plan-no-litellm-name.md, point 5).
        ({"LITELLM_OFFLINE_MODE": "1"}, "LITELLM_OFFLINE_MODE is set from outside the gateway"),
        ({"LITELLM_OFFLINE_MODE": "true"}, "LITELLM_OFFLINE_MODE is set from outside the gateway"),
        ({"LITELLM_MODE": "DEV"}, "LITELLM_MODE is set from outside the gateway"),
        ({"LITELLM_USER_AGENT": "x"}, "LITELLM_USER_AGENT is set from outside the gateway"),
        ({"LITELLM_MASTER_KEY": TEST_KEY}, "LITELLM_MASTER_KEY is set from outside the gateway"),
        ({"LITELLM_WORKER_STARTUP_HOOKS": "x:y"}, "LITELLM_WORKER_STARTUP_HOOKS is set"),
        ({"COMPTECH_GW_MODEL_API_BASE": "https://api.openai.com/v1"}, "its host name is not a local one"),
        ({"HTTPS_PROXY": "http://proxy.internal:3128"}, "HTTPS_PROXY is set"),
        ({"DATABASE_URL": "postgresql://db.internal/x"}, "DATABASE_URL is set"),
        ({"REDIS_HOST": "10.9.0.1", "REDIS_PORT": "6379"}, "REDIS_HOST is set"),
        ({"LITELLM_ENABLE_PYROSCOPE": "true", "PYROSCOPE_SERVER_ADDRESS": "http://p.internal"}, "LITELLM_ENABLE_PYROSCOPE is set"),
        ({"DATABASE_HOST": "db.internal", "IAM_TOKEN_DB_AUTH": "true"}, "IAM_TOKEN_DB_AUTH is set"),
        ({"ACTIONS_ID_TOKEN_REQUEST_URL": "http://x.internal"}, "ACTIONS_ID_TOKEN_REQUEST_URL is set"),
        ({"COMPTECH_GW_MODEL_API_BASE": "http://api\u3002openai\u3002com/v1"}, "characters other than ASCII"),
        ({"COMPTECH_GW_MODEL_API_BASE": "http://0xA9FEA9FE/v1"}, "its host name is a number"),
        ({"COMPTECH_GW_MODEL_API_BASE": "http://metadata.google.internal/v1"}, "cloud metadata address"),
        ({"COMPTECH_GW_MODEL_API_BASE": "http://ws:8000/v1"}, "'ws' does not resolve"),
        ({"COMPTECH_GW_MODEL_API_BASE": "http://169.254.169.254/v1"}, "not in a private address range"),
        ({"COMPTECH_GW_MASTER_KEY": "oidc/google/" + "x" * 40}, "COMPTECH_GW_MASTER_KEY holds a reference"),
        ({"COMPTECH_GW_MODEL_API_KEY": "os.environ/oidc/google/x"}, "holds a reference"),
        ({"COMPTECH_GW_MODEL_API_KEY": TEST_KEY}, "would send the master key"),
        ({"COMPTECH_GW_MODEL_API_KEY": "Bearer " + TEST_KEY}, "would send the master key"),
        ({"PYTHONPATH": "/evil:/app"}, "PYTHONPATH must be '/app'"),
    ],
)
def test_guard_refuses_in_image(env, message):
    stderr = start_and_expect_refusal(env)
    assert message in stderr
    # Only the change under test is refused: the good model address is a literal, so there are at most
    # two problems for each setting the case changes (an engine setting given from outside is refused as
    # that, and may also break a rule of its own), and no other.
    assert 1 <= stderr.count("\n- ") <= 2 * len(env), stderr


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("general_settings:\n", "general_settings:\n  litellm_license: false\n", "litellm_license"),
        ("litellm_settings:\n", "litellm_settings:\n  success_callback: [\"langsmith\"]\n", "success_callback"),
        ("hosted_vllm/local-model", "sagemaker/local-model", "model server on our own machines"),
        ("general_settings:\n", "general_settings:\n  enable_jwt_auth: true\n", "enable_jwt_auth"),
        ("os.environ/COMPTECH_GW_MODEL_API_KEY", "os.environ/oidc/google/x", "oidc/google/x"),
        ("os.environ/COMPTECH_GW_MODEL_API_KEY", "os.environ/LITELLM_MASTER_KEY", "never the master key"),
        ("os.environ/COMPTECH_GW_MODEL_API_KEY", "os.environ/COMPTECH_GW_MASTER_KEY", "Only general_settings.master_key"),
    ],
)
def test_guard_refuses_settings_in_image(tmp_path, old, new, message):
    config = tmp_path / "config.yaml"
    shipped = (ROOT / "gateway" / "comptech" / "config.yaml").read_text()
    assert old in shipped
    config.write_text(shipped.replace(old, new, 1))
    config.chmod(0o644)
    tmp_path.chmod(0o755)
    stderr = start_and_expect_refusal(
        {"CONFIG_FILE_PATH": "/config/config.yaml"}, ["-v", f"{config}:/config/config.yaml:ro"]
    )
    assert message in stderr


def test_no_records_volume_stops_start_up():
    assert "no volume is mounted at /records" in start_and_expect_refusal({}, records_volume=False)


def test_guard_refuses_dotenv_file(tmp_path):
    dotenv = tmp_path / ".env"
    dotenv.write_text("LITELLM_LICENSE=\n")
    dotenv.chmod(0o644)
    stderr = start_and_expect_refusal({}, ["-v", f"{dotenv}:/app/.env:ro"])
    assert "/app/.env exists" in stderr


# ----- point 3: data plane only, and only standard requests -----
def test_admin_routes_404(stack):
    requests = [
        stack.gateway_request(method, path, {} if method == "POST" else None)
        for _ in range(2)  # twice: a feature loaded on first use must not answer the second time either
        for path in ADMIN_PATHS
        for method in ("GET", "POST")
    ]
    requests.append(stack.gateway_request("OPTIONS", "/key/generate", headers={"origin": "https://evil.example"}))
    for request, answer in zip(requests, stack.probe_many(requests), strict=True):
        assert answer["status"] == 404, (request["method"], request["url"], answer)
        assert json.loads(answer["body"]) == {"detail": "Not Found"}


def test_no_browser_access(stack):
    origin = {"origin": "https://evil.example", "access-control-request-method": "POST"}
    preflight, call = stack.probe_many(
        [
            stack.gateway_request("OPTIONS", "/v1/chat/completions", headers=origin),
            stack.gateway_request("POST", "/v1/chat/completions", CHAT, headers={"origin": "https://evil.example"}),
        ]
    )
    assert preflight["status"] == 405
    assert call["status"] == 200
    for answer in (preflight, call):
        assert not any(h.startswith("access-control-") for h in answer["headers"]), answer["headers"]


def test_websocket_refused(stack):
    requests = [{**stack.gateway_request("GET", p), "websocket": True} for p in ("/v1/chat/completions", "/v1/realtime")]
    for request, answer in zip(requests, stack.probe_many(requests), strict=True):
        assert answer["status"] == 403, (request["url"], answer)


def test_route_table_is_the_allowlist(stack):
    from gateway.comptech.allowlist import COMPTECH_EXACT_PATHS

    line = next(l for l in stack.logs().splitlines() if "comptech-gateway: premium_user=False routes=" in l)
    routes = set(json.loads(line.split("routes=", 1)[1]))
    assert routes <= COMPTECH_EXACT_PATHS
    assert {"/v1/chat/completions", "/health/readiness"} <= routes
    assert not routes & {"/v1/models", "/models"}  # the request filter answers the model list (step 5)


def test_no_token_or_bad_token_refused(stack):
    tokens = {
        "": 401,
        "wrong-" + "x" * 40: 401,
        stack.master_key: 401,  # the master key is never accepted from callers
        stack.token(now=time.time() - 4000): 401,  # expired
        stack.token(claims={"aud": "someone-else"}): 401,
        stack.token(kid="key-unknown"): 401,
        stack.token(app="not-registered"): 403,
    }
    for path, body in (("/v1/chat/completions", CHAT), ("/v1/models", None)):
        method = "POST" if body else "GET"
        answers = stack.probe_many([stack.gateway_request(method, path, body, token=t) for t in tokens])
        for (token, status), answer in zip(tokens.items(), answers, strict=True):
            assert answer["status"] == status, (path, answer)
            assert ("auth_error" if status == 401 else "permission_error") in answer["body"]
    master = stack.probe_many([stack.gateway_request("POST", "/v1/chat/completions", CHAT, token=stack.master_key)])[0]
    assert "The token could not be checked." in master["body"]  # the same answer as any unreadable guess
    assert "a caller sent the master key" in stack.logs()  # only the log says why
    # Refusals are logged with the caller once the signature has passed, and never with token text.
    logs = stack.logs()
    assert "refused (403) caller=platform-a/not-registered" in logs
    for token in tokens:
        if len(token) > 20:
            assert token not in logs and token.split(".")[-1] not in logs


def test_sign_in_end_to_end(stack):
    """A registered application's token reaches the model. The model server sees the model's own key,
    never the caller's token and never the master key."""
    token = stack.token(app="sql-helper")
    answer = stack.gateway_call("POST", "/v1/chat/completions", CHAT, token=token)
    assert answer["status"] == 200, answer
    seen = stack.stub_seen_authorization()
    assert seen and set(seen) == {"Bearer none"}, seen


def test_master_key_never_in_answers_or_logs(stack):
    requests = [
        stack.gateway_request("POST", "/v1/chat/completions", CHAT),
        stack.gateway_request("POST", "/v1/chat/completions", {**CHAT, "stream": True}),
        stack.gateway_request("POST", "/v1/chat/completions", {**CHAT, "model": "nope"}),
        stack.gateway_request("POST", "/v1/chat/completions", CHAT, token=stack.master_key),
        stack.gateway_request("GET", "/v1/models"),
        stack.gateway_request("GET", "/key/generate"),
    ]
    for answer in stack.probe_many(requests):
        assert stack.master_key not in answer["body"]
        assert stack.master_key not in json.dumps(answer["headers"])
    assert stack.master_key not in stack.logs()


def test_hook_gives_a_non_admin_identity_in_image():
    code = (
        "import asyncio, json\n"
        "from types import SimpleNamespace\n"
        "from gateway.comptech.signin import Identity\n"
        "from gateway.comptech.signin_hook import SCOPE_KEY, user_api_key_auth\n"
        "request = SimpleNamespace(scope={'state': {SCOPE_KEY: Identity('platform-a', 'report-writer')}})\n"
        "auth = asyncio.run(user_api_key_auth(request, ''))\n"
        "print(json.dumps({'role': str(auth.user_role.value), 'alias': auth.key_alias, 'key': auth.api_key}))\n"
    )
    found = json.loads(python_in_image("-c", code).strip().splitlines()[-1])
    assert found == {"role": "internal_user", "alias": "platform-a/report-writer", "key": "comptech-app:platform-a/report-writer"}


def test_every_provider_choice_refused(stack):
    code = "import json, litellm\nprint(json.dumps(sorted({str(getattr(p, 'value', p)) for p in litellm.provider_list})))\n"
    providers = json.loads(python_in_image("-c", code).strip().splitlines()[-1])
    assert len(providers) > 50
    requests = []
    for provider in providers:
        requests.append(stack.gateway_request("POST", "/v1/chat/completions", {**CHAT, "custom_llm_provider": provider}))
        requests.append(stack.gateway_request("POST", "/v1/completions", {"model": "local-model", "prompt": "x", "custom_llm_provider": provider}))
        requests.append(stack.gateway_request("POST", "/v1/embeddings", {"model": "local-model", "input": "x", "custom_llm_provider": provider}))
    for request, answer in zip(requests, stack.probe_many(requests), strict=True):
        assert answer["status"] == 400, (request["body"], answer)
        assert "this gateway does not accept: custom_llm_provider" in answer["body"]  # the filter's own sentence


def test_client_overrides_refused(stack):
    overrides = [
        {"api_base": "http://api.openai.com/v1"},
        {"base_url": "http://api.openai.com/v1"},
        {"model": "openai/gpt-4o", "api_key": "sk-caller-own"},
        {"aws_access_key_id": "x", "aws_secret_access_key": "y", "aws_region_name": "eu-west-1"},
        {"metadata": {"tags": ["x"]}},
        {"extra_body": {"custom_llm_provider": "replicate"}},
        {"fallbacks": ["openai/gpt-4o"]},
        {"mock_response": "x"},
        {"model": "local-model,local-model,local-model"},
        {"model": "hosted_vllm/local-model"},
        {"model": "a2a/x"},
        {"tools": [{"type": "mcp", "server_url": "litellm_proxy"}]},
        {"messages": [{"role": "user", "content": "hi", "api_base": "http://x"}]},
    ]
    requests = [stack.gateway_request("POST", "/v1/chat/completions", {**CHAT, **o}) for o in overrides]
    for override, request, answer in zip(overrides, requests, stack.probe_many(requests), strict=True):
        if override.keys() == {"model"}:
            # Only the model changed: the model rules refuse it (step 5), naming no model.
            assert answer["status"] == 403, (request["body"], answer)
            assert "model must be a model this gateway serves to this application" in answer["body"], answer
        else:
            assert answer["status"] == 400, (request["body"], answer)
            assert "invalid_request_error" in answer["body"] and "accept" in answer["body"], answer


def test_picture_links_refused_even_when_streaming(stack):
    """A streamed reply without usage numbers makes LiteLLM count tokens itself, and it would
    download a picture link to do so. The filter refuses pictures before LiteLLM sees them."""
    picture = {"type": "image_url", "image_url": {"url": "http://93.184.216.35/b.png", "detail": "high"}}
    named = {"type": "image_url", "image_url": {"url": "https://img.comptech-gw-picture.invalid/b.png"}}
    requests = [
        stack.gateway_request("POST", "/v1/chat/completions", {**CHAT, "stream": True, "messages": [{"role": "user", "content": [p]}]})
        for p in (picture, named)
    ]
    for answer in stack.probe_many(requests):
        assert answer["status"] == 400, answer
        assert "only text parts" in answer["body"]


def test_streamed_text_call_served(stack):
    answer = stack.gateway_call("POST", "/v1/chat/completions", {**CHAT, "stream": True})
    assert answer["status"] == 200, answer
    assert STUB_REPLY in answer["body"]


def test_litellm_headers_ignored(stack):
    headers = {"x-litellm-model": "openai/gpt-4o", "x-litellm-tags": "x", "x-litellm-user-id": "someone"}
    answer = stack.gateway_call("POST", "/v1/chat/completions", CHAT, headers=headers)
    assert answer["status"] == 200, answer
    assert STUB_REPLY in answer["body"]


def test_hosted_model_refused(stack):
    models = ("openai/gpt-4o", "gpt-4o", "anthropic/claude-sonnet-5-5", "replicate/meta/llama")
    answers = stack.probe_many([stack.gateway_request("POST", "/v1/chat/completions", {**CHAT, "model": m}) for m in models])
    for model, answer in zip(models, answers, strict=True):
        assert answer["status"] == 403, (model, answer)
        assert "model must be a model this gateway serves to this application" in answer["body"]
        assert "local-model" not in answer["body"]


# ----- point 4: offline -----
def test_serves_offline(stack):
    assert stack.gateway_call("GET", "/health/readiness")["status"] == 200
    answer = stack.gateway_call("POST", "/v1/chat/completions", CHAT)
    assert answer["status"] == 200, answer
    assert STUB_REPLY in answer["body"]
    # Answers never name the model server's address or other internals.
    assert not any(h.startswith(("x-litellm", "llm_provider")) for h in answer["headers"]), answer["headers"]


@pytest.mark.parametrize("word", ["comptech-redirect-public", "comptech-redirect-private"])
@pytest.mark.parametrize("stream", [False, True])
def test_redirect_not_followed(stack, word, stream):
    """A model server that answers 307 must not make the gateway re-send the prompt elsewhere,
    to a public address or to another private one. The stub counts what reached it."""
    stack.wait_until_serving()  # a failed call pauses the model; each case must really reach the stub
    before = stack.stub_counts()
    body = {**CHAT, "stream": stream, "messages": [{"role": "user", "content": word}]}
    answer = stack.gateway_call("POST", "/v1/chat/completions", body)
    after = stack.stub_counts()
    assert answer["status"] != 429, answer  # 429 would mean the stub was never asked
    assert 400 <= answer["status"] < 600, answer  # the gateway answered, with an error
    assert after.get("/v1/chat/completions", 0) >= before.get("/v1/chat/completions", 0) + 1  # the redirect was served
    assert after.get("/v1/followed", 0) == 0  # and not followed to the private target
    assert "comptech-redirect-was-followed" not in answer["body"]
    assert not any("203.0.113.9" in line for line in stack.witness_lines())


def test_no_outbound_attempts(stack):
    """Every call above ran on this gateway. Three records must show nothing but the stub:
    the name server the gateway asks for outside names; the test's own audit hook (WITNESS),
    added before uvicorn and the gateway loaded; and the gateway's own connection check. The
    canary lookup at the end proves the name-server record works."""
    stack.wait_until_serving()
    stack.send_canary()
    assert set(stack.dns_queries()) == {CANARY}  # asked once per address family
    stub_ip = stack.stub_ip()
    witnessed = stack.witness_lines()
    sends = [l for l in witnessed if l.startswith(("socket.connect ", "socket.sendto ", "socket.sendmsg "))]
    lookups = [l for l in witnessed if l.startswith(("socket.getaddrinfo ", "socket.gethostbyname ", "socket.gethostbyaddr "))]
    assert any(f"('{stub_ip}', 8000)" in l for l in sends), "the witness did not see the call to the stub"
    # The one other: main.py's self-test (step 6) names an unlisted private address on a UDP socket, which sends
    # nothing, and the gateway's own check refuses it, once, at start.
    self_test = "socket.connect family=2 ('10.255.255.254', 9)"
    assert sends.count(self_test) == 1, sends
    assert [l for l in sends if f"('{stub_ip}', 8000)" not in l and "family=1 " not in l + " " and l != self_test] == []
    assert all(l.split(" ")[1] in ("'stub'", "'0.0.0.0'", f"'{stub_ip}'") for l in lookups), lookups
    egress = stack.egress_lines()
    start_up = [f"fixed 'stub' at {stub_ip}", "refused connect '10.255.255.254' 9",
                "self-test: the unlisted address 10.255.255.254 was refused", f"narrowed to stub:8000 at {stub_ip}; loopback"]
    assert [l for l in egress if l in start_up] == start_up, egress
    assert [l for l in egress if l != f"allowed connect '{stub_ip}' 8000" and l not in start_up] == []


def test_connection_check_refuses_outside_addresses_in_image():
    code = (
        "import json, socket\n"
        "from gateway.comptech import egress\n"
        "egress.install()\n"
        "out = {}\n"
        "for family, address in [(socket.AF_INET, ('203.0.113.9', 80)), (socket.AF_INET, ('169.254.169.254', 80)),\n"
        "                        (socket.AF_INET6, ('fd00:ec2::254', 80)), (socket.AF_INET, ('api.openai.com', 443))]:\n"
        "    s = socket.socket(family, socket.SOCK_STREAM)\n"
        "    try:\n"
        "        s.connect(address)\n"
        "        out[address[0]] = 'connected'\n"
        "    except PermissionError:\n"
        "        out[address[0]] = 'refused'\n"
        "    except OSError as e:\n"
        "        out[address[0]] = 'other: ' + str(e)\n"
        "    s.close()\n"
        "u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
        "for name, send in [('sendto', lambda: u.sendto(b'x', ('8.8.8.8', 53))),\n"
        "                   ('sendmsg', lambda: u.sendmsg([b'x'], [], 0, ('8.8.8.8', 53))),\n"
        "                   ('lookup', lambda: socket.getaddrinfo('secret-data.example.com', 80)),\n"
        "                   ('v4 zone', lambda: socket.socket().connect(('10.0.0.1%x', 80)))]:\n"
        "    try:\n"
        "        send()\n"
        "        out[name] = 'sent'\n"
        "    except PermissionError:\n"
        "        out[name] = 'refused'\n"
        "    except OSError as e:\n"
        "        out[name] = 'other: ' + str(e)\n"
        "print(json.dumps(out))\n"
    )
    found = json.loads(python_in_image("-c", code).strip().splitlines()[-1])
    # Python looks a name up before the audit event, so with no network the name fails there;
    # if it had resolved, the hook would refuse it as a name. Either way nothing connects.
    for key in ("api.openai.com", "v4 zone"):
        result = found.pop(key)
        assert result == "refused" or "name resolution" in result or "not known" in result, (key, result)
    assert set(found.values()) == {"refused"}, found


def test_keys_from_the_issuer_address():
    """Keys fetched from a local address at start-up; an unknown key starts an early fetch; while that
    fetch hangs, a valid call is still answered at once; the hung fetch then fails and is logged."""
    from tests.comptech.docker_stack import wait_for

    failed = "key fetch for platform-a failed"
    with Stack(IMAGE, signin_mode="url", extra_env={"COMPTECH_GW_SIGNIN_EARLY_FETCH_SECONDS": "1"}) as s:
        assert s.stub_counts().get("/jwks", 0) >= 1  # fetched at start-up
        assert s.gateway_call("POST", "/v1/chat/completions", CHAT)["status"] == 200
        s.stub_control("hang-jwks")
        before = s.stub_counts().get("/jwks", 0)

        def early_fetch_started() -> bool:
            s.gateway_call("POST", "/v1/chat/completions", CHAT, token=s.token(kid="key-new"))  # unknown key
            return s.stub_counts().get("/jwks", 0) > before

        wait_for(early_fetch_started, 30, "an early key fetch")
        answer = s.gateway_call("POST", "/v1/chat/completions", CHAT)
        assert answer["status"] == 200, answer
        assert failed not in s.logs(), "the valid call was answered only after the hung fetch gave up"
        wait_for(lambda: failed in s.logs(), 30, "the hung key fetch to time out")
        s.stub_control("serve-jwks")
        assert s.gateway_call("POST", "/v1/chat/completions", CHAT)["status"] == 200  # last good keys still work


def test_public_key_address_stops_start_up(tmp_path):
    from tests.comptech.tokens import issuer_entry, write_signin

    entry = issuer_entry("platform-a", ISSUER, "x")
    entry.pop("jwks_file")
    entry["jwks_url"] = "https://keys.example.com/jwks"
    write_signin(tmp_path, [entry], {})
    stderr = start_and_expect_refusal({"COMPTECH_GW_SIGNIN_FILE": "/other/signin.yaml"}, ["-v", f"{tmp_path}:/other:ro"])
    assert "jwks_url is not on the local network" in stderr


# ----- step 3: limits -----
def test_request_limit_in_image():
    with Stack(IMAGE, limits={"requests_per_minute": 2}) as s:
        answers = s.probe_many([s.gateway_request("POST", "/v1/chat/completions", CHAT) for _ in range(3)])
        assert [a["status"] for a in answers] == [200, 200, 429], answers
        assert int(answers[2]["headers"]["retry-after"]) >= 1
        assert "rate_limit_error" in answers[2]["body"] and "2 requests for this minute" in answers[2]["body"]
        event = next(l for l in s.logs().splitlines() if "comptech-event:" in l)
        found = json.loads(event.split("comptech-event: ", 1)[1])
        assert found["type"] == "limit_refused" and found["caller"] == "platform-a/report-writer"
        assert found["limit"] == "requests_per_minute"


def test_real_token_counts_replace_estimates_in_image():
    """Each call reserves only about 70 tokens but reports 1,000. With 3,000 a minute, the real counts must
    close the limit within a few calls; on estimates alone it would take about 40."""
    from tests.comptech.docker_stack import wait_for

    with Stack(IMAGE, limits={"tokens_per_minute": 3000}) as s:
        body = {**CHAT, "max_tokens": 10, "messages": [{"role": "user", "content": "usage:1000"}]}
        calls = []

        def refused() -> bool:
            calls.append(s.gateway_call("POST", "/v1/chat/completions", body)["status"])
            return calls[-1] == 429

        wait_for(refused, 60, "the token limit to close on real counts")
        assert len(calls) <= 6, calls
        assert set(calls[:-1]) == {200}


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/v1/completions", {"model": "local-model", "prompt": "usage:1000", "max_tokens": 10}),
        ("/v1/embeddings", {"model": "local-model", "input": "usage:1000"}),
    ],
)
def test_completions_and_embeddings_are_counted_in_image(path, body):
    """Each call reserves about 40 tokens but reports 1,000: with 2,500 a minute, real counts close the
    limit by the fourth call; on estimates alone it would take about 60."""
    from tests.comptech.docker_stack import wait_for

    with Stack(IMAGE, limits={"tokens_per_minute": 2500}) as s:
        statuses = []

        def refused() -> bool:
            statuses.append(s.gateway_call("POST", path, body)["status"])
            return statuses[-1] == 429

        wait_for(refused, 60, f"the token limit to close on {path} counts")
        assert len(statuses) <= 4 and set(statuses[:-1]) == {200}, statuses


def test_a_completions_stream_left_early_still_counts_for_the_day():
    """LiteLLM sends no report when a caller leaves a completions stream; the estimate must stay charged
    for the day, also after the call has closed."""
    from tests.comptech.docker_stack import wait_for

    body = {"model": "local-model", "prompt": "write", "max_tokens": 1000, "stream": True}
    with Stack(IMAGE, limits={"tokens_per_day": 1500}) as s:
        left = s.probe_many([{**s.gateway_request("POST", "/v1/completions", body), "leave_after_first_chunk": True}])[0]
        assert left["status"] == 200, left
        wait_for(lambda: "usage_unreported" in s.logs(), 90, "the call to close with no report")
        answer = s.gateway_call("POST", "/v1/completions", {**body, "stream": False})
        assert answer["status"] == 429 and "for today" in answer["body"], answer


def _config_with_timeout(tmp_path, seconds: int):
    config = tmp_path / "config.yaml"
    shipped = (ROOT / "gateway" / "comptech" / "config.yaml").read_text()
    config.write_text(shipped.replace("      api_key: os.environ/COMPTECH_GW_MODEL_API_KEY\n",
                                      f"      api_key: os.environ/COMPTECH_GW_MODEL_API_KEY\n      timeout: {seconds}\n"))
    config.chmod(0o644)
    tmp_path.chmod(0o755)
    return config


def test_a_timeout_keeps_the_day_charged(tmp_path):
    """A call that times out (408) may have made the model work: its estimate stays charged for the day."""
    from tests.comptech.docker_stack import wait_for

    body = {**CHAT, "max_tokens": 1000}
    with Stack(IMAGE, config=_config_with_timeout(tmp_path, 2), limits={"tokens_per_day": 1500}) as s:
        s.stub_control("slow-chat")
        answer = s.gateway_call("POST", "/v1/chat/completions", body)
        assert answer["status"] == 504 and "did not answer in time" in answer["body"], answer  # the engine said 408
        s.stub_control("serve-chat")
        wait_for(lambda: "usage_unreported" in s.logs(), 90, "the timed-out call to close with no count")
        later = s.gateway_call("POST", "/v1/chat/completions", body)
        assert later["status"] == 429 and "for today" in later["body"], later


def test_hanging_up_before_the_first_chunk_keeps_the_day_charged():
    from tests.comptech.docker_stack import wait_for

    body = {"model": "local-model", "prompt": "write", "max_tokens": 1000, "stream": True}
    with Stack(IMAGE, limits={"tokens_per_day": 1500}) as s:
        s.stub_control("slow-chat")  # the first chunk comes late, after the caller has gone
        [left] = s.probe_many([{**s.gateway_request("POST", "/v1/completions", body), "leave_after_dispatch": True}])
        assert left["status"] == 0 and s.stub_counts().get("/v1/completions") == 1
        wait_for(lambda: "usage_unreported" in s.logs(), 120, "the abandoned call to close with no count")
        s.stub_control("serve-chat")
        later = s.gateway_call("POST", "/v1/completions", {**body, "stream": False})
        assert later["status"] == 429 and "for today" in later["body"], later


def test_a_model_server_outage_gives_the_day_back():
    """Failures of the model server (5xx) must not use up applications' days."""
    from tests.comptech.docker_stack import wait_for

    body = {**CHAT, "max_tokens": 1000}
    with Stack(IMAGE, limits={"tokens_per_day": 2500}) as s:
        s.stub_control("fail-chat")
        failed = s.probe_many([s.gateway_request("POST", "/v1/chat/completions", body) for _ in range(2)])
        assert all(a["status"] >= 500 for a in failed), failed
        s.stub_control("serve-chat")
        # Two failed calls reserved about 2,100 of the 2,500; a third call (about 1,050) fits only
        # once they have closed and given the day back.
        wait_for(lambda: s.gateway_call("POST", "/v1/chat/completions", body)["status"] == 200, 90,
                 "the failed calls to give the day back")


def test_retries_are_off_in_image():
    """A failing model is called once per call: LiteLLM's retries would be model work counted as 0."""
    with Stack(IMAGE) as s:
        s.stub_control("fail-chat")
        before = s.stub_counts().get("/v1/chat/completions", 0)
        answer = s.gateway_call("POST", "/v1/chat/completions", CHAT)
        assert answer["status"] >= 400, answer
        assert s.stub_counts().get("/v1/chat/completions", 0) == before + 1
        s.stub_control("serve-chat")


def test_more_than_one_process_refused_in_image():
    """With --workers 2 the second worker cannot take the one-process socket; it stops the supervisor,
    so the container exits instead of serving with limits counted twice."""
    signin_dir = make_signin_dir(model_host="10.247.0.2:8000")
    records_dir = tempfile.mkdtemp(prefix="comptech-gw-test-records-")
    os.chmod(records_dir, 0o733)
    try:
        result = run_once(
            IMAGE,
            ["--network", "none", "--sysctl", "net.ipv4.ip_forward=0", "-e", "COMPTECH_GW_MASTER_KEY",
             "-e", "COMPTECH_GW_MODEL_API_BASE=http://10.247.0.2:8000/v1",
             "-e", "COMPTECH_GW_MODEL_API_KEY=none", "-e", "COMPTECH_GW_SIGNIN_FILE=/signin/signin.yaml",
             "-e", "COMPTECH_GW_RECORD_KEY_PLATFORM_A", "-v", f"{signin_dir}:/signin:ro", "-v", f"{records_dir}:/records"],
            ["--host", "0.0.0.0", "--port", "4000", "--loop", "asyncio", "--workers", "2"],
            env={"COMPTECH_GW_MASTER_KEY": TEST_KEY, "COMPTECH_GW_RECORD_KEY_PLATFORM_A": "r" * 40},
            timeout=240,
        )
    finally:
        _shutil.rmtree(signin_dir, ignore_errors=True)
        _shutil.rmtree(records_dir, ignore_errors=True)
    assert "Another gateway process is already running" in result.stderr, result.stderr[-3000:]


# ----- step 4: the record of every call -----
CANARY_PROMPT = "canary-prompt-7d1c"
CANARY_USER = "canary-user-31f9"


def _finals(entries: list[dict]) -> list[dict]:
    return [e for e in entries if e.get("entry") == "call" and e.get("phase") == "final"]


def test_every_call_is_recorded_without_text_in_image():
    from tests.comptech.docker_stack import wait_for

    with Stack(IMAGE) as s:
        token = s.token()
        calls = [
            ("/v1/chat/completions", {**CHAT, "user": CANARY_USER, "messages": [{"role": "user", "content": CANARY_PROMPT}]}),
            ("/v1/chat/completions", {**CHAT, "stream": True}),
            ("/v1/completions", {"model": "local-model", "prompt": CANARY_PROMPT, "max_tokens": 5}),
            ("/v1/embeddings", {"model": "local-model", "input": CANARY_PROMPT}),
        ]
        answers = s.probe_many([s.gateway_request("POST", p, b, token=token) for p, b in calls])
        assert [a["status"] for a in answers] == [200, 200, 200, 200], answers
        wait_for(lambda: len(_finals(s.record_entries())) >= 4, 60, "four final records")
        entries = s.record_entries()
        assert entries[0]["entry"] == "gateway_started" and entries[0]["on_keeper_failure"] == "refuse"
        write_aheads = [e for e in entries if e.get("phase") == "write_ahead"]
        finals = _finals(entries)
        assert len(write_aheads) == 4 and len(finals) == 4
        assert len({e["id"] for e in entries}) == len(entries)  # every entry has its own id
        for final in finals:
            assert final["caller"] == "platform-a/report-writer" and final["model"] == "local-model"
            assert final["model_kind"] == "own" and final["outcome"] == "answered" and final["status"] == 200
            assert isinstance(final["total_tokens"], int) and isinstance(final["duration_ms"], int)
            assert final["prompt_fingerprint"].startswith("hmac-sha256:k1:")
            assert final["engine_named_caller"] is True  # step 2's last check
        text = json.dumps(entries) + s.logs()
        for secret in (CANARY_PROMPT, CANARY_USER, token, s.master_key, s.record_key, "comptech-stub-reply"):
            assert secret not in text, secret


def test_keep_text_adds_text_for_that_application_only_in_image():
    from tests.comptech.docker_stack import wait_for

    with Stack(IMAGE, keep_text=("sql-helper",)) as s:
        body = {**CHAT, "messages": [{"role": "user", "content": CANARY_PROMPT}]}
        s.probe_many([s.gateway_request("POST", "/v1/chat/completions", body, token=s.token(app=a))
                      for a in ("sql-helper", "report-writer")])
        wait_for(lambda: len(_finals(s.record_entries())) >= 2, 60, "two final records")
        by_caller = {f["caller"]: f for f in _finals(s.record_entries())}
        assert CANARY_PROMPT in json.dumps(by_caller["platform-a/sql-helper"]["prompt_text"])
        assert "comptech-stub-reply" in json.dumps(by_caller["platform-a/sql-helper"]["answer_text"])
        assert "prompt_text" not in by_caller["platform-a/report-writer"]


def test_a_keeper_that_cannot_be_written_refuses_calls_in_image():
    from tests.comptech.docker_stack import wait_for

    with Stack(IMAGE, limits={"requests_per_minute": 3}) as s:
        assert s.gateway_call("POST", "/v1/chat/completions", CHAT)["status"] == 200
        (s.records_dir / "platform-a.jsonl").unlink()  # the keeper must reopen the file, and cannot
        s.records_dir.chmod(0o555)
        answer = s.gateway_call("POST", "/v1/chat/completions", CHAT)
        assert answer["status"] == 503 and "record keeper cannot be reached" in answer["body"], answer
        assert s.gateway_call("GET", "/health/readiness")["status"] == 200  # records never fail the probes
        assert s.gateway_call("POST", "/v1/chat/completions", CHAT)["status"] == 503  # the gate stays closed
        s.records_dir.chmod(0o733)
        # The writer finds the keeper working again within a few seconds and the gate opens by itself.
        wait_for(lambda: s.gateway_call("POST", "/v1/chat/completions", CHAT)["status"] == 200, 60, "the gate to open")
        # Refused calls gave their requests back: with a limit of 3, exactly one more call fits.
        assert [s.gateway_call("POST", "/v1/chat/completions", CHAT)["status"] for _ in range(2)] == [200, 429]
        wait_for(lambda: any(f.get("reason") == "keeper_unavailable" for f in _finals(s.record_entries())), 60,
                 "the refused call's final record")


def test_refusals_and_events_reach_the_keeper_in_image():
    from tests.comptech.docker_stack import wait_for

    with Stack(IMAGE, limits={"requests_per_minute": 1}) as s:
        s.probe_many([s.gateway_request("POST", "/v1/chat/completions", CHAT) for _ in range(4)])
        wait_for(lambda: any(e.get("entry") == "event" and e.get("type") == "limit_refused" for e in s.record_entries()),
                 60, "the limit event in the keeper")
        refused = [f for f in _finals(s.record_entries()) if f.get("outcome") == "refused"]
        assert len(refused) == 1 and refused[0]["reason"] == "requests_per_minute"  # the rest are folded


def test_a_caller_leaving_a_stream_is_recorded_in_image():
    from tests.comptech.docker_stack import wait_for

    body = {"model": "local-model", "prompt": "write", "max_tokens": 50, "stream": True}
    with Stack(IMAGE) as s:
        s.probe_many([{**s.gateway_request("POST", "/v1/completions", body), "leave_after_first_chunk": True}])
        wait_for(lambda: any(f.get("outcome") == "caller_left" for f in _finals(s.record_entries())), 90,
                 "a caller_left final record")


def test_shutdown_writes_finals_and_a_stop_note_in_image():
    from tests.comptech.docker_stack import wait_for

    with Stack(IMAGE) as s:
        assert s.gateway_call("POST", "/v1/chat/completions", CHAT)["status"] == 200
        docker("stop", "-t", "30", s.gateway)
        entries = s.record_entries()
        assert entries[-1]["entry"] == "gateway_stopped" and entries[-1]["waiting_left"] == 0
        assert len(_finals(entries)) == 1


def test_the_http_keeper_in_image():
    from tests.comptech.docker_stack import wait_for

    with Stack(IMAGE, record_mode="http") as s:
        assert s.gateway_call("POST", "/v1/chat/completions", CHAT)["status"] == 200
        wait_for(lambda: len(_finals(s.record_entries())) >= 1, 60, "a final record at the HTTP keeper")
        kinds = {e.get("entry") for e in s.record_entries()}
        assert {"gateway_started", "call"} <= kinds


def test_answer_fingerprints_follow_the_definition_in_image():
    """The gateway's answer fingerprint equals one computed here from the documented definition, and two
    streamed completions with different answers get different fingerprints."""
    from gateway.comptech import fingerprint as fp
    from tests.comptech.docker_stack import wait_for

    with Stack(IMAGE) as s:
        assert s.gateway_call("POST", "/v1/chat/completions", CHAT)["status"] == 200
        for word in ("alpha", "beta"):
            body = {"model": "local-model", "prompt": word, "max_tokens": 50, "stream": True}
            assert s.gateway_call("POST", "/v1/completions", body)["status"] == 200
        wait_for(lambda: len(_finals(s.record_entries())) >= 3, 60, "three final records")
        chat, first, second = _finals(s.record_entries())
        expected = fp.fingerprint(s.record_key.encode(), "k1", "report-writer", "answer",
                                  [{"content": "comptech-stub-reply", "reasoning_content": None, "tool_calls": None}])
        assert chat["answer_fingerprint"] == expected
        assert first["answer_fingerprint"] and first["answer_fingerprint"] != second["answer_fingerprint"]
        assert chat["engine_prompt_matches"] is True


def test_model_error_text_never_reaches_the_log_in_image():
    with Stack(IMAGE) as s:
        s.stub_control("echo-fail-chat")
        body = {**CHAT, "messages": [{"role": "user", "content": CANARY_PROMPT}]}
        answer = s.gateway_call("POST", "/v1/chat/completions", body)
        assert answer["status"] >= 500
        s.stub_control("serve-chat")
        assert CANARY_PROMPT not in s.logs()
        assert "http://stub:8000" not in s.logs()


def test_a_stop_during_a_call_writes_a_stopped_record_in_image():
    import subprocess as sp

    from tests.comptech.docker_stack import PYTHON as PY, wait_for

    command = ["--host", "0.0.0.0", "--port", "4000", "--loop", "asyncio", "--timeout-graceful-shutdown", "1"]
    with Stack(IMAGE, command=command) as s:
        s.stub_control("slow-chat")
        request = json.dumps([s.gateway_request("POST", "/v1/chat/completions", CHAT)])
        caller = sp.Popen(["docker", "exec", "-i", s.stub, PY, "/support/probe.py"], stdin=sp.PIPE, stdout=sp.PIPE, text=True)
        caller.stdin.write(request)
        caller.stdin.close()
        wait_for(lambda: s.stub_counts().get("/v1/chat/completions", 0) >= 1, 30, "the call to reach the model")
        docker("stop", "-t", "30", s.gateway)
        caller.wait(timeout=60)
        entries = s.record_entries()
        assert any(f.get("outcome") == "gateway_stopped" for f in _finals(entries)), entries[-3:]
        assert entries[-1]["entry"] == "gateway_stopped"


def test_a_retried_entry_is_stored_once_in_image():
    from tests.comptech.docker_stack import wait_for

    with Stack(IMAGE, record_mode="http") as s:
        s.stub_control("records-flaky")  # every entry's first POST fails, so the gateway retries it
        assert s.gateway_call("POST", "/v1/chat/completions", CHAT)["status"] in (200, 503)
        wait_for(lambda: len(_finals(s.record_entries())) >= 1, 90, "a final record despite the failures")
        posts = json.loads(s.probe("GET", "http://127.0.0.1:8000/records-posts")["body"])
        stored = s.record_entries()  # every entry the stub accepted, duplicates included
        assert len({e["id"] for e in stored}) == len(stored)  # the gateway never sent an accepted entry again
        assert any(n >= 2 for n in posts.values())  # and some entries were sent more than once


# ----- step 5: the model rules -----
def _config_with_relay(tmp_path):
    """The shipped settings plus relay-model: a hosted model reached through a relay (the stub, by its name relay)."""
    config = tmp_path / "config.yaml"
    shipped = (ROOT / "gateway" / "comptech" / "config.yaml").read_text()
    relay = ("  - model_name: relay-model\n    litellm_params:\n      model: hosted_vllm/relay-model\n"
             "      api_base: http://relay:8000/v1\n      api_key: os.environ/COMPTECH_GW_MODEL_API_KEY\n")
    config.write_text(shipped.replace("\ngeneral_settings:", relay + "\ngeneral_settings:", 1))
    config.chmod(0o644)
    tmp_path.chmod(0o755)
    return config


RELAY_MODELS = {"local-model": {"kind": "own", "host": "stub:8000"}, "relay-model": {"kind": "hosted", "host": "relay:8000"}}
RELAY_RULES = {"models": ["local-model", "relay-model"], "default_model_kinds": ["own"],
               "application_settings": {"sql-helper": {"model_kinds": []}}}


def test_the_model_rules_in_image(tmp_path):
    """An own-only application is refused the hosted model (which never sees the call), and answered by its own;
    an application feeding no model is refused; the model list, the records, the start note and the log agree."""
    from tests.comptech.docker_stack import wait_for

    canary = "comptech-canary-prompt-step5"
    with Stack(IMAGE, config=_config_with_relay(tmp_path), models=RELAY_MODELS, issuer_changes=RELAY_RULES) as s:
        hosted = s.gateway_call("POST", "/v1/chat/completions",
                                {"model": "relay-model", "messages": [{"role": "user", "content": canary}]})
        assert hosted["status"] == 403, hosted
        assert "it is a hosted model" in hosted["body"] and "permission_error" in hosted["body"]
        streamed = s.gateway_call("POST", "/v1/chat/completions", {**CHAT, "model": "relay-model", "stream": True})
        embedded = s.gateway_call("POST", "/v1/embeddings", {"model": "relay-model", "input": "x"})
        made_up = s.gateway_call("POST", "/v1/chat/completions", {**CHAT, "model": "made-up-model"})
        assert streamed["status"] == embedded["status"] == made_up["status"] == 403
        assert "local-model" not in made_up["body"] and "relay-model" not in made_up["body"]
        own = s.probe_many([
            s.gateway_request("POST", "/v1/chat/completions", CHAT),
            s.gateway_request("POST", "/v1/chat/completions", {**CHAT, "stream": True}),
            s.gateway_request("POST", "/v1/completions", {"model": "local-model", "prompt": "hi", "max_tokens": 5}),
            s.gateway_request("POST", "/v1/embeddings", {"model": "local-model", "input": "hi"}),
        ])
        assert [a["status"] for a in own] == [200, 200, 200, 200], own
        s.stub_control("fail-chat")
        assert s.gateway_call("POST", "/v1/chat/completions", CHAT)["status"] >= 500
        s.stub_control("serve-chat")
        assert s.stub_counts().get("model:relay-model", 0) == 0  # the hosted model never saw a call
        assert s.stub_counts().get("model:local-model", 0) == 5
        # An application registered as feeding no model.
        none = s.gateway_call("POST", "/v1/chat/completions", CHAT, token=s.token(app="sql-helper"))
        assert none["status"] == 403 and "feeding no model" in none["body"], none
        # The model list, per application.
        listed = json.loads(s.gateway_call("GET", "/v1/models")["body"])
        assert [m["id"] for m in listed["data"]] == ["local-model"]
        assert json.loads(s.gateway_call("GET", "/models", token=s.token(app="sql-helper"))["body"])["data"] == []
        # The records.
        def finals():
            return [e for e in s.record_entries() if e.get("phase") == "final"]

        # Refusals are folded per caller, reason and model: three first refusals; five model calls.
        wait_for(lambda: sum(e["outcome"] == "refused" for e in finals()) >= 3
                 and sum(e.get("model") == "local-model" for e in finals()) == 5, 90, "every final record")
        refusals = [(e["reason"], e.get("model"), e.get("model_kind")) for e in finals() if e["outcome"] == "refused"]
        assert ("model_kind_not_allowed", "relay-model", "hosted") in refusals
        assert ("model_not_approved", None, None) in refusals and ("no_models_allowed", None, None) in refusals
        calls = [e for e in finals() if e.get("model") == "local-model"]
        assert all(e["model_kind"] == "own" for e in calls)
        # LiteLLM called the checked model at its own address, on every path; a failed call is true or not known.
        answered = [e for e in calls if e["outcome"] == "answered"]
        assert sorted(e["kind"] for e in answered) == ["chat", "chat", "completion", "embedding"], calls
        assert all(e["engine_model_matches"] is True for e in answered), answered
        failed = [e for e in calls if e["outcome"] != "answered"]
        assert len(failed) == 1 and failed[0]["engine_model_matches"] in (True, None), failed
        assert "engine_called_another_model" not in json.dumps(s.record_entries())
        note = next(e for e in s.record_entries() if e.get("entry") == "gateway_started")
        assert note["models"] == RELAY_MODELS
        assert note["model_rules"]["applications"]["sql-helper"] == {"model_kinds": [], "models": []}
        assert note["model_rules"]["applications"]["report-writer"] == {"model_kinds": ["own"], "models": ["local-model"]}
        logs = s.logs()
        assert "model rules: model_kind_not_allowed model=relay-model" in logs
        assert canary not in logs and canary not in json.dumps(s.record_entries())


def test_a_model_moved_to_another_host_stops_start_up_in_image():
    stderr = start_and_expect_refusal({"COMPTECH_GW_MODEL_API_BASE": "http://10.247.0.3:8000/v1"})
    assert "Change both together" in stderr


def test_hosted_models_cannot_be_given_to_an_application_in_image():
    stderr = start_and_expect_refusal({}, issuer_changes={"application_settings": {"report-writer": {"model_kinds": ["own", "hosted"]}}})
    assert "Hosted models stay switched off" in stderr


def test_nothing_served_without_start_up_checks():
    """With uvicorn's lifespan off, the start-up checks never run, so nothing may be served."""
    with Stack(IMAGE, command=["--host", "0.0.0.0", "--port", "4000", "--loop", "asyncio", "--lifespan", "off"],
               expect_ready=False) as s:
        answers = s.probe_many([s.gateway_request("GET", "/health/readiness"), s.gateway_request("POST", "/v1/chat/completions", CHAT)])
    assert [a["status"] for a in answers] == [503, 503], answers


def test_uvloop_cannot_start():
    # uvloop is not in the image, so uvicorn itself cannot start on it. The check on any other
    # loop (checks.loop_problem) has a unit test.
    with pytest.raises(RuntimeError) as stopped:
        with Stack(IMAGE, command=["--host", "0.0.0.0", "--port", "4000", "--loop", "uvloop"]):
            pass
    assert "uvloop" in str(stopped.value)


def test_image_command_starts_on_python_loop():
    """The image's own CMD (no command given) starts to ready and serves."""
    with Stack(IMAGE) as s:
        assert s.gateway_call("POST", "/v1/chat/completions", CHAT)["status"] == 200
        assert "Run it with --loop asyncio" not in s.logs()


def test_engine_settings_are_not_in_the_image():
    """The engine's settings are set inside the gateway (engine_settings.py): docker inspect and docker history
    of the image show none of them, nor the engine's name anywhere (plan-no-litellm-name.md, point 5).
    The positive check first: what is read holds the image's own settings and command."""
    inspected = docker("image", "inspect", IMAGE).stdout
    history = docker("history", "--no-trunc", "--format", "{{.CreatedBy}}", IMAGE).stdout
    config = json.loads(inspected)[0]["Config"]
    assert "CONFIG_FILE_PATH=/app/gateway/comptech/config.yaml" in config["Env"]
    assert "gateway.comptech.main:app" in json.dumps(config["Entrypoint"]) and "CONFIG_FILE_PATH" in history
    for text in (inspected, history):
        assert "litellm" not in text.lower() and "berri" not in text.lower()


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
