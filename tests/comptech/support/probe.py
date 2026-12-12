"""Send one HTTP request and print the status and body as JSON. Run inside the test network.

Usage: probe.py METHOD URL [JSON_BODY] [BEARER_TOKEN]
"""

import json
import sys
import urllib.error
import urllib.request

method, url = sys.argv[1], sys.argv[2]
body = sys.argv[3].encode() if len(sys.argv) > 3 and sys.argv[3] else None
token = sys.argv[4] if len(sys.argv) > 4 else ""
request = urllib.request.Request(url, data=body, method=method)
if body is not None:
    request.add_header("content-type", "application/json")
if token:
    request.add_header("authorization", f"Bearer {token}")
try:
    with urllib.request.urlopen(request, timeout=60) as response:
        status, text = response.status, response.read().decode(errors="replace")
except urllib.error.HTTPError as e:
    status, text = e.code, e.read().decode(errors="replace")
print(json.dumps({"status": status, "body": text[:4000]}))
