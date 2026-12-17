"""Sign-in per application: check a caller's token from an OpenID Connect issuer.

The plan is docs/comptech/plan-step-2.md. In short:

- The settings file (``COMPTECH_GW_SIGNIN_FILE``) lists issuers. Each has its own
  exact ``iss``, audience, keys, application claim, maximum token lifetime and
  registered applications, so callers of different platforms are kept apart.
- A token's identity is ``Identity(issuer label, application id)``.
- Keys come from a JWKS file, or from the issuer's JWKS address on the local
  network, fetched by ``KeyFetcher`` (never PyJWT's own client).
- ``SignIn.check()`` runs every check in order and raises ``SignInError`` with
  a plain sentence; any unexpected error becomes a 401, never a 500.

Words: a *token* is a signed JSON Web Token; *JWKS* is the issuer's set of
public keys; a *claim* is a named value in a token (``iss`` issuer, ``aud``
audience, ``exp`` expiry, ``nbf`` not-before, ``iat`` issued-at); a *key id*
(``kid``) names the key a token was signed with.
"""

import asyncio
import json
import re
import ssl
import time
import urllib.parse
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from itertools import chain
from typing import Final

import jwt
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from jwt import PyJWK
from jwt.utils import base64url_decode

from gateway.comptech.logs import own_line
from gateway.comptech.reader_body import ReaderGrant, decode_reader_json
from gateway.comptech.reader_policy import reader_policy

ALGORITHMS: Final = frozenset({"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384"})
RSA_ALGORITHMS: Final = frozenset(a for a in ALGORITHMS if a[:2] in ("RS", "PS"))
EC_CURVES: Final[Mapping[str, str]] = {"ES256": "P-256", "ES384": "P-384"}
PRIVATE_MEMBERS: Final = frozenset({"d", "p", "q", "dp", "dq", "qi", "oth", "k"})
HEADER_KEY_MEMBERS: Final = frozenset({"jwk", "jku", "x5u", "x5c"})
APPLICATION_CLAIMS: Final = frozenset({"azp", "client_id"})
MAX_TOKEN_BYTES: Final = 8192
LEEWAY_SECONDS: Final = 60
UNREADABLE: Final = "The token could not be checked."
MIN_RSA_BITS: Final = 2048

ISSUER_KEYS: Final = frozenset(
    {
        "label", "issuer", "audience", "jwks_file", "jwks_url", "jwks_ca_file", "allow_plain_http",
        "application_claim", "required_claims", "max_token_lifetime_seconds", "applications",
        "default_limits", "application_limits", "default_max_tokens", "record", "application_settings",
        "models", "default_model_kinds",  # step 5: model_rules.py
    }
)
APPLICATION_SETTING_KEYS: Final = frozenset({"keep_text", "model_kinds", "models", "reader"})
RECORD_KEYS: Final = frozenset({"file", "url", "ca_file", "allow_plain_http", "token_env", "key_env", "key_id", "on_keeper_failure"})
OWN_ENV: Final = re.compile(r"COMPTECH_GW_[A-Z0-9_]{1,60}")
KEY_ID: Final = re.compile(r"[A-Za-z0-9._-]{1,16}")
LIMIT_KEYS: Final = ("requests_per_minute", "tokens_per_minute", "tokens_per_day")
LABEL: Final = re.compile(r"[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?")
APPLICATION_ID: Final = re.compile(r"[A-Za-z0-9._-]{1,64}")

# Fetching keys from the issuer's address.
FETCH_TIMEOUT_SECONDS: Final = 5.0
FETCH_MAX_BYTES: Final = 64 * 1024
REFRESH_SECONDS: Final = 300.0
EARLY_FETCH_GAP_SECONDS: Final = 60.0
MAX_KEY_AGE_SECONDS: Final = 3600.0

LOG_PREFIX: Final = "comptech-signin:"


def _log(message: str) -> None:
    try:
        own_line(f"{LOG_PREFIX} {message}")
    except Exception:
        pass  # a log line that cannot be written must not stop anything


@dataclass(frozen=True)
class Identity:
    """Who called: an application registered under one issuer."""

    issuer_label: str
    application: str

    @property
    def name(self) -> str:
        return f"{self.issuer_label}/{self.application}"


class SignInError(Exception):
    """A refusal. ``message`` goes to the caller; ``log`` (if set) only to the gateway's log;
    ``identity`` names the caller once the token's signature has passed (for the log only)."""

    def __init__(self, status: int, message: str, identity: "Identity | None" = None, log: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.identity = identity
        self.log = log or message


# ----- keys -----
def load_jwks(data: object, *, reader: bool = False) -> Mapping[str, PyJWK]:
    """Check a JWKS document and return its keys by key id. Raises ValueError with a plain sentence.

    The whole set is refused if any key breaks a rule: a set is trusted as one."""
    if isinstance(data, (bytes, str)):
        try:
            data = json.loads(data)
        except ValueError:
            raise ValueError("The key set is not valid JSON.") from None
    if not isinstance(data, dict) or not isinstance(data.get("keys"), list) or not data["keys"]:
        raise ValueError("The key set must be a JSON object with a non-empty list of keys.")
    keys: dict[str, PyJWK] = {}
    seen_kids: set[str] = set()
    for raw in data["keys"]:
        if not isinstance(raw, dict):
            raise ValueError("Each key in the set must be a JSON object.")
        kid, alg, kty = raw.get("kid"), raw.get("alg"), raw.get("kty")
        if PRIVATE_MEMBERS & set(raw):
            raise ValueError(f"The key {kid!r} holds private or shared-secret parts. Publish public keys only.")
        if "use" in raw and raw["use"] != "sig":
            continue  # an encryption key (Keycloak publishes one beside its signing key); never used here
        if not isinstance(kid, str) or not kid:
            raise ValueError("Each signing key needs a key id (kid).")
        if kid in seen_kids:
            raise ValueError(f"The key id {kid!r} appears twice.")
        seen_kids.add(kid)
        if reader and "key_ops" in raw and raw["key_ops"] != ["verify"]:
            raise ValueError("A Reader signing key must permit verification only.")
        if not isinstance(alg, str) or alg not in ALGORITHMS:
            raise ValueError(f"The key {kid!r} must name its algorithm (alg), one of {', '.join(sorted(ALGORITHMS))}.")
        if alg in RSA_ALGORITHMS and kty != "RSA":
            raise ValueError(f"The key {kid!r} names {alg} but is not an RSA key.")
        if alg in EC_CURVES and (kty != "EC" or raw.get("crv") != EC_CURVES[alg]):
            raise ValueError(f"The key {kid!r} names {alg} but is not an EC key on {EC_CURVES[alg]}.")
        try:
            key = PyJWK(raw, algorithm=alg)
        except Exception:
            raise ValueError(f"The key {kid!r} cannot be read.") from None
        if kty == "RSA" and getattr(key.key, "key_size", 0) < MIN_RSA_BITS:
            raise ValueError(f"The key {kid!r} is shorter than {MIN_RSA_BITS} bits.")
        keys[kid] = key
    if not keys:
        raise ValueError("The key set holds no signing keys.")
    return keys


def load_key_file(path: str, *, reader: bool) -> Mapping[str, PyJWK]:
    with open(path, "rb") as source:
        data: Final = source.read()
    return load_jwks(decode_reader_json(data), reader=True) if reader else load_jwks(data)


@dataclass
class KeyStore:
    """An issuer's current keys, replaced as a whole on each successful load."""

    keys: Mapping[str, PyJWK] = field(default_factory=dict)
    loaded_at: float | None = None  # clock time of the last good load; None means never
    max_age: float | None = None  # None: no limit (keys from a file)

    def replace(self, keys: Mapping[str, PyJWK], now: float) -> None:
        self.keys = keys
        self.loaded_at = now

    def current(self, now: float) -> Mapping[str, PyJWK]:
        if self.loaded_at is None:
            raise SignInError(503, "The gateway has no keys for this issuer yet. Try again shortly.")
        if self.max_age is not None and now - self.loaded_at > self.max_age:
            raise SignInError(503, "The gateway could not confirm this issuer's keys for over an hour. Try again later.")
        return self.keys


Getter = Callable[[str], Awaitable[tuple[int, bytes]]]


def https_getter(ca_file: str | None, timeout: float = FETCH_TIMEOUT_SECONDS, max_bytes: int = FETCH_MAX_BYTES) -> Getter:
    """Fetch a URL with a short timeout, a size cap, no redirects, no proxies and no compression."""
    import httpx

    verify: ssl.SSLContext | bool = ssl.create_default_context(cafile=ca_file) if ca_file else True

    async def get(url: str) -> tuple[int, bytes]:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False, verify=verify) as client:
            headers = {"accept": "application/json", "accept-encoding": "identity"}
            async with client.stream("GET", url, headers=headers) as response:
                if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
                    raise ValueError("The key set was sent compressed; it must be sent plain.")
                body = bytearray()
                async for chunk in response.aiter_raw():
                    body += chunk
                    if len(body) > max_bytes:
                        raise ValueError("The key set is larger than 64 KB.")
                return response.status_code, bytes(body)

    return get


class KeyFetcher:
    """Keeps an issuer's keys fresh from its JWKS address.

    One fetch at a time. Every REFRESH_SECONDS, and early when a token names an
    unknown key id, but never sooner than EARLY_FETCH_GAP_SECONDS after the last
    attempt, failed attempts included. A token never waits for a fetch."""

    def __init__(self, label: str, url: str, store: KeyStore, get: Getter, clock: Callable[[], float] = time.monotonic,
                 early_gap: float = EARLY_FETCH_GAP_SECONDS, refresh_seconds: float = REFRESH_SECONDS) -> None:
        self.label = label
        self.early_gap = early_gap
        self.refresh_seconds = refresh_seconds
        self.url = url
        self.store = store
        self.get = get
        self.clock = clock
        self.last_attempt: float | None = None
        self._lock = asyncio.Lock()
        self._early = asyncio.Event()

    async def fetch(self) -> bool:
        """One attempt. True when the keys were replaced."""
        async with self._lock:
            self.last_attempt = self.clock()
            try:
                status, body = await asyncio.wait_for(self.get(self.url), timeout=FETCH_TIMEOUT_SECONDS + 1)
                if status != 200:
                    raise ValueError(f"The key address answered {status}.")
                keys = load_jwks(body)
            except Exception as e:  # a failed fetch keeps the last good keys
                reason = str(e) if isinstance(e, ValueError) else type(e).__name__
                _log(f"key fetch for {self.label} failed: {reason}")
                return False
            self.store.replace(keys, self.clock())
            return True

    def early_fetch_allowed(self) -> bool:
        return self.last_attempt is None or self.clock() - self.last_attempt >= self.early_gap

    def request_early(self) -> None:
        if self.early_fetch_allowed():
            self._early.set()

    async def run(self) -> None:
        """Runs until cancelled. Nothing inside a round may end it: main.py stops serving if it ever ends."""
        while True:
            try:
                try:
                    await asyncio.wait_for(self._early.wait(), timeout=self.refresh_seconds)
                except TimeoutError:
                    pass
                self._early.clear()
                await self.fetch()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                _log(f"key refresh round for {self.label} failed: {type(e).__name__}; trying again")
                await asyncio.sleep(1)


# ----- settings -----
@dataclass
class Issuer:
    label: str
    issuer: str
    audience: str
    application_claim: str
    required_claims: Mapping[str, object]
    max_lifetime: int
    applications: frozenset[str]
    store: KeyStore
    fetcher: KeyFetcher | None = None
    jwks_url: str | None = None
    default_limits: Mapping[str, int] = field(default_factory=dict)
    application_limits: Mapping[str, Mapping[str, int]] = field(default_factory=dict)
    default_max_tokens: int = 1024
    record: Mapping[str, object] = field(default_factory=dict)
    keep_text: frozenset[str] = frozenset()
    reader_grants: Mapping[str, ReaderGrant] | None = field(default=None, repr=False)


def _scheme(url: object) -> str:
    try:
        parts = urllib.parse.urlsplit(url) if isinstance(url, str) else None
        _ = parts.port if parts else None
    except ValueError:
        return ""  # not a well-formed address: refused below with a plain sentence
    return parts.scheme if parts and parts.hostname else ""


def issuer_problems(entry: object, address_problem: Callable[[str], str | None]) -> list[str]:
    """Rules for one issuer entry. address_problem judges a jwks_url (the guard passes its own rule)."""
    if not isinstance(entry, Mapping):
        return ["Each issuer must be a mapping."]
    label = entry.get("label")
    where = f"The issuer {label!r}"
    problems = []
    extra = sorted(str(k) for k in entry if k not in ISSUER_KEYS)
    if extra:
        problems.append(f"{where} has settings this gateway does not accept: {', '.join(extra)}.")
    if not isinstance(label, str) or not LABEL.fullmatch(label):
        problems.append(f"{where}: label must be 1 to 32 lower-case letters, digits or hyphens.")
    plain_http = entry.get("allow_plain_http") is True
    if "allow_plain_http" in entry and not isinstance(entry["allow_plain_http"], bool):
        problems.append(f"{where}: allow_plain_http must be true or false.")
    issuer = entry.get("issuer")
    scheme = _scheme(issuer)
    if scheme != "https" and not (scheme == "http" and plain_http):
        problems.append(f"{where}: issuer must be an https address (http only with allow_plain_http: true).")
    if not isinstance(entry.get("audience"), str) or not entry["audience"]:
        problems.append(f"{where}: audience must be text.")
    has_file, has_url = "jwks_file" in entry, "jwks_url" in entry
    if has_file == has_url:
        problems.append(f"{where} needs exactly one of jwks_file or jwks_url.")
    if has_file and not isinstance(entry["jwks_file"], str):
        problems.append(f"{where}: jwks_file must be a path.")
    if has_url:
        url = entry["jwks_url"]
        url_scheme = _scheme(url)
        if url_scheme != "https" and not (url_scheme == "http" and plain_http):
            problems.append(f"{where}: jwks_url must be an https address (http only with allow_plain_http: true).")
        elif isinstance(url, str):
            reason = address_problem(url)
            if reason:
                problems.append(f"{where}: jwks_url is not on the local network: {reason}.")
    if "jwks_ca_file" in entry and (not has_url or not isinstance(entry["jwks_ca_file"], str)):
        problems.append(f"{where}: jwks_ca_file is a path, and only goes with jwks_url.")
    if entry.get("application_claim") not in APPLICATION_CLAIMS:
        problems.append(f"{where}: application_claim must be one of {', '.join(sorted(APPLICATION_CLAIMS))}.")
    required = entry.get("required_claims", {})
    if not isinstance(required, Mapping) or not all(isinstance(k, str) for k in required):
        problems.append(f"{where}: required_claims must map claim names to values.")
    elif not all(type(v) in (str, int, bool) for v in required.values()):
        problems.append(f"{where}: required_claims values must be text, a whole number or true/false (not empty, lists or maps).")
    lifetime = entry.get("max_token_lifetime_seconds")
    if isinstance(lifetime, bool) or not isinstance(lifetime, int) or not 60 <= lifetime <= 86400:
        problems.append(f"{where}: max_token_lifetime_seconds must be a whole number from 60 to 86400.")
    apps = entry.get("applications")
    if not isinstance(apps, list) or not apps:
        problems.append(f"{where} must list at least one application.")
    elif not all(isinstance(a, str) and APPLICATION_ID.fullmatch(a) for a in apps):
        problems.append(f"{where}: application ids are 1 to 64 letters, digits, dots, underscores or hyphens.")
    elif len(set(apps)) != len(apps):
        problems.append(f"{where} lists an application twice.")
    problems += _limit_problems(entry, where, apps if isinstance(apps, list) else [])
    problems += _record_problems(entry, where, apps if isinstance(apps, list) else [], address_problem)
    return problems


def _record_problems(entry: Mapping, where: str, apps: list, address_problem: Callable[[str], str | None]) -> list[str]:
    """The record keeper's settings (step 4). The environment settings they name are checked by the guard."""
    record = entry.get("record")
    if not isinstance(record, Mapping):
        return [f"{where}: record is required: every platform's calls are recorded."]
    problems = []
    extra = sorted(str(k) for k in record if k not in RECORD_KEYS)
    if extra:
        problems.append(f"{where}: record has settings this gateway does not accept: {', '.join(extra)}.")
    has_file, has_url = "file" in record, "url" in record
    if has_file == has_url:
        problems.append(f"{where}: record needs exactly one of file or url.")
    if has_file:
        path = record["file"]
        if not isinstance(path, str) or not re.fullmatch(r"/records/[A-Za-z0-9._-]{1,100}", path) or ".." in path:
            problems.append(f"{where}: record file must be a plain file name under /records/.")
    plain_http = record.get("allow_plain_http") is True
    if "allow_plain_http" in record and not isinstance(record["allow_plain_http"], bool):
        problems.append(f"{where}: record allow_plain_http must be true or false.")
    if has_url:
        url = record["url"]
        scheme = _scheme(url)
        if scheme != "https" and not (scheme == "http" and plain_http):
            problems.append(f"{where}: record url must be an https address (http only with allow_plain_http: true).")
        elif "?" in url or "#" in url:
            problems.append(f"{where}: record url may not have a query string.")
        else:
            reason = address_problem(url)
            if reason:
                problems.append(f"{where}: record url is not on the local network: {reason}.")
        if not (isinstance(record.get("token_env"), str) and OWN_ENV.fullmatch(record["token_env"])):
            problems.append(f"{where}: record token_env must name a COMPTECH_GW_ setting holding the keeper's token.")
    else:
        for key in ("token_env", "ca_file", "allow_plain_http"):
            if key in record:
                problems.append(f"{where}: record {key} only goes with url.")
    if "ca_file" in record and not isinstance(record["ca_file"], str):
        problems.append(f"{where}: record ca_file must be a path.")
    if not (isinstance(record.get("key_env"), str) and OWN_ENV.fullmatch(record["key_env"])):
        problems.append(f"{where}: record key_env must name a COMPTECH_GW_ setting holding the fingerprint key.")
    if not (isinstance(record.get("key_id"), str) and KEY_ID.fullmatch(record["key_id"])):
        problems.append(f"{where}: record key_id must be 1 to 16 letters, digits, dots, underscores or hyphens.")
    if record.get("on_keeper_failure", "refuse") not in ("refuse", "allow"):
        problems.append(f"{where}: record on_keeper_failure must be refuse or allow.")
    settings = entry.get("application_settings", {})
    if not isinstance(settings, Mapping):
        problems.append(f"{where}: application_settings must map applications to settings.")
    else:
        for app, values in settings.items():
            if app not in apps:
                problems.append(f"{where}: application_settings names {app!r}, which is not a registered application.")
            elif not isinstance(values, Mapping) or not values or not set(values) <= APPLICATION_SETTING_KEYS:
                problems.append(f"{where}: the settings for {app!r} may give only {', '.join(sorted(APPLICATION_SETTING_KEYS))}.")
            elif "keep_text" in values and not isinstance(values["keep_text"], bool):
                problems.append(f"{where}: keep_text for {app!r} must be true or false.")
    return problems


def _limit_value_ok(value: object, top: int = 1_000_000_000) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and 1 <= value <= top


def _limit_problems(entry: Mapping, where: str, apps: list) -> list[str]:
    problems = []
    default = entry.get("default_limits")
    if not isinstance(default, Mapping) or set(default) != set(LIMIT_KEYS):
        problems.append(f"{where}: default_limits must give exactly {', '.join(LIMIT_KEYS)}: no application is unlimited.")
    elif not all(_limit_value_ok(v) for v in default.values()):
        problems.append(f"{where}: each limit is a whole number from 1 to 1000000000.")
    overrides = entry.get("application_limits", {})
    if not isinstance(overrides, Mapping):
        problems.append(f"{where}: application_limits must map applications to limits.")
    else:
        for app, limits in overrides.items():
            if app not in apps:
                problems.append(f"{where}: application_limits names {app!r}, which is not a registered application.")
            elif not isinstance(limits, Mapping) or not limits or not set(limits) <= set(LIMIT_KEYS):
                problems.append(f"{where}: the limits for {app!r} may give only {', '.join(LIMIT_KEYS)}.")
            elif not all(_limit_value_ok(v) for v in limits.values()):
                problems.append(f"{where}: each limit for {app!r} is a whole number from 1 to 1000000000.")
    if "default_max_tokens" in entry and not _limit_value_ok(entry["default_max_tokens"], 1_000_000):
        problems.append(f"{where}: default_max_tokens is a whole number from 1 to 1000000.")
    return problems


def settings_problems(settings: object, address_problem: Callable[[str], str | None]) -> list[str]:
    from gateway.comptech import model_rules

    if not isinstance(settings, Mapping) or set(settings) != {"issuers", "models"}:
        return ["The rules file must hold exactly two sections, issuers and models."]
    issuers = settings["issuers"]
    if not isinstance(issuers, list) or not issuers:
        return ["The rules file must list at least one issuer."]
    problems = model_rules.models_problems(settings["models"])
    for entry in issuers:
        problems += issuer_problems(entry, address_problem)
        if isinstance(entry, Mapping):
            problems += model_rules.issuer_rules_problems(entry, settings["models"])
    records = [e.get("record") for e in issuers if isinstance(e, Mapping) and isinstance(e.get("record"), Mapping)]
    for key in ("file", "url", "token_env", "key_env"):
        values = [r[key] for r in records if key in r]
        if len(set(map(str, values))) != len(values):
            problems.append(f"Each platform needs its own record {key}: records of one platform must never reach another's.")
    labels = [e.get("label") for e in issuers if isinstance(e, Mapping)]
    values = [e.get("issuer") for e in issuers if isinstance(e, Mapping)]
    if len(set(map(str, labels))) != len(labels):
        problems.append("Each issuer needs its own label.")
    if len(set(map(str, values))) != len(values):
        problems.append("Each issuer value (iss) may appear only once.")
    if not problems:
        policy: Final = reader_policy(settings)
        if isinstance(policy, str):
            return [policy]
    return problems


def build_issuers(settings: Mapping, clock: Callable[[], float] = time.monotonic, getter_factory=https_getter,
                  early_gap: float = EARLY_FETCH_GAP_SECONDS) -> dict[str, Issuer]:
    """Issuers by their exact iss. Settings must have passed settings_problems. Loads JWKS files now."""
    trial: Final = reader_policy(settings)
    if isinstance(trial, str):
        raise ValueError(trial)
    issuers: dict[str, Issuer] = {}
    for entry in settings["issuers"]:
        url = entry.get("jwks_url")
        store = KeyStore(max_age=MAX_KEY_AGE_SECONDS if url else None)
        issuer = Issuer(
            label=entry["label"],
            issuer=entry["issuer"],
            audience=entry["audience"],
            application_claim=entry["application_claim"],
            required_claims=dict(entry.get("required_claims") or {}),
            max_lifetime=entry["max_token_lifetime_seconds"],
            applications=frozenset(entry["applications"]),
            store=store,
            jwks_url=url,
            default_limits=dict(entry["default_limits"]),
            application_limits={k: dict(v) for k, v in (entry.get("application_limits") or {}).items()},
            default_max_tokens=entry.get("default_max_tokens", 1024),
            record=dict(entry["record"]),
            keep_text=frozenset(a for a, v in (entry.get("application_settings") or {}).items() if v.get("keep_text")),
            reader_grants=trial.grants if trial is not None else None,
        )
        if url:
            issuer.fetcher = KeyFetcher(issuer.label, url, store, getter_factory(entry.get("jwks_ca_file")), clock, early_gap)
        else:
            store.replace(load_key_file(entry["jwks_file"], reader=trial is not None), clock())
        issuers[issuer.issuer] = issuer
    if trial is not None:
        keys: Final = tuple(_signing_keys(i) for i in issuers.values())
        if len(set(chain.from_iterable(keys))) != sum(map(len, keys)):
            raise ValueError("Every Reader issuer must have its own signing keys.")
    return issuers


def _signing_keys(issuer: Issuer) -> frozenset[bytes]:
    return frozenset(
        jwk.key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
        for jwk in issuer.store.keys.values()
    )


def _check_reader_claims(
    token: str, claims: Mapping[str, object], identity: Identity, grants: Mapping[str, ReaderGrant]
) -> None:
    header, payload, _ = token.split(".")
    if any(decode_reader_json(base64url_decode(part)) is None for part in (header, payload)):
        raise SignInError(401, UNREADABLE)
    iat, exp, nbf = claims["iat"], claims["exp"], claims.get("nbf", claims["iat"])
    if type(iat) is not int or type(exp) is not int or type(nbf) is not int or max(iat, nbf) >= exp:
        raise SignInError(401, "The service token needs a valid time interval.")
    grant: Final = grants.get(identity.name)
    binding: Final = {} if grant is None else {
        "installation": grant.installation, "product": grant.product, "feature": grant.feature,
    }
    expected: Final = {"azp": identity.application, "client_id": identity.application, **binding}
    if any(name in claims and claims[name] != value for name, value in expected.items()):
        raise SignInError(403, "The service token has conflicting application claims.")


def load_settings_file(path: str) -> object:
    """Read the rules file; a repeated key is an error (model_rules.load_strict)."""
    from gateway.comptech.model_rules import load_strict

    return load_strict(path)


# ----- tokens -----
def _same(value: object, expected: object) -> bool:
    """Equal and of the same type: true is not 1, "1" is not 1 (required claims hold text, whole numbers or true/false)."""
    return type(value) is type(expected) and value == expected


class SignIn:
    def __init__(self, issuers: dict[str, Issuer], master_key: str, clock: Callable[[], float] = time.monotonic,
                 wall_clock: Callable[[], float] = time.time) -> None:
        self.issuers = issuers
        self.master_key = master_key.encode()
        self.clock = clock
        self.wall_clock = wall_clock

    def check(self, authorization: list[bytes]) -> Identity:
        try:
            return self._check(authorization)
        except SignInError:
            raise
        except Exception:
            raise SignInError(401, UNREADABLE) from None

    def _check(self, authorization: list[bytes]) -> Identity:
        import hmac

        if not authorization:
            raise SignInError(401, "Sign in: send a token as 'Authorization: Bearer <token>'.")
        if len(authorization) > 1:
            raise SignInError(401, "Send exactly one Authorization header.")
        value = authorization[0]
        if not value.startswith(b"Bearer ") or len(value) <= 7:
            raise SignInError(401, "Sign in: send a token as 'Authorization: Bearer <token>'.")
        raw = value[7:]
        if hmac.compare_digest(raw, self.master_key):
            # The caller gets exactly the answer any unreadable string gets, so nobody can confirm a guess.
            raise SignInError(401, UNREADABLE, log="a caller sent the master key; it is never accepted from callers")
        if len(raw) > MAX_TOKEN_BYTES:
            raise SignInError(401, "The token is larger than 8 KB.")
        token = raw.decode("ascii")

        header = jwt.get_unverified_header(token)
        alg, kid = header.get("alg"), header.get("kid")
        if not isinstance(alg, str) or alg not in ALGORITHMS:
            raise SignInError(401, f"The token's algorithm must be one of {', '.join(sorted(ALGORITHMS))}.")
        if HEADER_KEY_MEMBERS & set(header):
            raise SignInError(401, "The token may not carry its own key or key address.")
        if not isinstance(kid, str):
            raise SignInError(401, "The token must name its key (kid).")
        unverified = jwt.decode(token, options={"verify_signature": False})
        iss = unverified.get("iss")
        if not isinstance(iss, str) or iss not in self.issuers:
            raise SignInError(401, "The token's issuer is not one this gateway trusts.")
        issuer = self.issuers[iss]

        keys = issuer.store.current(self.clock())
        key = keys.get(kid)
        if key is None:
            if issuer.fetcher is not None:
                issuer.fetcher.request_early()
            raise SignInError(401, "The token's key is not one of the issuer's current keys.")
        if key.algorithm_name != alg:
            raise SignInError(401, "The token's algorithm does not match its key.")

        def signed_caller() -> Identity | None:
            """Only for refusals PyJWT raises after the signature has passed: who the issuer signed for."""
            app = unverified.get(issuer.application_claim)
            return Identity(issuer.label, app) if isinstance(app, str) and APPLICATION_ID.fullmatch(app) else None

        try:
            claims = jwt.decode(
                token,
                key=key,
                algorithms=[alg],
                audience=issuer.audience,
                issuer=issuer.issuer,
                leeway=LEEWAY_SECONDS,
                options={
                    "verify_signature": True,
                    "verify_exp": True,
                    "verify_nbf": True,
                    "verify_iat": True,
                    "verify_aud": True,
                    "verify_iss": True,
                    "require": ["exp", "iat", "iss", "aud"],
                    "enforce_minimum_key_length": True,
                },
            )
        except jwt.ExpiredSignatureError:
            raise SignInError(401, "The token has expired.", signed_caller()) from None
        except jwt.ImmatureSignatureError:
            raise SignInError(401, "The token is not valid yet.", signed_caller()) from None
        except jwt.InvalidAudienceError:
            raise SignInError(401, "The token is not meant for this gateway (audience).", signed_caller()) from None
        except jwt.InvalidIssuerError:
            raise SignInError(401, "The token's issuer does not match.", signed_caller()) from None
        except jwt.MissingRequiredClaimError as e:
            claim = e.claim if e.claim in ("exp", "iat", "iss", "aud") else "a required claim"
            raise SignInError(401, f"The token lacks the claim {claim}.", signed_caller()) from None
        except jwt.InvalidSignatureError:
            raise SignInError(401, "The token's signature is not valid.") from None
        except jwt.InvalidTokenError:
            raise SignInError(401, "The token is not valid.") from None

        iat, exp = claims["iat"], claims["exp"]  # PyJWT has checked both are numbers
        application = claims.get(issuer.application_claim)
        well_formed = isinstance(application, str) and APPLICATION_ID.fullmatch(application) is not None
        identity_hint = Identity(issuer.label, application) if well_formed else None
        if exp - iat > issuer.max_lifetime:
            raise SignInError(401, "The token lives longer than this issuer allows.", identity_hint)
        if iat > self.wall_clock() + LEEWAY_SECONDS:
            raise SignInError(401, "The token was issued in the future.", identity_hint)
        if identity_hint is None:
            raise SignInError(401, f"The token lacks a well-formed application claim {issuer.application_claim}.")
        if issuer.reader_grants is not None:
            _check_reader_claims(token, claims, identity_hint, issuer.reader_grants)
        for name, expected in issuer.required_claims.items():
            if name not in claims or not _same(claims[name], expected):
                raise SignInError(401, f"The token's claim {name} does not have the required value.", identity_hint)
        if application not in issuer.applications:
            raise SignInError(403, "This application is not registered with the gateway.", identity_hint)
        return Identity(issuer.label, application)

    def issuer_by_label(self, label: str) -> Issuer:
        return next(i for i in self.issuers.values() if i.label == label)

    def limits_for(self, caller: str):
        """The limits of a caller named label/application."""
        from gateway.comptech.limits import limits_from_settings

        label, application = caller.split("/", 1)
        issuer = self.issuer_by_label(label)
        return limits_from_settings(issuer.default_limits, issuer.application_limits.get(application))

    def default_max_tokens_for(self, caller: str) -> int:
        return self.issuer_by_label(caller.split("/", 1)[0]).default_max_tokens

    def fetchers(self) -> list[KeyFetcher]:
        return [i.fetcher for i in self.issuers.values() if i.fetcher is not None]
