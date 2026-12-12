"""Print what an image holds: system packages, Python packages, and (with --source) source file hashes.

Used by test_image.py and gateway/comptech/check-reproducible.sh. The package part
is committed as gateway/comptech/image-packages.txt.
"""

import hashlib
import importlib.metadata as md
import os
import subprocess
import sys

print("== apk")
print("\n".join(sorted(subprocess.run(["apk", "info", "-v"], capture_output=True, text=True).stdout.split())))
print("== python")
for name, version in sorted({(d.metadata["Name"].lower(), d.version) for d in md.distributions()}):
    print(name, version)
if "--source" in sys.argv:
    print("== source")
    for top in ("/app/litellm", "/app/gateway"):
        for root, dirs, files in os.walk(top):
            dirs.sort()
            for f in sorted(files):
                if not f.endswith(".pyc"):
                    p = os.path.join(root, f)
                    print(hashlib.sha256(open(p, "rb").read()).hexdigest(), p)
