"""The gateway's own check on every outgoing connection: judge the address, not the name.

``install()`` runs first in main.py, before the guard and before LiteLLM loads.
It adds a Python audit hook that sees every ``socket.connect``,
``socket.sendto`` and ``socket.sendmsg`` the process makes, and refuses (raises
PermissionError) any whose address is not in a private range, or is a cloud
metadata address, or is a name rather than an address. Sockets of any family
other than internet and unix sockets are refused. Forward name lookups
(``socket.getaddrinfo``, ``gethostbyname``) are refused too, unless the name is
an address already or is one of the model hosts the guard approved
(``allow_names``): a lookup itself sends the name to a name server, which on
some hosts is a public one. Reverse lookups (``gethostbyaddr``,
``getnameinfo``) are always refused. This holds whatever caused the connection: a
redirect from the model server, a name that resolves to a public address, a DNS
change after start-up, or a LiteLLM feature nobody has found yet.

It also turns off redirects in httpx, httpx2 and requests, where present;
LiteLLM sets httpx to follow them. Its aiohttp client already refuses them.

Limits, by design and checked elsewhere:
- uvloop opens connections in C, out of the hook's sight, so the image runs
  uvicorn on Python's own event loop and main.py refuses to start on any other.
- A name given straight to ``connect``, ``sendto``, ``sendmsg`` or ``bind``
  is looked up in C before the audit event, so that lookup is not judged; the
  connection or datagram is still refused, because its address is a name. No
  code on the model path does this; it resolves first, through ``getaddrinfo``.
- Another program started by the gateway would not carry the hook. None is.

Narrowed after start-up reads the rules (step 6): ``restrict_to`` names the only
hosts and ports the gateway may connect to, which are the model servers and record keepers
in the rules file, and the key-set addresses of its issuers. After that, every other
address is refused, even a private one such as the server's own address on a Docker
network. Loopback stays allowed.

A host given as a name is looked up once, inside ``restrict_to``, and its addresses are fixed:
those private addresses are allowed with that name's ports, for the life of the process. A
later lookup of the name whose answer holds any other address is refused and logged, so a
changed or forged name-server answer cannot widen the list. If the name cannot be looked up
at start-up, its first answer later is the one fixed (and logged).

``self_test()`` proves the hook is in force and narrowed: it names an unlisted private address
on a UDP socket, which sends nothing, and expects a refusal. ``summary()`` is the log line that
lists the narrowed endpoints (hosts and ports only).

``COMPTECH_GW_EGRESS_LOG=all`` also logs allowed connections (the tests use it).
"""

import ipaddress
import os
import socket
import sys
import threading
from collections.abc import Iterable
from typing import Final

ALLOWED_NETWORKS: Final = tuple(
    ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "fc00::/7", "::1/128")
)
# Cloud metadata services inside those ranges, where cloud machines keep their credentials.
METADATA_NETWORKS: Final = tuple(ipaddress.ip_network(n) for n in ("fd00:ec2::/32", "fd20:ce::/32"))
LOG_PREFIX: Final = "comptech-egress:"

_installed = False
_allowed_names: set[str] = set()
# Set by restrict_to(): the only (address, port) pairs and names the gateway may connect to.
_narrowed = False
_allowed_endpoints: set[tuple[str, int]] = set()
_name_ports: dict[str, frozenset[int]] = {}
_fixed: dict[str, frozenset[str]] = {}  # each named host's addresses, from its first lookup
_lock = threading.Lock()
CONNECT_EVENTS: Final = ("socket.connect", "socket.sendto", "socket.sendmsg")
LOOKUP_EVENTS: Final = ("socket.getaddrinfo", "socket.gethostbyname")
REVERSE_LOOKUP_EVENTS: Final = ("socket.gethostbyaddr", "socket.getnameinfo")


def allow_names(names) -> None:
    """Let these host names be looked up (the guard calls this for model hosts that passed its checks)."""
    _allowed_names.update(_normal(n) for n in names)


def _normal(name: object) -> str:
    """Lower case only. A trailing dot is kept: "localhost." and "10.0.0.5." go to the name
    server, unlike "localhost" and "10.0.0.5", so they are different names here."""
    if isinstance(name, bytes):
        try:
            name = name.decode("idna")
        except UnicodeError:
            name = name.decode("ascii", errors="replace")  # an odd name is then simply not on the list
    return str(name).lower()


def _is_address(host: object) -> bool:
    try:
        ipaddress.ip_address(_normal(host).split("%", 1)[0] if ":" in _normal(host) else _normal(host))
    except ValueError:
        return False
    return True


def address_allowed(host: object) -> bool:
    """True only for an IP address (not a name) in a private range and not a metadata address."""
    if not isinstance(host, str):
        return False
    text = host.split("%", 1)[0] if ":" in host else host  # zone ids belong to IPv6 only
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    if any(ip in network for network in METADATA_NETWORKS):
        return False
    return any(ip in network for network in ALLOWED_NETWORKS)


def _address_key(host: object) -> str | None:
    """One spelling of an address (zone removed, IPv4 mapped into IPv6 written as IPv4); None for a name."""
    if not isinstance(host, str):
        return None
    text = host.strip("[]")
    text = text.split("%", 1)[0] if ":" in text else text
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return None
    mapped = getattr(ip, "ipv4_mapped", None)
    return str(mapped) if mapped is not None else ip.compressed


def endpoint_allowed(host: object, port: object) -> bool:
    """After restrict_to(): only loopback and the named endpoints. Before it: any local address."""
    if not address_allowed(host):
        return False
    if not _narrowed:
        return True
    key = _address_key(host)
    if key is None:
        return False
    if ipaddress.ip_address(key).is_loopback:
        return True
    with _lock:
        return isinstance(port, int) and (key, port) in _allowed_endpoints


def restrict_to(endpoints: Iterable[tuple[str, int]]) -> None:
    """From now on, connect only to these (host, port) pairs, and to loopback. Called once, after the rules
    file is read; a second call is refused, so nothing later can widen the list."""
    global _narrowed
    pairs = [(str(host), int(port)) for host, port in endpoints]
    with _lock:
        if _narrowed:
            raise RuntimeError("The connection check was already narrowed; it cannot be changed again.")
        names: dict[str, set[int]] = {}
        for host, port in pairs:
            key = _address_key(host)
            if key is not None:
                _allowed_endpoints.add((key, port))
            else:
                names.setdefault(_normal(host), set()).add(port)
        _name_ports.update({name: frozenset(ports) for name, ports in names.items()})
        _allowed_names.update(names)
        _wrap_lookup()
        _narrowed = True
    for name in sorted(names):  # outside the lock: the lookup takes it
        try:
            socket.getaddrinfo(name, None, 0, socket.SOCK_STREAM)
        except OSError as error:
            print(f"{LOG_PREFIX} could not look up {name!r} at start-up ({error}); its first answer will be fixed",
                  file=sys.stderr, flush=True)


def _wrap_lookup() -> None:
    """Fix a named endpoint's addresses at its first lookup; refuse a later answer with any other address.
    asyncio, httpx and aiohttp's default resolver all call socket.getaddrinfo by its module name."""
    original = socket.getaddrinfo
    if getattr(original, "_comptech_records_addresses", False):
        return

    def getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        answers = original(host, port, family, type, proto, flags)
        name = _normal(host) if host is not None else None
        ports = _name_ports.get(name) if name is not None else None
        if not ports:
            return answers
        keys = frozenset(k for k in (_address_key(a[4][0]) if a[4] else None for a in answers) if k is not None)
        with _lock:
            fixed = _fixed.get(name)
            if fixed is None:
                _fixed[name] = keys
                _allowed_endpoints.update((k, p) for k in keys if address_allowed(k) for p in ports)
        if fixed is None:
            print(f"{LOG_PREFIX} fixed {name!r} at {', '.join(sorted(keys))}", file=sys.stderr, flush=True)
        elif not keys <= fixed:
            _refuse("lookup answer", f"{name!r} -> {', '.join(sorted(keys - fixed))}",
                    f"the name was fixed at {', '.join(sorted(fixed))} when the gateway started")
        return answers

    getaddrinfo._comptech_records_addresses = True  # type: ignore[attr-defined]
    socket.getaddrinfo = getaddrinfo  # type: ignore[assignment]


SELF_TEST_ADDRESSES: Final = ("10.255.255.254", "172.31.255.254", "192.168.255.254")
SELF_TEST_PORT: Final = 9


def self_test() -> str | None:
    """None when an unlisted private address is refused; otherwise a sentence saying the check is not in force.
    A UDP socket's connect sends nothing (it only names the other end), so even a failed test sends no packet."""
    with _lock:
        address = next((a for a in SELF_TEST_ADDRESSES if (a, SELF_TEST_PORT) not in _allowed_endpoints), None)
    if address is None:
        return "The connection check's self-test found every test address on the list; the rules file is odd."
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((address, SELF_TEST_PORT))
    except PermissionError:
        print(f"{LOG_PREFIX} self-test: the unlisted address {address} was refused", file=sys.stderr, flush=True)
        return None
    except OSError as error:
        return f"The connection check's self-test could not run: {error}."
    finally:
        s.close()
    return (f"The connection check is not in force: the unlisted address {address} was not refused. "
            "The gateway stops rather than run without it.")


def summary() -> str:
    """One log line: where the gateway may connect (hosts and ports, never a secret)."""
    with _lock:
        numbers = sorted(f"{host}:{port}" for host, port in _allowed_endpoints
                         if not any(host in fixed for fixed in _fixed.values()))
        names = sorted(f"{name}:{','.join(map(str, sorted(ports)))} at {', '.join(sorted(_fixed.get(name, ()))) or 'not yet looked up'}"
                       for name, ports in _name_ports.items())
    return f"{LOG_PREFIX} narrowed to " + "; ".join(numbers + names + ["loopback"])


def _refuse(what: str, detail: str, reason: str = "it is not on the local network") -> None:
    print(f"{LOG_PREFIX} refused {what} {detail}", file=sys.stderr, flush=True)
    raise PermissionError(f"Comptech AI Gateway refuses {what} {detail}: {reason}.")


def _hook(event: str, args: tuple) -> None:
    if event in REVERSE_LOOKUP_EVENTS:
        _refuse("reverse lookup", repr(args[0] if args else None))
    if event in LOOKUP_EVENTS:
        name = args[0] if args else None
        if name is None or _is_address(name) or _normal(name) in _allowed_names or _normal(name) in ("", "localhost"):
            return
        _refuse("lookup", repr(name))
    if event not in CONNECT_EVENTS:
        return
    sock, address = args[0], args[1]
    if address is None:
        return  # sendmsg on a connected socket: its address was judged when it connected
    family = getattr(sock, "family", None)
    if family == socket.AF_UNIX:
        return  # unix sockets and socket pairs stay inside the container
    if family not in (socket.AF_INET, socket.AF_INET6):
        _refuse(event.split(".", 1)[1], f"on a socket of family {family!r}")
    host = address[0] if isinstance(address, tuple) and address else address
    port = address[1] if isinstance(address, tuple) and len(address) > 1 else None
    kind = event.split(".", 1)[1]
    if not address_allowed(host):
        _refuse(kind, f"{host!r} {port!r}")
    if not endpoint_allowed(host, port):
        _refuse(kind, f"{host!r} {port!r}", "it is not a model server, record keeper or key-set address in the rules file")
    if os.environ.get("COMPTECH_GW_EGRESS_LOG") == "all":
        print(f"{LOG_PREFIX} allowed {kind} {host!r} {port!r}", file=sys.stderr, flush=True)


def _no_redirects() -> None:
    import importlib

    clients = []
    for module_name in ("httpx", "httpx2"):
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        clients += [getattr(module, "Client", None), getattr(module, "AsyncClient", None)]
    for client in filter(None, clients):
        original = client.send
        if getattr(original, "_comptech_no_redirects", False):
            continue

        def send(self, request, *args, _original=original, **kwargs):
            kwargs["follow_redirects"] = False
            return _original(self, request, *args, **kwargs)

        send._comptech_no_redirects = True  # type: ignore[attr-defined]
        client.send = send  # type: ignore[method-assign]
    try:
        import requests
    except ImportError:
        return
    original_request = requests.Session.request
    if not getattr(original_request, "_comptech_no_redirects", False):

        def request(self, method, url, *args, _original=original_request, **kwargs):
            kwargs["allow_redirects"] = False
            return _original(self, method, url, *args, **kwargs)

        request._comptech_no_redirects = True  # type: ignore[attr-defined]
        requests.Session.request = request  # type: ignore[method-assign]


def install() -> None:
    """Add the hook once. Audit hooks cannot be removed, so this lasts for the life of the process."""
    global _installed
    if _installed:
        return
    sys.addaudithook(_hook)
    _no_redirects()
    _installed = True
