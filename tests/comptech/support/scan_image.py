"""Walk the image's files and report what the enterprise checks need, as JSON."""

import hashlib
import json
import os

SKIP = ("/proc", "/sys", "/dev", "/support")
LICENCE_TEXT = b'The BerriAI Enterprise license (the "Enterprise License")'

hashes, enterprise_paths, licence_hits, unreadable = set(), [], [], []
for top, dirs, files in os.walk("/", followlinks=False):
    if top.startswith(SKIP):
        dirs[:] = []
        continue
    for name in dirs + files:
        path = os.path.join(top, name)
        lowered = path.lower()
        if "litellm_enterprise" in lowered or "litellm-enterprise" in lowered or lowered.endswith("/proxy/enterprise"):
            enterprise_paths.append(path)
    for name in files:
        path = os.path.join(top, name)
        if os.path.islink(path) or not os.path.isfile(path):
            continue
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            unreadable.append(path)
            continue
        if data:
            hashes.add(hashlib.sha256(data).hexdigest())
        if LICENCE_TEXT in data:
            licence_hits.append(path)

print(json.dumps({
    "hashes": sorted(hashes),
    "enterprise_paths": enterprise_paths,
    "licence_hits": licence_hits,
    "unreadable": unreadable,
}))
