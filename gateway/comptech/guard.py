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
- the settings file holds anything not on its allow-list (sections, keys,
  providers): a block-list kept missing settings that open a route out, such
  as logging callbacks to outside services;
- a model's address is empty (LiteLLM would fall back to a hosted service) or
  is not on the local network (a single-label name, a private address, or a
  local suffix such as .svc or .internal);
- proxy settings would send calls through another machine.

Each check is a small function that returns a list of problems, so the tests
can call them one by one. Only ``enforce()`` reads the real process. See
docs/comptech/feature-licences.md for the reasons and line numbers.
"""

import importlib.util
import ipaddress
import os
import sys
import urllib.parse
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
    "AIOHTTP_TRUST_ENV": "it makes model calls follow proxy settings to another machine",
    "DISABLE_AIOHTTP_TRANSPORT": "it switches to an HTTP client that follows proxy settings",
    "DATABASE_URL": "step 1 runs without a database; step 3 decides how one is added",
}
LICENCE_MARKER: Final = "LITELLM_LICENSE"
# Proxy settings, in any letter case: they would send calls through another machine.
PROXY_ENV: Final = frozenset({"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "WS_PROXY", "WSS_PROXY"})

# The settings file's allow-list. Anything else is refused. Widen it on purpose, with a test.
ALLOWED_SECTIONS: Final = frozenset({"model_list", "general_settings", "litellm_settings"})
ALLOWED_GENERAL_SETTINGS: Final = frozenset({"master_key", "enable_jwt_auth"})
ALLOWED_LITELLM_SETTINGS: Final = frozenset({"telemetry"})
ALLOWED_MODEL_KEYS: Final = frozenset({"model_name", "litellm_params"})
ALLOWED_MODEL_PARAMS: Final = frozenset({"model", "api_base", "api_key", "timeout", "stream_timeout", "max_retries"})
# Model servers on our own machines. Hosted providers are a recorded decision (rule 2), not a setting here.
LOCAL_PROVIDERS: Final[tuple[str, ...]] = ("hosted_vllm/",)
LOCAL_SUFFIXES: Final[tuple[str, ...]] = (".local", ".internal", ".svc", ".cluster.local", ".lan", ".home.arpa")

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
    for name in sorted(environ):
        if name.upper() in PROXY_ENV:
            problems.append(f"{name} is set. Remove it: it would send calls through another machine.")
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


def local_address_problem(url: str) -> str | None:
    """None when the address is on the local network; otherwise the reason it is not."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return "it is not an http or https address"
    host = parts.hostname.rstrip(".").lower()
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if "." not in host or host.endswith(LOCAL_SUFFIXES):
            return None
        return "its host name is not a local one (one word, or ending in " + ", ".join(LOCAL_SUFFIXES) + ")"
    if ip.is_link_local:
        return "it is a link-local address, where cloud machines keep their credentials"
    if ip.is_private or ip.is_loopback:
        return None
    return "it is a public address"


def _resolve(value: object, environ: Mapping[str, str]) -> str:
    """The text a settings value stands for: itself, or the environment setting os.environ/NAME names."""
    if not isinstance(value, str):
        return ""
    if value.startswith("os.environ/"):
        return environ.get(value.removeprefix("os.environ/"), "").strip()
    return value.strip()


def _unexpected(keys: object, allowed: frozenset[str]) -> list[str]:
    return sorted(str(k) for k in keys if k not in allowed) if isinstance(keys, Mapping) else []


def model_names(settings: object) -> frozenset[str]:
    """The model names the settings file defines: the only names callers may ask for."""
    models = settings.get("model_list") if isinstance(settings, Mapping) else None
    if not isinstance(models, list):
        return frozenset()
    return frozenset(m["model_name"] for m in models if isinstance(m, Mapping) and isinstance(m.get("model_name"), str))


def check_model(entry: object, environ: Mapping[str, str]) -> list[str]:
    if not isinstance(entry, Mapping):
        return ["Each entry in model_list must be a mapping."]
    name = entry.get("model_name")
    label = repr(name)
    problems = [f"The model {label} has settings this gateway does not accept: {', '.join(_unexpected(entry, ALLOWED_MODEL_KEYS))}."] if _unexpected(entry, ALLOWED_MODEL_KEYS) else []
    if not isinstance(name, str) or not name or "," in name or "/" in name:
        problems.append(f"The model name {label} must be plain text without commas or slashes.")
    params = entry.get("litellm_params")
    if not isinstance(params, Mapping):
        return problems + [f"The model {label} needs litellm_params."]
    extra = _unexpected(params, ALLOWED_MODEL_PARAMS)
    if extra:
        problems.append(f"The model {label} has litellm_params this gateway does not accept: {', '.join(extra)}.")
    model = params.get("model")
    if not isinstance(model, str) or not model.startswith(LOCAL_PROVIDERS):
        problems.append(
            f"The model {label} must use a model server on our own machines ({', '.join(LOCAL_PROVIDERS)}). "
            "Turning on a hosted model is a recorded decision, not a setting."
        )
    address = _resolve(params.get("api_base"), environ)
    if not address:
        problems.append(
            f"The model {label} has no address (litellm_params.api_base, or the environment setting it names, "
            "is empty). LiteLLM would send its calls to a hosted service."
        )
    else:
        reason = local_address_problem(address)
        if reason:
            problems.append(f"The model {label} has an address that is not on the local network: {reason}.")
    api_key = params.get("api_key")
    if api_key is not None and not (isinstance(api_key, str) and api_key.startswith("os.environ/")):
        problems.append(f"The model {label} must take its api_key from the environment (os.environ/NAME), never the file.")
    return problems


def check_settings(settings: object, environ: Mapping[str, str]) -> list[str]:
    """Check the parsed settings file (config.yaml) against the environment it will run with."""
    if not isinstance(settings, Mapping):
        return ["The settings file must be a YAML mapping."]
    problems: list[str] = []
    for where, node, allowed in (
        ("The settings file", settings, ALLOWED_SECTIONS),
        ("general_settings", settings.get("general_settings") or {}, ALLOWED_GENERAL_SETTINGS),
        ("litellm_settings", settings.get("litellm_settings") or {}, ALLOWED_LITELLM_SETTINGS),
    ):
        if not isinstance(node, Mapping):
            problems.append(f"{where} must be a mapping.")
            continue
        extra = _unexpected(node, allowed)
        if extra:
            problems.append(f"{where} has settings this gateway does not accept: {', '.join(extra)}.")
    general = settings.get("general_settings") or {}
    master_key = general.get("master_key") if isinstance(general, Mapping) else None
    if master_key is not None and master_key != f"os.environ/{MASTER_KEY_ENV}":
        problems.append(
            f"general_settings.master_key must be absent or exactly os.environ/{MASTER_KEY_ENV}. "
            "Never put the key itself in the file."
        )
    litellm_settings = settings.get("litellm_settings") or {}
    if not isinstance(litellm_settings, Mapping) or litellm_settings.get("telemetry") is not False:
        problems.append("litellm_settings.telemetry must be false.")
    models = settings.get("model_list")
    if not isinstance(models, list) or not models:
        problems.append("model_list must list at least one model.")
        models = []
    for entry in models:
        problems += check_model(entry, environ)
    names = [m.get("model_name") for m in models if isinstance(m, Mapping)]
    if len(names) != len(set(map(str, names))):
        problems.append("Each model in model_list needs its own name.")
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
