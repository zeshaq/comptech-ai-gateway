"""Check a built image's layers for LiteLLM's enterprise code, failing closed.

Run by the build pipeline (10-pipeline.yaml, task check-and-tag) on the image that `skopeo copy ... dir:<folder>`
wrote: a manifest.json and one file per layer, named by its fingerprint. Standard library only.

It stops the run (exit 1) unless all of these hold:
- the manifest lists at least one layer, and every listed layer is present and can be read in full;
- no path in any layer has a folder or file named `enterprise` or `litellm_enterprise`
  (this also catches the link litellm/proxy/enterprise, whose own path ends in `enterprise`);
- the paths that the gateway's image must hold are there: `app/gateway/comptech/main.py` and `app/LICENSE`.
  This shows the listing really read the image: an empty or unread image cannot pass.

Layers compressed with zstd cannot be read by this program (Python 3.12's standard library has no zstd).
Such a layer stops the run with a plain sentence rather than being skipped.
"""

import json
import re
import sys
import tarfile
from pathlib import Path

ENTERPRISE = re.compile(r"(^|/)(enterprise|litellm_enterprise)(/|$)")
MUST_HAVE = ("app/gateway/comptech/main.py", "app/LICENSE")
READABLE = {
    "application/vnd.oci.image.layer.v1.tar",
    "application/vnd.oci.image.layer.v1.tar+gzip",
    "application/vnd.docker.image.rootfs.diff.tar",
    "application/vnd.docker.image.rootfs.diff.tar.gzip",
}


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
            paths = layer_paths(folder / name)
        except (OSError, tarfile.TarError, EOFError) as error:
            problems.append(f"Layer {name[:12]} cannot be read in full: {error}.")
            continue
        seen.update(paths)
        found = [p for p in paths if ENTERPRISE.search(p)]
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
