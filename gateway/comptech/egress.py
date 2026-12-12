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

``COMPTECH_GW_EGRESS_LOG=all`` also logs allowed connections (the tests use it).
"""

import ipaddress
import os
import socket
import sys
from typing import Final

ALLOWED_NETWORKS: Final = tuple(
    ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "fc00::/7", "::1/128")
)
# Cloud metadata services inside those ranges, where cloud machines keep their credentials.
METADATA_NETWORKS: Final = tuple(ipaddress.ip_network(n) for n in ("fd00:ec2::/32", "fd20:ce::/32"))
LOG_PREFIX: Final = "comptech-egress:"

_installed = False
_allowed_names: set[str] = set()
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


def _refuse(what: str, detail: str) -> None:
    print(f"{LOG_PREFIX} refused {what} {detail}", file=sys.stderr, flush=True)
    raise PermissionError(f"Comptech AI Gateway refuses {what} {detail}: it is not on the local network.")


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
