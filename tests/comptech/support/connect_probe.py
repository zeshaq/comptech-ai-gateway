"""Try connections and name lookups from inside a container; print what happened, as JSON.

stdin: a JSON list of [host, port] pairs (a TCP connection each) and of ["lookup", name] pairs.
Each attempt has its own short deadline (CONNECT_SECONDS): a connection that is silently dropped
ends as "timeout", which is a failure to connect, as it must be on an internal network.
No gateway code is loaded: this is a fresh process, without the gateway's own connection check.
"""

import json
import socket
import sys

CONNECT_SECONDS = 3


def attempt(item):
    if item[0] == "lookup":
        try:
            return "resolved " + ",".join(sorted({a[4][0] for a in socket.getaddrinfo(item[1], 443)}))
        except OSError as error:
            return f"failed: {error}"
    host, port = item
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    s = socket.socket(family, socket.SOCK_STREAM)
    s.settimeout(CONNECT_SECONDS)
    try:
        s.connect((host, port))
        return "connected"
    except socket.timeout:
        return "timeout"
    except OSError as error:
        return f"failed: {error}"
    finally:
        s.close()


print(json.dumps([attempt(item) for item in json.load(sys.stdin)]))
