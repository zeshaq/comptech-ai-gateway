# Plan: step 2, sign-in per application

Written on 12 December 2026, after step 1 was finished (`ac15b6ac74`). Revised the same day after a Fable review (high effort). Status: **approved under the owner's standing rule to take the recommended choices; being built.**

The contract is `datamesh-integration.md`, section "2. Sign-in per application". LiteLLM's built-in JWT sign-in is a paid feature (`feature-licences.md`, section 1), so we write our own.

Words used here:

- **Token:** a signed JSON Web Token (JWT) that an application gets from an **OpenID Connect issuer** (DataMesh's Keycloak when joined; any standard issuer standalone) and sends in the `Authorization: Bearer …` header.
- **JWKS:** the issuer's published public keys ("JSON Web Key Set"), used to check a token's signature. Each key has a **key id** (`kid`), which a token names in its header.
- **Claim:** a named value inside a token: `iss` (issuer), `aud` (audience: who the token is for), `exp` (expiry time), `nbf` ("not before" time), `iat` (issued-at time), `azp` or `client_id` (the application the token was issued to).
- **Leeway:** a few seconds' allowance for clocks that disagree slightly.
- **ASGI scope:** the record of one request that each layer of the web server passes to the next.

## The approach (recommended, taken)

**Two layers.**

1. **Our request filter checks the token** before any body is read, as today. On success it removes `Authorization` and puts the checked identity, `(issuer label, application id)`, in the request's ASGI scope (`scope["state"]["comptech_identity"]`).
2. **A small sign-in hook of ours inside LiteLLM** (LiteLLM's MIT `custom_auth` setting, `gateway/comptech/signin_hook.py`) reads that identity and returns an ordinary, non-admin LiteLLM identity whose key name is `label/application`. With no identity in the scope it refuses (401).

Why not hand LiteLLM the master key: a master-key call makes the caller LiteLLM's administrator (`litellm/proxy/auth/user_api_key_auth.py:2719-2750`), which skips per-team model rules, and every call would carry one shared name, so LiteLLM's records and token counts could not name the application. With the hook, LiteLLM's records name the application, its per-key limiter can serve step 3, and a call that somehow skipped the filter is refused by LiteLLM too.

The hook's known traps (`feature-licences.md`, section 1) are handled: LiteLLM's own model and budget checks stay off on this path (our filter and later steps do them); the identity always carries a key name, so per-key limits can count; and the hook's settings are on the guard's allow-list with fixed values.

**Several issuers, kept apart.** The gateway serves DataMesh and digidoc. Each issuer is listed with its own `iss`, audience, keys, application claim and a short label. An application's identity is the pair (issuer label, application id), so the same id under two issuers is two applications. A key id that appears under two issuers is only ever looked up within the issuer the token names.

**Registered applications only.** The application id must be listed for that issuer; otherwise 403.

**Keys from a file or from the issuer.** For each issuer, either:

- a JWKS file mounted into the container (fully offline; the default); or
- the issuer's JWKS address, on the local network. Our own fetcher (not PyJWT's `PyJWKClient`, which blocks for up to 30 seconds and has no size cap): one fetch at a time, in a background task, 5-second timeout, 64 KB cap, no redirects, no proxies. It fetches at start-up (start-up stops if the first fetch fails), then every 5 minutes, and early when a token names an unknown key id, at most once a minute, failed fetches included. Each fetch replaces the whole set, so a withdrawn key stops working. If fetches keep failing, the last good set is kept for at most 1 hour; after that every token is refused with a plain sentence. A token waits for no fetch: an unknown key id is refused at once and only schedules the early fetch.
- For `https` addresses, an optional `jwks_ca_file` names the certificate authority for that issuer (a bank's own). Plain `http` is allowed only with `allow_plain_http: true` written in the settings, a recorded choice: anyone who can answer that name on the network could then issue tokens.
- Nothing is ever fetched from the `issuer` value itself.

## Settings

A new file named by `COMPTECH_GW_SIGNIN_FILE` (YAML; the guard checks it with an allow-list):

```yaml
issuers:
  - label: platform-a                       # letters, digits, hyphens; unique
    issuer: https://idp.platform-a.svc/realms/main   # the exact "iss"; unique
    audience: comptech-gateway              # must appear in "aud"
    jwks_file: /config/platform-a-jwks.json # or jwks_url (local network), with jwks_ca_file
    application_claim: azp                  # azp or client_id
    required_claims: {}                     # optional extra exact-match claims
    max_token_lifetime_seconds: 3600        # exp - iat may not exceed this
    applications: [report-writer, sql-helper]
```

Guard rules: only these keys; labels and issuers unique; `issuer` an `https` address (or `http` with `allow_plain_http: true`); exactly one of `jwks_file` or `jwks_url`; a `jwks_url` on the local network (the same rule as model addresses, and its host approved for lookup); `application_claim` one of `azp`, `client_id`; `max_token_lifetime_seconds` from 60 to 86400; at least one application; application ids of letters, digits, `.`, `_`, `-`, at most 64 characters.

**Keycloak note for the README:** `azp` is Keycloak's application claim, but Keycloak also sets it for people who sign in through that client. Register service-account clients only, give them an audience mapper for the gateway's audience, and use `required_claims` (for example a client role) where a realm also has people signing in.

## What a token must pass

In this order, each refusal a plain sentence, before the body is read:

1. Exactly one `Authorization` header, `Bearer` and a token of at most 8 KB. Otherwise 401.
2. The header's `alg`, `kid` and the payload's `iss` are text; `alg` is one of `RS256`, `RS384`, `RS512`, `PS256`, `PS384`, `PS512`, `ES256`, `ES384`; the header carries no key of its own (`jwk`, `jku`, `x5u`, `x5c`). Otherwise 401.
3. `iss` names a configured issuer, and `kid` names a key in that issuer's set. Otherwise 401.
4. The signature checks with that key, whose own `alg` must match the token's.
5. With PyJWT told explicitly: algorithms = the key's own; `issuer` and `audience` always passed; `require` = `exp`, `iat`, `iss`, `aud`; minimum key length enforced; 60 seconds' leeway. `aud` may be text or a list.
6. `exp - iat` at most the issuer's maximum lifetime; `iat` not in the future.
7. The application claim is present and is text; any `required_claims` match exactly.
8. The application is registered for that issuer. Otherwise 403.

Any unexpected error in these checks is a 401, never a 500.

Keys are loaded and checked at start-up and on each fetch: each must have a `kid` (unique within the issuer) and an `alg` from the list; RSA keys at least 2048 bits; only RSA and EC public keys; a key with private parts, a shared-secret key or any other type stops start-up (file) or is refused as a whole set (fetch).

## "Done when" points

1. **Callers sign in with tokens.** A valid token from a configured issuer, for a registered application, reaches the model. LiteLLM sees a non-admin identity named `label/application`; no caller holds or sends the master key.
2. **Every check refuses.** Each failure in "What a token must pass" gives its own 401 or 403 with a plain sentence, before the body is read; no error is a 500.
3. **The master key is refused from callers**, and appears in no answer or log.
4. **Issuers are kept apart.**
5. **Keys work offline and from the local network**, with the fetch rules above (timeouts, cap, refresh, withdrawal, maximum age, rate limit), and a token never waits for a fetch.
6. **The identity reaches LiteLLM** and appears in its record of the call, and in the gateway's refusal log, without any token text.
7. **Written down and reviewed.** README (including the Keycloak note), BRANDING.md, `feature-licences.md` (sign-in route corrected; PyJWT and `cryptography` licences) and this plan's results are current; a Fable review at `xhigh` of the sign-in code.

## Tests

The tests make their own key pairs and tokens; no outside issuer is needed. Times are injected (a clock the test controls), never waited for.

| Point | Test |
|---|---|
| 1 | Image: a registered application's token gets the stub's reply. The stub records the `Authorization` it receives: the model's own key, never the caller's token or the master key. |
| 2 | Unit, one per refusal: no header; two headers; not Bearer; over 8 KB; `alg: none`; `HS256` signed with the public key; header carrying its own key (`jwk`, `jku`, `x5c`); non-text `iss`/`kid`/`alg`; unknown issuer; unknown key id; bad signature; key `alg` differs from token `alg`; wrong `iss`; `aud` missing, wrong, as text, as a list; expired; `nbf` in the future; no `exp`; no `iat`; lifetime too long; `iat` in the future; claim missing or not text; required claim wrong; unregistered application. A `receive` that fails if called proves no body is read. |
| 3 | Unit and image: `Bearer <master key>` gets 401; the master key is in no answer (including errors and streams) or log line. |
| 4 | Unit: two issuers with their own keys; a token signed by one but claiming the other is refused; the same key id under both is looked up per issuer; identities differ. |
| 5 | Unit: key loading rules (private key, shared secret, short RSA, missing or duplicate `kid`, missing `alg`); the fetcher with an injected clock: refresh, early fetch rate limit counting failures, whole-set replacement (a withdrawn key is refused), last-good set kept up to 1 hour then refused. Image: a JWKS server on the internal test network; a hung JWKS server does not delay a valid call; a public `jwks_url` stops start-up. |
| 6 | Image: the identity `label/application` appears in LiteLLM's call record (its standard logging payload), and the refusal log holds no token text. |

## Tasks

1. Unit tests first (`tests/comptech/test_signin.py`, guard rules).
2. `gateway/comptech/signin.py`: settings, key loading, fetcher, token checks, identity.
3. `gateway/comptech/signin_hook.py`: LiteLLM's `custom_auth` hook.
4. Guard: `COMPTECH_GW_SIGNIN_FILE` and its rules; `general_settings.custom_auth` allowed with its one fixed value; `checks.py` updated for the loaded settings.
5. Request filter: the token check in place of the master-key check; identity into the scope; `Authorization` removed.
6. Image tests with a JWKS server on the test network.
7. README, BRANDING.md, `feature-licences.md`.
8. Fable review at `xhigh`; fix; commit and push (the owner's standing instruction of 12 December 2026 is to commit, push and merge without waiting; CLAUDE.md still says the owner decides, and the owner can align it).

## Risks

- **Clock skew:** 60 seconds' leeway; refusals say "expired" plainly.
- **Key rotation:** address mode refreshes every 5 minutes and early on an unknown key id; file mode needs the file updated and a restart (README).
- **Issuer outage:** tokens keep working for up to 1 hour on the last good keys, then stop with a plain sentence.
- **LiteLLM's sign-in hook path** may change in upstream merges; the image tests cover it end to end.

## Not in step 2

Limits (step 3), the call record (step 4), model rules per application (step 5). Token revocation lists and token introspection are not used: short-lived tokens (capped by `max_token_lifetime_seconds`) and the issuer's own controls are the standard approach.

## Results (12 December 2026)

Built as planned. 635 tests pass (unit, repository and image).

- `gateway/comptech/signin.py`: issuers, key sets (file, or a local address with its own fetcher), token checks, identity.
- `gateway/comptech/signin_hook.py`: LiteLLM's `custom_auth` hook, returning a non-admin identity named `label/application`.
- The request filter checks the token before any body is read, removes `Authorization`, and puts the identity in the request's scope. A probe never carries an identity, even a forged one.
- The guard requires the sign-in file and checks it (keys, addresses, rules), allows `custom_auth` only with its one value, and refuses a file that would shadow the hook. After start-up, `checks.py` confirms LiteLLM loaded our hook.

Changes from the plan:

- **Point 6 (the identity in LiteLLM's record of the call):** the identity reaches LiteLLM (the hook is tested in the image, and calls succeed through it), but LiteLLM's record of the call can only be seen once step 4 adds the record keeper. The check moves to step 4.
- Two `Authorization` headers are refused by the sign-in check itself; the image tests cannot send two (urllib joins them), so this is a unit test.

### Fable review at `xhigh` (12 December 2026) and what was done

The review found no token that is wrongly accepted and no way to reach LiteLLM with an identity that was not earned. What it found, and what was done:

| # | Finding | Fix |
|---|---|---|
| 1 | A stock Keycloak key set was refused: Keycloak publishes an encryption key (`use: enc`) beside its signing key. | Keys that are not for signing are skipped (private parts are still refused in any key); a Keycloak-shaped test. Key sets without `alg` (for example Microsoft Entra ID) stay refused; the README says so. |
| 2 | The key-fetch rules were mostly untested: the image test never triggered a fetch; the refresh loop and the getter had no tests. | The early-fetch gap is a setting (`COMPTECH_GW_SIGNIN_EARLY_FETCH_SECONDS`); the image test waits for the early fetch to start, checks a valid call is answered while it hangs, then waits for the logged failure. Unit tests for the loop (early, timer, errors) and the getter against a real local server (size cap, no redirects, timeout, bad certificate file). |
| 3 | A blank required claim matched a missing claim; `true` equalled `1`. | Empty values are refused in the settings; a required claim must be present, of the same type and equal. |
| 4 | Nothing watched the key-refresh task. | Errors inside a round no longer end it; if a task ever ends, the gateway stops serving (503), so the platform restarts it. |
| 5 | The refusal log named nobody; refusals after sign-in were not logged; no test for token text in logs. | Refusals are logged with the caller once the signature has passed; later refusals too; a test that no token text reaches the log. |
| 6 | Wrong advice when the settings file is in `/app`. | The guard says to move the settings file. |
| 7 | Bad addresses and a bad certificate file gave tracebacks. | Plain sentences, checked by the guard. |
| 8 | The master-key refusal confirmed a guess. | The caller gets the same sentence as any bad token; only the log says why. |
| nits | First key fetch ran before other start-up checks; compressed key sets; tasks not awaited; the test folder made too early; stale lines in `feature-licences.md`; ID tokens. | Fetch only when start-up is otherwise sound; `accept-encoding: identity`; tasks awaited at shutdown; the folder made when a stack starts; lines corrected; README suggests `typ: Bearer`. |

Tests: 655 pass.

### Verification review at `xhigh` (12 December 2026) and what was done

Still no token wrongly accepted and no unearned identity. It found one new problem in the previous commit and three partial fixes:

| Finding | Fix |
|---|---|
| The refusal log quoted the caller's own message, which can hold field names from the body: a signed-in caller could forge log lines for another platform's caller, write a 5 MB line, or put token text in the log. A signed `azp` with line breaks was logged too. | Refusals after sign-in are logged with fixed wording only; every log line is printable ASCII, cut short; a caller is named only when its application id is well formed (a malformed one is refused). |
| The master key and an unreadable guess got different sentences. | Both get "The token could not be checked."; a test compares them. |
| Required claims were type-checked at the top level only. | Required claims may hold only text, whole numbers or true/false, matched by type and value. |
| Expired, not-yet-valid and wrong-audience tokens (signature passed) named nobody in the log. | They name the caller the issuer signed for. |
| The loop test passed against the old loop; the watcher had no test. | A test with a clock that fails outside `fetch()`; the watcher moved to `request_filter.stop_when_ended` with tests (it stops serving with a reason, and stays quiet at shutdown). |
| Nits: `²` passed the setting check; a gzip key set was unpacked before the size cap; README named only a missing `alg`; a comment said a log line existed; the 503 after a stopped refresh said "start-up". | Digits only; compressed key sets refused before reading; README lists the algorithms; the line now exists; the 503 gives the real reason. |

Tests: 672 pass. These last fixes were not reviewed again; they are small and covered by tests.

**Step 2 is done**, except point 6's check of LiteLLM's own record of the call, which moves to step 4 (the record keeper).

