"""GPU tests of step 6: vLLM with the downloaded model, on the stack's two networks, run as the stack file runs it
(plan-step-6.md, test table rows 1, 2 and 4 to 7).

Skipped, with the reason, until the GPU is reachable through CDI, the weights are in the volume
comptech-gw-weights and the vLLM image is present. They never pull an image or download weights.
    COMPTECH_GW_IMAGE=comptech-gw:dev pytest tests/comptech/test_model_server_gpu.py
"""

import json
import os
import re
import secrets
import shutil

import pytest

from tests.comptech.docker_stack import (TwoNetworkStack, docker, gpu_ready, leftovers, no_route, probe_from, restarted_since,
                                         run_once, server_addresses, server_snapshot, vllm_run, wait_for)

IMAGE = os.environ.get("COMPTECH_GW_IMAGE")
WHY_NOT = gpu_ready() if IMAGE and shutil.which("docker") else "set COMPTECH_GW_IMAGE to a built image; needs the docker CLI"

pytestmark = pytest.mark.skipif(WHY_NOT is not None, reason=WHY_NOT or "")

BANGLA = re.compile("[ঀ-৿]")
# vLLM 0.35.0's routes, read from its source (vllm/entrypoints). Each must need the key; /health alone does not.
VLLM_ROUTES = [("POST", "/invocations"), ("POST", "/v1/chat/completions"), ("POST", "/v1/completions"),
               ("GET", "/v1/models"), ("POST", "/tokenize"), ("POST", "/detokenize"), ("GET", "/metrics"),
               ("GET", "/version"), ("GET", "/load"), ("POST", "/ping"), ("GET", "/ping"), ("POST", "/pooling"),
               ("POST", "/v1/embeddings"), ("POST", "/v1/responses"), ("GET", "/openapi.json"), ("GET", "/docs"),
               ("POST", "/v1/audio/transcriptions"), ("GET", "/server_info"), ("POST", "/reset_prefix_cache")]


def chat(content: str, **more) -> dict:
    return {"model": "local-model", "messages": [{"role": "user", "content": content}], "max_tokens": 200, **more}


@pytest.fixture(scope="module")
def gpu():
    before = server_snapshot()
    stack = TwoNetworkStack(IMAGE, model="vllm")
    with stack:
        # vLLM loads the model onto the GPU after the gateway is up: wait until a call is answered.
        wait_for(lambda: stack.gateway_call("POST", "/v1/chat/completions", chat("Say OK."))["status"] == 200, 900,
                 "the model server to load the model")
        yield stack
    assert restarted_since(before) == []
    assert not [n for n in leftovers() if n.startswith(stack.prefix)], leftovers()


def text_of(answer: dict) -> str:
    """The answer's text, from a plain answer or from a stream of chunks."""
    body = answer["body"]
    if body.lstrip().startswith("{"):
        return json.loads(body)["choices"][0]["message"]["content"] or ""
    parts = []
    for line in body.splitlines():
        if line.startswith("data: ") and line != "data: [DONE]":
            delta = json.loads(line[6:])["choices"]
            parts.append((delta[0].get("delta") or {}).get("content") or "" if delta else "")
    return "".join(parts)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(("prompt", "bangla"), [("Name three colours, in English.", False),
                                                ("বাংলায় তিনটি রঙের নাম লিখুন।", True)])
def test_answers_in_english_and_bangla(gpu, prompt, bangla, stream):
    answer = gpu.gateway_call("POST", "/v1/chat/completions", chat(prompt, stream=stream))
    assert answer["status"] == 200, answer
    text = text_of(answer)
    assert text.strip(), answer
    assert "<think>" not in text  # thinking is off at the model server
    assert bool(BANGLA.search(text)) or not bangla, text


def test_records_say_own_matching_and_counted(gpu):
    """Every answered call's final record, streamed calls included (the earlier tests sent both kinds)."""
    count = len([e for e in gpu.record_entries() if e.get("phase") == "final"])
    assert gpu.gateway_call("POST", "/v1/chat/completions", chat("Say OK.", stream=True))["status"] == 200
    wait_for(lambda: len([e for e in gpu.record_entries() if e.get("phase") == "final"]) > count, 60, "the final record")
    finals = [e for e in gpu.record_entries() if e.get("phase") == "final" and e.get("status") == 200]
    assert len(finals) >= 5
    for entry in finals:
        assert entry["model_kind"] == "own" and entry["litellm_model_matches"] is True, entry
        assert entry["prompt_tokens"] > 0 and entry["completion_tokens"] > 0, entry


def test_a_bad_call_from_one_application_does_not_stop_another(gpu):
    bad = chat("hello", response_format={"type": "json_schema", "json_schema": {"name": "x", "schema": {"type": "nonsense"}}})
    assert gpu.gateway_call("POST", "/v1/chat/completions", bad, token=gpu.token(app="report-writer"))["status"] == 400
    assert gpu.gateway_call("POST", "/v1/chat/completions", chat("Say OK."), token=gpu.token(app="sql-helper"))["status"] == 200


def test_prompt_text_never_in_the_model_servers_log(gpu):
    marker = "comptech-marker-" + secrets.token_hex(8)
    gpu.gateway_call("POST", "/v1/chat/completions", chat(f"Repeat {marker}"))
    gpu.gateway_call("POST", "/v1/chat/completions", chat(f"Repeat {marker}", max_tokens=10**6))  # too long
    gpu.gateway_call("POST", "/v1/chat/completions", chat(f"Repeat {marker}", response_format={"type": "json_schema",
                     "json_schema": {"name": "x", "schema": {"type": "nonsense"}}}))  # a bad schema
    gpu.probe_many([{**gpu.gateway_request("POST", "/v1/chat/completions", chat(f"Repeat {marker}", stream=True)),
                     "leave_after_first_chunk": True}], via=gpu.caller)
    # A later call's access line shows the log has caught up before it is read: count the lines in both of the
    # model server's output streams just before that call, then wait for one more.
    lines_before = gpu.model_logs().count("POST /v1/chat/completions")
    ending = gpu.gateway_call("POST", "/v1/chat/completions", chat("Say OK."))
    assert ending["status"] == 200
    wait_for(lambda: gpu.model_logs().count("POST /v1/chat/completions") > lines_before, 60,
             "the model server's log to show the last call")
    assert marker not in gpu.model_logs()


def test_every_route_but_health_needs_the_key(gpu):
    base = f"http://{gpu.model_ip}:8000"
    requests = [{"method": m, "url": base + p, "body": "{}" if m == "POST" else None} for m, p in VLLM_ROUTES]
    answers = probe_from(gpu.gateway, requests)
    assert [(r["url"], a["status"]) for r, a in zip(requests, answers) if a["status"] != 401] == []
    assert probe_from(gpu.gateway, [{"method": "GET", "url": base + "/health", "body": None}])[0]["status"] == 200
    keyed = probe_from(gpu.gateway, [{"method": "GET", "url": base + "/v1/models", "body": None, "token": gpu.model_key}])[0]
    assert keyed["status"] == 200


def test_no_shared_memory_of_earlier_calls(gpu):
    """Prefix caching off, shown by behaviour: the same long prompt twice never hits vLLM's prefix cache."""
    prompt = "Summarise in one word: " + " ".join(["the quarterly ledger balances"] * 200)
    for _ in range(2):
        assert gpu.gateway_call("POST", "/v1/chat/completions", chat(prompt, max_tokens=5))["status"] == 200
    metrics = probe_from(gpu.gateway, [{"method": "GET", "url": f"http://{gpu.model_ip}:8000/metrics", "body": None,
                                        "token": gpu.model_key}])[0]["body"]
    # Only the count itself, vllm:prefix_cache_hits_total{...}, not its "_created" time stamp.
    hits = [float(l.rsplit(" ", 1)[1]) for l in metrics.splitlines() if l.startswith("vllm:prefix_cache_hits_total{")]
    assert hits and all(h == 0 for h in hits), [l for l in metrics.splitlines() if "prefix_cache" in l]


def test_the_key_is_in_no_log(gpu):
    for container in (gpu.gateway, gpu.model_container):
        logs = docker("logs", container, check=False)
        assert gpu.model_key not in logs.stdout + logs.stderr, container


def test_vllm_is_reachable_only_through_the_gateway_and_has_no_route_out(gpu):
    assert no_route(gpu.connect_from(gpu.caller, [[gpu.model_ip, 8000]]))
    outside = [["1.1.1.1", 443], ["2606:4700:4700::1111", 443], ["lookup", "huggingface.co"], [gpu.gateway_front_ip, 4000]]
    outside += [[address, port] for address in server_addresses().values() for port in (22, 8000)]
    results = gpu.connect_from(gpu.model_container, outside)
    assert no_route(results), list(zip(outside, results))


def test_a_short_key_stops_the_model_server_before_vllm_starts():
    """The entry point checks the key's length before anything else; vLLM never starts and the GPU is not used.
    No network: it stops before it would need one."""
    args, command, image = vllm_run()
    result = run_once(image, ["--network", "none", *args], command, env={"VLLM_API_KEY": "short"}, timeout=600)
    assert result.returncode != 0
    output = result.stdout + result.stderr
    assert "The model server will not start" in output and "VLLM_API_KEY of at least 32 characters" in output, output[-2000:]
    assert "starting vLLM" not in output


def test_vllm_runs_hardened(gpu):
    config = gpu.inspect(gpu.model_container)
    host = config["HostConfig"]
    assert config["Config"]["User"] == "65532:65532" and host["ReadonlyRootfs"] is True
    assert host["CapDrop"] == ["ALL"] and "no-new-privileges:true" in host["SecurityOpt"]
    assert host["IpcMode"] != "host" and not host["Privileged"] and not host.get("PortBindings")
    env = dict(e.split("=", 1) for e in config["Config"]["Env"])
    assert "VLLM_DEBUG_LOG_API_SERVER_RESPONSE" not in env and env["HF_HUB_OFFLINE"] == "1"
