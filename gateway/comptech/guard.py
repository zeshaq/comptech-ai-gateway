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
  is not on the local network (a plain one-word name, a named private address
  range, or a local suffix such as .svc or .internal; never a cloud metadata
  address, a number written as a host name, or a name with non-ASCII dots);
- the environment holds any name outside its allow-list: LiteLLM acts on many
  environment settings with no settings-file entry (Redis, databases, profilers,
  proxies, cloud sign-in), so only known names and our own COMPTECH_GW_* pass;
- a settings value reads the environment through anything but
  os.environ/COMPTECH_GW_... (LiteLLM treats os.environ/oidc/... as "fetch a
  cloud token").

Each check is a small function that returns a list of problems, so the tests
can call them one by one. Only ``enforce()`` reads the real process. See
docs/comptech/feature-licences.md for the reasons and line numbers.
"""

import importlib.util
import ipaddress
import os
import re
import socket
import ssl
import sys
import urllib.parse
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Final, NoReturn

import yaml

from gateway.comptech import engine_settings, model_rules, signin
from gateway.comptech.egress import address_allowed, allow_names
from gateway.comptech.reader_policy import MODEL_KEY, ReaderPolicy, reader_policy, reserved_model

MASTER_KEY_ENV: Final = "COMPTECH_GW_MASTER_KEY"
SIGNIN_FILE_ENV: Final = "COMPTECH_GW_SIGNIN_FILE"
# The shortest gap between early key fetches, in seconds (1 to 3600; 60 when unset).
EARLY_FETCH_ENV: Final = "COMPTECH_GW_SIGNIN_EARLY_FETCH_SECONDS"
# LiteLLM's custom_auth setting may name only our own hook (gateway/comptech/signin_hook.py).
HOOK_PATH: Final = "gateway.comptech.signin_hook.user_api_key_auth"
MIN_MASTER_KEY_LENGTH: Final = 32

# Settings that must be exactly "true": BRANDING.md's offline patch set, plus the
# switch that makes lazy routes register at start-up so they are trimmed.
REQUIRED_TRUE_ENV: Final[tuple[str, ...]] = engine_settings.OFFLINE
# The engine's other settings with one right value (engine_settings.py sets them all inside the process):
# its mode (any value but DEV stops it reading a .env file) and the User-Agent the model server sees.
REQUIRED_EXACT_ENV: Final[Mapping[str, str]] = {
    name: value for name, value in engine_settings.SETTINGS.items() if name not in engine_settings.OFFLINE
}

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

# The environment's allow-list. Anything else is refused: LiteLLM reads hundreds of
# environment settings, and several open a route out with no settings-file entry
# (REDIS_HOST, DATABASE_HOST with IAM_TOKEN_DB_AUTH, LITELLM_ENABLE_PYROSCOPE, ...).
ALLOWED_ENV: Final = frozenset(
    {
        # Set by Docker, the base image or this image's Dockerfile.
        "PATH", "HOME", "HOSTNAME", "SSL_CERT_FILE", "PYTHONPATH", "PYTHONDONTWRITEBYTECODE", "PYTHONUNBUFFERED",
        "TERM", "TZ", "CONFIG_FILE_PATH", MASTER_KEY_ENV,
        # Locale names; Python itself sets LC_CTYPE when it switches the C locale to UTF-8.
        "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE",
        # Kubernetes adds these to every container, even with enableServiceLinks: false.
        # LiteLLM does not read them.
        "KUBERNETES_SERVICE_HOST", "KUBERNETES_SERVICE_PORT", "KUBERNETES_SERVICE_PORT_HTTPS",
        "KUBERNETES_PORT", "KUBERNETES_PORT_443_TCP", "KUBERNETES_PORT_443_TCP_PROTO",
        "KUBERNETES_PORT_443_TCP_PORT", "KUBERNETES_PORT_443_TCP_ADDR",
        *REQUIRED_TRUE_ENV, *REQUIRED_EXACT_ENV,
    }
)
OWN_ENV_PREFIX: Final = "COMPTECH_GW_"
# Allowed names whose value is fixed: another value could load code or certificates from elsewhere.
PINNED_ENV: Final[Mapping[str, str]] = {
    "PATH": "/app/.venv/bin:/usr/local/sbin:/usr/local/bin:/usr/bin:/usr/sbin:/sbin:/bin",
    "HOME": "/home/nonroot",
    "SSL_CERT_FILE": "/etc/ssl/certs/ca-certificates.crt",
    "PYTHONPATH": "/app",
}
REFERENCE_PREFIXES: Final = ("os.environ/", "oidc/")
TIMING_LIMITS: Final[Mapping[str, float]] = {"timeout": 3600, "stream_timeout": 3600}
# The only form a settings value may use to read the environment.
ENV_REFERENCE: Final = re.compile(r"os\.environ/(COMPTECH_GW_[A-Z0-9_]+)")
NUMBER_MODEL_PARAMS: Final = frozenset(TIMING_LIMITS)

# The settings file's allow-list. Anything else is refused. Widen it on purpose, with a test.
ALLOWED_SECTIONS: Final = frozenset({"model_list", "general_settings", "litellm_settings"})
# enable_jwt_auth is not allowed: LiteLLM gates it as a paid feature (CLAUDE.md rule 1).
ALLOWED_GENERAL_SETTINGS: Final = frozenset({"master_key", "custom_auth"})
ALLOWED_LITELLM_SETTINGS: Final = frozenset({"telemetry"})
ALLOWED_MODEL_KEYS: Final = frozenset({"model_name", "litellm_params"})
# max_retries is not allowed: LiteLLM's retries are off (each retry is model work it reports as 0 tokens).
ALLOWED_MODEL_PARAMS: Final = frozenset({"model", "api_base", "api_key", "timeout", "stream_timeout"})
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
                f"{name} is set. Remove it: a licence for the engine turns on paid features and calls "
                "its maker's licence server, even when empty."
            )
    for name, reason in FORBIDDEN_ENV.items():
        if name in environ:
            problems.append(f"{name} is set. Remove it: {reason}.")
    for name in sorted(environ):
        if name.upper() in PROXY_ENV:
            problems.append(f"{name} is set. Remove it: it would send calls through another machine.")
        elif (
            name not in ALLOWED_ENV
            and not name.startswith(OWN_ENV_PREFIX)
            and name not in FORBIDDEN_ENV
            and LICENCE_MARKER not in name.upper()
        ):
            problems.append(
                f"{name} is set. Remove it: only known settings and {OWN_ENV_PREFIX}* may be in this gateway's "
                "environment, because the engine acts on many others without a settings-file entry."
            )
    for name in REQUIRED_TRUE_ENV:
        if environ.get(name) != "true":
            problems.append(f'{name} must be exactly "true". It is one of the offline settings.')
    for name, value in PINNED_ENV.items():
        if name in environ and environ[name] != value:
            problems.append(f"{name} must be {value!r}, the image's own value, or unset.")
    for name in sorted(environ):
        if (name.startswith(OWN_ENV_PREFIX) or name == MASTER_KEY_ENV) and environ[name].strip().lower().startswith(REFERENCE_PREFIXES):
            problems.append(f"{name} holds a reference ({environ[name].split('/', 1)[0]}/...). The engine would resolve it again, for example by fetching a cloud token.")
    for name, value in REQUIRED_EXACT_ENV.items():
        if environ.get(name) != value:
            problems.append(f'{name} must be exactly "{value}", the value the gateway sets for the engine.')
    key = environ.get(MASTER_KEY_ENV, "")
    if len(key) < MIN_MASTER_KEY_LENGTH or key.startswith("os.environ/"):
        problems.append(
            f"{MASTER_KEY_ENV} must be set to a random secret of at least {MIN_MASTER_KEY_LENGTH} characters. "
            "Without one, the engine answers anyone."
        )
    if not environ.get(SIGNIN_FILE_ENV):
        problems.append(f"{SIGNIN_FILE_ENV} must name the rules file: callers sign in with tokens, and it holds the model rules.")
    gap = environ.get(EARLY_FETCH_ENV)
    if gap is not None and not (re.fullmatch(r"[0-9]{1,4}", gap) and 1 <= int(gap) <= 3600):
        problems.append(f"{EARLY_FETCH_ENV} must be a whole number of seconds from 1 to 3600.")
    path = environ.get("CONFIG_FILE_PATH", "")
    if not path:
        problems.append("CONFIG_FILE_PATH must name the settings file.")
    elif not path.lower().endswith(SETTINGS_ENDINGS):
        problems.append("CONFIG_FILE_PATH must end in .yaml or .yml. The engine silently ignores any other file.")
    return problems


METADATA_NAMES: Final = frozenset(
    {"metadata", "metadata.google.internal", "metadata.goog", "instance-data", "instance-data.ec2.internal", "metadata.azure.internal"}
)
_LABEL: Final = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?")
_NUMBER_LIKE: Final = re.compile(r"(0x[0-9a-f]*|[0-9]+)")


def local_address_problem(url: str) -> str | None:
    """None when the address is on the local network; otherwise the reason it is not."""
    try:
        parts = urllib.parse.urlsplit(url)
        hostname = parts.hostname
        _ = parts.port
    except ValueError:
        return "it is not a well-formed address"
    if parts.scheme not in ("http", "https") or not hostname:
        return "it is not an http or https address"
    if parts.username is not None or parts.password is not None:
        return "it holds a user name or password"
    host = hostname.rstrip(".").lower()
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        mapped = getattr(ip, "ipv4_mapped", None)
        if mapped is not None:
            ip = mapped
        if address_allowed(str(ip)):
            return None
        return "it is not in a private address range (10/8, 172.16/12, 192.168/16, 127/8, fc00::/7, ::1), or it is a cloud metadata address"
    if not host.isascii():
        return "its host name has characters other than ASCII letters, digits, hyphens and dots"
    labels = host.split(".")
    if not all(_LABEL.fullmatch(label) for label in labels):
        return "its host name has characters other than ASCII letters, digits, hyphens and dots"
    if _NUMBER_LIKE.fullmatch(labels[-1]) or all(_NUMBER_LIKE.fullmatch(label) for label in labels):
        return "its host name is a number, which can stand for any address"
    if host in METADATA_NAMES or any(label in ("metadata", "instance-data") for label in labels):
        return "it is a cloud metadata address, where cloud machines keep their credentials"
    if len(labels) == 1 or host.endswith(LOCAL_SUFFIXES):
        return None
    return "its host name is not a local one (one word, or ending in " + ", ".join(LOCAL_SUFFIXES) + ")"


def resolve_host(host: str) -> list[str]:
    """The addresses a name resolves to now. An empty list when it does not resolve."""
    try:
        return sorted({info[4][0] for info in socket.getaddrinfo(host, None)})
    except OSError:
        return []


def resolved_address_problem(url: str, resolve) -> str | None:
    """Judge the addresses a model's host name resolves to, not only how the name is spelt."""
    host = urllib.parse.urlsplit(url).hostname or ""  # as LiteLLM will ask for it, trailing dot and all
    try:
        ipaddress.ip_address(host)
        return None  # an address literal was judged already
    except ValueError:
        pass
    allow_names({host})  # passed the spelling rules, so the connection check may look it up
    addresses = resolve(host)
    if not addresses:
        return f"its host name {host!r} does not resolve. Start the model server first"
    outside = [a for a in addresses if not address_allowed(a)]
    if outside:
        return f"its host name {host!r} resolves to addresses outside the local network: {', '.join(outside)}"
    return None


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


def check_model(entry: object, environ: Mapping[str, str], resolve=None) -> list[str]:
    if not isinstance(entry, Mapping):
        return ["Each entry in model_list must be a mapping."]
    name = entry.get("model_name")
    label = repr(name)
    problems = [f"The model {label} has settings this gateway does not accept: {', '.join(_unexpected(entry, ALLOWED_MODEL_KEYS))}."] if _unexpected(entry, ALLOWED_MODEL_KEYS) else []
    if not isinstance(name, str) or not model_rules.MODEL_NAME.fullmatch(name):
        # Plain names only: a name such as "*" would be a LiteLLM wildcard.
        problems.append(f"The model name {label} must be 1 to 64 ASCII letters, digits, dots, underscores, colons or hyphens.")
    params = entry.get("litellm_params")
    if not isinstance(params, Mapping):
        return problems + [f"The model {label} needs its settings (where it is and how to reach it)."]
    extra = _unexpected(params, ALLOWED_MODEL_PARAMS)
    if extra:
        problems.append(f"The model {label} has settings this gateway does not accept: {', '.join(extra)}.")
    model = params.get("model")
    if not isinstance(model, str) or not model.startswith(LOCAL_PROVIDERS):
        problems.append(
            f"The model {label} must use a model server on our own machines ({', '.join(LOCAL_PROVIDERS)}). "
            "Turning on a hosted model is a recorded decision, not a setting."
        )
    if reserved_model(model) and model != f"hosted_vllm/{name}":
        problems.append("A private Reader model cannot be served under another name.")
    address = _resolve(params.get("api_base"), environ)
    if not address:
        problems.append(
            f"The model {label} has no address (its api_base, or the environment setting it names, "
            "is empty). The engine would send its calls to a hosted service."
        )
    else:
        reason = local_address_problem(address)
        if reason is None and resolve is not None:
            reason = resolved_address_problem(address, resolve)
        if reason:
            problems.append(f"The model {label} has an address that is not on the local network: {reason}.")
    api_key = params.get("api_key")
    if api_key is not None and not (isinstance(api_key, str) and ENV_REFERENCE.fullmatch(api_key)):
        problems.append(
            f"The model {label} must take its api_key from the environment as os.environ/{OWN_ENV_PREFIX}NAME, "
            "never from the file and never the master key."
        )
    key_value = _resolve(api_key, environ) if isinstance(api_key, str) else ""
    master = environ.get(MASTER_KEY_ENV, "")
    if key_value and master and master in key_value:
        problems.append(f"The model {label} would send the master key to its model server. Give it its own key.")
    for key in sorted(NUMBER_MODEL_PARAMS & set(params)):
        value = params[key]
        limit = TIMING_LIMITS[key]
        # Compare with the bounds before anything else: a huge number must not crash the guard.
        ok = not isinstance(value, bool) and isinstance(value, (int, float)) and 0 < value <= limit
        if not ok:
            problems.append(f"The model {label} setting {key} must be a number above 0 up to {limit:g}.")
    return problems


def _strings(node: object):
    if isinstance(node, str):
        yield node
    elif isinstance(node, Mapping):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list):
        for item in node:
            yield from _strings(item)


def general_settings_problems(general: object, *, reader: bool) -> tuple[str, ...]:
    if not isinstance(general, Mapping):
        return ("general_settings must be a mapping.",)
    refresh: Final = "disable_model_info_refresh"
    if reader and general.get(refresh) is not True:
        return ("Reader requires general_settings.disable_model_info_refresh to be true.",)
    allowed: Final = ALLOWED_GENERAL_SETTINGS | {refresh} if reader else ALLOWED_GENERAL_SETTINGS
    extra: Final = _unexpected(general, allowed)
    return (f"general_settings has settings this gateway does not accept: {', '.join(extra)}.",) if extra else ()


def check_settings(settings: object, environ: Mapping[str, str], resolve=None) -> list[str]:
    """Check the parsed settings file (config.yaml) against the environment it will run with."""
    if not isinstance(settings, Mapping):
        return ["The settings file must be a YAML mapping."]
    problems: list[str] = []
    for where, node, allowed in (
        ("The settings file", settings, ALLOWED_SECTIONS),
        ("The settings file's engine section", settings.get("litellm_settings") or {}, ALLOWED_LITELLM_SETTINGS),
    ):
        if not isinstance(node, Mapping):
            problems.append(f"{where} must be a mapping.")
            continue
        extra = _unexpected(node, allowed)
        if extra:
            problems.append(f"{where} has settings this gateway does not accept: {', '.join(extra)}.")
    master_reference = f"os.environ/{MASTER_KEY_ENV}"
    if sum(1 for value in _strings(settings) if value == master_reference) > 1:
        problems.append(f"Only general_settings.master_key may read {MASTER_KEY_ENV}: the master key never leaves the gateway.")
    for value in _strings(settings):
        if value.startswith("os.environ/") and not ENV_REFERENCE.fullmatch(value):
            problems.append(
                f"The settings value {value!r} must read the environment as os.environ/{OWN_ENV_PREFIX}NAME. "
                "The engine treats other forms, such as os.environ/oidc/..., as instructions to fetch cloud tokens."
            )
    general = settings.get("general_settings") or {}
    if not isinstance(general, Mapping) or general.get("custom_auth") != HOOK_PATH:
        problems.append(f"general_settings.custom_auth must be exactly {HOOK_PATH}: callers sign in through it.")
    master_key = general.get("master_key") if isinstance(general, Mapping) else None
    if master_key != master_reference:
        problems.append(
            f"general_settings.master_key must be exactly os.environ/{MASTER_KEY_ENV}. "
            "Never put the key itself in the file; without the setting, the engine looks for a key of its own."
        )
    litellm_settings = settings.get("litellm_settings") or {}
    if not isinstance(litellm_settings, Mapping) or litellm_settings.get("telemetry") is not False:
        problems.append("The settings file must keep the engine's telemetry off (telemetry: false).")
    models = settings.get("model_list")
    if not isinstance(models, list) or not models:
        problems.append("model_list must list at least one model.")
        models = []
    for entry in models:
        problems += check_model(entry, environ, resolve)
    names = [m.get("model_name") for m in models if isinstance(m, Mapping)]
    problems.extend(general_settings_problems(general, reader=any(map(reserved_model, names))))
    if len(names) != len(set(map(str, names))):
        problems.append("Each model in model_list needs its own name.")
    elif len(names) != len({str(n).lower() for n in names}):
        problems.append("Two model names in model_list differ only in case.")
    return problems


def config_model_hosts(settings: object, environ: Mapping[str, str]) -> dict[str, str]:
    """Each model name in config.yaml, with the host of its address after reading the environment."""
    models = settings.get("model_list") if isinstance(settings, Mapping) else None
    hosts = {}
    for m in models if isinstance(models, list) else []:
        if isinstance(m, Mapping) and isinstance(m.get("model_name"), str) and isinstance(m.get("litellm_params"), Mapping):
            hosts[m["model_name"]] = model_rules.host_of(_resolve(m["litellm_params"].get("api_base"), environ))
    return hosts


def _endpoint(url: object) -> tuple[str, int] | None:
    """The host (as a client asks for it) and port of an address; None if it has neither."""
    if not isinstance(url, str):
        return None
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port if parts.port is not None else {"http": 80, "https": 443}.get(parts.scheme.lower())
    except ValueError:
        return None
    return (parts.hostname, port) if parts.hostname and port is not None else None


def outgoing_endpoints(settings: object, rules: object, environ: Mapping[str, str]) -> set[tuple[str, int]]:
    """Every host and port the gateway needs to connect to (step 6): each model's address in config.yaml after
    reading the environment, and each issuer's key-set address and record keeper in the rules file.
    main.py narrows the connection check (egress.py) to these, after the checks above have passed."""
    urls: list[object] = []
    models = settings.get("model_list") if isinstance(settings, Mapping) else None
    for m in models if isinstance(models, list) else []:
        if isinstance(m, Mapping) and isinstance(m.get("litellm_params"), Mapping):
            urls.append(_resolve(m["litellm_params"].get("api_base"), environ))
    issuers = rules.get("issuers") if isinstance(rules, Mapping) else None
    for entry in issuers if isinstance(issuers, list) else []:
        if isinstance(entry, Mapping):
            urls.append(entry.get("jwks_url"))
            record = entry.get("record")
            if isinstance(record, Mapping):
                urls.append(record.get("url"))
    return {e for e in map(_endpoint, urls) if e is not None}


FORWARDING_FILES: Final = ("/proc/sys/net/ipv4/ip_forward", "/proc/sys/net/ipv6/conf/all/forwarding")


def network_interfaces() -> list[str] | None:
    """The container's network interfaces other than loopback; None when they cannot be read."""
    try:
        return sorted(n for n in os.listdir("/sys/class/net") if n != "lo")
    except OSError:
        return None


def forwarding_problems(read: Callable[[str], str] | None = None, interfaces: list[str] | None = None) -> list[str]:
    # interfaces: the container's network interfaces other than loopback (read from /sys/class/net when None).
    """A gateway that joins two networks must not pass traffic between them (step 6). Docker turns IPv4
    forwarding on inside containers, so such a gateway is started with --sysctl net.ipv4.ip_forward=0. With one
    network there is nothing to pass traffic to, and the check does not apply: Kubernetes and OpenShift treat
    that setting as unsafe and would refuse it."""
    def _read(path: str) -> str:
        with open(path, encoding="ascii") as f:
            return f.read()

    interfaces = network_interfaces() if interfaces is None else interfaces
    if interfaces is not None and len(interfaces) <= 1:
        return []  # one network (when the list cannot be read, forwarding must be off, to be safe)
    read = read or _read
    problems = []
    for path in FORWARDING_FILES:
        try:
            value = read(path).strip()
        except FileNotFoundError:
            value = "0" if "ipv6" in path else "missing"  # no IPv6 in this kernel: nothing to forward
        except OSError:
            value = "unreadable"
        if value != "0":
            problems.append(
                f"Traffic forwarding must be off inside the gateway ({path} is {value!r}): start it with "
                f"--sysctl {path.removeprefix('/proc/sys/').replace('/', '.')}=0."
            )
    return problems


def check_models_match(settings: object, rules: object, environ: Mapping[str, str]) -> list[str]:
    """The rules file's models section against config.yaml (step 5): the same names, each on its host."""
    if not isinstance(rules, Mapping) or not isinstance(rules.get("models"), Mapping):
        return []  # reported by the rules file's own checks
    problems: Final = model_rules.config_problems(rules["models"], config_model_hosts(settings, environ))
    if problems:
        return problems
    trial: Final = reader_policy(rules)
    if isinstance(trial, str):
        return [trial]
    if trial is None:
        return []
    deployment: Final = settings["model_list"][0]["litellm_params"]
    if "api_key" in deployment:
        return ["Only the private Reader client may use the dedicated model key."]
    key: Final = environ.get(MODEL_KEY, "")
    if any(environ.get(issuer["record"]["key_env"], "") in key for issuer in rules["issuers"]):
        return ["The Reader model must use a separate key from each record keeper."]
    return list(reader_deployment_problems(deployment, trial, environ))


def reader_deployment_problems(
    params: Mapping[str, object], trial: ReaderPolicy, environ: Mapping[str, str]
) -> tuple[str, ...]:
    key: Final = environ.get(MODEL_KEY, "")
    if (
        params.get("model") != f"hosted_vllm/{trial.model}"
        or params.get("api_base") != f"https://{trial.host}/v1"
        or params.get("api_key") is not None
        or not re.fullmatch(r"[!-~]{32,}", key)
        or key.lower().startswith(REFERENCE_PREFIXES)
        or environ.get(MASTER_KEY_ENV, "") in key
    ):
        return ("The Reader release requires its exact served name, private HTTPS endpoint and separate model key.",)
    return ()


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
        problems.append("The engine's link to the enterprise folder (proxy/enterprise) exists. Enterprise code must not be in this image.")
    return problems


def check_no_dotenv(litellm_dir: Path | None, cwd: Path) -> list[str]:
    """LiteLLM's .env search starts in its own folder and walks up; also look in the working folder."""
    places = {cwd, *cwd.parents}
    if litellm_dir is not None:
        places |= {litellm_dir, *litellm_dir.parents}
    return [
        f"{place / '.env'} exists. Remove it: the engine may read settings from it that the guard never sees."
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
        return model_rules.load_strict(path), []  # a repeated key is an error, not "the last one wins"
    except OSError as e:
        return None, [f"The settings file {path} cannot be read: {e.strerror}."]
    except yaml.YAMLError as e:
        return None, [f"The settings file {path} is not valid YAML: {model_rules.yaml_problem(e)}."]
    except UnicodeDecodeError:
        return None, [f"The settings file {path} is not UTF-8 text."]
    except RecursionError:
        return None, [f"The settings file {path} is nested too deeply."]
    except (ValueError, TypeError, AttributeError, OverflowError):
        # A value YAML cannot make (a date such as 2026-99-99, "!!int abc", a huge number). Its text is not shown.
        return None, [f"The settings file {path} holds a value that cannot be read."]


def load_signin_file(path: str) -> tuple[object, list[str]]:
    """The rules file (COMPTECH_GW_SIGNIN_FILE), read strictly, or a plain sentence."""
    try:
        return signin.load_settings_file(path), []
    except OSError as e:
        return None, [f"The rules file {path} cannot be read: {e.strerror}."]
    except yaml.YAMLError as e:
        return None, [f"The rules file {path} is not valid YAML: {model_rules.yaml_problem(e)}."]
    except UnicodeDecodeError:
        return None, [f"The rules file {path} is not UTF-8 text."]
    except RecursionError:
        return None, [f"The rules file {path} is nested too deeply."]
    except (ValueError, TypeError, AttributeError, OverflowError):
        return None, [f"The rules file {path} holds a value that cannot be read."]


def check_signin_file(path: str, resolve=None, environ: Mapping[str, str] | None = None) -> list[str]:
    """The rules file (COMPTECH_GW_SIGNIN_FILE): its rules, its key files, and its key addresses."""
    data, problems = load_signin_file(path)
    return problems or check_signin_data(data, resolve, environ)


def check_signin_data(data: object, resolve=None, environ: Mapping[str, str] | None = None) -> list[str]:
    """The rules file's parsed contents: sign-in, limits, record and model rules, key files and key addresses."""

    def address_problem(url: str) -> str | None:
        reason = local_address_problem(url)
        if reason is None and resolve is not None:
            reason = resolved_address_problem(url, resolve)
        return reason

    problems = signin.settings_problems(data, address_problem)
    if problems:
        return problems
    reader: Final = reader_policy(data) is not None
    for entry in data["issuers"]:
        for key in ("jwks_file", "jwks_ca_file"):
            if key in entry and not os.path.isfile(entry[key]):
                problems.append(f"The issuer {entry['label']!r}: {key} {entry[key]} cannot be found.")
        if "jwks_ca_file" in entry and os.path.isfile(entry["jwks_ca_file"]):
            try:
                ssl.create_default_context(cafile=entry["jwks_ca_file"])
            except (ssl.SSLError, OSError, ValueError):
                problems.append(f"The issuer {entry['label']!r}: jwks_ca_file holds no usable certificate.")
        if "jwks_file" in entry and os.path.isfile(entry["jwks_file"]):
            try:
                signin.load_key_file(entry["jwks_file"], reader=reader)
            except (OSError, ValueError) as e:
                problems.append(f"The issuer {entry['label']!r}: its key file is refused: {e}")
        problems += _record_environment_problems(entry, environ)
    problems += _record_values_differ(data["issuers"], environ)
    return problems


def _normal_url(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    default = {"https": 443, "http": 80}.get(parts.scheme.lower())
    return f"{parts.scheme.lower()}://{(parts.hostname or '').rstrip('.').lower()}:{parts.port or default}{parts.path.rstrip('/')}"


def _record_values_differ(issuers: list, environ: Mapping[str, str] | None) -> list[str]:
    """The same key, token, file or keeper on two platforms would let one platform's records meet the other's."""
    seen: dict[str, dict[str, str]] = {"file": {}, "url": {}, "key": {}, "token": {}}
    problems = []
    for entry in issuers:
        record, label = entry["record"], entry["label"]
        values = {
            "file": os.path.normpath(record["file"]) if "file" in record else None,
            "url": _normal_url(record["url"]) if "url" in record else None,
            "key": environ.get(record["key_env"]) if environ is not None else None,
            "token": environ.get(record["token_env"]) if environ is not None and "token_env" in record else None,
        }
        for kind, value in values.items():
            if not value:
                continue
            if value in seen[kind]:
                problems.append(f"The platforms {seen[kind][value]!r} and {label!r} share a record {kind}: each needs its own.")
            seen[kind][value] = label
    return problems


def _separate_volume(folder: str) -> bool:
    """True when folder is on its own mounted volume, not the container's own disk."""
    try:
        return os.stat(folder).st_dev != os.stat("/").st_dev
    except OSError:
        return False


def _record_environment_problems(entry: Mapping, environ: Mapping[str, str] | None) -> list[str]:
    """The record keeper's secrets, folder and certificate file, for one issuer (step 4)."""
    record, label = entry["record"], entry["label"]
    problems = []
    if environ is not None:
        key = environ.get(record["key_env"], "")
        if len(key) < MIN_MASTER_KEY_LENGTH:
            problems.append(f"The issuer {label!r}: {record['key_env']} must hold a fingerprint key of at least {MIN_MASTER_KEY_LENGTH} characters.")
        elif key == environ.get(MASTER_KEY_ENV):
            problems.append(f"The issuer {label!r}: the fingerprint key must not be the master key.")
        if "token_env" in record:
            token = environ.get(record["token_env"], "")
            if len(token) < 16:
                problems.append(f"The issuer {label!r}: {record['token_env']} must hold the record keeper's token.")
            elif token == environ.get(MASTER_KEY_ENV) or token == key:
                problems.append(f"The issuer {label!r}: the record keeper's token must be a secret of its own.")
    if "file" in record and environ is not None:  # a run-time check, like the secrets above
        folder = os.path.dirname(record["file"])
        if not os.path.isdir(folder) or not os.access(folder, os.W_OK):
            problems.append(f"The issuer {label!r}: the record folder {folder} is missing or cannot be written. Mount a volume there.")
        elif not _separate_volume(folder):
            problems.append(f"The issuer {label!r}: no volume is mounted at {folder}: records would be lost with the container.")
    if "ca_file" in record:
        try:
            ssl.create_default_context(cafile=record["ca_file"])
        except (ssl.SSLError, OSError, ValueError):
            problems.append(f"The issuer {label!r}: record ca_file holds no usable certificate.")
    return problems


def check_hook_not_shadowed(config_path: str) -> list[str]:
    """LiteLLM looks for the hook as a file next to the settings file before importing it normally."""
    shadow = os.path.join(os.path.dirname(config_path), *HOOK_PATH.split(".")[:-1]) + ".py"
    if not os.path.lexists(shadow):
        return []
    real = os.path.join(os.path.dirname(os.path.abspath(__file__)), "signin_hook.py")
    if os.path.exists(real) and os.path.realpath(shadow) == os.path.realpath(real):
        return [
            "Move the settings file out of /app: from there the engine would load a second copy of the "
            "gateway's sign-in hook as a separate module, which the start-up checks cannot vouch for."
        ]
    return [f"{shadow} exists. Remove it: the engine would load it in place of the gateway's own sign-in hook."]


def collect_problems(environ: Mapping[str, str]) -> list[str]:
    problems = check_environment(environ)
    litellm_dir = _litellm_dir()
    problems += check_enterprise_absent(litellm_dir=litellm_dir)
    problems += check_no_dotenv(litellm_dir, Path.cwd())
    path = environ.get("CONFIG_FILE_PATH")
    settings = None  # set only when the settings file passed its own checks
    if path and path.lower().endswith(SETTINGS_ENDINGS):  # a wrong ending is already reported
        loaded, read_problems = load_settings(path)
        settings_problems = read_problems or check_settings(loaded, environ, resolve_host)
        problems += settings_problems
        settings = None if settings_problems else loaded
        problems += check_hook_not_shadowed(path)
    signin_path = environ.get(SIGNIN_FILE_ENV)
    if signin_path:
        rules, signin_problems = load_signin_file(signin_path)
        signin_problems = signin_problems or check_signin_data(rules, resolve_host, environ)
        problems += signin_problems
        if settings is not None and not signin_problems:
            problems += check_models_match(settings, rules, environ)
    return problems


def check_loaded(settings: object, rules: object, environ: Mapping[str, str]) -> list[str]:
    """The checks above, on the very objects the gateway goes on to use (main.py), not on another read of the
    files: a file rewritten during start-up must not give rules that differ from the ones checked."""
    problems = check_settings(settings, environ, resolve_host)
    rules_problems = check_signin_data(rules, resolve_host, environ)
    problems += rules_problems
    if not problems:
        problems += check_models_match(settings, rules, environ)
    return problems


def stop(problems: Sequence[str]) -> NoReturn:
    """Print the refusal on the real error stream, under any wrapper logs.py put there: a refusal may name a
    setting the operator gave (LITELLM_...), and it must be shown exactly so it can be removed."""
    lines = "\n".join(f"- {p}" for p in problems)
    err = getattr(sys.stderr, "inner", sys.stderr)
    print(f"Comptech AI Gateway will not start:\n{lines}", file=err, flush=True)
    raise SystemExit(2)


def enforce(environ: Mapping[str, str] | None = None, outside: Mapping[str, str] | None = None) -> None:
    """Stop the process with a plain message if any check fails. `outside` is the environment as it came from
    outside the gateway (engine_settings.apply() keeps it); no engine setting may be in it."""
    problems = []
    if outside is None and environ is None:
        outside = engine_settings.outside()
        if outside is None:
            # The live process: apply() must have kept the outside copy, or the check below would be skipped.
            problems.append("The engine's settings were not set before the checks (engine_settings.apply() must run "
                            "first, in main.py), so settings given from outside could not be judged.")
    problems += (engine_settings.outside_problems(outside) if outside is not None else [])
    problems += collect_problems(os.environ if environ is None else environ)
    if problems:
        stop(problems)
