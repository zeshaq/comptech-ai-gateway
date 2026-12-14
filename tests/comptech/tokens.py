"""Test-only keys and tokens: the tests act as their own OpenID Connect issuers."""

import functools
import json
import time
from pathlib import Path

import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

AUDIENCE = "comptech-gateway"


@functools.cache
def rsa_key(name: str = "a", bits: int = 2048):
    return rsa.generate_private_key(public_exponent=65537, key_size=bits)


@functools.cache
def ec_key(name: str = "a"):
    return ec.generate_private_key(ec.SECP256R1())


def public_jwk(private_key, kid: str, alg: str = "RS256") -> dict:
    public = private_key.public_key()
    jwk = (ECAlgorithm.to_jwk(public, as_dict=True) if alg.startswith("ES") else RSAAlgorithm.to_jwk(public, as_dict=True))
    return {**jwk, "kid": kid, "alg": alg, "use": "sig"}


def jwks(*keys: dict) -> dict:
    return {"keys": list(keys)}


def record_key_env(label: str) -> str:
    return "COMPTECH_GW_RECORD_KEY_" + label.upper().replace("-", "_")


def issuer_entry(label: str, issuer: str, jwks_file: str, applications=("report-writer",), **extra) -> dict:
    entry = {
        "label": label,
        "issuer": issuer,
        "audience": AUDIENCE,
        "jwks_file": jwks_file,
        "application_claim": "azp",
        "max_token_lifetime_seconds": 3600,
        "applications": list(applications),
        "default_limits": {"requests_per_minute": 1000, "tokens_per_minute": 1_000_000, "tokens_per_day": 100_000_000},
        "record": {"file": f"/records/{label}.jsonl", "key_env": record_key_env(label), "key_id": "k1"},
        "models": ["local-model"],
        "default_model_kinds": ["own"],
    }
    entry.update(extra)
    return entry


def make_token(private_key, kid: str, issuer: str, *, alg: str = "RS256", app: str = "report-writer",
               claims: dict | None = None, drop: tuple = (), headers: dict | None = None, now: float | None = None) -> str:
    now = time.time() if now is None else now
    payload = {"iss": issuer, "aud": AUDIENCE, "azp": app, "iat": int(now), "exp": int(now) + 600, "sub": "service-" + app}
    payload.update(claims or {})
    for name in drop:
        payload.pop(name, None)
    return jwt.encode(payload, private_key, algorithm=alg, headers={"kid": kid, **(headers or {})})


def models_section(host: str = "stub:8000", **more: dict) -> dict:
    """The rules file's models section: local-model of kind own on host (host and port), plus any more given."""
    return {"local-model": {"kind": "own", "host": host}, **more}


def write_signin(directory: Path, issuers: list[dict], key_sets: dict[str, dict], models: dict | None = None) -> Path:
    """Write key-set files and a sign-in file into directory; return the sign-in file's path.
    key_sets maps a file name to a JWKS document; issuer entries refer to the files by path.
    models is the rules file's models section (models_section() when not given)."""
    import yaml

    directory.mkdir(parents=True, exist_ok=True)
    for name, document in key_sets.items():
        (directory / name).write_text(json.dumps(document))
        (directory / name).chmod(0o644)
    path = directory / "signin.yaml"
    path.write_text(yaml.safe_dump({"issuers": issuers, "models": models if models is not None else models_section()}))
    path.chmod(0o644)
    directory.chmod(0o755)
    return path
