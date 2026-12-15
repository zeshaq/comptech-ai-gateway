"""GPU test of step 6: model-server/compose.yaml itself, with vLLM on the GPU (plan-step-6.md, points 4 and 6).

The other GPU tests (test_model_server_gpu.py) run vLLM with "docker run", built from the stack file's settings.
This one starts the stack file with docker compose, changing only names, network ranges, fixed addresses and the
rules file (docker_stack.ComposeStack, model="vllm"). It shows that compose hands the GPU over through CDI, that
the model service's entry point, files and health check work as written, and that a call through the gateway is
answered.

It runs after test_model_server_gpu.py (pytest takes the files in name order), whose vLLM is stopped by then:
there is room on the GPU for one vLLM at a time. Skipped, with the reason, as the other GPU tests are.
    COMPTECH_GW_IMAGE=comptech-gw:dev pytest tests/comptech/test_model_server_gpu_compose.py
"""

import json
import os
import shutil

import pytest

from tests.comptech.docker_stack import ComposeStack, docker, gpu_ready, leftovers, restarted_since, server_snapshot, wait_for

IMAGE = os.environ.get("COMPTECH_GW_IMAGE")
WHY_NOT = gpu_ready() if IMAGE and shutil.which("docker") else "set COMPTECH_GW_IMAGE to a built image; needs the docker CLI"

pytestmark = pytest.mark.skipif(WHY_NOT is not None, reason=WHY_NOT or "")


def test_the_stack_file_runs_vllm_on_the_gpu():
    before = server_snapshot()
    with ComposeStack(IMAGE, model="vllm") as stack:
        # The health check runs every 15 seconds once vLLM is up; the weights check and loading come first.
        wait_for(lambda: stack.model_health() in ("healthy", "unhealthy") or
                 docker("inspect", "-f", "{{.State.Running}}", stack.model, check=False).stdout.strip() != "true",
                 900, "the model service's health check")
        assert stack.model_health() == "healthy", docker("logs", "--tail", "50", stack.model, check=False).stderr[-3000:]
        logs = docker("logs", stack.model, check=False)
        assert "The key and the weights passed their checks; starting vLLM." in logs.stdout + logs.stderr
        # The GPU arrived through CDI: its device file is there, and vLLM (healthy) is using it.
        found = docker("exec", stack.model, "python3", "-I", "-c", "import os; print(os.path.exists('/dev/nvidia0'))")
        assert found.stdout.strip() == "True"
        answer = stack.call(stack.token())
        assert answer["status"] == 200, answer
        assert json.loads(answer["body"])["choices"][0]["message"]["content"].strip()
    assert restarted_since(before) == []
    assert not [n for n in leftovers() if n.startswith(stack.prefix)], leftovers()
