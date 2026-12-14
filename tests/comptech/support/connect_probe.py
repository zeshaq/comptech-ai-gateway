"""Try connections and name lookups from inside a container; print what happened, as JSON.

stdin: a JSON list of [host, port] pairs (a TCP connection each) and of ["lookup", name] pairs.
Each attempt has its own short deadline (CONNECT_SECONDS). The answers say how it ended, because
only some endings mean "no route":
- "connected": something answered.
- "refused": a machine answered that nothing listens on that port. There IS a route.
- "unreachable: <errno>": no route from here (ENETUNREACH, EHOSTUNREACH), or no such address
  family here at all (EAFNOSUPPORT, EADDRNOTAVAIL: no IPv6 in the container).
- "timeout": the connection was silently dropped.
- "failed: <errno> <text>": anything else; tests treat it as not proving the absence of a route.
- lookups: "resolved <addresses>" or "lookup failed: <text>".
No gateway code is loaded: this is a fresh process, without the gateway's own connection check.
"""

import errno
import json
import socket
import sys

CONNECT_SECONDS = 3
NO_ROUTE = {errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EAFNOSUPPORT, errno.EADDRNOTAVAIL}


def attempt(item):
    if item[0] == "lookup":
        try:
            return "resolved " + ",".join(sorted({a[4][0] for a in socket.getaddrinfo(item[1], 443)}))
        except OSError as error:
            return f"lookup failed: {error}"
    host, port = item
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    s = None
    try:
        s = socket.socket(family, socket.SOCK_STREAM)
        s.settimeout(CONNECT_SECONDS)
        s.connect((host, port))
        return "connected"
    except socket.timeout:
        return "timeout"
    except ConnectionRefusedError:
        return "refused"
    except OSError as error:
        name = errno.errorcode.get(error.errno, str(error.errno))
        return f"unreachable: {name}" if error.errno in NO_ROUTE else f"failed: {name} {error}"
    finally:
        if s is not None:
            s.close()


print(json.dumps([attempt(item) for item in json.load(sys.stdin)]))
