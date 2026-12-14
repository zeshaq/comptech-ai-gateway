"""Image tests of step 6 that need no GPU: the stub model server in vLLM's place, on the stack's two networks
(plan-step-6.md, test table rows 1, 2 and 7).

Run only when COMPTECH_GW_IMAGE names a built image, for example:
    COMPTECH_GW_IMAGE=comptech-gw:dev pytest tests/comptech/test_model_server_image.py
"""

import json
import os
import shutil
import socket
import subprocess

import pytest

from tests.comptech.docker_stack import (PYTHON, SUPPORT, TwoNetworkStack, docker, leftovers, restarted_since, server_snapshot,
                                         wait_for)

IMAGE = os.environ.get("COMPTECH_GW_IMAGE")

pytestmark = [
    pytest.mark.skipif(IMAGE is None, reason="set COMPTECH_GW_IMAGE to a built image"),
    pytest.mark.skipif(shutil.which("docker") is None, reason="needs the docker CLI"),
]

CHAT = {"model": "local-model", "messages": [{"role": "user", "content": "hello"}]}
STUB_REPLY = "comptech-stub-reply"
OUTSIDE = [["1.1.1.1", 443], ["8.8.8.8", 53], ["2606:4700:4700::1111", 443], ["lookup", "example.com"]]


@pytest.fixture(scope="module")
def two():
    before = server_snapshot()
    stack = TwoNetworkStack(IMAGE)
    with stack:
        yield stack
    # Nothing else on the server changed, and nothing of this run is left (plan point 7).
    assert restarted_since(before) == []
    assert not [n for n in leftovers() if n.startswith(stack.prefix)], leftovers()


def failed(results: list[str]) -> bool:
    return all(r.startswith(("failed", "timeout")) for r in results)


def test_a_call_from_the_front_network_reaches_the_model_through_the_gateway(two):
    answer = two.gateway_call("POST", "/v1/chat/completions", CHAT)
    assert answer["status"] == 200, answer
    assert STUB_REPLY in answer["body"]
    assert two.stub_counts().get("model:local-model", 0) >= 1


def test_the_model_server_cannot_be_reached_from_the_front_network(two):
    """By address, not by name: from the caller on the front network, nothing on the model server answers."""
    results = two.connect_from(two.caller, [[two.model_ip, 8000], [two.model_ip, 22], [two.gateway_models_ip, 4000]])
    assert failed(results), results
    assert two.connect_from(two.caller, [[two.gateway_front_ip, 4000]]) == ["connected"]  # the door is open


def test_the_model_server_cannot_be_reached_from_another_network(two):
    from tests.comptech.docker_stack import create_internal_network

    two.networks.append(create_internal_network(f"{two.prefix}-other"))
    other = two._run("other", ["-v", f"{SUPPORT}:/support:ro", "--entrypoint", PYTHON], ["-c", "import signal\nsignal.pause()\n"],
                     network_args=["--network", two.networks[-1]])
    assert failed(two.connect_from(other, [[two.model_ip, 8000], [two.gateway_front_ip, 4000]]))


def test_the_model_server_cannot_be_reached_from_the_server_itself(two):
    """The models network is isolated: the server has no address on it and no route to it."""
    assert two.bridge_address(two.models_net) in ("", "<nil>") or not _has_local_address(two.bridge_address(two.models_net))
    route = subprocess.run(["ip", "route", "get", two.model_ip], capture_output=True, text=True).stdout
    bridge = "br-" + two.network(two.models_net)["Id"][:12]
    assert bridge not in route, route
    s = socket.socket()
    s.settimeout(3)
    try:
        assert s.connect_ex((two.model_ip, 8000)) != 0
    except socket.timeout:
        pass
    finally:
        s.close()


def _has_local_address(address: str) -> bool:
    out = subprocess.run(["ip", "-4", "-o", "addr"], capture_output=True, text=True).stdout
    return f" {address}/" in out


def test_only_the_gateway_and_the_model_server_join_the_models_network(two):
    network = two.network(two.models_net)
    assert network["Internal"] is True and network["EnableIPv6"] is False
    assert network["Options"].get("com.docker.network.bridge.gateway_mode_ipv4") == "isolated"
    members = sorted(c["Name"] for c in network["Containers"].values())
    assert members == sorted([two.gateway, two.stub])
    front = two.network(two.front_net)
    assert front["Internal"] is True and front["EnableIPv6"] is False


def test_the_model_server_is_on_one_network_publishes_nothing_and_shares_nothing(two):
    for container in (two.stub, two.gateway):
        config = two.inspect(container)
        host = config["HostConfig"]
        assert host["NetworkMode"] not in ("host", "bridge", "default"), container
        published = [p for p in (config["NetworkSettings"].get("Ports") or {}).values() if p]  # None: exposed only
        assert not host.get("PortBindings") and not published, container
        assert host["IpcMode"] != "host" and host["PidMode"] != "host" and not host["Privileged"], container
    front, models = two.network(two.front_net)["Name"], two.network(two.models_net)["Name"]
    assert list(two.inspect(two.stub)["NetworkSettings"]["Networks"]) == [models]
    assert sorted(two.inspect(two.gateway)["NetworkSettings"]["Networks"]) == sorted([front, models])
    assert two.inspect(two.stub)["NetworkSettings"]["Networks"][models]["IPAddress"] == two.model_ip


def test_an_impostor_with_the_model_servers_names_on_the_front_network_receives_nothing(two):
    """The gateway calls the model server by its fixed address; a container named like it elsewhere gets nothing."""
    impostor = two._run("impostor", ["--network-alias", "vllm", "--network-alias", "stub", "-v", f"{SUPPORT}:/support:ro",
                                     "--entrypoint", PYTHON], ["/support/stub_model.py"], network_args=["--network", two.front_net])
    wait_for(lambda: two.probe("GET", "http://127.0.0.1:8000/health", via=impostor)["status"] == 200, 60, "the impostor")
    before = two.stub_counts().get("model:local-model", 0)
    assert two.gateway_call("POST", "/v1/chat/completions", CHAT)["status"] == 200
    assert two.stub_counts().get("model:local-model", 0) == before + 1
    seen = json.loads(two.probe("GET", "http://127.0.0.1:8000/counts", via=impostor)["body"])
    assert not any(k.startswith(("model:", "/v1")) for k in seen), seen
    assert two.probe("GET", "http://127.0.0.1:8000/seen", via=impostor)["body"] == "[]"  # no key reached it


def test_no_route_out_from_the_model_server(two):
    attempts = OUTSIDE + [[a, 8000] for a in (two.bridge_address(two.front_net),) if a] + [[two.gateway_front_ip, 4000]]
    results = two.connect_from(two.stub, attempts)
    assert failed(results), results


def test_no_route_out_from_a_fresh_process_in_the_gateway(two):
    """A process started with docker exec does not carry the gateway's connection check: the networks alone
    must stop it reaching outside."""
    results = two.connect_from(two.gateway, OUTSIDE)
    assert failed(results), results


def test_forwarding_is_off_in_the_gateway(two):
    for path in ("/proc/sys/net/ipv4/ip_forward", "/proc/sys/net/ipv6/conf/all/forwarding"):
        assert docker("exec", two.gateway, "cat", path).stdout.strip() == "0"


def test_the_gateways_code_refuses_the_servers_own_address(two):
    """The front network cannot be isolated, so the server has an address there. The gateway's connection check,
    narrowed to the rules file's endpoints, refuses it before any packet is sent; the model server is allowed."""
    front_bridge = two.bridge_address(two.front_net)
    assert front_bridge, "the front network should give the server an address"
    code = (
        "import json, socket\n"
        "from gateway.comptech import egress\n"
        "egress.install()\n"
        f"egress.restrict_to([({two.model_ip!r}, 8000)])\n"
        "out = []\n"
        f"for host, port in [({front_bridge!r}, 22), ({front_bridge!r}, 8000), ({two.gateway_front_ip!r}, 4000), ({two.model_ip!r}, 8000)]:\n"
        "    s = socket.socket()\n"
        "    s.settimeout(3)\n"
        "    try:\n"
        "        s.connect((host, port))\n"
        "        out.append('connected')\n"
        "    except PermissionError:\n"
        "        out.append('refused')\n"
        "    except OSError as e:\n"
        "        out.append('other: ' + str(e))\n"
        "    s.close()\n"
        "print(json.dumps(out))\n"
    )
    result = docker("exec", two.gateway, PYTHON, "-c", code)
    assert result.stdout.strip() == '["refused", "refused", "refused", "connected"]', result.stdout + result.stderr


def test_the_running_gateway_connected_only_to_the_model_server(two):
    """Its own connection record: every allowed connection was to the model server's fixed address."""
    lines = [l for l in two.egress_lines() if l.startswith("allowed ")]
    assert lines and all(l == f"allowed connect '{two.model_ip}' 8000" for l in lines), lines


def test_the_key_reaches_the_model_server(two):
    assert f"Bearer {two.model_key}" in two.stub_seen_authorization()
