"""The gateway's own check on every outgoing connection: judge the address, not the name.

``install()`` runs first in main.py, before the guard and before LiteLLM loads.
It adds a Python audit hook that sees every ``socket.connect`` and
``socket.sendto`` the process makes, and refuses (raises PermissionError) any
whose address is not in a private range, or is a cloud metadata address, or is
a name rather than an address. This holds whatever caused the connection: a
redirect from the model server, a name that resolves to a public address, a DNS
change after start-up, or a LiteLLM feature nobody has found yet.

It also turns off redirects in httpx, which LiteLLM sets to follow; LiteLLM's
other client (aiohttp) already refuses them.

Limits, by design and checked elsewhere:
- uvloop opens connections in C, out of the hook's sight, so the image runs
  uvicorn on Python's own event loop and main.py refuses to start on any other.
- Name lookups are made by the C library, not Python sockets; the addresses they
  lead to are still checked when connected to.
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


def address_allowed(host: object) -> bool:
    """True only for an IP address (not a name) in a private range and not a metadata address."""
    if not isinstance(host, str):
        return False
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    if any(ip in network for network in METADATA_NETWORKS):
        return False
    return any(ip in network for network in ALLOWED_NETWORKS)


def _hook(event: str, args: tuple) -> None:
    if event not in ("socket.connect", "socket.sendto"):
        return
    sock, address = args[0], args[1]
    if getattr(sock, "family", None) not in (socket.AF_INET, socket.AF_INET6):
        return  # unix sockets and socket pairs stay inside the container
    host = address[0] if isinstance(address, tuple) and address else address
    port = address[1] if isinstance(address, tuple) and len(address) > 1 else None
    kind = event.split(".", 1)[1]
    if not address_allowed(host):
        print(f"{LOG_PREFIX} refused {kind} {host!r} {port!r}", file=sys.stderr, flush=True)
        raise PermissionError(f"Comptech AI Gateway refuses connections to {host!r}: it is not on the local network.")
    if os.environ.get("COMPTECH_GW_EGRESS_LOG") == "all":
        print(f"{LOG_PREFIX} allowed {kind} {host!r} {port!r}", file=sys.stderr, flush=True)


def _no_redirects() -> None:
    import httpx

    for client in (httpx.Client, httpx.AsyncClient):
        original = client.send
        if getattr(original, "_comptech_no_redirects", False):
            continue

        def send(self, request, *args, _original=original, **kwargs):
            kwargs["follow_redirects"] = False
            return _original(self, request, *args, **kwargs)

        send._comptech_no_redirects = True  # type: ignore[attr-defined]
        client.send = send  # type: ignore[method-assign]


def install() -> None:
    """Add the hook once. Audit hooks cannot be removed, so this lasts for the life of the process."""
    global _installed
    if _installed:
        return
    sys.addaudithook(_hook)
    _no_redirects()
    _installed = True
