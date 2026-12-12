"""Test-only audit hook: log every name lookup and socket connection the process makes.

Mounted into the gateway container by the tests (never part of the image) and
loaded by Python at start-up because its folder is first on PYTHONPATH.
"""

import sys


def _audit(event, args):
    if event == "socket.getaddrinfo":
        print(f"comptech-audit: getaddrinfo {args[0]!r} {args[1]!r}", file=sys.stderr, flush=True)
    elif event == "socket.connect":
        print(f"comptech-audit: connect {args[1]!r}", file=sys.stderr, flush=True)


sys.addaudithook(_audit)
