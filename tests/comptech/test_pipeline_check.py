"""deploy/pipelines/check_layers.py: the build pipeline's check that an image holds no enterprise code.
It must fail closed (plan-no-litellm-name.md, task 2, and Fable's review of the build, finding 2)."""

import gzip
import hashlib
import importlib.util
import io
import json
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("check_layers", ROOT / "deploy" / "pipelines" / "check_layers.py")
check_layers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_layers)

GZ = "application/vnd.oci.image.layer.v1.tar+gzip"
GATEWAY_FILES = ("app/gateway/comptech/main.py", "app/LICENSE")


def tar_layer(paths, compress=True) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as layer:
        for path in paths:
            info = tarfile.TarInfo(path)
            info.size = 1
            layer.addfile(info, io.BytesIO(b"x"))
    return gzip.compress(raw.getvalue()) if compress else raw.getvalue()


def image(folder: Path, layers) -> Path:
    """layers: (bytes, media type) pairs, written the way `skopeo copy dir:` writes them."""
    entries = []
    for data, media in layers:
        digest = hashlib.sha256(data).hexdigest()
        (folder / digest).write_bytes(data)
        entries.append({"mediaType": media, "digest": "sha256:" + digest, "size": len(data)})
    (folder / "manifest.json").write_text(json.dumps({"schemaVersion": 2, "layers": entries}))
    return folder


def test_a_gateway_image_passes(tmp_path):
    folder = image(tmp_path, [(tar_layer(["app/", "app/litellm/proxy/hooks/x.py"]), GZ),
                              (tar_layer(GATEWAY_FILES), GZ),
                              (tar_layer(["app/litellm/proxy/enterprise_billing/billing_metrics.py",
                                          "app/litellm/proxy/enterprises_note.txt"], compress=False),
                               "application/vnd.oci.image.layer.v1.tar")])
    assert check_layers.check(folder) == []


def test_enterprise_code_stops_it(tmp_path):
    for path in ("app/enterprise/x.py", "app/litellm/proxy/enterprise", "usr/lib/python3/litellm_enterprise/__init__.py",
                 "app/.venv/lib/python3.13/site-packages/litellm_enterprise-0.1.20.dist-info/METADATA",
                 "tmp/litellm_enterprise-0.1.20-py3-none-any.whl", "opt/litellm-enterprise/x.py",
                 "app/Enterprise/x.py", "app/ENTERPRISE", "app/my.enterprise.hooks/x.py",
                 "app/litellm/proxy/enterprise_billing_extra/x.py"):
        folder = tmp_path / path.replace("/", "_")
        folder.mkdir()
        problems = check_layers.check(image(folder, [(tar_layer(GATEWAY_FILES), GZ), (tar_layer([path]), GZ)]))
        assert len(problems) == 1 and "enterprise code" in problems[0] and path in problems[0]


def test_a_layer_that_cannot_be_read_stops_it(tmp_path):
    problems = check_layers.check(image(tmp_path, [(tar_layer(GATEWAY_FILES), GZ), (gzip.compress(b"not a tar" * 50), GZ)]))
    assert len(problems) == 1 and "cannot be read in full" in problems[0]


def test_a_zstd_layer_stops_it(tmp_path):
    problems = check_layers.check(image(tmp_path, [(tar_layer(GATEWAY_FILES), GZ),
                                                   (b"(\xb5/\xfd" + bytes(20), "application/vnd.oci.image.layer.v1.tar+zstd")]))
    assert len(problems) == 1 and "cannot read" in problems[0]


def test_a_missing_layer_file_stops_it(tmp_path):
    folder = image(tmp_path, [(tar_layer(GATEWAY_FILES), GZ), (tar_layer(["app/other"]), GZ)])
    manifest = json.loads((folder / "manifest.json").read_text())
    (folder / manifest["layers"][1]["digest"].split(":")[1]).unlink()
    problems = check_layers.check(folder)
    assert len(problems) == 1 and "cannot be read in full" in problems[0]


def test_an_image_without_the_gateways_files_proves_nothing(tmp_path):
    problems = check_layers.check(image(tmp_path, [(tar_layer(["app/other"]), GZ)]))
    assert len(problems) == 1 and "proves nothing" in problems[0] and "app/LICENSE" in problems[0]


def test_no_layers_or_no_manifest_stops_it(tmp_path):
    assert check_layers.check(image(tmp_path, [])) == ["The image's manifest lists no layers."]
    (tmp_path / "manifest.json").unlink()
    assert check_layers.check(tmp_path) == ["The image's manifest.json is missing or cannot be read."]


def test_main_exit_codes(tmp_path, capsys):
    good = tmp_path / "good"
    good.mkdir()
    assert check_layers.main(["x", str(image(good, [(tar_layer(GATEWAY_FILES), GZ)]))]) == 0
    bad = tmp_path / "bad"
    bad.mkdir()
    assert check_layers.main(["x", str(image(bad, [(tar_layer(["app/enterprise/x"]), GZ)]))]) == 1
    assert "not tagged" in capsys.readouterr().out


# ----- Fable's verification review, finding 5 -----
def test_a_plain_layer_cut_short_stops_it(tmp_path):
    """A plain tar cut at a member boundary can still be listed without an error; its fingerprint shows it."""
    whole = tar_layer(GATEWAY_FILES + ("app/enterprise/x.py",), compress=False)
    cut = whole[:512 * 4]  # the first two members (header and one block each): the enterprise file is cut off
    folder = image(tmp_path, [(whole, "application/vnd.oci.image.layer.v1.tar")])
    name = json.loads((folder / "manifest.json").read_text())["layers"][0]["digest"].split(":")[1]
    (folder / name).write_bytes(cut)
    assert check_layers.layer_paths(folder / name)  # listing alone does not notice
    problems = check_layers.check(folder)
    assert len(problems) == 1 and "fingerprint" in problems[0]


def test_a_layer_of_another_size_than_the_manifest_says_stops_it(tmp_path):
    folder = image(tmp_path, [(tar_layer(GATEWAY_FILES), GZ)])
    manifest = json.loads((folder / "manifest.json").read_text())
    manifest["layers"][0]["size"] += 1
    (folder / "manifest.json").write_text(json.dumps(manifest))
    problems = check_layers.check(folder)
    assert len(problems) == 1 and "the manifest says" in problems[0]
