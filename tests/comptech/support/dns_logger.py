"""Test-only name server: logs every name it is asked for and answers "no such name".

The gateway container is started with --dns pointing here. Docker's own name
server answers container names (such as "stub") and passes every other name on
to this one, so any lookup of an outside name (license.litellm.ai, api.openai.com,
...) shows up in this container's log. It needs port 53, so the tests run it as
root inside its container.
"""

import socket

server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
server.bind(("0.0.0.0", 53))
print("dns-logger: ready", flush=True)
while True:
    data, addr = server.recvfrom(512)
    i, labels = 12, []
    while i < len(data) and data[i]:
        n = data[i]
        labels.append(data[i + 1 : i + 1 + n].decode(errors="replace"))
        i += n + 1
    print("dns-query: " + ".".join(labels), flush=True)
    # Answer NXDOMAIN: same id, response flag and "no such name", the question echoed back.
    server.sendto(data[:2] + bytes([0x81, 0x83]) + data[4:6] + bytes(6) + data[12 : i + 5], addr)
