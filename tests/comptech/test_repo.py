"""Checks on the files in the repository (plan points 5 and 7). No Docker needed."""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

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
    # Later lines win in a .dockerignore, so "*" must come first and the "!" lines straight after it:
    # the two code folders, and the licence and notice that go with every copy (MIT licence).
    assert ignore[:5] == ["*", "!gateway/", "!litellm/", "!LICENSE", "!NOTICE"]
    assert not any(l.startswith("!") for l in ignore[5:])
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


def test_shipped_settings_and_readme_example_have_one_own_model():
    """Hosted models ship as none allowed (plan-step-5.md point 6)."""
    from gateway.comptech import model_rules

    config = model_rules.load_strict(str(COMPTECH / "config.yaml"))
    assert [m["model_name"] for m in config["model_list"]] == ["local-model"]
    assert config["model_list"][0]["litellm_params"]["model"].startswith("hosted_vllm/")
    readme = (COMPTECH / "README.md").read_text()
    block = readme.split("## The model rules (step 5)", 1)[1].split("```yaml", 1)[1].split("```", 1)[0]
    example = model_rules.loads_strict(block)
    # The hosted line is commented out; the model server is named by its fixed address in the stack (step 6).
    assert example["models"] == {"local-model": {"kind": "own", "host": "10.248.1.20:8000"}}
    assert "hosted" not in example["issuers"][0]["default_model_kinds"]


def test_main_builds_the_rules_from_the_objects_it_checked():
    """main.py must check the very objects it builds from (plan-step-5.md, review finding 2)."""
    main = (COMPTECH / "main.py").read_text()
    assert "guard.check_loaded(_SETTINGS, RULES_FILE, os.environ)" in main
    assert "ModelRules(RULES_FILE)" in main and "build_issuers(\n        RULES_FILE," in main
    assert "load_settings_file(" not in main  # no second, unchecked read of the rules file
    assert main.index("guard.check_loaded(") < main.index("ModelRules(RULES_FILE)")


def test_main_narrows_the_connection_check_after_the_checks():
    """Step 6: forwarding off, then the connection check narrowed to the checked files' endpoints, before the
    sign-in, the record keepers or LiteLLM's start-up can connect anywhere."""
    main = (COMPTECH / "main.py").read_text()
    checked = main.index("guard.check_loaded(_SETTINGS, RULES_FILE, os.environ)")
    forwarding = main.index("_problems += guard.forwarding_problems()")
    stop = main.index("    guard.stop(_problems)", forwarding)
    narrowed = main.index("egress.restrict_to(guard.outgoing_endpoints(_SETTINGS, RULES_FILE, os.environ))")
    proved = main.index("_egress_problem = egress.self_test()")
    stopped = main.index("    guard.stop([_egress_problem])", proved)
    logged = main.index("print(egress.summary(), file=_sys.stderr, flush=True)")
    assert checked < forwarding < stop < narrowed < proved < stopped < logged < main.index("SIGNIN: Final = SignIn(")
    assert main.index("SIGNIN: Final = SignIn(") < main.index("app: Final = RequestFilter(")


def test_engine_settings_are_set_before_the_engine_is_imported():
    """main.py: engine_settings.apply() runs before the first import that loads the engine (it reads its settings
    while it loads), and the modules imported before it import nothing of the engine."""
    import ast

    main = (COMPTECH / "main.py").read_text()
    applied = main.index("engine_settings.apply()")
    engine_import = re.compile(r"^\s*(import litellm\b|from litellm\b|from gateway\.main import|import gateway\.main\b)", re.M)
    first = engine_import.search(main)
    assert first is not None and applied < first.start()
    before = main[:applied]
    imported = set(re.findall(r"^from gateway\.comptech import (\w+)", before, re.M))
    assert imported == {"egress", "engine_settings"}, imported
    # Every gateway module imported before the first engine import, followed through their own imports all the
    # way down (Fable's verification review, finding 2): none may import the engine, directly or indirectly.
    early = set(re.findall(r"^from gateway\.comptech import (\w+)", main[:first.start()], re.M))
    assert {"egress", "engine_settings", "guard", "logs"} <= early, early
    assert engine_free_closure(early) is True


def comptech_imports(name: str) -> tuple[set[str], list[str]]:
    """The gateway modules a gateway module imports, and any engine modules it imports (anywhere in the file,
    functions included: the guard's functions run before the engine is imported)."""
    import ast

    tree = ast.parse((COMPTECH / f"{name}.py").read_text())
    ours, engine = set(), []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:  # a relative import, "from . import x" or "from .x import y"
                base = node.module or ""
                ours |= {base.split(".")[0]} if base else {a.name for a in node.names}
                continue
            modules = [node.module or ""]
            if node.module == "gateway.comptech":
                ours |= {a.name for a in node.names}
        else:
            continue
        for m in modules:
            if m == "litellm" or m.startswith(("litellm.", "gateway.main")) or m == "gateway.main":
                engine.append(m)
            elif m.startswith("gateway.comptech."):
                ours.add(m.split(".")[2])
    return ours, engine


def engine_free_closure(start: set[str]) -> bool:
    seen, todo = set(), list(start)
    while todo:
        name = todo.pop()
        if name in seen or not (COMPTECH / f"{name}.py").exists():
            continue
        seen.add(name)
        ours, engine = comptech_imports(name)
        assert not engine, (name, engine)
        todo.extend(ours - seen)
    return True


def test_the_import_follower_finds_an_engine_import_two_steps_down(tmp_path, monkeypatch):
    """The follower above, shown able to fail: a module that imports one that imports the engine."""
    (tmp_path / "a.py").write_text("from gateway.comptech import b\n")
    (tmp_path / "b.py").write_text("def later():\n    import litellm.proxy\n")
    monkeypatch.setattr(sys.modules[__name__], "COMPTECH", tmp_path)
    with pytest.raises(AssertionError, match="litellm.proxy"):
        engine_free_closure({"a"})


def test_pipeline_builds_the_gateway_image_only():
    """The owner's cluster pipeline builds the data-plane image, never LiteLLM's full root image
    (which holds enterprise/ and the admin screens), and checks for enterprise code before tagging."""
    text = (ROOT / "deploy" / "pipelines" / "10-pipeline.yaml").read_text()
    pipeline = yaml.safe_load(text)
    tasks = {t["name"]: t for t in pipeline["spec"]["tasks"]}
    build = {p["name"]: p["value"] for p in tasks["build-push"]["params"]}
    assert build["DOCKERFILE"] == "./gateway/comptech/Dockerfile" and build["CONTEXT"] == "."
    assert tasks["build-push"]["runAfter"] == ["prepare"]
    assert "cp gateway/comptech/Dockerfile.dockerignore .dockerignore" in tasks["prepare"]["taskSpec"]["steps"][0]["script"]
    steps = {s["name"]: s for s in tasks["check-and-tag"]["taskSpec"]["steps"]}
    assert list(steps) == ["fetch-layers", "no-enterprise-code", "skopeo-tag"]  # the check comes before any tag
    assert "deploy/pipelines/check_layers.py /layers/image" in steps["no-enterprise-code"]["script"]
    assert "./Dockerfile" not in text.replace("./gateway/comptech/Dockerfile", "")
    # Its tags all begin "gateway-": the plain "latest" is the CD pipeline's (deploy/cd), which builds the full
    # image by the owner's decision of 17 December 2026.
    # It is pushed as "unchecked-": no gateway- tag names it until the check has passed (Fable's verification
    # review, finding 4).
    assert build["IMAGE"] == "$(params.image):unchecked-$(tasks.clone.results.COMMIT)"
    assert "gateway-" not in build["IMAGE"]
    tag = steps["skopeo-tag"]["script"]
    assert ':gateway-$(params.commit)"' in tag and ':gateway-$SHORT"' in tag and ':gateway-latest"' in tag
    assert ':latest"' not in tag
    # The copy check refuses ADD and copy lines in any letter case (tried in the next test).
    assert "grep -i -E '^[[:space:]]*(copy|add)([[:space:]]|$)'" in tasks["prepare"]["taskSpec"]["steps"][0]["script"]


def test_pipeline_copy_check_on_the_real_dockerfile_and_bad_lines(tmp_path):
    """The prepare step's script, run on the gateway's Dockerfile (passes) and with each bad line added (stops)."""
    pipeline = yaml.safe_load((ROOT / "deploy" / "pipelines" / "10-pipeline.yaml").read_text())
    script = {t["name"]: t for t in pipeline["spec"]["tasks"]}["prepare"]["taskSpec"]["steps"][0]["script"]
    folder = tmp_path / "gateway" / "comptech"
    folder.mkdir(parents=True)
    (folder / "Dockerfile.dockerignore").write_text((COMPTECH / "Dockerfile.dockerignore").read_text())
    dockerfile = (COMPTECH / "Dockerfile").read_text()

    def run(extra: str) -> int:
        (folder / "Dockerfile").write_text(dockerfile + extra)
        return subprocess.run(["sh", "-c", script], cwd=tmp_path, capture_output=True).returncode

    assert run("") == 0
    for bad in ("ADD https://example.org/x /app/\n", "copy enterprise /app/enterprise\n", "COPY . /app/\n",
                "COPY --from=builder /app /app \\\n  enterprise /x\n", "COPY litellm /app/litellm \\\n"):
        assert run(bad) == 1, bad



def test_the_product_pages_never_name_the_engine():
    """plan-no-litellm-name.md, point 6: the front page (but its licence section), the operator's guide and the
    stack's files. Positive check first: each page holds what it is for."""
    names = re.compile(r"litellm|berri", re.IGNORECASE)
    front = (ROOT / "README.md").read_text()
    body, licence = front.split("\n## Licence\n", 1)
    assert "Comptech AI Gateway" in body and "Copyright (c) 2023 Berri AI" in licence and "MIT" in licence
    operating = (COMPTECH / "OPERATING.md").read_text()
    compose = (ROOT / "model-server" / "compose.yaml").read_text()
    example = (ROOT / "model-server" / "env.example").read_text()
    assert "COMPTECH_GW_MASTER_KEY" in operating and "COMPTECH_GW_MASTER_KEY" in example and "services:" in compose
    for name, text in (("README.md", body), ("OPERATING.md", operating), ("compose.yaml", compose), ("env.example", example)):
        assert names.findall(text) == [], name


def test_front_page_kept_on_upstream_merges():
    attributes = (ROOT / ".gitattributes").read_text().splitlines()
    assert "/README.md merge=ours" in attributes  # the front page only, not every README.md in the tree
    if shutil.which("git") and (ROOT / ".git").exists():
        check = subprocess.run(["git", "check-attr", "merge", "--", "README.md", "gateway/comptech/README.md",
                                "litellm/proxy/README.md"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
        assert check.splitlines() == ["README.md: merge: ours", "gateway/comptech/README.md: merge: unspecified",
                                      "litellm/proxy/README.md: merge: unspecified"], check
    assert "git config merge.ours.driver true" in (ROOT / "BRANDING.md").read_text()
