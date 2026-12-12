# Plan: step 2, sign-in per application

Written on 12 December 2026, after step 1 was finished (`ac15b6ac74`). Status: **draft. Under the owner's standing rule, the recommended choices below are taken on the owner's behalf, the plan is reviewed by Fable, and then built.**

The contract is `datamesh-integration.md`, section "2. Sign-in per application". What we may use is in `feature-licences.md`: LiteLLM's built-in JWT sign-in is a paid feature, so we write our own.

Words used here:

- **Token:** a signed JSON Web Token (JWT) that an application gets from an **OpenID Connect issuer** (DataMesh's Keycloak when joined; any standard issuer standalone) and sends in the `Authorization: Bearer …` header.
- **JWKS:** the issuer's published public keys ("JSON Web Key Set"), used to check a token's signature.
- **Claim:** a named value inside a token, such as `iss` (issuer), `aud` (audience), `exp` (expiry) or `azp` (the application the token was issued to).

## What is there after step 1

- The request filter (`gateway/comptech/request_filter.py`) refuses a call before reading its body unless `Authorization` is exactly `Bearer <master key>`. Callers therefore hold the master key today. The contract forbids that.
- The connection check (`egress.py`) allows connections only to private addresses, and name lookups only for approved hosts.
- The guard (`guard.py`) allows only listed environment names and settings.

## The approach (recommended, taken)

**Sign-in happens in our request filter, not in LiteLLM.** After a token is checked, the filter replaces the caller's `Authorization` with the master key before LiteLLM sees the request, and keeps the application's identity for later steps (limits, the call record, the model rules). Callers never hold the master key; a caller who sends it is refused.

Why this and not LiteLLM's `custom_auth` hook:

- Our filter already refuses before any body is read; a token check fits there.
- LiteLLM's custom sign-in path has traps (`feature-licences.md`, section 1): it skips the model allow-list and budgets unless switched back on, its per-key limits need an `api_key`, and per-key budgets are not checked on it at all.
- Steps 3 to 5 (limits, the call record, the model rules) can then live in the same layer, with one identity, independent of LiteLLM's key database.

**Several issuers, each kept apart.** The gateway serves DataMesh and digidoc, and their callers must be kept apart. Each issuer is listed with its own expected `iss`, audience, keys, application claim and a short label. An application's identity is the pair (issuer label, application id), so the same id from two issuers is two applications.

**Registered applications only.** A valid token from a known issuer is not enough: the application id must be listed for that issuer. An unknown application is refused (403).

**Keys from a file or from the issuer.** For each issuer, the keys come either:

- from a JWKS file mounted into the container (fully offline; the default), or
- from the issuer's JWKS address, which must be on the local network. It is fetched at start-up and again when a token names an unknown key, at most once a minute. The guard checks the address like a model address, approves its host for lookup, and the connection check still judges every connection.

## Settings

A new file, named by `COMPTECH_GW_SIGNIN_FILE` (YAML, checked by the guard with an allow-list):

```yaml
issuers:
  - label: datamesh                 # short name, letters and hyphens
    issuer: https://keycloak.datamesh.svc/realms/datamesh   # the exact "iss"
    audience: comptech-gateway      # must appear in "aud"
    jwks_file: /config/datamesh-jwks.json    # or: jwks_url: http://keycloak.datamesh.svc/...
    application_claim: azp          # the claim naming the application
    applications: [bi-assistant, sql-helper]
```

Rules the guard enforces on this file: only these keys; labels unique; `issuer` an `https` or `http` address; exactly one of `jwks_file` or `jwks_url`; a `jwks_url` on the local network (same rule as model addresses); at least one application; application ids plain text.

## What a token must pass

In this order, with a plain sentence for each refusal:

1. A `Bearer` token in `Authorization`, of reasonable size (at most 8 KB). Otherwise 401.
2. Its header names an algorithm on a short list: `RS256`, `RS384`, `RS512`, `PS256`, `ES256`, `ES384`. Never `none`, never an `HS*` algorithm (which would let a public key be used as a shared secret). Otherwise 401.
3. Its unverified `iss` names a configured issuer. Otherwise 401.
4. Its `kid` names a key in that issuer's set, and the signature checks with that key. Otherwise 401.
5. `iss` equals the configured value exactly; `aud` contains the configured audience; `exp` is in the future and `nbf`/`iat` are not in the future, with at most 60 seconds' leeway; `exp` is required. Otherwise 401.
6. The application claim is present and is a string. Otherwise 401.
7. The application is registered for that issuer. Otherwise 403.

Checks use PyJWT (MIT, already in the image) with explicit algorithms, required claims and audience; nothing is decoded "unverified" except to choose the issuer and key.

## "Done when" points

1. **Callers sign in with tokens.** A valid token from a configured issuer, for a registered application, reaches the model; LiteLLM sees the master key, the caller never does.
2. **Every check refuses.** Each failure in "What a token must pass" gives its own 401 or 403 with a plain sentence, before the body is read.
3. **The master key is refused from callers.**
4. **Issuers are kept apart.** A token signed by one issuer's key is refused when it claims another issuer; the same application id under two issuers is two identities; an application registered for one issuer is unknown to the other.
5. **Keys work offline and from the local network.** A JWKS file works with no network; a JWKS address on the local network is fetched at start-up and on an unknown key (rate-limited); a JWKS address outside the local network stops start-up.
6. **The identity reaches later steps.** The filter hands the identity (issuer label, application id) to the next layer, and it appears in the start-up and refusal logs without any token text.
7. **Written down and reviewed.** README, BRANDING.md and this plan's results are current; a Fable review at `xhigh` of the sign-in code.

## Tests

The tests make their own key pairs and tokens; no outside issuer is needed.

| Point | Test |
|---|---|
| 1 | Image: a token for a registered application gets the stub's reply (200). The stub records the `Authorization` header it receives: it is the model's own key, never the caller's token and never the master key. |
| 2 | Unit: one test per refusal: no header, not Bearer, oversized, `alg: none`, `HS256` signed with the public key, unknown issuer, unknown `kid`, bad signature, wrong `iss`, missing or wrong `aud`, expired, `nbf` in the future, no `exp`, missing or non-string application claim, unregistered application. A `receive` that fails if called proves the body is not read. Image: a few of these end to end. |
| 3 | Unit and image: `Bearer <master key>` gets 401. |
| 4 | Unit: two issuers with their own keys; cross-signed tokens refused; identities differ. |
| 5 | Unit: JWKS file loading and errors. Image: a small JWKS server on the internal test network; unknown `kid` triggers one refetch, not more than once a minute; a public `jwks_url` stops start-up (guard). |
| 6 | Unit: the identity is passed on in the ASGI scope; logs hold no token text. |

## Tasks

1. Write the unit tests for the token checks (`tests/comptech/test_signin.py`) and the settings rules.
2. Write `gateway/comptech/signin.py`: settings loading, key sets (file and address), token checks, identity.
3. Extend the guard for `COMPTECH_GW_SIGNIN_FILE` and its rules; approve `jwks_url` hosts for lookup.
4. Change the request filter: token check in place of the master-key check; swap `Authorization` to the master key; refuse the master key from callers; put the identity in the ASGI scope (`scope["state"]["comptech_identity"]`).
5. Image tests with a JWKS server on the test network.
6. README, BRANDING.md, `feature-licences.md` (PyJWT and `cryptography` licences noted).
7. Fable review at `xhigh`; fix; commit and push.

## Risks

- **Clock skew** between the issuer and the gateway: 60 seconds' leeway; refusals say "expired" plainly.
- **Key rotation:** a new `kid` triggers one refetch (address mode); in file mode the file must be updated and the gateway restarted. Written down in the README.
- **The master key stays a single internal secret** for LiteLLM; it never leaves the gateway, and the guard already keeps it out of model keys.
- **Token size and parsing cost:** capped at 8 KB before any parsing; signature checks are fast, but run off the event loop if profiling shows a need.
- **Step 3 depends on this identity.** The identity format is fixed now, `(issuer label, application id)`, so limits and records can key on it.

## Not in step 2

Limits (step 3), the call record (step 4), the model rules per application (step 5). Token revocation lists and token introspection are not used: short-lived tokens and the issuer's own controls are the standard approach.
