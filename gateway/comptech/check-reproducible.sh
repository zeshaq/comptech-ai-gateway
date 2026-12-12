#!/bin/sh
# Build the Comptech gateway image twice without cache and compare what is inside:
# the system packages, the Python packages, and the hashes of every source file.
# The packages must also match the committed list gateway/comptech/image-packages.txt,
# so a version that floats between commits is caught, not only one that floats
# between two builds minutes apart.
# Slow and heavy on the shared server: run it by hand, on the owner's word.
# Removes only the two images it made (by tag). Never prunes.
set -eu
cd "$(dirname "$0")/../.."

A=comptech-gw:repro-a
B=comptech-gw:repro-b
OUT=$(mktemp -d)
trap 'docker image rm -f "$A" "$B" >/dev/null 2>&1 || true; rm -rf "$OUT"' EXIT


for tag in "$A" "$B"; do
    if ! docker build --no-cache --progress=plain -f gateway/comptech/Dockerfile -t "$tag" . > "$OUT/build-${tag##*:}.log" 2>&1; then
        echo "The build of $tag failed. The end of its log:" >&2
        tail -40 "$OUT/build-${tag##*:}.log" >&2
        exit 1
    fi
    docker run --rm --name "comptech-gw-repro-${tag##*:}-list" --network none --user 0 \
        -v "$PWD/tests/comptech/support:/support:ro" --entrypoint /app/.venv/bin/python \
        "$tag" /support/list_packages.py --source > "$OUT/${tag##*:}.txt"
done

sed '/^== source$/,$d' "$OUT/repro-a.txt" > "$OUT/packages-a.txt"
if ! diff -u gateway/comptech/image-packages.txt "$OUT/packages-a.txt"; then
    echo "Different from the committed list gateway/comptech/image-packages.txt: see above." >&2
    exit 1
fi
if diff -u "$OUT/repro-a.txt" "$OUT/repro-b.txt"; then
    echo "Same: both builds match each other and the committed package list, and their source files match."
    echo "Image IDs (a stretch goal to match): $(docker image inspect -f '{{.Id}}' "$A") $(docker image inspect -f '{{.Id}}' "$B")"
else
    echo "Different: see above." >&2
    exit 1
fi
