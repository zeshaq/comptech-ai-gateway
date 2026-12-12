"""Unit tests for gateway/comptech/egress.py: every connection judged by its address."""

import socket
from types import SimpleNamespace

import httpx
import pytest

from gateway.comptech import egress


@pytest.mark.parametrize(
    "host",
    ["10.0.0.5", "172.20.0.3", "192.168.1.9", "127.0.0.1", "fd12::5", "::1", "::ffff:10.0.0.5", "fe12::1%eth0".replace("fe12", "fd12")],
)
def test_private_addresses_allowed(host):
    assert egress.address_allowed(host)


@pytest.mark.parametrize(
    "host",
    [
        "8.8.8.8", "203.0.113.9", "169.254.169.254", "::ffff:169.254.169.254", "fd00:ec2::254", "fd20:ce::254",
        "100.64.0.1", "2606:4700::1111", "2002:808:808::1", "64:ff9b::808:808", "0.0.0.0", "::", "fe80::1%eth0",
        "api.openai.com", "stub", "", None, 42,
    ],
)
def test_other_addresses_refused(host):
    assert not egress.address_allowed(host)


def fake_socket(family: int) -> SimpleNamespace:
    return SimpleNamespace(family=family)


@pytest.mark.parametrize("event", ["socket.connect", "socket.sendto"])
def test_hook_refuses_outside_addresses(event, capsys):
    with pytest.raises(PermissionError):
        egress._hook(event, (fake_socket(socket.AF_INET), ("203.0.113.9", 80)))
    assert "comptech-egress: refused" in capsys.readouterr().err


def test_hook_refuses_names():
    with pytest.raises(PermissionError):
        egress._hook("socket.connect", (fake_socket(socket.AF_INET), ("api.openai.com", 443)))


def test_hook_allows_local_and_logs_when_asked(monkeypatch, capsys):
    monkeypatch.setenv("COMPTECH_GW_EGRESS_LOG", "all")
    egress._hook("socket.connect", (fake_socket(socket.AF_INET), ("10.0.0.5", 8000)))
    assert "comptech-egress: allowed connect '10.0.0.5' 8000" in capsys.readouterr().err


def test_hook_ignores_unix_sockets_and_other_events():
    egress._hook("socket.connect", (fake_socket(socket.AF_UNIX), "/tmp/x.sock"))
    egress._hook("open", ("/etc/passwd", "r", 0))


def test_redirects_are_not_followed():
    egress._no_redirects()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "model":
            return httpx.Response(307, headers={"location": "http://elsewhere/x"})
        return httpx.Response(200, text="followed")

    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
        assert client.get("http://model/x").status_code == 307
        assert client.get("http://model/x", follow_redirects=True).status_code == 307
