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
import subprocess
import time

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


def gpu_memory_used_mib() -> int:
    """The GPU's memory in use, all programs together, read with nvidia-smi on the server (reading only)."""
    out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                         capture_output=True, text=True, check=True).stdout
    return int(out.split()[0])


@pytest.fixture(scope="module")
def gpu():
    before = server_snapshot()
    memory_before = gpu_memory_used_mib()
    stack = TwoNetworkStack(IMAGE, model="vllm")
    started = time.monotonic()
    with stack:
        # vLLM loads the model onto the GPU after the gateway is up: wait until a call is answered.
        wait_for(lambda: stack.gateway_call("POST", "/v1/chat/completions", chat("Say OK."))["status"] == 200, 900,
                 "the model server to load the model")
        stack.first_answer_seconds = time.monotonic() - started
        stack.gpu_memory_mib = gpu_memory_used_mib() - memory_before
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
    # Thinking is off at the model server. Qwen's template puts the opening <think> in the prompt, so a thinking
    # answer would show only the closing tag: both are looked for.
    assert "<think>" not in text and "</think>" not in text
    assert bool(BANGLA.search(text)) or not bangla, text


def test_thinking_is_off_so_a_short_answer_is_short(gpu):
    """With thinking on, "Say OK." would first spend many tokens on reasoning."""
    answer = gpu.gateway_call("POST", "/v1/chat/completions", chat("Say OK."))
    assert answer["status"] == 200
    assert json.loads(answer["body"])["usage"]["completion_tokens"] <= 10, answer["body"]


def answered_finals(gpu) -> list[dict]:
    return [e for e in gpu.record_entries() if e.get("phase") == "final" and e.get("status") == 200]


def test_records_say_own_matching_and_counted(gpu):
    """Every answered call's final record, streamed calls included. Two more calls (one plain, one streamed) give
    exactly two more records, whatever ran before."""
    count = len(answered_finals(gpu))
    assert gpu.gateway_call("POST", "/v1/chat/completions", chat("Say OK."))["status"] == 200
    assert gpu.gateway_call("POST", "/v1/chat/completions", chat("Say OK.", stream=True))["status"] == 200
    wait_for(lambda: len(answered_finals(gpu)) >= count + 2, 60, "the two final records")
    finals = answered_finals(gpu)
    assert len(finals) == count + 2
    for entry in finals:
        assert entry["model_kind"] == "own" and entry["engine_model_matches"] is True, entry
        assert entry["prompt_tokens"] > 0 and entry["completion_tokens"] > 0, entry


def test_a_bad_call_from_one_application_does_not_stop_another(gpu):
    bad = chat("hello", response_format={"type": "json_schema", "json_schema": {"name": "x", "schema": {"type": "nonsense"}}})
    assert gpu.gateway_call("POST", "/v1/chat/completions", bad, token=gpu.token(app="report-writer"))["status"] == 400
    assert gpu.gateway_call("POST", "/v1/chat/completions", chat("Say OK."), token=gpu.token(app="sql-helper"))["status"] == 200


def test_prompt_text_never_in_the_model_servers_log(gpu):
    """Good and failed calls, each reaching vLLM itself: a failed call is where a server is most likely to log
    the prompt. Each of the six calls leaves exactly one access line, so the test waits for six more lines (in
    both output streams) before it reads the log, and then requires exactly six."""
    marker = "comptech-marker-" + secrets.token_hex(8)
    lines_before = gpu.model_logs().count("POST /v1/chat/completions")
    assert gpu.gateway_call("POST", "/v1/chat/completions", chat(f"Repeat {marker}"))["status"] == 200
    # Too long for the model: a prompt past vLLM's 32,768 tokens, under the gateway's own limits, so vLLM refuses
    # it and the gateway answers with the too-long row (Fable's review of the no-name build, finding 3b).
    too_long = gpu.gateway_call("POST", "/v1/chat/completions", chat(f"Repeat {marker} " + "word " * 40_000, max_tokens=5))
    assert too_long["status"] == 400 and json.loads(too_long["body"])["error"]["code"] == "context_length_exceeded", too_long
    # Asking for more answer tokens than the model allows is a wrong field value, as vLLM words it ("max_tokens=40000
    # cannot be greater than max_model_len=32768"): the general 400 row, not the too-long one.
    too_many = gpu.gateway_call("POST", "/v1/chat/completions", chat(f"Repeat {marker}", max_tokens=40_000))
    assert too_many["status"] == 400 and json.loads(too_many["body"])["error"]["code"] == "invalid_request", too_many
    bad_schema = gpu.gateway_call("POST", "/v1/chat/completions", chat(f"Repeat {marker}", response_format={
        "type": "json_schema", "json_schema": {"name": "x", "schema": {"type": "nonsense"}}}))
    assert bad_schema["status"] == 400, bad_schema
    gpu.probe_many([{**gpu.gateway_request("POST", "/v1/chat/completions", chat(f"Repeat {marker}", stream=True)),
                     "leave_after_first_chunk": True}], via=gpu.caller)  # a stream cut short
    assert gpu.gateway_call("POST", "/v1/chat/completions", chat("Say OK."))["status"] == 200
    wait_for(lambda: gpu.model_logs().count("POST /v1/chat/completions") >= lines_before + 6, 120,
             "the model server's log to show all six calls")
    logs = gpu.model_logs()
    assert logs.count("POST /v1/chat/completions") == lines_before + 6
    assert marker not in logs


def test_every_route_but_health_needs_the_key(gpu):
    base = f"http://{gpu.model_ip}:8000"
    # vLLM's routes as written out above, a path vLLM does not have, and the same routes with a wrong key.
    routes = [*VLLM_ROUTES, ("GET", "/" + secrets.token_hex(6)), ("POST", "/" + secrets.token_hex(6))]
    requests = [{"method": m, "url": base + p, "body": "{}" if m == "POST" else None} for m, p in routes]
    requests += [{**r, "token": secrets.token_urlsafe(32)} for r in requests]
    answers = probe_from(gpu.gateway, requests)
    assert [(r["method"], r["url"], a["status"]) for r, a in zip(requests, answers) if a["status"] != 401] == []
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


def test_text_only(gpu):
    """A message with a picture, sent straight to vLLM with the key (the gateway's body rules would refuse it
    first), is refused by vLLM itself: reading images is off. The picture is written in the call, so nothing is
    fetched."""
    pixel = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
    body = {"model": "local-model", "max_tokens": 5, "messages": [{"role": "user", "content": [
        {"type": "text", "text": "What is in this picture?"}, {"type": "image_url", "image_url": {"url": pixel}}]}]}
    answer = probe_from(gpu.gateway, [{"method": "POST", "url": f"http://{gpu.model_ip}:8000/v1/chat/completions",
                                       "body": json.dumps(body), "token": gpu.model_key}])[0]
    assert answer["status"] == 400, answer


# What the GPU hand-over (CDI, nvidia.com/gpu=all) and the stack file put in the model server, apart from the
# driver's own library files and Docker's usual mounts. A change in either shows here, for a person to judge.
# Two of these are more than CUDA needs (plan-step-6.md, Risks): NVIDIA's persistence program's socket on the
# server, and the display card's device files (/dev/dri).
EXPECTED_MOUNTS = {
    "/comptech/fetch_weights.py", "/comptech/key_guard.py", "/comptech/launch_model.py", "/comptech/licences",
    "/comptech/weights.lock", "/jit", "/tmp", "/weights",
    "/run/nvidia-ctk-hook/*", "/run/nvidia-persistenced/socket",
    "/etc/OpenCL/vendors/nvidia.icd", "/etc/vulkan/icd.d/nvidia_icd.json", "/etc/vulkan/implicit_layer.d/nvidia_layers.json",
    "/usr/bin/nvidia-cuda-mps-control", "/usr/bin/nvidia-cuda-mps-server", "/usr/bin/nvidia-debugdump",
    "/usr/bin/nvidia-persistenced", "/usr/bin/nvidia-smi", "/usr/bin/nvidia-xconfig",
    "/usr/lib/firmware/nvidia/*/gsp_ga10x.bin", "/usr/lib/firmware/nvidia/*/gsp_tu10x.bin",
    "/usr/share/X11/xorg.conf.d/10-nvidia.conf", "/usr/share/egl/egl_external_platform.d/10_nvidia_wayland.json",
    "/usr/share/egl/egl_external_platform.d/15_nvidia_gbm.json", "/usr/share/egl/egl_external_platform.d/20_nvidia_xcb.json",
    "/usr/share/egl/egl_external_platform.d/20_nvidia_xlib.json", "/usr/share/glvnd/egl_vendor.d/10_nvidia.json",
    "/usr/share/nvidia/nvoptix.bin",
}
DOCKER_MOUNTS = {"/", "/dev", "/dev/mqueue", "/dev/pts", "/dev/shm", "/etc/hostname", "/etc/hosts", "/etc/resolv.conf"}
EXPECTED_DEVICES = {
    "/dev/nvidia0", "/dev/nvidiactl", "/dev/nvidia-uvm", "/dev/nvidia-uvm-tools", "/dev/nvidia-modeset",
    "/dev/dri/card0", "/dev/dri/renderD128",
    "/dev/null", "/dev/zero", "/dev/full", "/dev/random", "/dev/urandom", "/dev/tty",
}
LISTING = r"""
import json, os, stat
mounts = sorted({line.split()[4] for line in open("/proc/self/mountinfo")})
devices = []
for root, dirs, files in os.walk("/dev"):
    if root.startswith(("/dev/pts", "/dev/shm", "/dev/mqueue")):
        continue
    for name in files:
        path = os.path.join(root, name)
        if stat.S_ISCHR(os.lstat(path).st_mode):
            devices.append(path)
print(json.dumps({"mounts": mounts, "devices": sorted(devices)}))
"""


def normal_mount(path: str) -> str | None:
    """The mount as EXPECTED_MOUNTS writes it, or None for Docker's own and the driver's library files."""
    if path in DOCKER_MOUNTS or path.startswith(("/proc", "/sys")):
        return None  # Docker's own, and its masking of parts of /proc and /sys
    if re.fullmatch(r"/usr/lib/x86_64-linux-gnu/(.+/)?[^/]+\.so(\.[0-9.]+)?", path):
        return None  # the driver's library files, which CUDA needs
    path = re.sub(r"^/run/nvidia-ctk-hook/[0-9a-f-]+$", "/run/nvidia-ctk-hook/*", path)
    return re.sub(r"^/usr/lib/firmware/nvidia/[0-9.]+/", "/usr/lib/firmware/nvidia/*/", path)


def test_the_model_server_gets_exactly_the_expected_mounts_and_devices(gpu):
    found = json.loads(docker("exec", gpu.model_container, "python3", "-I", "-c", LISTING).stdout)
    mounts = {m for m in map(normal_mount, found["mounts"]) if m is not None}
    assert mounts == EXPECTED_MOUNTS, {"unexpected": sorted(mounts - EXPECTED_MOUNTS), "missing": sorted(EXPECTED_MOUNTS - mounts)}
    devices = set(found["devices"])
    assert devices == EXPECTED_DEVICES, {"unexpected": sorted(devices - EXPECTED_DEVICES), "missing": sorted(EXPECTED_DEVICES - devices)}


def test_gpu_memory_and_time_to_first_answer(gpu):
    """Measured, for the plan's results; the run's output shows them (pytest -s)."""
    print(f"\nvLLM: first answer {gpu.first_answer_seconds:.0f} s after the stack began; GPU memory used {gpu.gpu_memory_mib} MiB")
    assert 0 < gpu.gpu_memory_mib <= 0.85 * 20475 + 512  # vLLM's share of the 20 GB card, with a small margin


def test_vllm_runs_hardened(gpu):
    config = gpu.inspect(gpu.model_container)
    host = config["HostConfig"]
    assert "The key and the weights passed their checks; starting vLLM." in gpu.model_logs()
    weights = [m for m in config["Mounts"] if m["Destination"] == "/weights"]
    assert len(weights) == 1 and weights[0]["RW"] is False, weights
    assert config["Config"]["User"] == "65532:65532" and host["ReadonlyRootfs"] is True
    assert host["CapDrop"] == ["ALL"] and "no-new-privileges:true" in host["SecurityOpt"]
    assert host["IpcMode"] != "host" and not host["Privileged"] and not host.get("PortBindings")
    env = dict(e.split("=", 1) for e in config["Config"]["Env"])
    assert "VLLM_DEBUG_LOG_API_SERVER_RESPONSE" not in env and env["HF_HUB_OFFLINE"] == "1"
