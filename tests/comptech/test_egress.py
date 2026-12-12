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
        "api.openai.com", "stub", "", None, 42, "10.0.0.1%x",
    ],
)
def test_other_addresses_refused(host):
    assert not egress.address_allowed(host)


def fake_socket(family: int) -> SimpleNamespace:
    return SimpleNamespace(family=family)


@pytest.mark.parametrize("event", ["socket.connect", "socket.sendto", "socket.sendmsg"])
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
    egress._hook("socket.sendmsg", (fake_socket(socket.AF_INET), None))  # connected socket: judged at connect
    egress._hook("open", ("/etc/passwd", "r", 0))


def test_hook_refuses_other_socket_families():
    with pytest.raises(PermissionError):
        egress._hook("socket.sendto", (fake_socket(17), (b"eth0", 0)))  # 17 is AF_PACKET on Linux


@pytest.mark.parametrize("event", ["socket.getaddrinfo", "socket.gethostbyname"])
def test_lookups_of_unapproved_names_refused(event):
    with pytest.raises(PermissionError):
        egress._hook(event, ("secret-data.example.com", 80, 0, 0, 0, 0))


def test_lookups_of_addresses_localhost_and_approved_names_allowed():
    egress.allow_names({"model-server.internal"})
    for name in ("10.0.0.5", "0.0.0.0", "::1", "localhost", None, "", "MODEL-SERVER.internal", b"model-server.internal"):
        egress._hook("socket.getaddrinfo", (name, 80, 0, 0, 0, 0))


@pytest.mark.parametrize("name", ["localhost.", "10.0.0.5.", "model-server.internal."])
def test_trailing_dots_are_different_names(name):
    """A trailing dot sends the name to the name server; it is not the approved name."""
    egress.allow_names({"model-server.internal"})
    with pytest.raises(PermissionError):
        egress._hook("socket.getaddrinfo", (name, 80, 0, 0, 0, 0))


@pytest.mark.parametrize(("event", "args"), [("socket.gethostbyaddr", ("8.8.8.8",)), ("socket.gethostbyaddr", ("10.0.0.5",)), ("socket.getnameinfo", (("8.8.8.8", 80), 0))])
def test_reverse_lookups_always_refused(event, args):
    with pytest.raises(PermissionError):
        egress._hook(event, args)


def test_redirects_are_not_followed():
    egress._no_redirects()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "model":
            return httpx.Response(307, headers={"location": "http://elsewhere/x"})
        return httpx.Response(200, text="followed")

    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
        assert client.get("http://model/x").status_code == 307
        assert client.get("http://model/x", follow_redirects=True).status_code == 307
        with client.stream("GET", "http://model/x", follow_redirects=True) as streamed:
            assert streamed.status_code == 307


def test_async_redirects_are_not_followed():
    import asyncio

    egress._no_redirects()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "model":
            return httpx.Response(307, headers={"location": "http://elsewhere/x"})
        return httpx.Response(200, text="followed")

    async def run() -> int:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
            return (await client.post("http://model/x", json={}, follow_redirects=True)).status_code

    assert asyncio.run(run()) == 307
