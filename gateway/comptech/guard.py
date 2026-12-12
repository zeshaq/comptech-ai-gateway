"""The start-up guard of the Comptech gateway.

It runs before LiteLLM is imported, because LiteLLM decides whether paid
("premium") features are on while its module loads
(litellm/proxy/proxy_server.py, the LicenseCheck call near the top). It
refuses to start, with a plain sentence, when:

- a LiteLLM licence is offered in any way (the environment, even empty, or
  the settings file);
- any of the three names enterprise code loads under can be found;
- there is no strong master key (without one LiteLLM answers anyone);
- the offline settings are not all on;
- the settings could come from somewhere other than the one settings file.

Each check is a small function that returns a list of problems, so the
tests can call them one by one. Only ``enforce()`` reads the real process.
See docs/comptech/feature-licences.md for the reasons and line numbers.
"""

import importlib.util
import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Final

import yaml

MASTER_KEY_ENV: Final = "LITELLM_MASTER_KEY"
MIN_MASTER_KEY_LENGTH: Final = 32

# Settings that must be on, from BRANDING.md's offline patch set, plus the
# switch that makes lazy routes register at start-up so they are trimmed.
REQUIRED_TRUE_ENV: Final[tuple[str, ...]] = (
    "LITELLM_OFFLINE_MODE",
    "LITELLM_LOCAL_MODEL_COST_MAP",
    "LITELLM_LOCAL_BLOG_POSTS",
    "LITELLM_DISABLE_LATEST_RELEASE_CHECK",
    "LITELLM_TELEMETRY_DISABLED",
    "LITELLM_DONT_SHOW_FEEDBACK_BOX",
    "LITELLM_DISABLE_LAZY_ROUTES",
)

# Environment names that must not be present at all, with the reason.
FORBIDDEN_ENV: Final[Mapping[str, str]] = {
    "LITELLM_LICENSE": "a LiteLLM licence turns on paid features and calls license.litellm.ai, even when empty",
    "WORKER_CONFIG": "settings must come only from the file named by CONFIG_FILE_PATH",
    "LITELLM_CONFIG_BUCKET_NAME": "settings must not be fetched from a cloud bucket",
    "SERVER_ROOT_PATH": "a path prefix would change the paths the allow-list matches",
}

ENTERPRISE_MODULES: Final[tuple[str, ...]] = ("litellm_enterprise", "enterprise")

_TRUE: Final = frozenset({"1", "true", "yes", "on"})


def check_environment(environ: Mapping[str, str]) -> list[str]:
    problems: list[str] = []
    for name, reason in FORBIDDEN_ENV.items():
        if name in environ:
            problems.append(f"{name} is set. Remove it: {reason}.")
    for name in REQUIRED_TRUE_ENV:
        if environ.get(name, "").strip().lower() not in _TRUE:
            problems.append(f"{name} must be true. It is one of the offline settings.")
    key = environ.get(MASTER_KEY_ENV, "")
    if len(key) < MIN_MASTER_KEY_LENGTH or key.startswith("os.environ/"):
        problems.append(
            f"{MASTER_KEY_ENV} must be set to a random secret of at least {MIN_MASTER_KEY_LENGTH} characters. "
            "Without one, LiteLLM answers anyone."
        )
    if not environ.get("CONFIG_FILE_PATH"):
        problems.append("CONFIG_FILE_PATH must name the settings file.")
    return problems


def check_settings(settings: object) -> list[str]:
    """Check the parsed settings file (config.yaml)."""
    if not isinstance(settings, Mapping):
        return ["The settings file must be a YAML mapping."]
    problems: list[str] = []
    if "include" in settings:
        problems.append("The settings file must not include other files. Keep all settings in one file.")
    if "environment_variables" in settings:
        problems.append(
            "The settings file must not have an environment_variables section. "
            "Set the environment on the container instead, so the guard can check it."
        )
    general = settings.get("general_settings") or {}
    if not isinstance(general, Mapping):
        problems.append("general_settings must be a mapping.")
        general = {}
    if "litellm_license" in general:
        problems.append("general_settings.litellm_license is set. Remove it: it turns on paid features.")
    if general.get("allow_requests_on_db_unavailable") not in (None, False, "false", "False"):
        problems.append(
            "general_settings.allow_requests_on_db_unavailable must be off. "
            "It lets calls through without checking who sent them."
        )
    master_key = general.get("master_key")
    if master_key is not None and master_key != f"os.environ/{MASTER_KEY_ENV}":
        problems.append(
            f"general_settings.master_key must be absent or exactly os.environ/{MASTER_KEY_ENV}. "
            "Never put the key itself in the file."
        )
    litellm_settings = settings.get("litellm_settings") or {}
    if isinstance(litellm_settings, Mapping) and litellm_settings.get("telemetry") is not False:
        problems.append("litellm_settings.telemetry must be false.")
    return problems


def check_enterprise_absent(
    find_spec: Callable[[str], object | None] | None = None,
    litellm_dir: Path | None = None,
) -> list[str]:
    if find_spec is None:
        find_spec = importlib.util.find_spec
    problems: list[str] = []
    for name in ENTERPRISE_MODULES:
        if find_spec(name) is not None:
            problems.append(f"The Python module '{name}' can be found. Enterprise code must not be in this image.")
    if litellm_dir is not None and os.path.lexists(litellm_dir / "proxy" / "enterprise"):
        problems.append("litellm/proxy/enterprise exists. Enterprise code must not be in this image.")
    return problems


def _litellm_dir() -> Path | None:
    """Find the litellm package folder without importing it."""
    spec = importlib.util.find_spec("litellm")
    if spec is None or not spec.submodule_search_locations:
        return None
    return Path(next(iter(spec.submodule_search_locations)))


def load_settings(path: str) -> tuple[object, list[str]]:
    try:
        with open(path, encoding="utf-8") as f:
            return yaml.safe_load(f), []
    except OSError as e:
        return None, [f"The settings file {path} cannot be read: {e.strerror}."]
    except yaml.YAMLError:
        return None, [f"The settings file {path} is not valid YAML."]


def collect_problems(environ: Mapping[str, str]) -> list[str]:
    problems = check_environment(environ)
    problems += check_enterprise_absent(litellm_dir=_litellm_dir())
    path = environ.get("CONFIG_FILE_PATH")
    if path:
        settings, read_problems = load_settings(path)
        problems += read_problems or check_settings(settings)
    return problems


def enforce(environ: Mapping[str, str] | None = None) -> None:
    """Stop the process with a plain message if any check fails."""
    problems = collect_problems(os.environ if environ is None else environ)
    if problems:
        lines = "\n".join(f"- {p}" for p in problems)
        print(f"Comptech AI Gateway will not start:\n{lines}", file=sys.stderr, flush=True)
        raise SystemExit(2)
