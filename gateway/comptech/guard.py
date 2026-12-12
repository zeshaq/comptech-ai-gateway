"""The start-up guard of the Comptech gateway.

It runs before LiteLLM is imported, because LiteLLM decides whether paid
("premium") features are on while its module loads
(litellm/proxy/proxy_server.py, the LicenseCheck call near the top). main.py
runs it again after the import and at the end of start-up. It refuses to
start, with a plain sentence, when:

- a LiteLLM licence is offered in any way (any environment name containing
  LITELLM_LICENSE, even empty; the settings file; a .env file LiteLLM would read);
- any of the three names enterprise code loads under can be found;
- there is no strong master key (without one LiteLLM answers anyone);
- the offline settings are not all exactly "true" (LiteLLM ignores "1" or "yes");
- the settings could come from anywhere but the one checked settings file;
- the settings turn on anything that lets a caller pick a provider, an
  address or credentials, or let a call through unchecked;
- a model has no address, so LiteLLM would fall back to a hosted service.

Each check is a small function that returns a list of problems, so the tests
can call them one by one. Only ``enforce()`` reads the real process. See
docs/comptech/feature-licences.md for the reasons and line numbers.
"""

import importlib.util
import os
import sys
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Final

import yaml

MASTER_KEY_ENV: Final = "LITELLM_MASTER_KEY"
MIN_MASTER_KEY_LENGTH: Final = 32

# Settings that must be exactly "true": BRANDING.md's offline patch set, plus the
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

# Any value but DEV stops LiteLLM reading a .env file (litellm/_process_defaults.py).
REQUIRED_EXACT_ENV: Final[Mapping[str, str]] = {"LITELLM_MODE": "PRODUCTION"}

# Environment names that must not be present at all, with the reason.
FORBIDDEN_ENV: Final[Mapping[str, str]] = {
    "WORKER_CONFIG": "settings must come only from the file named by CONFIG_FILE_PATH",
    "LITELLM_CONFIG_BUCKET_NAME": "settings must not be fetched from a cloud bucket",
    "SERVER_ROOT_PATH": "a path prefix would change the paths the allow-list matches",
    "SERVER_ROOT_PATHS": "a path prefix would change the paths the allow-list matches",
    "LITELLM_WORKER_STARTUP_HOOKS": "it runs code the guard cannot check",
    "LITELLM_DEV_ENV_HOT_RELOAD": "it lets a .env file override the checked environment",
}
LICENCE_MARKER: Final = "LITELLM_LICENSE"

# Settings keys refused at any depth of the settings file.
FORBIDDEN_SETTINGS: Final[Mapping[str, str]] = {
    "include": "keep all settings in one file, so the guard sees them all",
    "environment_variables": "set the environment on the container instead, so the guard can check it",
    "litellm_license": "it turns on paid features",
    "allow_client_side_credentials": "it lets a caller send its own provider credentials and addresses",
    "configurable_clientside_auth_params": "it lets a caller send its own provider credentials and addresses",
    "pass_through_all_models": "it sends unknown model names straight to their provider",
    "allow_requests_on_db_unavailable": "it lets calls through without checking who sent them",
}

ENTERPRISE_MODULES: Final[tuple[str, ...]] = ("litellm_enterprise", "enterprise")
SETTINGS_ENDINGS: Final = (".yaml", ".yml")


def check_environment(environ: Mapping[str, str]) -> list[str]:
    problems: list[str] = []
    for name in sorted(environ):
        if LICENCE_MARKER in name.upper():
            problems.append(
                f"{name} is set. Remove it: a LiteLLM licence turns on paid features and calls "
                "license.litellm.ai, even when empty."
            )
    for name, reason in FORBIDDEN_ENV.items():
        if name in environ:
            problems.append(f"{name} is set. Remove it: {reason}.")
    for name in REQUIRED_TRUE_ENV:
        if environ.get(name) != "true":
            problems.append(f'{name} must be exactly "true". It is one of the offline settings.')
    for name, value in REQUIRED_EXACT_ENV.items():
        if environ.get(name) != value:
            problems.append(f'{name} must be exactly "{value}", so LiteLLM never reads a .env file.')
    key = environ.get(MASTER_KEY_ENV, "")
    if len(key) < MIN_MASTER_KEY_LENGTH or key.startswith("os.environ/"):
        problems.append(
            f"{MASTER_KEY_ENV} must be set to a random secret of at least {MIN_MASTER_KEY_LENGTH} characters. "
            "Without one, LiteLLM answers anyone."
        )
    path = environ.get("CONFIG_FILE_PATH", "")
    if not path:
        problems.append("CONFIG_FILE_PATH must name the settings file.")
    elif not path.lower().endswith(SETTINGS_ENDINGS):
        problems.append("CONFIG_FILE_PATH must end in .yaml or .yml. LiteLLM silently ignores any other file.")
    return problems


def _walk_keys(node: object) -> Iterator[tuple[str, object]]:
    if isinstance(node, Mapping):
        for key, value in node.items():
            yield str(key), value
            yield from _walk_keys(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk_keys(item)


def _resolves(value: object, environ: Mapping[str, str]) -> bool:
    """True when a settings value names a non-empty address, directly or through os.environ/NAME."""
    if not isinstance(value, str) or not value.strip():
        return False
    if value.startswith("os.environ/"):
        return bool(environ.get(value.removeprefix("os.environ/"), "").strip())
    return value.startswith(("http://", "https://"))


def check_settings(settings: object, environ: Mapping[str, str]) -> list[str]:
    """Check the parsed settings file (config.yaml) against the environment it will run with."""
    if not isinstance(settings, Mapping):
        return ["The settings file must be a YAML mapping."]
    problems: list[str] = []
    seen: set[str] = set()
    for key, value in _walk_keys(settings):
        if key in FORBIDDEN_SETTINGS and key not in seen and value not in (None, False, "false", "False"):
            seen.add(key)
            problems.append(f"The settings file sets {key}. Remove it: {FORBIDDEN_SETTINGS[key]}.")
    general = settings.get("general_settings") or {}
    if not isinstance(general, Mapping):
        problems.append("general_settings must be a mapping.")
        general = {}
    master_key = general.get("master_key")
    if master_key is not None and master_key != f"os.environ/{MASTER_KEY_ENV}":
        problems.append(
            f"general_settings.master_key must be absent or exactly os.environ/{MASTER_KEY_ENV}. "
            "Never put the key itself in the file."
        )
    litellm_settings = settings.get("litellm_settings") or {}
    if not isinstance(litellm_settings, Mapping) or litellm_settings.get("telemetry") is not False:
        problems.append("litellm_settings.telemetry must be false.")
    models = settings.get("model_list") or []
    if not isinstance(models, list):
        problems.append("model_list must be a list.")
        models = []
    for entry in models:
        name = entry.get("model_name", "?") if isinstance(entry, Mapping) else "?"
        params = entry.get("litellm_params") if isinstance(entry, Mapping) else None
        if not isinstance(params, Mapping) or not _resolves(params.get("api_base"), environ):
            problems.append(
                f"The model {name!r} has no address (litellm_params.api_base, or the environment "
                "setting it names, is empty). LiteLLM would send its calls to a hosted service."
            )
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


def check_no_dotenv(litellm_dir: Path | None, cwd: Path) -> list[str]:
    """LiteLLM's .env search starts in its own folder and walks up; also look in the working folder."""
    places = {cwd, *cwd.parents}
    if litellm_dir is not None:
        places |= {litellm_dir, *litellm_dir.parents}
    return [
        f"{place / '.env'} exists. Remove it: LiteLLM may read settings from it that the guard never sees."
        for place in sorted(places)
        if (place / ".env").exists()
    ]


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
    litellm_dir = _litellm_dir()
    problems += check_enterprise_absent(litellm_dir=litellm_dir)
    problems += check_no_dotenv(litellm_dir, Path.cwd())
    path = environ.get("CONFIG_FILE_PATH")
    if path:
        settings, read_problems = load_settings(path)
        problems += read_problems or check_settings(settings, environ)
    return problems


def stop(problems: list[str]) -> None:
    lines = "\n".join(f"- {p}" for p in problems)
    print(f"Comptech AI Gateway will not start:\n{lines}", file=sys.stderr, flush=True)
    raise SystemExit(2)


def enforce(environ: Mapping[str, str] | None = None) -> None:
    """Stop the process with a plain message if any check fails."""
    problems = collect_problems(os.environ if environ is None else environ)
    if problems:
        stop(problems)
