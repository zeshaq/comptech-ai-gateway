"""The model-rules check (step 5): which models each application may call.

The plan is docs/comptech/plan-step-5.md. In short:

- The rules file (``COMPTECH_GW_SIGNIN_FILE``) has a top-level ``models`` section:
  each model in config.yaml with its **kind** (``own``: on the bank's own machines;
  ``hosted``: run by an outside company, reached through a relay) and the **host
  and port** its address must have (``vllm:8000``). A kind is a setting because a relay on the local network
  can front a hosted model: the address alone cannot tell.
- Each issuer (platform) lists its approved ``models`` and ``default_model_kinds``;
  each application may narrow both in ``application_settings``.
- At start-up every application gets one frozen set of allowed models. The request
  filter checks each model call against it, and answers the model list from it.
- Hosted models stay switched off until personal-data masking is built: no
  application may be given the kind ``hosted``, by any setting.

The rules file and config.yaml are read with ``load_strict``: a repeated key is an
error, not "the last one wins".
"""

import re
import time
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

import yaml

from gateway.comptech.reader_policy import reader_policy, reserved_model

KINDS: Final = frozenset({"own", "hosted"})
# Kinds an application may be given in this step. "hosted" waits for personal-data masking.
KINDS_ALLOWED_NOW: Final = frozenset({"own"})
MODEL_NAME: Final = re.compile(r"[A-Za-z0-9._:-]{1,64}")
# A host name (lower case) or an IPv6 address in brackets, then a port: "vllm:8000", "10.0.0.5:8000", "[fd00::5]:8000".
HOST: Final = re.compile(r"(?:[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?|\[[0-9a-f:.]{2,45}\]):[0-9]{1,5}")
MODEL_KEYS: Final = frozenset({"kind", "host"})
APPLICATION_RULE_KEYS: Final = frozenset({"model_kinds", "models"})
HOSTED_OFF: Final = (
    "Hosted models stay switched off until personal-data masking (the contract's section 6) is built; "
    "turning one on will also need a recorded decision."
)
NOT_APPROVED: Final = "model must be a model this gateway serves to this application; GET /v1/models lists them."
NO_MODELS: Final = "This application is registered as feeding no model, so it may not call one."


# ----- strict YAML -----
class _StrictLoader(yaml.SafeLoader):
    """yaml.SafeLoader, but a mapping may not repeat a key, keys must be text, and aliases (``*name``) are
    refused: an alias can make a structure that refers to itself, and these files need none."""

    def compose_node(self, parent, index):
        if self.check_event(yaml.events.AliasEvent):
            mark = self.peek_event().start_mark
            raise yaml.composer.ComposerError(None, None, "aliases (*name) are not accepted", mark)
        return super().compose_node(parent, index)


def _strict_mapping(loader: _StrictLoader, node: yaml.MappingNode, deep: bool = False) -> dict:
    loader.flatten_mapping(node)
    seen: set[object] = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, str):
            raise yaml.constructor.ConstructorError(
                None, None, f"a key must be text, not {type(key).__name__} ({key!r})", key_node.start_mark)
        if key in seen:
            raise yaml.constructor.ConstructorError(None, None, f"the key {key!r} appears twice", key_node.start_mark)
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)


_StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _strict_mapping)


def loads_strict(text: str) -> object:
    return yaml.load(text, Loader=_StrictLoader)  # noqa: S506 - a SafeLoader subclass


def load_strict(path: str) -> object:
    with open(path, encoding="utf-8") as f:
        return loads_strict(f.read())


def yaml_problem(error: yaml.YAMLError) -> str:
    """A short sentence for a YAML error: what and where, never the file's text."""
    problem = getattr(error, "problem", None) or "it cannot be read"
    mark = getattr(error, "problem_mark", None)
    where = f" (line {mark.line + 1})" if mark is not None else ""
    return f"{problem}{where}"


# ----- checking the settings -----
def _word_list(value: object, allowed: frozenset[str] | None = None) -> list[str] | None:
    """A list of distinct text words (from ``allowed`` if given), or None."""
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value) or len(set(value)) != len(value):
        return None
    if allowed is not None and not set(value) <= allowed:
        return None
    return value


def host_of(address: object) -> str:
    """The host and port of an address, as the rules file writes them: the host name in lower case without
    a trailing dot (an IPv6 address in brackets), then the port, or 80 or 443 for http or https ("" if none)."""
    if not isinstance(address, str):
        return ""
    try:
        parts = urllib.parse.urlsplit(address)
        host = (parts.hostname or "").rstrip(".").lower()
        port = parts.port if parts.port is not None else {"http": 80, "https": 443}.get(parts.scheme.lower())
    except ValueError:
        return ""
    if not host or port is None:
        return ""
    host = normal_host(host)
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def normal_host(host: str) -> str:
    """One spelling for an address: IPv6 compressed, an IPv4 address mapped into IPv6 written as IPv4."""
    import ipaddress

    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return host
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return str(address.ipv4_mapped)
    return address.compressed


def _host_name(host_and_port: str) -> str:
    return host_and_port.rsplit(":", 1)[0]


def models_problems(models: object) -> list[str]:
    """The top-level models section on its own."""
    if not isinstance(models, Mapping) or not models:
        return ["The rules file needs a models section giving each model's kind and host."]
    problems = []
    folded: dict[str, str] = {}
    hosts: dict[str, set[str]] = {}
    for name, entry in models.items():
        if not isinstance(name, str) or not MODEL_NAME.fullmatch(name):
            problems.append(f"The model name {name!r} must be 1 to 64 ASCII letters, digits, dots, underscores, colons or hyphens.")
        if isinstance(name, str) and name.lower() in folded:
            problems.append(f"The model names {folded[name.lower()]!r} and {name!r} differ only in case.")
        folded[str(name).lower()] = name
        if not isinstance(entry, Mapping) or set(entry) not in (MODEL_KEYS, MODEL_KEYS | {"reader"}):
            problems.append(f"The model {name!r} must give exactly kind and host, with an optional Reader release.")
            continue
        if reserved_model(name) and "reader" not in entry:
            problems.append("The synthetic Reader model name requires a pinned Reader release.")
        kind = entry["kind"] if isinstance(entry["kind"], str) else None
        if kind not in KINDS:
            problems.append(f"The model {name!r}: kind must be own or hosted.")
        host = entry["host"]
        if not isinstance(host, str) or not HOST.fullmatch(host) or ".." in host:
            problems.append(f"The model {name!r}: host must be the host name (lower case) and port of its address, "
                            "such as vllm:8000.")
        elif host != host_of(f"http://{host}"):
            problems.append(f"The model {name!r}: write its host as {host_of(f'http://{host}')!r}, the one spelling of that address.")
        elif kind in KINDS:
            hosts.setdefault(_host_name(host), set()).add(kind)
    for host, kinds in sorted(hosts.items()):
        if len(kinds) > 1:
            problems.append(f"The host {host!r} carries both own and hosted models: one address cannot be both.")
    return problems


def issuer_rules_problems(entry: Mapping, models: object) -> list[str]:
    """One issuer's model rules: its approved models, default kinds, and each application's rules."""
    where = f"The issuer {entry.get('label')!r}"
    known = models if isinstance(models, Mapping) else {}
    problems = []
    approved = _word_list(entry.get("models"))
    if not approved:
        problems.append(f"{where}: models must list this platform's approved models (at least one, each once).")
        approved = []
    for name in approved:
        if name not in known:
            problems.append(f"{where}: models names {name!r}, which is not in the rules file's models section.")
    defaults = _word_list(entry.get("default_model_kinds"), KINDS)
    if defaults is None:
        problems.append(f"{where}: default_model_kinds must list kinds (own, hosted), each once; [] means none.")
    elif "hosted" in defaults:
        problems.append(f"{where}: default_model_kinds may not hold hosted: a hosted model is never a default. {HOSTED_OFF}")
    settings = entry.get("application_settings", {})
    if not isinstance(settings, Mapping):
        return problems  # reported with the other application_settings rules
    for app, values in settings.items():
        if not isinstance(values, Mapping):
            continue  # reported with the other application_settings rules
        app_where = f"{where}: the application {app!r}"
        if "reader" in values and not any(
            isinstance(model, Mapping) and "reader" in model for model in known.values()
        ):
            problems.append(f"{app_where}: Reader access requires a pinned Reader model.")
        kinds = defaults or []
        if "model_kinds" in values:
            kinds = _word_list(values["model_kinds"], KINDS)
            if kinds is None:
                problems.append(f"{app_where}: model_kinds must list kinds (own, hosted), each once; [] means none.")
                kinds = []
            elif not set(kinds) <= KINDS_ALLOWED_NOW:
                problems.append(f"{app_where} is given hosted models. {HOSTED_OFF}")
        if "models" in values:
            names = _word_list(values["models"])
            if not names:
                problems.append(f"{app_where}: models must list at least one model, each once (leave it out for the platform's list).")
                continue
            for name in names:
                if name not in approved:
                    problems.append(f"{app_where}: models names {name!r}, which is not on this platform's models.")
                elif isinstance(known.get(name), Mapping) and known[name].get("kind") not in kinds:
                    problems.append(f"{app_where}: models names {name!r}, whose kind is not one this application may use.")
    return problems


def config_problems(models: Mapping, config_hosts: Mapping[str, str]) -> list[str]:
    """The models section against config.yaml: the same names, and each model's address on its host.
    config_hosts maps each model name in config.yaml to its address's host (after reading the environment)."""
    problems = []
    for name in sorted(set(config_hosts) - set(models)):
        problems.append(f"The model {name!r} in the settings file has no kind and host in the rules file's models section.")
    # (config_hosts holds host_of() of each address: host and port.)
    for name in sorted(set(models) - set(config_hosts)):
        problems.append(f"The rules file's models section names {name!r}, which is not in the settings file.")
    for name in sorted(set(models) & set(config_hosts)):
        expected = models[name].get("host") if isinstance(models[name], Mapping) else None
        if config_hosts[name] != expected:
            problems.append(
                f"The model {name!r} has an address whose host and port are not the ones the rules file gives ({expected!r}). "
                "Change both together: the host ties the model's kind to its address."
            )
    return problems


# ----- the rules -----
@dataclass(frozen=True)
class Refusal:
    reason: str  # no_models_allowed, model_kind_not_allowed, model_not_approved
    message: str
    model: str | None = None  # only a model on the caller's platform list; never a caller's own text
    model_kind: str | None = None


class ModelRules:
    """Allowed models per caller (``label/application``), worked out once at start-up."""

    def __init__(self, settings: Mapping, created: int | None = None) -> None:
        """Settings must have passed the guard's checks. As a last line, the kinds are checked again here:
        rules are never built with a kind no application may have in this step."""
        policy: Final = reader_policy(settings)
        if isinstance(policy, str):
            raise ValueError(policy)
        self.reader = policy
        models = settings["models"]
        self.kinds: Mapping[str, str] = {name: m["kind"] for name, m in models.items()}
        self.hosts: Mapping[str, str] = {name: m["host"] for name, m in models.items()}
        self.created = int(time.time()) if created is None else created
        self.platform_models: dict[str, frozenset[str]] = {}
        self.default_kinds: dict[str, frozenset[str]] = {}
        self.app_kinds: dict[str, frozenset[str]] = {}
        self.app_models: dict[str, frozenset[str] | None] = {}
        self.allowed: dict[str, frozenset[str]] = {}
        for entry in settings["issuers"]:
            label = entry["label"]
            platform = frozenset(entry["models"])
            defaults = frozenset(entry["default_model_kinds"])
            self.platform_models[label] = platform
            self.default_kinds[label] = defaults
            app_settings = entry.get("application_settings") or {}
            for app in entry["applications"]:
                caller = f"{label}/{app}"
                values = app_settings.get(app) or {}
                kinds = frozenset(values["model_kinds"]) if "model_kinds" in values else defaults
                if not kinds <= KINDS_ALLOWED_NOW:
                    raise ValueError(f"The application {caller!r} would be given hosted models. {HOSTED_OFF}")
                names = frozenset(values["models"]) if "models" in values else None
                if not (names or frozenset()) <= platform or not platform <= self.kinds.keys():
                    raise ValueError(f"The application {caller!r} names models outside its platform's list.")
                self.app_kinds[caller] = kinds
                self.app_models[caller] = names
                self.allowed[caller] = frozenset(m for m in (names or platform) if self.kinds[m] in kinds)

    def allowed_for(self, caller: str) -> frozenset[str]:
        return self.allowed.get(caller, frozenset())

    def kind_of(self, model: str) -> str | None:
        return self.kinds.get(model)

    def host_of_model(self, model: str) -> str | None:
        return self.hosts.get(model)

    def nothing_allowed(self, caller: str) -> Refusal | None:
        return None if self.allowed_for(caller) else Refusal("no_models_allowed", NO_MODELS)

    def check(self, caller: str, model: object) -> Refusal | None:
        """None when the caller may call this model; otherwise the refusal."""
        if not self.allowed_for(caller):
            return Refusal("no_models_allowed", NO_MODELS)
        if isinstance(model, str) and model in self.allowed_for(caller):
            return None
        label = caller.split("/", 1)[0]
        if isinstance(model, str) and model in self.platform_models.get(label, frozenset()):
            kind = self.kinds[model]
            if kind not in self.app_kinds.get(caller, frozenset()):
                may = ", ".join(sorted(self.app_kinds.get(caller, frozenset()))) or "no"
                return Refusal("model_kind_not_allowed",
                               f"This application may not use the model {model}: it is a {kind} model, and this "
                               f"application may use {may} models only.", model, kind)
            return Refusal("model_not_approved", NOT_APPROVED, model, kind)
        return Refusal("model_not_approved", NOT_APPROVED)

    def model_list(self, caller: str) -> dict:
        """The model list in OpenAI's shape: only the models this caller may call."""
        return {
            "object": "list",
            "data": [{"id": m, "object": "model", "created": self.created, "owned_by": "comptech-gateway"}
                     for m in sorted(self.allowed_for(caller))],
        }

    def start_note(self, label: str) -> dict:
        """The rules in force for one platform, for its start note. Nothing about any other platform."""
        prefix = f"{label}/"
        release: Final = {} if self.reader is None else {"reader": {
            "expected_model_revision": self.reader.revision,
            "certificate_sha256": self.reader.certificate_sha256,
        }}
        return {
            **release,
            "models": {m: {"kind": self.kinds[m], "host": self.hosts[m]} for m in sorted(self.platform_models[label])},
            "model_rules": {
                "default_model_kinds": sorted(self.default_kinds[label]),
                "applications": {
                    caller.removeprefix(prefix): {
                        "model_kinds": sorted(self.app_kinds[caller]),
                        "models": sorted(self.allowed[caller]),
                    }
                    for caller in sorted(self.allowed) if caller.startswith(prefix)
                },
            },
        }
