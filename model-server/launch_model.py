"""The model server's entry point (step 6): check, then start vLLM. Python's standard library only.

The stack file runs this in vLLM's own image, in place of vLLM's entry point ("vllm serve"):

    python3 -I /comptech/launch_model.py --lock /comptech/weights.lock --weights /weights -- <vLLM's settings>

Every time the container starts, whoever starts it (docker compose, Docker's restart after a crash, a reboot):
1. The key between the gateway and the model server (VLLM_API_KEY) must be at least 32 characters.
2. The weights volume must hold exactly the lock file's files, each the right size and fingerprint, and nothing
   else (fetch_weights.py's check). No network is used.
Only then does this program replace itself with "vllm serve" and vLLM's settings, so nothing can change
between the check and the start except through the read-only volume. If a check fails, it says why and stops;
vLLM never starts and the GPU is not touched.
"""

import argparse
import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))  # -I leaves this folder off Python's search path; fetch_weights.py is next to us
import fetch_weights as fw  # noqa: E402

KEY_ENV = "VLLM_API_KEY"
MIN_KEY_LENGTH = 32


def problems_before_start(lock_path: str, weights: str, environ: Mapping[str, str]) -> list[str]:
    """Every reason vLLM must not start; [] when it may."""
    problems = []
    if len(environ.get(KEY_ENV, "")) < MIN_KEY_LENGTH:
        problems.append(f"The model server needs {KEY_ENV} of at least {MIN_KEY_LENGTH} characters "
                        "(COMPTECH_GW_MODEL_API_KEY in the .env file).")
    try:
        lock = fw.read_lock(lock_path)
    except fw.Stop as stop:
        return problems + [str(stop)]
    try:
        problems += fw.check(lock, Path(weights))
    except OSError as error:
        problems.append(f"The weights in {weights} cannot be read: {error}.")
    return problems


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None,
         exec_: Callable[[str, list[str]], object] = os.execvp) -> int:
    parser = argparse.ArgumentParser(description="Check the key and the weights, then start vLLM.")
    parser.add_argument("--lock", required=True)
    parser.add_argument("--weights", required=True)
    parser.add_argument("vllm_args", nargs=argparse.REMAINDER, help="after --: vLLM's own settings")
    args = parser.parse_args(argv)
    vllm_args = args.vllm_args[1:] if args.vllm_args[:1] == ["--"] else args.vllm_args
    problems = problems_before_start(args.lock, args.weights, os.environ if environ is None else environ)
    if problems:
        print("The model server will not start:\n" + "\n".join(f"- {p}" for p in problems), file=sys.stderr, flush=True)
        return 1
    print("The key and the weights passed their checks; starting vLLM.", file=sys.stderr, flush=True)
    exec_("vllm", ["vllm", "serve", *vllm_args])
    return 0  # only reached when exec_ is a stand-in


if __name__ == "__main__":
    raise SystemExit(main())
