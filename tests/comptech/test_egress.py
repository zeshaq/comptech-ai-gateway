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


# ----- narrowed to the rules file's endpoints (step 6) -----
@pytest.fixture
def narrowed(monkeypatch):
    """Undo restrict_to() after each test: the module keeps its state for the life of the process."""
    monkeypatch.setattr(egress, "_narrowed", False)
    monkeypatch.setattr(egress, "_allowed_endpoints", set())
    monkeypatch.setattr(egress, "_name_ports", {})
    monkeypatch.setattr(egress, "_fixed", {})
    monkeypatch.setattr(egress, "_allowed_names", set())
    monkeypatch.setattr(socket, "getaddrinfo", socket.getaddrinfo)

    def restrict(endpoints, answers=None):
        """answers: what the name server would say, so no real lookup is made. The dict may be changed later,
        to play a name server whose answer changes. A name it does not hold fails to resolve."""
        if answers is not None:
            def fake(host, port, family=0, type=0, proto=0, flags=0):
                if host not in answers:
                    raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
                return [(socket.AF_INET6 if ":" in a else socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port or 0))
                        for a in answers[host]]
            monkeypatch.setattr(socket, "getaddrinfo", fake)
        egress.restrict_to(endpoints)

    return restrict


def connect(host, port, family=socket.AF_INET):
    egress._hook("socket.connect", (fake_socket(family), (host, port)))


def test_before_narrowing_any_local_address_is_allowed(narrowed):
    connect("10.248.0.1", 22)


def test_after_narrowing_only_named_endpoints_and_loopback(narrowed, capsys):
    narrowed([("10.248.1.20", 8000), ("fd00:1::5", 443)])
    connect("10.248.1.20", 8000)
    connect("::ffff:10.248.1.20", 8000, socket.AF_INET6)  # the same address, written another way
    connect("fd00:1:0::5", 443, socket.AF_INET6)
    connect("127.0.0.1", 4000)
    connect("::1", 4000, socket.AF_INET6)
    for host, port in [("10.248.1.20", 22), ("10.248.0.1", 8000), ("10.248.0.1", 22), ("192.168.1.9", 8000), ("fd00:1::6", 443)]:
        with pytest.raises(PermissionError, match="not a model server, record keeper or key-set address"):
            connect(host, port, socket.AF_INET6 if ":" in host else socket.AF_INET)
    assert "comptech-egress: refused connect '10.248.0.1' 22" in capsys.readouterr().err


def test_after_narrowing_outside_addresses_still_refused_as_before(narrowed):
    narrowed([("203.0.113.9", 80)])  # an outside address can never be made allowed
    with pytest.raises(PermissionError, match="not on the local network"):
        connect("203.0.113.9", 80)


def test_named_endpoint_fixed_at_start_up_at_the_addresses_its_lookup_returned(narrowed, capsys):
    narrowed([("vllm", 8000), ("keeper.svc", 443)], answers={"vllm": ["10.248.1.20"], "keeper.svc": ["10.9.9.9", "8.8.8.8"]})
    connect("10.248.1.20", 8000)  # looked up once, inside restrict_to
    egress._hook("socket.getaddrinfo", ("vllm", 8000, 0, 0, 0, 0))  # the name is approved for lookups
    assert "comptech-egress: fixed 'vllm' at 10.248.1.20" in capsys.readouterr().err
    socket.getaddrinfo("vllm", 8000)  # the same answer again: fine
    connect("10.248.1.20", 8000)
    connect("10.9.9.9", 443)
    with pytest.raises(PermissionError):
        connect("10.248.1.20", 443)  # the name's own port only
    with pytest.raises(PermissionError):
        connect("8.8.8.8", 443)  # an outside answer is never allowed


def test_a_changed_answer_is_refused_and_never_widens(narrowed, capsys):
    """A name server that later answers with another address (the server's own, say) cannot widen the list."""
    answers = {"keycloak": ["10.248.0.7"]}
    narrowed([("keycloak", 8443)], answers=answers)
    answers["keycloak"] = ["10.248.0.1"]
    with pytest.raises(PermissionError, match="fixed at 10.248.0.7"):
        socket.getaddrinfo("keycloak", 8443)
    assert "comptech-egress: refused lookup answer 'keycloak' -> 10.248.0.1" in capsys.readouterr().err
    with pytest.raises(PermissionError):
        connect("10.248.0.1", 8443)
    connect("10.248.0.7", 8443)  # the fixed address stays allowed
    answers["keycloak"] = ["10.248.0.7", "10.248.0.1"]  # adding an address is a change too
    with pytest.raises(PermissionError):
        socket.getaddrinfo("keycloak", 8443)


def test_a_name_unknown_at_start_up_is_fixed_at_its_first_answer(narrowed, capsys):
    answers = {}
    narrowed([("keeper.svc", 443)], answers=answers)
    assert "could not look up 'keeper.svc' at start-up" in capsys.readouterr().err
    with pytest.raises(PermissionError):
        connect("10.9.9.9", 443)
    answers["keeper.svc"] = ["10.9.9.9"]
    socket.getaddrinfo("keeper.svc", 443)
    connect("10.9.9.9", 443)
    answers["keeper.svc"] = ["10.9.9.10"]
    with pytest.raises(PermissionError):
        socket.getaddrinfo("keeper.svc", 443)


def test_self_test_passes_when_narrowed_and_fails_when_not(narrowed, monkeypatch, capsys):
    """The unit tests do not add the audit hook to their own process (it could never be removed), so a socket
    class here passes each connect through the hook, as Python does once the hook is added."""
    narrowed([("10.248.1.20", 8000)])
    plain = socket.socket

    class Checked(plain):
        def connect(self, address):
            egress._hook("socket.connect", (self, address))
            return super().connect(address)

    monkeypatch.setattr(socket, "socket", Checked)
    assert egress.self_test() is None
    assert "comptech-egress: self-test: the unlisted address 10.255.255.254 was refused" in capsys.readouterr().err
    monkeypatch.setattr(socket, "socket", plain)  # no hook: a UDP connect is allowed, and sends nothing
    problem = egress.self_test()
    assert problem is not None and "10.255.255.254" in problem


def test_summary_lists_hosts_and_ports(narrowed):
    narrowed([("10.248.1.20", 8000), ("keycloak", 8443), ("keeper.svc", 443)], answers={"keycloak": ["10.248.0.7"]})
    assert egress.summary() == ("comptech-egress: narrowed to 10.248.1.20:8000; keeper.svc:443 at not yet looked up; "
                                "keycloak:8443 at 10.248.0.7; loopback")


def test_lookups_of_other_names_do_not_widen(narrowed):
    narrowed([("vllm", 8000)], answers={"other": ["10.248.0.1"]})
    socket.getaddrinfo("other", 8000)
    with pytest.raises(PermissionError):
        connect("10.248.0.1", 8000)


def test_restrict_to_cannot_be_called_twice(narrowed):
    narrowed([("10.248.1.20", 8000)])
    with pytest.raises(RuntimeError):
        egress.restrict_to([("10.248.0.1", 22)])
    with pytest.raises(PermissionError):
        connect("10.248.0.1", 22)
