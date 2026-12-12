"""Make gateway/comptech/requirements.txt from uv.lock. Run from the repository root:

    python gateway/comptech/make_requirements.py [path-to-uv] > gateway/comptech/requirements.txt

What goes in:
- every package of LiteLLM's ``proxy`` extra, as pinned in uv.lock;
- plus ``prisma`` (the database library, Apache 2.0) and the packages it needs.
  LiteLLM imports it in many places, even with no database; without it, a
  refused sign-in becomes a 500 error instead of a 401.

What stays out: ``litellm-enterprise`` (BerriAI's commercial licence), the
workspace members, LiteLLM itself (the image uses its source), the Postgres
drivers ``psycopg`` and ``psycopg-binary`` (LGPL-3.0; no database is used yet),
the profiler ``pyroscope-io`` (it sends data to an outside server when switched
on), ``uvloop`` and ``granian`` (not used: uvicorn runs on Python's own event
loop so the connection check sees every connection), and the rest of the
``extra_proxy`` extra.

``soundfile`` stays, though its wheel bundles libsndfile (LGPL-2.1): LiteLLM
imports it at start-up (litellm/proxy/pass_through_endpoints/
llm_provider_handlers/transcribe_passthrough_logging_handler.py). It is
recorded in docs/comptech/feature-licences.md for the lawyer.

Both exports come from the same lock file, so a package that appears in both
has the same version and hashes.
"""

import re
import subprocess
import sys
import tomllib
from pathlib import Path

EXTRA_PACKAGES = ("prisma",)
COMMON = [
    "export", "--frozen", "--no-default-groups", "--no-emit-project", "--no-emit-workspace",
    "--no-emit-package", "litellm-enterprise", "--no-header",
    # Postgres drivers (LGPL-3.0), only needed with a database, which step 1 does not use.
    "--no-emit-package", "psycopg", "--no-emit-package", "psycopg-binary",
    # A profiler that sends data to an outside server when switched on (LITELLM_ENABLE_PYROSCOPE).
    "--no-emit-package", "pyroscope-io",
    # Faster event loop and server. uvloop opens connections out of sight of the connection check
    # (egress.py), and granian is not used: the image runs uvicorn on Python's own loop.
    "--no-emit-package", "uvloop", "--no-emit-package", "granian",
]


def export(uv: str, *extras: str) -> str:
    args = [uv, *COMMON]
    for extra in extras:
        args += ["--extra", extra]
    return subprocess.run(args, capture_output=True, text=True, check=True).stdout


def blocks(text: str) -> dict[str, str]:
    """Split an export into one block per package, keyed by name (a name may have several marker lines)."""
    out: dict[str, str] = {}
    for block in re.split(r"\n(?=[a-z0-9])", text.strip()):
        name = re.match(r"[a-z0-9][a-z0-9._-]*", block).group(0)
        out[name] = (out[name] + "\n" + block) if name in out else block
    return out


def closure(lock: dict, roots: tuple[str, ...]) -> set[str]:
    deps = {p["name"]: [d["name"] for d in p.get("dependencies", [])] for p in lock["package"]}
    seen: set[str] = set()
    todo = list(roots)
    while todo:
        name = todo.pop()
        if name not in seen:
            seen.add(name)
            todo += deps.get(name, [])
    return seen


def main(uv: str = "uv") -> str:
    proxy = blocks(export(uv, "proxy"))
    wider = blocks(export(uv, "proxy", "extra_proxy"))
    lock = tomllib.loads(Path("uv.lock").read_text())
    wanted = set(proxy) | (closure(lock, EXTRA_PACKAGES) & set(wider))
    assert "litellm-enterprise" not in wanted
    return "\n".join(wider[name] for name in sorted(wanted)) + "\n"


if __name__ == "__main__":
    sys.stdout.write(main(*sys.argv[1:2]))
