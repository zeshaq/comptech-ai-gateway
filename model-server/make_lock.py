"""Write the lock file for one model at one revision, from Hugging Face's own record (step 6).

Python's standard library only. Run once, after the owner chose the model:

    python make_lock.py --repo Qwen/Qwen3.5-4B --revision <40 characters> --licence apache-2.0 --out weights.lock

What it does:
- Reads Hugging Face's record of the model at that revision. Its revision must be the one asked for, it must
  need no sign-up, and its page's licence tag must be the licence given.
- Lists the files on fetch_weights.py's allow-list, and says which files it left out and why.
- Large files: Hugging Face's record gives their SHA-256 fingerprint, which goes into the lock.
- Small files (the settings, tokenizer, chat template, licence): Hugging Face gives only git's own code for
  them (SHA-1 of "blob <size>\\0" and the content). Each is downloaded, checked against that code, and its
  SHA-256 is written into the lock. Their content is then checked as fetch_weights.py checks a download:
  no auto_map, the model type, and the standard licence text.
- Prints every line of the licence file that is not a line of the standard text, and names the chat template
  files, for a person to read before the owner's "yes".
- Prints the lock file's own SHA-256 fingerprint: the owner's "yes" names it.

--licence-without-file is only for a model whose licence is stated on its page and not in a file; the owner's
"yes" must say so (plan-step-6.md, decision 1).
"""

import argparse
import hashlib
import json
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_weights as fw  # noqa: E402  (this folder; standard library only)

LEFT_OUT_QUIETLY = (".md", ".gitattributes", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".pdf")
# Every file except the weights is read into memory to be checked before the lock is written; none may be
# larger than this (Qwen's tokenizer.json, the largest so far, is 12.8 MB).
MAX_READ_BYTES = 64 * 1024 * 1024


def git_blob_sha1(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def get_json(url: str, *, open_=None, schemes=("https",), hosts=frozenset({"huggingface.co"})) -> object:
    """A JSON answer from Hugging Face's API, with no redirects, proxy or token."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in schemes or (parts.hostname or "") not in hosts:
        raise fw.Stop(f"Refused to connect to {parts.scheme}://{parts.hostname}.")
    try:
        with (open_ or fw.opener().open)(urllib.request.Request(url, headers={"User-Agent": "comptech-gw-fetch"}), timeout=60) as r:
            if r.headers.get("Link") and 'rel="next"' in r.headers.get("Link"):
                raise fw.Stop("Hugging Face's file list came in pages; this program reads one page only.")
            return json.loads(r.read())
    except urllib.error.HTTPError as error:
        raise fw.Stop(f"Hugging Face answered {error.code} for {parts.path}.") from None
    except ValueError:
        raise fw.Stop(f"Hugging Face's answer for {parts.path} is not JSON.") from None


def make_lock(repo: str, revision: str, licence: str, *, licence_without_file: bool = False,
              source: str = fw.SOURCE, open_kwargs: dict | None = None, report=print) -> dict:
    open_kwargs = open_kwargs or {}
    api = {k: v for k, v in open_kwargs.items() if k in ("open_", "schemes")}
    if "redirect_hosts" in open_kwargs:
        api["hosts"] = open_kwargs["redirect_hosts"]
    if not fw.REVISION.fullmatch(revision):
        raise fw.Stop("The revision must be the 40-character code of one exact version, not a branch name.")
    if not fw.REPO.fullmatch(repo) or ".." in repo:
        raise fw.Stop(f"The repo {repo!r} must be <owner>/<name>.")
    if licence not in fw.LICENCES:
        raise fw.Stop("The licence must be apache-2.0 or mit (CLAUDE.md, rule 4).")
    info = get_json(f"{source}/api/models/{repo}/revision/{revision}", **api)
    if not isinstance(info, dict) or info.get("sha") != revision:
        raise fw.Stop(f"Hugging Face's record is not of revision {revision}.")
    if info.get("gated") not in (False, None) or info.get("private"):
        raise fw.Stop("The model needs a sign-up or is private; only models anyone can download are used.")
    page_licence = (info.get("cardData") or {}).get("license") if isinstance(info.get("cardData"), dict) else None
    if page_licence != licence:
        raise fw.Stop(f"The model page's licence tag is {page_licence!r}, not {licence!r}.")
    tree = get_json(f"{source}/api/models/{repo}/tree/{revision}?recursive=true", **api)
    if not isinstance(tree, list):
        raise fw.Stop("Hugging Face's file list is not a list.")
    files, left_out = [], []
    for item in tree:
        if not isinstance(item, dict) or item.get("type") != "file":
            continue
        name = item.get("path")
        if fw.name_problem(name):
            if not (isinstance(name, str) and name.endswith(LEFT_OUT_QUIETLY)):
                left_out.append(name)
            continue
        files.append(item)
    with tempfile.TemporaryDirectory(prefix="comptech-gw-lock-") as tmp:
        folder = Path(tmp)
        entries = []
        for item in sorted(files, key=lambda i: i["path"]):
            lfs = item.get("lfs")
            if isinstance(lfs, dict):
                sha256, size = lfs.get("oid"), lfs.get("size", item.get("size"))
                if not (isinstance(sha256, str) and fw.SHA256.fullmatch(sha256) and isinstance(size, int)):
                    raise fw.Stop(f"Hugging Face's record of {item['path']} has no usable fingerprint.")
                if not item["path"].endswith(".safetensors") and size > MAX_READ_BYTES:
                    raise fw.Stop(f"{item['path']} is larger than {MAX_READ_BYTES // (1024 * 1024)} MB; only weights "
                                  "(.safetensors) may be that large.")
                if not item["path"].endswith(".safetensors"):
                    # A large settings or tokenizer file (Qwen's tokenizer.json is 12.8 MB) is still read
                    # here, so that what it says is checked before the lock is written. Only the weights
                    # themselves are taken on the record's word.
                    url = fw.resolve_url(source, repo, revision, item["path"])
                    with fw.open_url(url, revision, **open_kwargs) as response:
                        data = response.read(size + 1)
                    if len(data) != size or hashlib.sha256(data).hexdigest() != sha256:
                        raise fw.Stop(f"{item['path']} does not match its fingerprint in Hugging Face's record.")
                    (folder / item["path"]).write_bytes(data)
            else:
                url = fw.resolve_url(source, repo, revision, item["path"])
                with fw.open_url(url, revision, **open_kwargs) as response:
                    data = response.read(int(item.get("size", 0)) + 1)
                if git_blob_sha1(data) != item.get("oid") or len(data) != item.get("size"):
                    raise fw.Stop(f"{item['path']} does not match git's code for it in Hugging Face's record.")
                (folder / item["path"]).write_bytes(data)
                sha256, size = hashlib.sha256(data).hexdigest(), len(data)
            entries.append({"name": item["path"], "size": size, "sha256": sha256})
        names = [e["name"] for e in entries]
        licence_file = next((n for n in fw.LICENCE_FILES if n in names), None)
        if licence_file is None and not licence_without_file:
            raise fw.Stop("The model has no licence file. Use --licence-without-file only with the owner's word.")
        if licence_file is not None and licence_without_file:
            raise fw.Stop("The model has a licence file; --licence-without-file does not apply.")
        try:
            model_type = json.loads((folder / "config.json").read_text(encoding="utf-8")).get("model_type")
        except (OSError, ValueError, AttributeError):
            raise fw.Stop("config.json is missing or not readable.") from None
        lock = {
            "format": 1, "source": fw.SOURCE, "repo": repo, "revision": revision, "model_type": model_type,
            "licence": licence, "licence_file": licence_file, "licence_without_file": licence_without_file,
            "files": entries, "total_bytes": sum(e["size"] for e in entries),
        }
        problems = fw.lock_problems(lock) or fw.content_problems(folder, lock)
        if problems:
            raise fw.Stop(" ".join(problems))
        if licence_file is not None:
            text = (folder / licence_file).read_text(encoding="utf-8")
            extra = fw.licence_lines_to_read(text, licence)
            report(f"Read these lines of {licence_file} yourself; they are not lines of the standard {licence} text:"
                   + "".join(f"\n    {line}" for line in extra) if extra else
                   f"{licence_file} has no line outside the standard {licence} text.")
        templates = [n for n in ("chat_template.jinja", "tokenizer_config.json") if n in names]
        report("Read the chat template yourself before the owner's yes: " + " and ".join(templates)
               + " (tokenizer_config.json may hold one under chat_template).")
    if left_out:
        report("Left out (not on the allow-list): " + ", ".join(sorted(map(str, left_out))))
    return lock


def lock_text(lock: dict) -> str:
    return json.dumps(lock, indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the lock file for one model at one revision.")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--licence", required=True, choices=sorted(fw.LICENCES))
    parser.add_argument("--licence-without-file", action="store_true")
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    try:
        lock = make_lock(args.repo, args.revision, args.licence, licence_without_file=args.licence_without_file)
    except fw.Stop as stop:
        print(f"Stopped: {stop}", file=sys.stderr)
        return 1
    text = lock_text(lock)
    Path(args.out).write_text(text, encoding="utf-8")
    print(f"Wrote {args.out}: {len(lock['files'])} files, {lock['total_bytes']} bytes.")
    print(f"Its SHA-256 fingerprint, for the owner's word: {hashlib.sha256(text.encode()).hexdigest()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
