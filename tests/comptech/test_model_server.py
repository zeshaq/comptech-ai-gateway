"""Unit tests for model-server/ (step 6): the lock file, the download and its check, the licence texts,
the key guard, and the stack file. No Docker, no GPU, no network beyond a local stand-in for Hugging Face."""

import asyncio
import hashlib
import importlib.util
import ipaddress
import json
import os
import re
import sys
from pathlib import Path

import pytest
import yaml

from tests.comptech.support.fake_hub import REPO, REVISION, FakeHub

ROOT = Path(__file__).resolve().parents[2]
MODEL_SERVER = ROOT / "model-server"
VLLM_IMAGE = "vllm/vllm-openai@sha256:2bc6605febd23ee04e059289f098f85346c403fb43c674df16279ed1aeb7d9ff"


def load(name: str):
    sys.path.insert(0, str(MODEL_SERVER))
    try:
        spec = importlib.util.spec_from_file_location(name, MODEL_SERVER / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(MODEL_SERVER))


fw = load("fetch_weights")
sys.modules["fetch_weights"] = fw  # make_lock imports it by name: one module, one Stop
ml = load("make_lock")
kg = load("key_guard")
lm = load("launch_model")

APACHE = (MODEL_SERVER / "licences" / "Apache-2.0.txt").read_text()
MIT = (MODEL_SERVER / "licences" / "MIT.txt").read_text()
MIT_SHA256 = "f9c4c77baa3828004ee54b8a4f2db2e88ed44a6237a493965bf551fac0fcb62d"
QWEN_STYLE_APACHE = APACHE.replace("Copyright [yyyy] [name of copyright owner]", "Copyright 2026 Example Labs")
CONFIG = json.dumps({"model_type": "tiny", "architectures": ["TinyForCausalLM"]}).encode()


def model_files(**changes: bytes) -> dict[str, bytes]:
    files = {
        "config.json": CONFIG,
        "tokenizer_config.json": b'{"chat_template": "{{ messages }}"}',
        "chat_template.jinja": b"{% for m in messages %}{{ m.content }}{% endfor %}",
        "LICENSE": QWEN_STYLE_APACHE.encode(),
        "model.safetensors": os.urandom(3000),
        "README.md": b"# a model",
        "modeling_tiny.py": b"import os",
        "onnx/model.onnx": b"x",
    }
    files.update(changes)
    return files


@pytest.fixture
def hub():
    with FakeHub(model_files(), large={"model.safetensors"}) as h:
        yield h


def opens(hub_: FakeHub) -> dict:
    """Allow plain http to the stand-in, which listens on 127.0.0.1 and 'localhost'."""
    return {"open_": fw.opener().open, "schemes": ("http",), "redirect_hosts": frozenset({"127.0.0.1", "localhost"})}


def make(hub_: FakeHub, **kwargs) -> dict:
    return ml.make_lock(REPO, REVISION, kwargs.pop("licence", "apache-2.0"), source=hub_.source, open_kwargs=opens(hub_),
                        report=lambda line: None, **kwargs)


def fetch(hub_: FakeHub, lock: dict, dest: Path) -> Path:
    return fw.fetch(lock, dest, source=hub_.source, open_kwargs=opens(hub_))


def nothing_in_place(dest: Path) -> bool:
    return list(dest.iterdir()) == []


# ----- make_lock.py -----
def test_make_lock_from_the_record(hub):
    reported = []
    lock = ml.make_lock(REPO, REVISION, "apache-2.0", source=hub.source, open_kwargs=opens(hub), report=reported.append)
    assert fw.lock_problems(lock) == []
    names = [f["name"] for f in lock["files"]]
    assert names == ["LICENSE", "chat_template.jinja", "config.json", "model.safetensors", "tokenizer_config.json"]
    entry = {f["name"]: f for f in lock["files"]}
    files = model_files()
    assert entry["model.safetensors"]["sha256"] == hashlib.sha256(hub.files["model.safetensors"]).hexdigest()
    assert entry["config.json"]["sha256"] == hashlib.sha256(files["config.json"]).hexdigest()
    assert lock["model_type"] == "tiny" and lock["licence_file"] == "LICENSE" and lock["licence_without_file"] is False
    assert reported[0] == "Read these lines of LICENSE yourself; they are not lines of the standard apache-2.0 text:\n    Copyright 2026 Example Labs"
    assert reported[1].startswith("Read the chat template yourself before the owner's yes: chat_template.jinja and tokenizer_config.json")
    assert reported[2:] == ["Left out (not on the allow-list): modeling_tiny.py, onnx/model.onnx"]
    # The large file is never downloaded to make the lock: its fingerprint comes from the record.
    assert not any("model.safetensors" in r for r in hub.requests if "/cdn/" in r or "/resolve/" in r)


def test_lock_text_is_stable_and_has_a_fingerprint(hub):
    lock = make(hub)
    text = ml.lock_text(lock)
    assert json.loads(text) == lock and text == ml.lock_text(json.loads(text))


@pytest.mark.parametrize("revision", ["main", "0123456", REVISION.upper(), REVISION + "0"])
def test_make_lock_needs_a_full_revision(hub, revision):
    with pytest.raises(fw.Stop, match="40-character"):
        ml.make_lock(REPO, revision, "apache-2.0", source=hub.source, open_kwargs=opens(hub))


def test_make_lock_checks_git_code_of_small_files(hub):
    hub.served["config.json"] = CONFIG.replace(b"tiny", b"tinx")  # same size, other content
    with pytest.raises(fw.Stop, match="does not match git's code"):
        make(hub)


def test_make_lock_needs_the_record_of_that_revision(hub):
    hub.record_sha = "f" * 40
    with pytest.raises(fw.Stop, match="not of revision"):
        make(hub)


def test_make_lock_needs_the_page_licence_to_agree(hub):
    hub.page_licence = "gpl-3.0"
    with pytest.raises(fw.Stop, match="licence tag is 'gpl-3.0'"):
        make(hub)


def test_make_lock_needs_the_revision_header(hub):
    hub.commit_header = None
    with pytest.raises(fw.Stop, match="did not confirm revision"):
        make(hub)


def test_make_lock_refuses_auto_map():
    config = json.dumps({"model_type": "tiny", "auto_map": {"AutoModel": "other/repo--modeling.TinyModel"}}).encode()
    with FakeHub(model_files(**{"config.json": config}), large={"model.safetensors"}) as h, \
            pytest.raises(fw.Stop, match="auto_map"):
        make(h)


def test_make_lock_without_a_licence_file_only_on_purpose():
    files = model_files()
    del files["LICENSE"]
    with FakeHub(files, large={"model.safetensors"}) as h:
        with pytest.raises(fw.Stop, match="no licence file"):
            make(h)
        lock = make(h, licence_without_file=True)
    assert lock["licence_file"] is None and lock["licence_without_file"] is True and fw.lock_problems(lock) == []


def large_tokenizer_hub(tokenizer: bytes) -> FakeHub:
    return FakeHub(model_files(**{"tokenizer.json": tokenizer}), large={"model.safetensors", "tokenizer.json"})


def test_make_lock_reads_a_large_settings_file():
    """Large files other than weights (Qwen's tokenizer.json is 12.8 MB) are read and checked too."""
    tokenizer = json.dumps({"model": {"type": "BPE"}}).encode()
    with large_tokenizer_hub(tokenizer) as h:
        lock = make(h)
        assert any("/cdn/tokenizer.json" in r for r in h.requests)
        assert not any("/cdn/model.safetensors" in r for r in h.requests)
    entry = {f["name"]: f for f in lock["files"]}
    assert entry["tokenizer.json"]["sha256"] == hashlib.sha256(tokenizer).hexdigest()


def test_make_lock_checks_what_a_large_settings_file_says():
    tokenizer = json.dumps({"auto_map": {"AutoTokenizer": "other/repo--tok.Tok"}}).encode()
    with large_tokenizer_hub(tokenizer) as h, pytest.raises(fw.Stop, match="auto_map"):
        make(h)


def test_make_lock_checks_a_large_settings_file_against_its_fingerprint():
    tokenizer = json.dumps({"model": {"type": "BPE"}}).encode()
    with large_tokenizer_hub(tokenizer) as h:
        h.served["tokenizer.json"] = tokenizer.replace(b"BPE", b"XYZ")
        with pytest.raises(fw.Stop, match="does not match its fingerprint"):
            make(h)


def test_make_lock_caps_a_large_settings_file(monkeypatch):
    """A large file other than weights is read into memory to be checked, so its size is capped (64 MB)."""
    assert ml.MAX_READ_BYTES == 64 * 1024 * 1024
    monkeypatch.setattr(ml, "MAX_READ_BYTES", 100)
    with large_tokenizer_hub(json.dumps({"model": {"type": "BPE", "pad": "x" * 200}}).encode()) as h, \
            pytest.raises(fw.Stop, match="larger than"):
        make(h)


# ----- the committed lock file: the owner's word (plan-step-6.md, "The owner's word") -----
OWNERS_WORD = {"repo": "Qwen/Qwen3.5-4B", "revision": "851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a",
               "sha256": "567dfbc626c11ee27bb3849fdb7541725a06ab023e6335739c69e9f13e37bfec"}


def test_the_committed_lock_file_is_the_owners_word():
    text = (MODEL_SERVER / "weights.lock").read_bytes()
    lock = json.loads(text)
    assert fw.lock_problems(lock) == []
    assert hashlib.sha256(text).hexdigest() == OWNERS_WORD["sha256"]
    assert (lock["repo"], lock["revision"]) == (OWNERS_WORD["repo"], OWNERS_WORD["revision"])
    assert lock["licence"] == "apache-2.0" and lock["licence_file"] == "LICENSE" and lock["model_type"] == "qwen3_5"
    plan = (ROOT / "docs" / "comptech" / "plan-step-6.md").read_text()
    assert all(value in plan for value in OWNERS_WORD.values())


# ----- the lock file's form -----
@pytest.fixture
def lock(hub):
    return make(hub)


@pytest.mark.parametrize(("change", "words"), [
    ({"revision": "main"}, "40-character"),
    ({"licence": "gpl-3.0"}, "apache-2.0 or mit"),
    ({"source": "https://example.com"}, "source must be"),
    ({"repo": "../x"}, "<owner>/<name>"),
    ({"total_bytes": 1}, "total_bytes"),
    ({"licence_file": None}, "licence_without_file: true"),
    ({"extra": 1}, "exactly these keys"),
])
def test_lock_problems(lock, change, words):
    assert any(words in p for p in fw.lock_problems({**lock, **change}))


@pytest.mark.parametrize("name", ["modeling_tiny.py", "pytorch_model.bin", "model.pt", "model.ckpt", "../x",
                                  "onnx/model.onnx", "a/../config.json", "notes.txt", ".hidden", "model .safetensors",
                                  "tokenizer.model", "chat_template.json", "LICENSE.txt", "processor_config.json"])
def test_lock_refuses_names_off_the_allow_list(lock, name):
    files = lock["files"] + [{"name": name, "size": 1, "sha256": "0" * 64}]
    problems = fw.lock_problems({**lock, "files": files, "total_bytes": lock["total_bytes"] + 1})
    assert any("allow-list" in p or "no folder" in p for p in problems), problems


def test_read_lock_stops_with_plain_sentences(tmp_path, lock):
    path = tmp_path / "weights.lock"
    path.write_text(json.dumps({**lock, "revision": "main"}))
    with pytest.raises(fw.Stop, match="40-character"):
        fw.read_lock(path)
    path.write_text("{")
    with pytest.raises(fw.Stop, match="cannot be read"):
        fw.read_lock(path)


# ----- fetch_weights.py -----
def test_fetch_then_check(hub, lock, tmp_path):
    final = fetch(hub, lock, tmp_path)
    assert final == tmp_path / "model"
    assert sorted(p.name for p in final.iterdir()) == sorted(f["name"] for f in lock["files"])
    assert fw.check(lock, tmp_path) == []


def test_fetch_refuses_when_a_download_is_already_there(hub, lock, tmp_path):
    (tmp_path / "model").mkdir()
    with pytest.raises(fw.Stop, match="already exists"):
        fetch(hub, lock, tmp_path)


def test_wrong_size_stops_and_leaves_nothing(hub, lock, tmp_path):
    hub.served["model.safetensors"] = hub.files["model.safetensors"] + b"x"
    with pytest.raises(fw.Stop, match="larger than"):
        fetch(hub, lock, tmp_path)
    assert nothing_in_place(tmp_path)
    hub.served["model.safetensors"] = hub.files["model.safetensors"][:-1]
    with pytest.raises(fw.Stop, match="not 3000"):
        fetch(hub, lock, tmp_path)
    assert nothing_in_place(tmp_path)


def test_wrong_fingerprint_stops_and_leaves_nothing(hub, lock, tmp_path):
    data = bytearray(hub.files["model.safetensors"])
    data[100] ^= 1
    hub.served["model.safetensors"] = bytes(data)
    with pytest.raises(fw.Stop, match="fingerprint"):
        fetch(hub, lock, tmp_path)
    assert nothing_in_place(tmp_path)


@pytest.mark.parametrize("header", [None, "f" * 40])
def test_missing_or_wrong_revision_header_stops(hub, lock, tmp_path, header):
    hub.commit_header = header
    with pytest.raises(fw.Stop, match="did not confirm revision"):
        fetch(hub, lock, tmp_path)
    assert nothing_in_place(tmp_path)


def test_redirect_off_the_list_is_refused_before_connecting(hub, lock, tmp_path):
    hub.large_location = "http://127.0.0.2:9/steal/model.safetensors"
    with pytest.raises(fw.Stop, match="Refused to connect to http://127.0.0.2"):
        fetch(hub, lock, tmp_path)
    assert nothing_in_place(tmp_path)


def test_plain_http_is_refused_by_default(hub, lock, tmp_path):
    with pytest.raises(fw.Stop, match="Refused to connect"):
        fw.fetch(lock, tmp_path, source=hub.source)
    assert nothing_in_place(tmp_path)


def served_lock(files: dict[str, bytes], **lock_changes) -> tuple[FakeHub, dict]:
    """A stand-in serving these files, and a lock naming them as they are (so only the content check can object)."""
    hub_ = FakeHub(files, large={"model.safetensors"})
    entries = [{"name": n, "size": len(d), "sha256": hashlib.sha256(d).hexdigest()} for n, d in sorted(files.items())
               if not fw.name_problem(n)]
    lock_ = {"format": 1, "source": fw.SOURCE, "repo": REPO, "revision": REVISION, "model_type": "tiny",
             "licence": "apache-2.0", "licence_file": "LICENSE", "licence_without_file": False, "files": entries,
             "total_bytes": sum(e["size"] for e in entries), **lock_changes}
    assert fw.lock_problems(lock_) == []
    return hub_, lock_


@pytest.mark.parametrize(("changes", "lock_changes", "words"), [
    ({"config.json": json.dumps({"model_type": "tiny", "auto_map": {"AutoConfig": "x--y.Z"}}).encode()}, {}, "auto_map"),
    ({"tokenizer_config.json": json.dumps({"auto_map": {"AutoTokenizer": ["a--b.C", None]}}).encode()}, {}, "auto_map"),
    ({}, {"model_type": "other"}, "model type is 'tiny'"),
    ({"LICENSE": APACHE.replace("9. Accepting Warranty", "9a. You may not use the Work in a bank.\n\n   9. Accepting Warranty").encode()}, {}, "not the standard"),
    ({"LICENSE": b"GNU GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007\n"}, {}, "not the standard"),
    ({"LICENSE": MIT.encode()}, {}, "not the standard"),  # an MIT text under an apache-2.0 lock
])
def test_content_refusals_leave_nothing(tmp_path, changes, lock_changes, words):
    hub_, lock_ = served_lock(model_files(**changes), **lock_changes)
    with hub_, pytest.raises(fw.Stop, match=words):
        fetch(hub_, lock_, tmp_path)
    assert nothing_in_place(tmp_path)


def test_check_finds_a_changed_file_and_an_extra_file(hub, lock, tmp_path):
    final = fetch(hub, lock, tmp_path)
    (final / "extra.safetensors").write_bytes(b"x")
    assert fw.check(lock, tmp_path) == ["Files the lock file does not name: extra.safetensors."]
    (final / "extra.safetensors").unlink()
    data = bytearray((final / "model.safetensors").read_bytes())
    data[5] ^= 1
    (final / "model.safetensors").write_bytes(bytes(data))
    assert fw.check(lock, tmp_path) == ["model.safetensors differs from the lock file (size or fingerprint)."]


def test_check_refuses_anything_else_in_the_volume(hub, lock, tmp_path):
    fetch(hub, lock, tmp_path)
    (tmp_path / ".incoming-0123456789ab").mkdir()  # left by a download that was stopped
    (tmp_path / "notes").write_text("x")
    assert fw.check(lock, tmp_path) == ["The weights volume holds more than the model folder: .incoming-0123456789ab, notes. "
                                        "Remove them on purpose (a folder named .incoming-... is left by a stopped download)."]


def test_check_refuses_links(hub, lock, tmp_path):
    final = fetch(hub, lock, tmp_path)
    (final / "config.json").unlink()
    (final / "config.json").symlink_to("/etc/hostname")
    assert "config.json is missing, or is not a plain file." in fw.check(lock, tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    final.rename(tmp_path / "real")
    (tmp_path / "model").symlink_to(tmp_path / "real")
    assert fw.check(lock, tmp_path) == [f"{tmp_path / 'model'} is not a folder of downloaded weights."]


def test_command_line_check(hub, lock, tmp_path, capsys):
    volume = tmp_path / "volume"
    volume.mkdir()
    fetch(hub, lock, volume)
    lock_path = tmp_path / "weights.lock"
    lock_path.write_text(ml.lock_text(lock))
    assert fw.main(["check", "--lock", str(lock_path), "--dest", str(volume)]) == 0
    (volume / "model" / "chat_template.jinja").write_text("changed")
    assert fw.main(["check", "--lock", str(lock_path), "--dest", str(volume)]) == 1
    assert "chat_template.jinja differs" in capsys.readouterr().err


# ----- the licence texts -----
def test_licence_texts_kept_are_the_standard_ones():
    # The SHA-256 of the Apache Software Foundation's own LICENSE-2.0.txt.
    assert hashlib.sha256(APACHE.encode()).hexdigest() == "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"
    assert MIT.startswith("Permission is hereby granted, free of charge") and MIT.rstrip().endswith("SOFTWARE.")
    # Pinned too, so that any change to the kept MIT text shows here.
    assert hashlib.sha256(MIT.encode()).hexdigest() == MIT_SHA256


@pytest.mark.parametrize("text", [
    APACHE, QWEN_STYLE_APACHE, APACHE.split("APPENDIX")[0], "\n\n" + QWEN_STYLE_APACHE.replace("\n", "\n  "),
    APACHE.replace("Copyright [yyyy] [name of copyright owner]", "Copyright 2024-2026 Example Labs, Inc."),
])
def test_apache_texts_accepted(text):
    assert fw.licence_matches(text, "apache-2.0")


@pytest.mark.parametrize("text", [
    APACHE.replace("Grant of Copyright License", "Grant of Limited License"),
    APACHE.replace("END OF TERMS AND CONDITIONS", "10. You may not use the Work in a bank.\n\nEND OF TERMS AND CONDITIONS"),
    QWEN_STYLE_APACHE + "\nAdditional terms: no use in banks.\n",
    APACHE.replace("Copyright [yyyy] [name of copyright owner]", "Copyright Example Labs"),
    "",
])
def test_apache_texts_refused(text):
    assert text != APACHE
    assert not fw.licence_matches(text, "apache-2.0")


@pytest.mark.parametrize("text", [
    "MIT License\n\nCopyright (c) 2025 Example Labs\n\n" + MIT,
    "Microsoft.\nCopyright (c) Microsoft Corporation.\n\nMIT License\n\n" + MIT.replace('"AS IS"', "*AS IS*"),
])
def test_mit_texts_accepted(text):
    assert fw.licence_matches(text, "mit")


@pytest.mark.parametrize("text", [
    MIT,  # no copyright line at all
    "Copyright (c) 2025 Example Labs\nNot for use in banks.\n\n" + MIT,
    "Copyright (c) 2025 Example Labs\n\n" + MIT.replace("free of charge", "for a fee"),
    "Copyright (c) 2025 Example Labs\n\n" + MIT + "\nExcept for banks.\n",
])
def test_mit_texts_refused(text):
    assert not fw.licence_matches(text, "mit")


@pytest.mark.parametrize("line", [
    "Copyright (c) 2025 Example Labs. This licence does not cover use by banks, nor any use at all by anyone",
    "Copyright (c) 2025 Example Labs — not for banks",
    "Copyright (c) 2025 Example Labs; see NOTICE for extra terms that apply",
])
def test_mit_copyright_lines_have_a_fixed_short_form(line):
    assert not fw.licence_matches(line + "\n\n" + MIT, "mit")


def test_licence_lines_to_read():
    assert fw.licence_lines_to_read(QWEN_STYLE_APACHE, "apache-2.0") == ["Copyright 2026 Example Labs"]
    text = "MIT License\n\nCopyright (c) 2025 Example Labs. Not for banks.\n\n" + MIT
    assert fw.licence_lines_to_read(text, "mit") == ["MIT License", "Copyright (c) 2025 Example Labs. Not for banks."]


# ----- launch_model.py -----
def checked_volume(hub_, lock_, tmp_path) -> tuple[Path, Path]:
    fetch(hub_, lock_, tmp_path / "weights")
    lock_path = tmp_path / "weights.lock"
    lock_path.write_text(ml.lock_text(lock_))
    return lock_path, tmp_path / "weights"


def launch(lock_path, weights, key, capsys=None):
    calls = []
    code = lm.main(["--lock", str(lock_path), "--weights", str(weights), "--", "/weights/model", "--port=8000"],
                   environ={"VLLM_API_KEY": key}, exec_=lambda program, args: calls.append((program, args)))
    return code, calls


def test_launcher_starts_vllm_after_both_checks(hub, lock, tmp_path, capsys):
    (tmp_path / "weights").mkdir()
    lock_path, weights = checked_volume(hub, lock, tmp_path)
    code, calls = launch(lock_path, weights, "k" * 32)
    assert code == 0 and calls == [("vllm", ["vllm", "serve", "/weights/model", "--port=8000"])]
    assert "passed their checks" in capsys.readouterr().err


@pytest.mark.parametrize("key", ["", "short", "k" * 31])
def test_launcher_refuses_a_short_key(hub, lock, tmp_path, capsys, key):
    (tmp_path / "weights").mkdir()
    lock_path, weights = checked_volume(hub, lock, tmp_path)
    code, calls = launch(lock_path, weights, key)
    assert code == 1 and calls == []
    assert "VLLM_API_KEY of at least 32 characters" in capsys.readouterr().err


def test_launcher_refuses_weights_that_differ(hub, lock, tmp_path, capsys):
    (tmp_path / "weights").mkdir()
    lock_path, weights = checked_volume(hub, lock, tmp_path)
    (weights / "model" / "chat_template.jinja").write_text("changed")
    code, calls = launch(lock_path, weights, "k" * 32)
    assert code == 1 and calls == []
    assert "chat_template.jinja differs from the lock file" in capsys.readouterr().err


def test_launcher_refuses_a_missing_lock_or_volume(tmp_path, capsys):
    code, calls = launch(tmp_path / "missing.lock", tmp_path, "k" * 32)
    assert code == 1 and calls == [] and "cannot be read" in capsys.readouterr().err


# ----- key_guard.py -----
KEY = "k" * 40


def run_guard(scope: dict, key: str = KEY):
    """Call the guard once; return (what the inner app saw, what was sent)."""
    seen, sent = [], []

    async def inner(scope_, receive, send):
        seen.append(scope_["path"] if "path" in scope_ else scope_["type"])

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        sent.append(message)

    asyncio.run(kg.KeyGuard(inner, key=key)(scope, receive, send))
    return seen, sent


def http(path: str, method: str = "POST", headers: list | None = None) -> dict:
    return {"type": "http", "path": path, "method": method, "headers": headers or []}


@pytest.mark.parametrize("key", ["", "short", "k" * 31])
def test_key_guard_needs_a_long_key(key):
    with pytest.raises(RuntimeError, match="at least 32 characters"):
        kg.KeyGuard(lambda *a: None, key=key)


def test_key_guard_reads_the_key_from_the_environment(monkeypatch):
    monkeypatch.delenv("VLLM_API_KEY", raising=False)
    with pytest.raises(RuntimeError):
        kg.KeyGuard(lambda *a: None)
    monkeypatch.setenv("VLLM_API_KEY", KEY)
    kg.KeyGuard(lambda *a: None)


@pytest.mark.parametrize("path", ["/invocations", "/v1/chat/completions", "/tokenize", "/detokenize", "/metrics",
                                  "/v1/models", "/health/", "/docs", "/", "/pooling", "/v2/x"])
def test_every_route_needs_the_key(path):
    seen, sent = run_guard(http(path))
    assert seen == [] and sent[0]["status"] == 401
    seen, sent = run_guard(http(path, headers=[(b"authorization", f"Bearer {KEY}".encode())]))
    assert seen == [path] and sent == []


def test_health_is_open_for_reading_only():
    assert run_guard(http("/health", "GET"))[0] == ["/health"]
    assert run_guard(http("/health", "HEAD"))[0] == ["/health"]
    assert run_guard(http("/health", "POST"))[1][0]["status"] == 401


@pytest.mark.parametrize("headers", [
    [(b"authorization", f"Bearer {KEY}x".encode())],
    [(b"authorization", KEY.encode())],
    [(b"authorization", f"Basic {KEY}".encode())],
    [(b"authorization", f"Bearer {KEY}".encode()), (b"authorization", f"Bearer {KEY}".encode())],
    [(b"x-api-key", KEY.encode())],
])
def test_wrong_keys_refused(headers):
    seen, sent = run_guard(http("/v1/chat/completions", headers=headers))
    assert seen == [] and sent[0]["status"] == 401 and b"key" in sent[1]["body"]


def test_scheme_word_in_any_case():
    seen, _ = run_guard(http("/v1/completions", headers=[(b"Authorization", f"bearer {KEY}".encode())]))
    assert seen == ["/v1/completions"]


def test_websockets_need_the_key_and_lifespan_passes():
    seen, sent = run_guard({"type": "websocket", "path": "/v1/realtime", "headers": []})
    assert seen == [] and sent == [{"type": "websocket.close", "code": 1008}]
    assert run_guard({"type": "lifespan"})[0] == ["lifespan"]


# ----- compose.yaml -----
COMPOSE = yaml.safe_load((MODEL_SERVER / "compose.yaml").read_text())
SERVICES = COMPOSE["services"]
MODEL = SERVICES["model"]
GATEWAY = SERVICES["gateway"]
NETWORKS = COMPOSE["networks"]


def test_every_name_begins_comptech_gw():
    assert COMPOSE["name"] == "comptech-gw"
    assert all(s["container_name"].startswith("comptech-gw-") for s in SERVICES.values())
    assert all(n["name"].startswith("comptech-gw-") for n in NETWORKS.values())
    assert all(v["name"].startswith("comptech-gw-") for v in COMPOSE["volumes"].values())


def test_no_port_published_and_no_host_network():
    for name, service in SERVICES.items():
        assert "ports" not in service and "expose" not in service, name
        assert service.get("network_mode") in (None, "none"), name
        assert "ipc" not in service and "pid" not in service and "privileged" not in service, name


def test_both_networks_internal_and_models_isolated():
    for network in NETWORKS.values():
        assert network["internal"] is True and network["enable_ipv6"] is False
    assert NETWORKS["models"]["driver_opts"] == {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"}
    subnets = [ipaddress.ip_network(n["ipam"]["config"][0]["subnet"]) for n in NETWORKS.values()]
    tests_pool = ipaddress.ip_network("10.247.0.0/16")
    assert not any(s.overlaps(tests_pool) for s in subnets) and not subnets[0].overlaps(subnets[1])


def test_model_server_on_one_network_at_a_fixed_address_the_gateway_uses():
    assert MODEL["networks"] == {"models": {"ipv4_address": "10.248.1.20"}}
    assert GATEWAY["networks"] == {"front": {"ipv4_address": "10.248.0.10"}, "models": {"ipv4_address": "10.248.1.10"}}
    assert GATEWAY["environment"]["COMPTECH_GW_MODEL_API_BASE"] == "http://10.248.1.20:8000/v1"
    assert GATEWAY["sysctls"] == {"net.ipv4.ip_forward": "0"}


def test_model_server_pinned_and_hardened():
    assert MODEL["image"] == VLLM_IMAGE
    assert MODEL["user"] == "65532:65532" and MODEL["read_only"] is True
    assert MODEL["cap_drop"] == ["ALL"] and MODEL["security_opt"] == ["no-new-privileges:true"]
    assert MODEL["shm_size"] == "2gb" and MODEL["mem_limit"] == "32g" and MODEL["cpus"] == 8
    assert MODEL["devices"] == ["nvidia.com/gpu=all"]
    assert MODEL["pids_limit"] == 4096
    # One scratch folder may hold code that runs: vLLM's /jit, for the GPU code Triton and vLLM build at start,
    # writable by vLLM's user only. /tmp and the gateway's scratch folder keep Docker's default, noexec.
    assert MODEL["tmpfs"] == ["/tmp:size=8g,mode=1777", "/jit:size=2g,mode=0700,uid=65532,gid=65532,exec"]
    assert [f for s in SERVICES.values() for f in s["tmpfs"] if "exec" in f.split(":", 1)[1].split(",")] == \
        ["/jit:size=2g,mode=0700,uid=65532,gid=65532,exec"]
    env = MODEL["environment"]
    assert {k: env[k] for k in ("TRITON_CACHE_DIR", "TORCHINDUCTOR_CACHE_DIR", "VLLM_CACHE_ROOT")} == \
        {"TRITON_CACHE_DIR": "/jit/triton", "TORCHINDUCTOR_CACHE_DIR": "/jit/inductor", "VLLM_CACHE_ROOT": "/jit/vllm"}
    # No Python code from the writable home folder, in vLLM or its health check.
    assert env["PYTHONNOUSERSITE"] == "1" and MODEL["healthcheck"]["test"][1:3] == ["python3", "-I"]
    for name, service in SERVICES.items():
        assert service["cap_drop"] == ["ALL"] and service["logging"]["options"] == {"max-size": "10m", "max-file": "3"}, name
        assert service["read_only"] is True and service["pids_limit"] and service["mem_limit"] and service["cpus"], name
        assert service["security_opt"] == ["no-new-privileges:true"] and service["tmpfs"], name
    assert sorted(SERVICES) == ["gateway", "model"]


def test_gateway_listens_on_its_front_address_only():
    assert GATEWAY["command"] == ["--host", "10.248.0.10", "--port", "4000", "--loop", "asyncio", "--timeout-graceful-shutdown", "20"]
    assert GATEWAY["mem_limit"] == "4g" and GATEWAY["pids_limit"] == 512 and GATEWAY["stop_grace_period"] == "60s"


def test_model_server_flags():
    flags = MODEL["command"]
    assert flags[0] == "/weights/model"
    for flag in ["--served-model-name=local-model", "--max-model-len=32768", "--gpu-memory-utilization=0.85",
                 "--no-enable-prefix-caching", "--language-model-only", "--disable-fastapi-docs",
                 "--middleware=key_guard.KeyGuard"]:
        assert flag in flags
    template = [f for f in flags if f.startswith("--default-chat-template-kwargs=")]
    assert [json.loads(f.split("=", 1)[1]) for f in template] == [{"enable_thinking": False}]
    text = " ".join(flags)
    for refused in ("trust-remote-code", "enable-log-requests", "enable-log-outputs", "enable-prefix-caching ",
                    "api-key", "allowed-origins", "enable-auto-tool-choice"):
        assert refused not in text.replace("--no-enable-prefix-caching", "") + " "


def test_model_server_offline_and_keyed():
    env = MODEL["environment"]
    assert {k: env[k] for k in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "VLLM_NO_USAGE_STATS", "DO_NOT_TRACK")} == \
        dict.fromkeys(("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "VLLM_NO_USAGE_STATS", "DO_NOT_TRACK"), "1")
    assert env["VLLM_API_KEY"].startswith("${COMPTECH_GW_MODEL_API_KEY:?")
    assert GATEWAY["environment"]["COMPTECH_GW_MODEL_API_KEY"].startswith("${COMPTECH_GW_MODEL_API_KEY:?")
    assert env["PYTHONPATH"] == "/comptech"
    assert not any(k.startswith("VLLM_DEBUG") or k == "VLLM_LOGGING_LEVEL" for k in env)


def test_weights_and_key_checked_at_every_start_by_the_entry_point():
    """Not a separate service: Docker's own restarts (after a crash, a reboot) would skip it. The model container's
    entry point checks, then becomes vllm serve."""
    assert MODEL["entrypoint"] == ["python3", "-I", "/comptech/launch_model.py", "--lock", "/comptech/weights.lock",
                                   "--weights", "/weights", "--"]
    assert "depends_on" not in MODEL
    assert MODEL["volumes"] == [
        "comptech-gw-weights:/weights:ro",
        "./launch_model.py:/comptech/launch_model.py:ro",
        "./fetch_weights.py:/comptech/fetch_weights.py:ro",
        "./weights.lock:/comptech/weights.lock:ro",
        "./licences:/comptech/licences:ro",
        "./key_guard.py:/comptech/key_guard.py:ro",
    ]
    assert all(v.endswith(":ro") for v in MODEL["volumes"])
    assert not any(".env" in v for v in MODEL["volumes"])  # only the files it needs, never the whole folder
    assert COMPOSE["volumes"]["comptech-gw-weights"] == {"name": "comptech-gw-weights", "external": True}


def test_model_server_files_are_not_copied_into_the_gateway_image():
    assert MODEL_SERVER.parent == ROOT
    dockerfile = (ROOT / "gateway" / "comptech" / "Dockerfile").read_text()
    assert "model-server" not in dockerfile


def test_programs_use_the_standard_library_only():
    allowed = set(sys.stdlib_module_names) | {"fetch_weights"}
    for name in ("fetch_weights.py", "make_lock.py", "key_guard.py", "launch_model.py"):
        text = (MODEL_SERVER / name).read_text()
        modules = re.findall(r"^\s*(?:import|from)\s+([A-Za-z_][\w]*)", text, flags=re.M)
        assert set(modules) <= allowed, (name, set(modules) - allowed)
