"""Check a built image's layers for LiteLLM's enterprise code, failing closed.

Run by the build pipeline (10-pipeline.yaml, task check-and-tag) on the image that `skopeo copy ... dir:<folder>`
wrote: a manifest.json and one file per layer, named by its fingerprint. Standard library only.

It stops the run (exit 1) unless all of these hold:
- the manifest lists at least one layer, and every listed layer is present, has exactly the fingerprint
  (SHA-256) its name says and the size the manifest gives, and can be read in full. The fingerprint check is
  what proves "in full" for an uncompressed layer: a plain tar cut short can still be listed without an error;
- no part of any path names `enterprise` as a word, in any letter case, alone or joined by `-`, `_` or `.`:
  `enterprise`, `litellm_enterprise`, `litellm-enterprise`, `litellm_enterprise-0.1.dist-info`, a wheel file
  named so, and the link litellm/proxy/enterprise. One folder is named as an exception, below;
- the paths that the gateway's image must hold are there: `app/gateway/comptech/main.py` and `app/LICENSE`.
  This shows the listing really read the image: an empty or unread image cannot pass.

Layers compressed with zstd cannot be read by this program (Python 3.12's standard library has no zstd).
Such a layer stops the run with a plain sentence rather than being skipped.
"""

import hashlib
import json
import re
import sys
import tarfile
from pathlib import Path

# "enterprise" as a word inside one path component: at its start or end, or between "-", "_" or ".".
ENTERPRISE_WORD = re.compile(r"(?:^|[-_.])enterprise(?:[-_.]|$)", re.IGNORECASE)
# The one exception: LiteLLM's MIT code under litellm/ (not enterprise/), which only acts for a deployment with
# a paid licence, and the gateway refuses every licence (guard.py). Checked on 15 December 2026.
ALLOWED = ("app/litellm/proxy/enterprise_billing",)
CHUNK = 1024 * 1024
MUST_HAVE = ("app/gateway/comptech/main.py", "app/LICENSE")
READABLE = {
    "application/vnd.oci.image.layer.v1.tar",
    "application/vnd.oci.image.layer.v1.tar+gzip",
    "application/vnd.docker.image.rootfs.diff.tar",
    "application/vnd.docker.image.rootfs.diff.tar.gzip",
}


def names_enterprise(path: str) -> bool:
    if any(path == allowed or path.startswith(allowed + "/") for allowed in ALLOWED):
        return False
    return any(ENTERPRISE_WORD.search(part) for part in path.split("/"))


def fingerprint(path: Path) -> tuple[str, int]:
    """The file's SHA-256 and size, read in pieces (a layer can be hundreds of megabytes)."""
    digest, size = hashlib.sha256(), 0
    with path.open("rb") as file:
        while piece := file.read(CHUNK):
            digest.update(piece)
            size += len(piece)
    return digest.hexdigest(), size


def layer_paths(path: Path) -> list[str]:
    """Every path in one layer. Raises OSError or tarfile.TarError when the layer cannot be read in full."""
    with tarfile.open(path, mode="r:*") as layer:  # plain tar or gzip, found from the file itself
        return [member.name.removeprefix("./") for member in layer]


def check(folder: Path) -> list[str]:
    """What stops the run, as plain sentences; an empty list means the image passes."""
    try:
        manifest = json.loads((folder / "manifest.json").read_text())
        layers = manifest["layers"]
    except (OSError, ValueError, KeyError, TypeError):
        return ["The image's manifest.json is missing or cannot be read."]
    if not isinstance(layers, list) or not layers:
        return ["The image's manifest lists no layers."]
    problems, seen = [], set()
    for entry in layers:
        digest = entry.get("digest", "") if isinstance(entry, dict) else ""
        media = entry.get("mediaType", "") if isinstance(entry, dict) else ""
        name = digest.split(":", 1)[-1]
        if not re.fullmatch(r"[0-9a-f]{64}", name):
            problems.append(f"A layer has no usable fingerprint: {digest!r}.")
            continue
        if media not in READABLE:
            problems.append(f"Layer {name[:12]} is stored as {media!r}, which this check cannot read.")
            continue
        try:
            actual, size = fingerprint(folder / name)
        except OSError as error:
            problems.append(f"Layer {name[:12]} cannot be read in full: {error}.")
            continue
        if actual != name:
            problems.append(f"Layer {name[:12]} cannot be read in full: its fingerprint is {actual[:12]}, not its name.")
            continue
        expected = entry.get("size")
        if isinstance(expected, int) and not isinstance(expected, bool) and expected != size:
            problems.append(f"Layer {name[:12]} cannot be read in full: {size} bytes, the manifest says {expected}.")
            continue
        try:
            paths = layer_paths(folder / name)
        except (OSError, tarfile.TarError, EOFError) as error:
            problems.append(f"Layer {name[:12]} cannot be read in full: {error}.")
            continue
        seen.update(paths)
        found = [p for p in paths if names_enterprise(p)]
        if found:
            problems.append(f"Layer {name[:12]} holds enterprise code: " + ", ".join(found[:5]))
    missing = [p for p in MUST_HAVE if p not in seen]
    if missing and not problems:
        problems.append("The gateway's own files were not found in the image, so the listing proves nothing: "
                        + ", ".join(missing))
    return problems


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: check_layers.py <folder written by skopeo copy dir:>", file=sys.stderr)
        return 2
    problems = check(Path(argv[1]))
    for problem in problems:
        print(problem)
    if problems:
        print("The image is not tagged.")
        return 1
    print("Every layer was read; no enterprise code; the gateway's own files are there.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
