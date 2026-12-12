#!/bin/sh
# Build the Comptech gateway image twice without cache and compare what is inside:
# the system packages, the Python packages, and the hashes of every source file.
# Slow and heavy on the shared server: run it by hand, on the owner's word.
# Removes only the two images it made (by tag). Never prunes.
set -eu
cd "$(dirname "$0")/../.."

A=comptech-gw:repro-a
B=comptech-gw:repro-b
OUT=$(mktemp -d)
trap 'docker image rm -f "$A" "$B" >/dev/null 2>&1 || true; rm -rf "$OUT"' EXIT

LIST='
import hashlib, importlib.metadata as md, os, subprocess
print("== apk")
print(subprocess.run(["apk", "info", "-v"], capture_output=True, text=True).stdout.strip())
print("== python")
for d in sorted(md.distributions(), key=lambda d: d.metadata["Name"].lower()):
    print(d.metadata["Name"].lower(), d.version)
print("== source")
for top in ("/app/litellm", "/app/gateway"):
    for root, dirs, files in os.walk(top):
        dirs.sort()
        for f in sorted(files):
            if f.endswith(".pyc"):
                continue
            p = os.path.join(root, f)
            print(hashlib.sha256(open(p, "rb").read()).hexdigest(), p)
'

for tag in "$A" "$B"; do
    if ! docker build --no-cache --progress=plain -f gateway/comptech/Dockerfile -t "$tag" . > "$OUT/build-${tag##*:}.log" 2>&1; then
        echo "The build of $tag failed. The end of its log:" >&2
        tail -40 "$OUT/build-${tag##*:}.log" >&2
        exit 1
    fi
    docker run --rm --network none --user 0 --entrypoint /app/.venv/bin/python "$tag" -c "$LIST" > "$OUT/${tag##*:}.txt"
done

if diff -u "$OUT/repro-a.txt" "$OUT/repro-b.txt"; then
    echo "Same: system packages, Python packages and source files match."
    echo "Image IDs (a stretch goal to match): $(docker image inspect -f '{{.Id}}' "$A") $(docker image inspect -f '{{.Id}}' "$B")"
else
    echo "Different: see above." >&2
    exit 1
fi
