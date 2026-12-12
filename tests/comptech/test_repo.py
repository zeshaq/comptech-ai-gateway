"""Checks on the files in the repository (plan points 5 and 7). No Docker needed."""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMPTECH = ROOT / "gateway" / "comptech"
DOCKERFILE = (COMPTECH / "Dockerfile").read_text()



def test_base_images_pinned_by_digest():
    images = re.findall(r"^ARG \w+_IMAGE=(\S+)$", DOCKERFILE, flags=re.M)
    assert len(images) == 2
    assert all("@sha256:" in image for image in images), images
    for line in re.findall(r"^FROM (\S+)", DOCKERFILE, flags=re.M):
        assert line.startswith("$") or "@sha256:" in line, line


def test_system_packages_pinned():
    lines = [l for l in (COMPTECH / "apk-packages.txt").read_text().splitlines() if l.strip()]
    assert lines
    assert all(re.fullmatch(r"[a-z0-9.+_-]+=[0-9][\w.+-]*", l) for l in lines), lines
    assert DOCKERFILE.count("apk add --no-cache $(cat /tmp/apk-packages.txt)") == 2


def test_python_packages_hashed_and_wheels_only():
    assert "--require-hashes" in DOCKERFILE
    assert "--only-binary :all:" in DOCKERFILE
    text = (COMPTECH / "requirements.txt").read_text()
    packages = re.findall(r"^([a-z0-9][a-z0-9._-]*)==", text, flags=re.M)
    assert len(packages) > 50
    blocks = re.split(r"\n(?=[a-z0-9])", text.strip())
    assert all("--hash=sha256:" in b for b in blocks)


def test_no_enterprise_package_in_requirements():
    text = (COMPTECH / "requirements.txt").read_text().lower()
    assert re.search(r"^litellm[-_]enterprise", text, flags=re.M) is None


def test_requirements_match_lock():
    uv = os.environ.get("COMPTECH_UV") or shutil.which("uv")
    if uv is None:
        pytest.skip("needs uv (set COMPTECH_UV)")
    fresh = subprocess.run(
        [sys.executable, "gateway/comptech/make_requirements.py", uv],
        cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout
    assert fresh == (COMPTECH / "requirements.txt").read_text(), "remake requirements.txt (see README.md)"


def test_dockerignore_keeps_enterprise_and_secrets_out():
    ignore = [l for l in (COMPTECH / "Dockerfile.dockerignore").read_text().splitlines() if l and not l.startswith("#")]
    # Later lines win in a .dockerignore, so "*" must come first and the two "!" lines straight after it.
    assert ignore[:3] == ["*", "!gateway/", "!litellm/"]
    assert not any(l.startswith("!") for l in ignore[3:])
    for line in ["litellm/proxy/enterprise", "litellm/proxy/*.yaml", "**/.env", "**/.env.*"]:
        assert line in ignore
    assert "COPY . " not in DOCKERFILE


def test_branding_lists_every_comptech_file():
    branding = (ROOT / "BRANDING.md").read_text()
    files = sorted(
        str(p.relative_to(ROOT))
        for p in COMPTECH.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    )
    missing = [f for f in files if f"`{f}`" not in branding]
    assert not missing, f"add to BRANDING.md: {missing}"
