"""Download a model's weights exactly as the lock file names them, or check a download (step 6).

Python's standard library only. Run in the throwaway container that the README describes:

    python fetch_weights.py fetch --lock weights.lock --dest /weights
    python fetch_weights.py check --lock weights.lock --dest /weights     (no network; before every start)

What it guarantees:
- It asks Hugging Face only for the lock file's files, at the lock's revision (a 40-character code),
  and stops unless Hugging Face's answer names that revision (its X-Repo-Commit header).
- It follows a redirect only to a host on REDIRECT_HOSTS, over HTTPS. It uses no proxy and no token.
- It checks each file's size and SHA-256 fingerprint while writing, and stops at the first difference.
- It writes into a new, empty folder, follows no links, and moves the folder into place as
  <dest>/model only when every file has passed. On any failure the folder is removed: no partial
  download is ever in place.
- The lock file may list only the names on the allow-list (ALLOWED_NAMES, and *.safetensors). Program
  files and the older weight formats, which can run code when loaded, are refused. So are settings that
  name code or other repositories (``auto_map``), and a model type other than the lock's.
- The licence file must match a standard Apache 2.0 or MIT text kept in licences/, apart from spacing,
  quotation marks, and short copyright lines of a fixed form. A sentence can still hide in a copyright
  line, so make_lock.py prints every line that is not in the standard text, for a person to read.

"check" compares <dest>/model with the lock: every file, its size and fingerprint, and no other files. Anything
else in <dest> (a folder left by a stopped download, for example) is refused too. It opens no link.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import ssl
import stat
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Final

HERE: Final = Path(__file__).resolve().parent
SOURCE: Final = "https://huggingface.co"
# Hugging Face's own file hosts. Small files are redirected on huggingface.co itself; large ones
# to its content network. A redirect anywhere else stops the download.
REDIRECT_HOSTS: Final = frozenset({
    "huggingface.co", "us.aws.cdn.hf.co", "cas-bridge.xethub.hf.co", "cdn-lfs.hf.co", "cdn-lfs-us-1.hf.co",
    "cdn-lfs.huggingface.co", "cdn-lfs-us-1.huggingface.co",
})
MAX_REDIRECTS: Final = 3
# The plan's names (plan-step-6.md, "What the lock file may list"), plus three that the models in its table
# need, all plain JSON: video_preprocessor_config.json (A, Qwen3.5-4B), special_tokens_map.json (D and E) and
# added_tokens.json (E). Nothing that holds a program or a binary tokenizer. One chat template file only.
ALLOWED_NAMES: Final = frozenset({
    "config.json", "generation_config.json", "tokenizer.json", "tokenizer_config.json", "vocab.json", "merges.txt",
    "chat_template.jinja", "preprocessor_config.json", "model.safetensors.index.json", "LICENSE",
    "video_preprocessor_config.json", "special_tokens_map.json", "added_tokens.json",
})
NAME: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
WEIGHTS_NAME: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.safetensors")
REPO: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}")
REVISION: Final = re.compile(r"[0-9a-f]{40}")
SHA256: Final = re.compile(r"[0-9a-f]{64}")
MODEL_TYPE: Final = re.compile(r"[a-z0-9_]{1,64}")
LICENCES: Final = {"apache-2.0": "Apache-2.0.txt", "mit": "MIT.txt"}
LICENCE_FILES: Final = ("LICENSE",)
# A copyright holder: at most 60 letters, digits, spaces and . , & ( ) ' -
HOLDER: Final = r"[A-Za-z0-9][A-Za-z0-9 .,&()'-]{0,59}"
YEARS: Final = r"[0-9]{4}(?:-[0-9]{4})?"
# An MIT copyright line, after spacing is made single: "Copyright (c) 2025 Example Labs.", "(c) Microsoft Corporation."
MIT_COPYRIGHT: Final = re.compile(rf"(?:Copyright(?: \(c\)| \u00a9)?|\(c\)|\u00a9) (?:{YEARS},? )?{HOLDER}")
LOCK_KEYS: Final = frozenset({"format", "source", "repo", "revision", "model_type", "licence", "licence_file",
                              "licence_without_file", "files", "total_bytes"})
FILE_KEYS: Final = frozenset({"name", "size", "sha256"})
FINAL_FOLDER: Final = "model"
CHUNK: Final = 1 << 20


class Stop(Exception):
    """A plain sentence saying why the download or check stopped."""


# ----- the lock file -----
def name_problem(name: object) -> str | None:
    if not isinstance(name, str) or not NAME.fullmatch(name) or ".." in name:
        return f"The file name {name!r} may hold only letters, digits, dots, hyphens and underscores, with no folder."
    if name in ALLOWED_NAMES or WEIGHTS_NAME.fullmatch(name):
        return None
    return (f"The file {name!r} is not on the allow-list: only the model's settings, tokenizer, chat template, "
            "licence and .safetensors weights may be downloaded. Program files and older weight formats "
            "(.py, .bin, .pt, .ckpt) can run code when loaded.")


def lock_problems(lock: object) -> list[str]:
    """Every reason this lock file cannot be used; [] when it can."""
    if not isinstance(lock, dict):
        return ["The lock file must be a JSON object."]
    problems = []
    if set(lock) != LOCK_KEYS:
        problems.append(f"The lock file must have exactly these keys: {', '.join(sorted(LOCK_KEYS))}.")
    if lock.get("format") != 1:
        problems.append("The lock file's format must be 1.")
    if lock.get("source") != SOURCE:
        problems.append(f"The lock file's source must be {SOURCE}.")
    repo = lock.get("repo")
    if not isinstance(repo, str) or not REPO.fullmatch(repo) or ".." in repo:
        problems.append(f"The lock file's repo {repo!r} must be <owner>/<name>.")
    if not isinstance(lock.get("revision"), str) or not REVISION.fullmatch(lock["revision"]):
        problems.append("The lock file's revision must be the 40-character code of one exact version, not a branch name.")
    if not isinstance(lock.get("model_type"), str) or not MODEL_TYPE.fullmatch(lock["model_type"]):
        problems.append("The lock file's model_type must be the model type its config.json states.")
    if lock.get("licence") not in LICENCES:
        problems.append("The lock file's licence must be apache-2.0 or mit (CLAUDE.md, rule 4).")
    files = lock.get("files")
    if not isinstance(files, list) or not files:
        return problems + ["The lock file must list its files."]
    names = []
    for entry in files:
        if not isinstance(entry, dict) or set(entry) != FILE_KEYS:
            problems.append("Each file in the lock file needs exactly name, size and sha256.")
            continue
        problem = name_problem(entry["name"])
        if problem:
            problems.append(problem)
        if not isinstance(entry["size"], int) or isinstance(entry["size"], bool) or entry["size"] < 0:
            problems.append(f"The size of {entry['name']!r} must be a whole number of bytes.")
        if not isinstance(entry["sha256"], str) or not SHA256.fullmatch(entry["sha256"]):
            problems.append(f"The sha256 of {entry['name']!r} must be 64 lower-case hexadecimal characters.")
        names.append(entry["name"])
    if len(set(names)) != len(names):
        problems.append("The lock file lists a file twice.")
    if "config.json" not in names or not any(isinstance(n, str) and WEIGHTS_NAME.fullmatch(n) for n in names):
        problems.append("The lock file must list config.json and at least one .safetensors file.")
    licence_file = lock.get("licence_file")
    if licence_file is None:
        if lock.get("licence_without_file") is not True:
            problems.append("A model without a licence file needs licence_without_file: true, which only the owner's word allows.")
    elif licence_file not in LICENCE_FILES or licence_file not in names:
        problems.append("The lock file's licence_file must be one of its files, LICENSE.")
    elif lock.get("licence_without_file") is not False:
        problems.append("licence_without_file must be false when the model has a licence file.")
    sizes = [e.get("size") for e in files if isinstance(e, dict)]
    if all(isinstance(s, int) for s in sizes) and lock.get("total_bytes") != sum(sizes):
        problems.append("The lock file's total_bytes must be the sum of its files' sizes.")
    return problems


def read_lock(path: str | Path) -> dict:
    try:
        lock = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise Stop(f"The lock file {str(path)!r} cannot be read: {error}.") from None
    problems = lock_problems(lock)
    if problems:
        raise Stop(" ".join(problems))
    return lock


# ----- what the downloaded files say -----
def _normal_text(text: str) -> str:
    """Spacing and quotation marks do not count: Microsoft writes *AS IS* where the standard text has "AS IS"."""
    return " ".join(text.replace('"', " ").replace("*", " ").split())


def licence_matches(text: str, licence: str, texts: Path = HERE / "licences") -> bool:
    """True when text is the standard licence, apart from spacing, quotation marks and the copyright line."""
    standard = (texts / LICENCES[licence]).read_text(encoding="utf-8")
    if licence == "apache-2.0":
        # The appendix's "Copyright [yyyy] [name of copyright owner]" is filled in by each maker; the
        # appendix may also be left out. Nothing else may differ.
        terms, appendix = standard.split("END OF TERMS AND CONDITIONS", 1)
        head = _normal_text(terms + "END OF TERMS AND CONDITIONS")
        given = _normal_text(text)
        if given in (head, _normal_text(standard)):  # without the appendix, or with it left unfilled
            return True
        before, after = (_normal_text(p) for p in appendix.split("Copyright [yyyy] [name of copyright owner]", 1))
        pattern = re.escape(head + " " + before) + rf" Copyright {YEARS} {HOLDER} " + re.escape(after)
        return re.fullmatch(pattern, given) is not None
    # MIT: the standard text, after a title and copyright lines. Another short line is allowed only when it is
    # part of a copyright holder's name ("Microsoft." above "Copyright (c) Microsoft Corporation.").
    start = text.find("Permission is hereby granted")
    if start < 0 or _normal_text(text[start:]) != _normal_text(standard):
        return False
    lines = [" ".join(line.split()) for line in text[:start].splitlines() if line.strip()]
    starts = [line for line in lines if re.match(r"(?:Copyright\b|\(c\)|\u00a9)", line)]
    copyrights = [line for line in starts if MIT_COPYRIGHT.fullmatch(line)]
    if len(copyrights) != len(starts):
        return False  # a copyright line longer or odder than the fixed form
    for line in lines:
        if line in ("MIT License", "The MIT License", "The MIT License (MIT)") or line in copyrights:
            continue
        holder = line.rstrip(".").strip()
        if not (0 < len(holder) <= 60 and any(holder in c for c in copyrights)):
            return False
    return bool(copyrights)


def licence_lines_to_read(text: str, licence: str, texts: Path = HERE / "licences") -> list[str]:
    """The licence file's lines that are not lines of the standard text: copyright lines, titles, and any line
    wrapped differently. make_lock.py prints them, for a person to read before the owner's "yes"."""
    standard = {_normal_text(line) for line in (texts / LICENCES[licence]).read_text(encoding="utf-8").splitlines()}
    return [line.strip() for line in text.splitlines() if line.strip() and _normal_text(line) not in standard]


def read_no_link(path: Path) -> bytes:
    """A plain file's bytes, never through a link."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise OSError(f"{path.name} is not a plain file")
        return f.read()


def _keys_anywhere(value: object) -> Iterator[str]:
    if isinstance(value, dict):
        for key, inner in value.items():
            yield key
            yield from _keys_anywhere(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _keys_anywhere(inner)


def content_problems(folder: Path, lock: dict, texts: Path = HERE / "licences") -> list[str]:
    """What the downloaded settings and licence say, against the lock."""
    problems = []
    for entry in lock["files"]:
        if not entry["name"].endswith(".json"):
            continue
        try:
            data = json.loads(read_no_link(folder / entry["name"]).decode("utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            problems.append(f"{entry['name']} is not readable JSON.")
            continue
        if "auto_map" in set(_keys_anywhere(data)):
            problems.append(f"{entry['name']} names program code or another repository (auto_map); it is refused.")
        if entry["name"] == "config.json" and (not isinstance(data, dict) or data.get("model_type") != lock["model_type"]):
            found = data.get("model_type") if isinstance(data, dict) else None
            problems.append(f"config.json says the model type is {found!r}, not {lock['model_type']!r} as the lock file says.")
    if lock["licence_file"] is not None:
        try:
            text = read_no_link(folder / lock["licence_file"]).decode("utf-8")
        except (OSError, UnicodeDecodeError):
            text = ""
        if not licence_matches(text, lock["licence"], texts):
            problems.append(f"{lock['licence_file']} is not the standard {lock['licence']} text.")
    return problems


# ----- downloading -----
class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # every redirect is judged by fetch_url, not followed by urllib


def opener(context: ssl.SSLContext | None = None) -> urllib.request.OpenerDirector:
    """No proxy from the environment, no redirects, certificates checked."""
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context or ssl.create_default_context()),
        _NoRedirects(),
    )


def open_url(url: str, revision: str, *, open_: Callable | None = None, redirect_hosts=REDIRECT_HOSTS,
             schemes=("https",), timeout: float = 60):
    """Open url, following at most MAX_REDIRECTS redirects to listed hosts. The first answer must carry
    X-Repo-Commit equal to revision. Returns the final response, ready to read."""
    open_ = open_ or opener().open
    seen_commit = False
    for _ in range(MAX_REDIRECTS + 1):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in schemes or (parts.hostname or "") not in redirect_hosts:
            raise Stop(f"Refused to connect to {parts.scheme}://{parts.hostname}: not one of Hugging Face's listed hosts.")
        try:
            response = open_(urllib.request.Request(url, headers={"User-Agent": "comptech-gw-fetch"}), timeout=timeout)
            status, headers = response.status, response.headers
        except urllib.error.HTTPError as error:
            response, status, headers = error, error.code, error.headers
        if not seen_commit:
            if headers.get("X-Repo-Commit") != revision:
                response.close()
                raise Stop(f"Hugging Face did not confirm revision {revision} for {parts.path} "
                           f"(it named {headers.get('X-Repo-Commit')!r}).")
            seen_commit = True
        if status in (301, 302, 303, 307, 308):
            location = headers.get("Location")
            response.close()
            if not location:
                raise Stop(f"A redirect for {parts.path} named no address.")
            url = urllib.parse.urljoin(url, location)
            continue
        if status != 200:
            response.close()
            raise Stop(f"Hugging Face answered {status} for {parts.path}.")
        return response
    raise Stop(f"Too many redirects for {urllib.parse.urlsplit(url).path}.")


def write_checked(response, path: Path, size: int, sha256: str) -> None:
    """Write a new file (never an existing one, never through a link), checking size and fingerprint."""
    digest = hashlib.sha256()
    written = 0
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "wb") as out:
        while chunk := response.read(CHUNK):
            written += len(chunk)
            if written > size:
                raise Stop(f"{path.name} is larger than the lock file's {size} bytes.")
            digest.update(chunk)
            out.write(chunk)
    if written != size:
        raise Stop(f"{path.name} is {written} bytes, not {size} as the lock file says.")
    if digest.hexdigest() != sha256:
        raise Stop(f"{path.name} does not have the fingerprint the lock file names.")


def resolve_url(source: str, repo: str, revision: str, name: str) -> str:
    return f"{source}/{repo}/resolve/{revision}/{urllib.parse.quote(name)}"


def fetch(lock: dict, dest: Path, *, source: str = SOURCE, open_kwargs: dict | None = None,
          texts: Path = HERE / "licences") -> Path:
    """Download into a new folder under dest, then move it to dest/model. Returns the final folder."""
    dest = Path(dest)
    final = dest / FINAL_FOLDER
    if os.path.lexists(final):
        raise Stop(f"{final} already exists. Check it with 'check', or remove it on purpose first.")
    free = shutil.disk_usage(dest).free
    if free < lock["total_bytes"]:
        raise Stop(f"{dest} has {free} bytes free; the download needs {lock['total_bytes']}.")
    staging = dest / f".incoming-{os.urandom(6).hex()}"
    os.mkdir(staging, 0o755)  # new and empty, or this fails
    try:
        for entry in lock["files"]:
            response = open_url(resolve_url(source, lock["repo"], lock["revision"], entry["name"]), lock["revision"],
                                **(open_kwargs or {}))
            with response:
                write_checked(response, staging / entry["name"], entry["size"], entry["sha256"])
        problems = content_problems(staging, lock, texts)
        if problems:
            raise Stop(" ".join(problems))
        os.rename(staging, final)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return final


# ----- checking a download -----
def check(lock: dict, dest: Path, texts: Path = HERE / "licences") -> list[str]:
    """dest/model against the lock: exactly its files, each the right size and fingerprint, and nothing else in
    dest. [] when all is well."""
    folder = Path(dest) / FINAL_FOLDER
    if folder.is_symlink() or not folder.is_dir():
        return [f"{folder} is not a folder of downloaded weights."]
    expected = {e["name"]: e for e in lock["files"]}
    problems = []
    others = sorted(p.name for p in Path(dest).iterdir() if p.name != FINAL_FOLDER)
    if others:
        problems.append(f"The weights volume holds more than the model folder: {', '.join(others)}. "
                        "Remove them on purpose (a folder named .incoming-... is left by a stopped download).")
    present = sorted(p.name for p in folder.iterdir())
    extra = [n for n in present if n not in expected]
    if extra:
        problems.append(f"Files the lock file does not name: {', '.join(extra)}.")
    for name, entry in expected.items():
        digest = hashlib.sha256()
        try:
            fd = os.open(folder / name, os.O_RDONLY | os.O_NOFOLLOW)  # a link is refused here, not followed
        except OSError:
            problems.append(f"{name} is missing, or is not a plain file.")
            continue
        with os.fdopen(fd, "rb") as f:
            status = os.fstat(f.fileno())
            if not stat.S_ISREG(status.st_mode):
                problems.append(f"{name} is missing, or is not a plain file.")
                continue
            while chunk := f.read(CHUNK):
                digest.update(chunk)
        if status.st_size != entry["size"] or digest.hexdigest() != entry["sha256"]:
            problems.append(f"{name} differs from the lock file (size or fingerprint).")
    return problems or content_problems(folder, lock, texts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download, or check, the weights a lock file names.")
    parser.add_argument("action", choices=("fetch", "check"))
    parser.add_argument("--lock", required=True)
    parser.add_argument("--dest", required=True)
    args = parser.parse_args(argv)
    try:
        lock = read_lock(args.lock)
        if args.action == "fetch":
            print(f"Downloaded {lock['repo']} at {lock['revision']} into {fetch(lock, Path(args.dest))}.")
            return 0
        problems = check(lock, Path(args.dest))
    except Stop as stop:
        print(f"Stopped: {stop}", file=sys.stderr)
        return 1
    if problems:
        print("The weights do not match the lock file:\n" + "\n".join(f"- {p}" for p in problems), file=sys.stderr)
        return 1
    print(f"The weights match the lock file ({lock['repo']} at {lock['revision']}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
