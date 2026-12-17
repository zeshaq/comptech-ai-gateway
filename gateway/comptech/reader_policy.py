import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from itertools import chain
from types import MappingProxyType
from typing import Final

from gateway.comptech.egress import address_allowed
from gateway.comptech.reader_body import FIXTURE_KEYS, ReaderGrant

MODEL_PREFIX: Final = "reader-synthetic-"
MODEL_KEY: Final = "COMPTECH_GW_MODEL_API_KEY"
_IDENTIFIER: Final = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_DIGEST: Final = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True, slots=True)
class ReaderPolicy:
    model: str
    host: str
    revision: str
    certificate: bytes = field(repr=False)
    certificate_sha256: str
    grants: Mapping[str, ReaderGrant] = field(repr=False)


def reserved_model(name: object) -> bool:
    return isinstance(name, str) and name.rsplit("/", 1)[-1].strip().lower().startswith(MODEL_PREFIX)


def _approved_images(version: object, hashes: object) -> bool:
    return (
        isinstance(version, str) and version in FIXTURE_KEYS
        and isinstance(hashes, list) and bool(hashes)
        and all(isinstance(value, str) and _DIGEST.fullmatch(value) for value in hashes)
        and len(hashes) == len(set(hashes))
    )


def _grant(profile: object) -> ReaderGrant | None:
    if not isinstance(profile, Mapping) or set(profile) != {"installation", "product", "feature", "fixtures"}:
        return None
    installation, product, feature = profile["installation"], profile["product"], profile["feature"]
    if not all(isinstance(value, str) and _IDENTIFIER.fullmatch(value) for value in (installation, product, feature)):
        return None
    fixtures: Final = profile["fixtures"]
    if not isinstance(fixtures, Mapping) or not fixtures:
        return None
    if not all(_approved_images(version, hashes) for version, hashes in fixtures.items()):
        return None
    return ReaderGrant(installation, product, feature, MappingProxyType({
        version: frozenset(hashes) for version, hashes in fixtures.items()
    }))


def _issuer_problem(issuer: Mapping[str, object], model: str) -> str | None:
    claims: Final = issuer.get("required_claims")
    record: Final = issuer.get("record")
    lifetime: Final = issuer.get("max_token_lifetime_seconds")
    if issuer.get("models") != [model] or issuer.get("default_model_kinds") != []:
        return "A Reader trial needs a dedicated model and empty default grants."
    if (
        "jwks_file" not in issuer or "jwks_url" in issuer or issuer.get("allow_plain_http")
        or not isinstance(claims, Mapping) or claims.get("service_account") is not True or claims.get("typ") != "Bearer"
        or type(lifetime) is not int or not 60 <= lifetime <= 300
    ):
        return "A Reader trial needs local public keys and short-lived service account tokens."
    if not isinstance(record, Mapping) or "file" not in record or record.get("on_keeper_failure", "refuse") != "refuse":
        return "A Reader trial needs a file keeper that refuses calls on failure."
    return None


def _application_grant(entry: object, model: str) -> ReaderGrant | str | None:
    if not isinstance(entry, Mapping) or entry.get("keep_text", False) is not False:
        return "Reader applications must leave text retention off."
    if not entry.get("model_kinds") and "models" not in entry and "reader" not in entry:
        return None
    grant: Final = _grant(entry.get("reader"))
    if grant is None or entry.get("models") != [model] or entry.get("model_kinds") != ["own"]:
        return "Each Reader application needs explicit own model access, identity and approved fixture digests."
    return grant


def _issuer_grants(issuer: Mapping[str, object], model: str) -> Mapping[str, ReaderGrant] | str:
    problem: Final = _issuer_problem(issuer, model)
    if problem:
        return problem
    settings: Final = issuer.get("application_settings", {})
    if not isinstance(settings, Mapping):
        return "Invalid Reader application settings."
    checked: Final = {name: _application_grant(entry, model) for name, entry in settings.items()}
    error: Final = next((g for g in checked.values() if isinstance(g, str)), None)
    if error:
        return error
    grants: Final = {f"{issuer['label']}/{name}": g for name, g in checked.items() if isinstance(g, ReaderGrant)}
    if len({(g.installation, g.product) for g in grants.values()}) > 1:
        return "A Reader issuer must represent a single installation and product."
    return MappingProxyType(grants)


def _grants(issuers: Sequence[Mapping[str, object]], model: str) -> Mapping[str, ReaderGrant] | str:
    groups: Final = tuple(_issuer_grants(issuer, model) for issuer in issuers)
    problem: Final = next((group for group in groups if isinstance(group, str)), None)
    if problem:
        return problem
    active: Final = tuple(group for group in groups if isinstance(group, Mapping) and group)
    grants: Final = dict(chain.from_iterable(group.items() for group in active))
    if len({(g.installation, g.product) for g in grants.values()}) != len(active):
        return "Each installation and product must have a single Reader issuer."
    if len({(g.installation, g.product, g.feature) for g in grants.values()}) != len(grants):
        return "Each Reader feature must have a unique caller."
    return MappingProxyType(grants)


def reader_policy(settings: Mapping[str, object]) -> ReaderPolicy | str | None:
    models: Final = settings.get("models")
    issuers: Final = settings.get("issuers")
    if not isinstance(models, Mapping):
        return "Invalid model settings."
    releases: Final = tuple(name for name, model in models.items() if isinstance(model, Mapping) and "reader" in model)
    if not releases:
        return None
    if len(models) != 1 or not isinstance(issuers, list) or not issuers:
        return "The synthetic Reader trial must run with one dedicated release."
    name: Final = releases[0]
    model: Final = models[name]
    release: Final = model["reader"]
    if model.get("kind") != "own" or not isinstance(release, Mapping) or set(release) != {
        "revision", "certificate_pem", "certificate_sha256"
    }:
        return "A Reader deployment needs a private model with its revision, certificate and fingerprint."
    host: Final = model.get("host")
    if not isinstance(host, str):
        return "The Reader model host is missing."
    address, _, port = host.rpartition(":")
    if (
        ":" in address or not address_allowed(address) or not re.fullmatch("[1-9][0-9]{0,4}", port)
        or int(port) > 65535
    ):
        return "The Reader model needs a fixed private IPv4 address and port."
    revision: Final = release["revision"]
    certificate: Final = release["certificate_pem"]
    digest: Final = release["certificate_sha256"]
    if (
        not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{40}", revision) or name != MODEL_PREFIX + revision
        or not isinstance(digest, str) or not _DIGEST.fullmatch(digest)
        or not isinstance(certificate, str) or not certificate.isascii() or not 1 <= len(certificate) <= 16384
    ):
        return "The Reader model name must bind the revision and the release must pin its TLS certificate."
    grants: Final = _grants(issuers, name)
    if isinstance(grants, str):
        return grants
    return ReaderPolicy(name, host, revision, certificate.encode("ascii"), digest, grants)
