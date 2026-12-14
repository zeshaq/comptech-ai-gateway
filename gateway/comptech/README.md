# Comptech gateway image (data plane only)

This folder builds the Comptech AI Gateway as a container image that:

- answers **model calls only** (chat, completions, embeddings, the model list, and the health probes);
- holds **no code from `enterprise/`** (BerriAI's commercial licence) and has LiteLLM's paid ("premium") features off;
- runs **offline**: its own connection check refuses every connection outside the private address ranges, and the guard refuses settings known to open a route out. The tests check every lookup and connection a test run makes. The network the gateway runs on stays the outer guarantee: give it no route out. The image runs uvicorn with `--loop asyncio`, because uvloop opens connections out of the check's sight; the gateway refuses to start on any other event loop.

The plan and its "done when" points are in `docs/comptech/plan-step-1.md`. What we may use from LiteLLM is in `docs/comptech/feature-licences.md`.

## Files

| File | What it is |
|---|---|
| `main.py` | The entry point. Installs the connection check, runs the guard, loads upstream's `gateway/main.py`, runs the guard again, trims routes, checks once more after start-up (including that uvicorn runs on Python's own event loop), and puts the request filter in front. |
| `egress.py` | The connection check: every connection, datagram (`sendto`, `sendmsg`) and name lookup the process makes is judged. Connections must go to a private address that is not a cloud metadata address; lookups may only ask for the model hosts the guard approved. Sockets other than internet and unix sockets are refused. Redirects are off in httpx, httpx2 and requests. `COMPTECH_GW_EGRESS_LOG=all` logs allowed connections too. |
| `guard.py` | Checks run before LiteLLM loads and again after. The gateway refuses to start if a LiteLLM licence is offered in any way, enterprise code can be found, the master key is missing or weak, an offline setting is not exactly `true`, `LITELLM_MODE` is not `PRODUCTION`, a `.env` file is present, the environment holds a name outside its allow-list (known names and `COMPTECH_GW_*`), the settings file holds anything outside its allow-list or reads the environment other than as `os.environ/COMPTECH_GW_...`, or a model is not a local model server (`hosted_vllm/`) at a local address. |
| `allowlist.py` | The exact paths the gateway answers. |
| `request_filter.py` | The outermost layer, at every request (answering 503 until the start-up checks have passed): allowed paths and methods only, no websockets or query strings, a short list of request and answer headers, and for model calls a JSON body checked by `body_rules.py`. LiteLLM gets a fresh copy of what was checked. |
| `body_rules.py` | The allow-list for model-call bodies, value by value: standard OpenAI fields, text-only messages, function tools only, and `model` must be text. |
| `model_rules.py` | The model-rules check (step 5): each model's kind and host, each platform's approved models, each application's allowed kinds and models; the strict YAML loader. |
| `checks.py` | Checks on what LiteLLM actually loaded, run at the end of start-up: the settings file, the models, their addresses and hosts, paid features off, no database, cache, Redis or named logging callbacks, and no setting that would let LiteLLM call another model (aliases, fallbacks, wildcards). |
| `image-packages.txt` | The packages the image must hold. A test and `check-reproducible.sh` compare the image with it. |
| `config.yaml` | Default settings: one local model, no hosted model, telemetry off. No secrets. |
| `Dockerfile`, `Dockerfile.dockerignore` | The image. The ignore file lets in only `gateway/` and `litellm/`, so `enterprise/` and `.env` files never reach the build. |
| `apk-packages.txt` | System packages, with fixed versions. |
| `requirements.txt` | Python packages with hashes, made from `uv.lock` by `make_requirements.py`. Never edit by hand. |
| `make_requirements.py` | Makes `requirements.txt`: the `proxy` extra plus `prisma` (Apache 2.0, which LiteLLM imports even with no database), without `litellm-enterprise`. |
| `check-reproducible.sh` | Builds twice without cache and compares the contents. Slow; run by hand. |

## Build

From the repository root:

```sh
docker build -f gateway/comptech/Dockerfile -t comptech-gw:$(git rev-parse --short HEAD) .
```

The build needs the internet (it downloads packages). The running image does not.

## Run (by hand, on this shared server)

Pick a free port from 4000 to 4009 first (`ss -ltn`), never one from 8300 to 8449. Bind to 127.0.0.1 only. Keep the master key in a `.env` file that is never committed:

```sh
docker run --rm --name comptech-gw-manual -p 127.0.0.1:4000:4000 \
  --env-file .env \
  -v /path/to/signin:/signin:ro \
  -e COMPTECH_GW_SIGNIN_FILE=/signin/signin.yaml \
  -e COMPTECH_GW_MODEL_API_BASE=http://<model-server>:8000/v1 \
  -e COMPTECH_GW_MODEL_API_KEY=none \
  comptech-gw:<tag>
```

## Sign-in (step 2)

Callers are applications. Each sends a token from an OpenID Connect issuer in `Authorization: Bearer <token>`. The master key is never accepted from callers; it stays inside the gateway.

The sign-in file (`COMPTECH_GW_SIGNIN_FILE`) lists the issuers. Each platform (for example DataMesh and digidoc) gets its own entry, so its callers are kept apart:

```yaml
issuers:
  - label: platform-a                       # letters, digits, hyphens; unique
    issuer: https://idp.platform-a.svc/realms/main   # the token's exact "iss"
    audience: comptech-gateway              # must appear in the token's "aud"
    jwks_file: /signin/platform-a-jwks.json # the issuer's public keys (offline); or:
    # jwks_url: https://idp.platform-a.svc/realms/main/protocol/openid-connect/certs
    # jwks_ca_file: /signin/bank-ca.pem     # the certificate authority for that address
    application_claim: azp                  # azp (Keycloak) or client_id
    required_claims: {}                     # extra claims that must match exactly
    max_token_lifetime_seconds: 3600
    applications: [report-writer, sql-helper]
```

- A token must pass: a signature with one of the issuer's keys (RSA of at least 2048 bits, or EC; never `none` or a shared secret), the exact issuer, the gateway's audience, an expiry and issue time with at most 60 seconds' clock difference, a lifetime no longer than the issuer allows, and a registered application. Each refusal is a plain sentence: 401, or 403 for an application that is not registered.
- Keys from a file need a restart when the issuer rotates its keys. Keys from an address (local network only) are fetched at start-up, every 5 minutes, and early when a token names an unknown key (at most once a minute). If the issuer is down, the last good keys are used for up to an hour.
- `jwks_url` must use `https`, or `http` only with `allow_plain_http: true` written in the file, a recorded choice: anyone who can answer that name could then issue tokens.
- **Keycloak:** register service-account clients only, give each an audience mapper for the gateway's audience, and keep `application_claim: azp`. Keycloak also sets `azp` for people who sign in through a client, so where a realm has people signing in, add a `required_claims` entry that only service accounts carry. Adding `typ: Bearer` to `required_claims` also refuses Keycloak's ID tokens. Keycloak's encryption key (`use: enc`) in its key set is skipped.
- **Key sets:** each signing key must name its algorithm (`alg`), one of RS256/384/512, PS256/384/512, ES256 or ES384. A signing key without `alg` (for example from Microsoft Entra ID) or with another algorithm (such as ES512 or EdDSA) makes the whole set refused; publish a key set that fits, or ask for this to be widened as a recorded decision.
- **Refusals** are logged as `comptech-gateway: refused (<status>) caller=<label/application>: <reason>`, naming the caller only once the token's signature has passed. The reason is fixed wording, in printable characters, cut short: nothing a caller sends (field names, claims, tokens) reaches the log. A caller who sends the master key gets exactly the answer any unreadable string gets; only the log says why.
- `COMPTECH_GW_SIGNIN_EARLY_FETCH_SECONDS` (1 to 3600, default 60) sets the shortest gap between early key fetches.
- LiteLLM sees each call as an ordinary, non-admin identity named `label/application` (for example `platform-a/report-writer`), through our sign-in hook (`signin_hook.py`).

Any other environment setting stops the gateway: only the names the image sets (with their image values for `PATH`, `HOME`, `SSL_CERT_FILE` and `PYTHONPATH`), `LITELLM_MASTER_KEY` and `COMPTECH_GW_*` are allowed. `COMPTECH_GW_*` values must not be references such as `os.environ/...` or `oidc/...`, and the model's key must not be the master key. The model server's host name must resolve, at start-up, to private addresses only, so start the model server first. On Kubernetes, set `enableServiceLinks: false`, or the service variables it adds will stop the gateway; the fixed `KUBERNETES_*` names Kubernetes always adds are allowed. `.env` here is a file on the host that Docker reads; it is never copied into the image, and the guard refuses to start if one is found inside. It must set `LITELLM_MASTER_KEY` to a random secret of at least 32 characters. To use other settings, mount a file ending in `.yaml` and set `CONFIG_FILE_PATH`; the guard checks it. `COMPTECH_GW_MAX_BODY_BYTES` sets the largest request body (10 MB by default).

## Limits (step 3)

Every registered application has three limits, set per issuer in the sign-in file, with optional settings per application:

```yaml
    default_limits:                 # required: no application is unlimited
      requests_per_minute: 60
      tokens_per_minute: 20000
      tokens_per_day: 500000        # the UTC day
    default_max_tokens: 1024        # written into calls that give no answer limit
    application_limits:
      sql-helper: {tokens_per_day: 2000000}
```

- Requests are counted at sign-in, before the request is read. Refused calls are not counted.
- Each call reserves an estimate of its tokens (its size in bytes divided by 2, plus its answer limit times `n` or `best_of`, times the number of prompts). A call that gives no answer limit gets `default_max_tokens` written in; `max_tokens` and `max_completion_tokens` go up to 1,000,000; when both are given, the larger is reserved. The real count, from LiteLLM's own record of the call, replaces the estimate once it is above zero. A count of zero never lowers the charge. A call with no count keeps its estimate for the minute; for the day too, unless no model work was possible (a refusal such as 400 or 429, or a model-server failure, 5xx); calls that keep it raise a `usage_unreported` event. A cancelled completions stream, or a server that leaves out usage, is therefore charged its whole estimate: set a realistic `max_tokens`.
- LiteLLM's own retries are off: a caller that wants a retry sends the call again, and it is counted again.
- A refusal is HTTP 429, type `rate_limit_error`, with a plain sentence and `Retry-After` in seconds. A call bigger than a whole limit is told so, without `Retry-After`.
- Each refusal is an event line, `comptech-event: {...}`: the first of a burst at once, later ones folded and counted in a closing event. Step 4 sends events to the record keeper.
- **One process.** Counts live in the gateway's memory: a container started with `--workers` stops. Run one copy per platform; several copies, or a restart, do not share or keep counts (open points in `docs/comptech/plan-step-3.md`).

## The record of every call (step 4)

Each platform names its own record keeper in the sign-in file:

```yaml
    record:
      file: /records/platform-a.jsonl            # a file on a volume mounted at /records; or:
      # url: https://records.platform-a.svc/v1/entries, with token_env (and ca_file, or allow_plain_http: true)
      key_env: COMPTECH_GW_RECORD_KEY_PLATFORM_A  # the fingerprint secret, at least 32 characters
      key_id: k1
      on_keeper_failure: refuse                   # or allow: a recorded choice
    application_settings:
      report-writer: {keep_text: false}           # true only where a bank turns text keeping on
```

- Every model call gets a record before it runs (the call waits until the keeper has it) and a final record once it has ended: the time, the application, the model and its kind, the outcome, the status, token counts, cost if known, how long it took, fingerprints of the prompt and the answer, and whether LiteLLM named the same application.
- If the keeper cannot take the record before a call, the call is refused with 503 and its limits are given back (unless `on_keeper_failure: allow`). If final records cannot be written for 60 seconds (or 1,000 or 50 MB wait), that platform's calls are refused until they are written; other platforms and the health probes are not affected.
- Calls refused after sign-in, and events (limit refusals, calls with no count), go to the same keeper. Each entry has a unique id (`<start-up id>-<platform label>-<number>`), sent to an HTTP keeper as `Idempotency-Key`: the keeper must store an id once. Call numbers count per platform and restart at 1 with each start; read them with `start_up_id`. Each start and shutdown is noted; a `keeper_check` note tests a keeper after a failed write-ahead record. A write-ahead record that timed out may still arrive later, before or after its `refused (keeper_unavailable)` final record.
- **Fingerprints** are keyed hashes (version 1, defined in `fingerprint.py`): the same text gives the same fingerprint, but the text cannot be read back. To match a text later: `python -m gateway.comptech.fingerprint --key-env COMPTECH_GW_RECORD_KEY_PLATFORM_A --key-id k1 --application report-writer --field prompt --kind chat < body.json`.
- The file keeper writes one JSON line per entry, flushed to disk, mode 0600, and reopens the file if it was rotated. Mount a `comptech-gw-` volume at `/records`: the gateway refuses to start without one.
- Stopping: calls still running 20 seconds after a stop get a `gateway_stopped` final record; give the container platform a stop grace period of at least 60 seconds (`docker stop -t 60`, or `terminationGracePeriodSeconds: 60`): 20 for calls, 10 for writing what waits, and room to spare.
- LiteLLM's warnings and errors are logged without their text (it can quote prompts or addresses): only where they happened and the error's type. uvicorn's own start-up messages are kept, without tracebacks; its access lines leave out the caller's address and any query string.
- LiteLLM's retries and its cooldown after failures are off: with one local model, a cooldown would only turn a model outage into "rate limit" answers.

## The model rules (step 5)

The rules file (the sign-in file, `COMPTECH_GW_SIGNIN_FILE`) also says which models each application may call. A top-level `models` section gives every model in `config.yaml` its kind and the host and port of its address:

```yaml
models:
  local-model: {kind: own, host: "vllm:8000"}      # own: on the bank's own machines
  # relay-model: {kind: hosted, host: "relay.models.svc:8000"}   # hosted: an outside company, through a relay
issuers:
  - label: platform-a
    # ... sign-in, limits and record settings as above ...
    models: [local-model]                   # required: this platform's approved models
    default_model_kinds: [own]              # required; [] means "feeds no model"; never hosted
    application_settings:
      report-writer: {model_kinds: [own], models: [local-model]}   # both optional: narrow the platform's
      batch-loader: {model_kinds: []}       # registered as feeding no model
```

- **Kinds are a setting.** A relay on the local network can front a hosted model, so the address cannot tell. The gateway refuses to start unless every model in `config.yaml` has a kind and a host here, and each model's address (after its environment setting is read) has that host name and port (80 or 443 when the address gives none; an IPv6 address in brackets, `[fd00::5]:8000`). Re-pointing a model in `config.yaml` or its environment alone therefore stops the gateway: change both together. One host name may not carry both kinds, on any port.
- **Each platform has its own approved models.** An application may call the models on its platform's list (or its own narrower list) whose kind it may use. Everything else is refused with HTTP 403, type `permission_error`, before any limit is reserved and before anything reaches the model: a model of a kind it may not use (the sentence names the kind), and, with one sentence for every case, a model off its list, another platform's model, or a name that is no model. An application that may call no model is refused before its body is read.
- **Hosted models are switched off** until personal-data masking is built: `hosted` cannot be a default and cannot be given to any application. DataMesh's register maps on as none → `[]`, own → `[own]`, and, for now, hosted → `[own]`.
- **Every refusal is recorded** in the platform's keeper (reason `no_models_allowed`, `model_kind_not_allowed` or `model_not_approved`), with the model and its kind when it is one of the platform's models, never a caller's own text; folded per caller, reason and model. The log line names the caller, the reason and such a model.
- **`GET /v1/models`** is answered by the gateway itself: only the models the calling application may call.
- **The start note** in each keeper lists that platform's models (kind and host) and every application's kinds and allowed models.
- **LiteLLM calls the checked model:** the gateway refuses to start if LiteLLM loaded any alias, fallback, wildcard or default model, or a model or address override for every call (and if one of those settings can no longer be found, after an upstream merge). Each final record says whether LiteLLM's record names the checked model at that model's host and port (`litellm_model_matches`: `true`, `false`, or `null` when the record gives no address, as for some failures). `false` raises an event and stays `false` for that call; a mismatch reported after the final record still raises the event. Within one host and port, LiteLLM's deployment id must be the model's own.
- The rules file is read at start-up, and strictly: a key written twice is an error, not "the last one wins"; aliases (`*name`) are refused; a file that is not UTF-8 or is nested too deeply is refused with a sentence. The gateway checks the very copy it builds the rules from, so a file rewritten during start-up cannot slip through; still, replace the file in one step (write a new file, then rename it). Changing the rules needs a restart.

## Test

Tests live in `tests/comptech/`. Unit and repository tests need only Python with `pytest`, `starlette`, `httpx` and `pyyaml`:

```sh
COMPTECH_UV=$(which uv) pytest tests/comptech
```

The image tests run when `COMPTECH_GW_IMAGE` names a built image:

```sh
COMPTECH_GW_IMAGE=comptech-gw:<tag> pytest tests/comptech
```

They start containers on an internal Docker network (no route out) with a stub model server, a logging name server and a probe. Every name begins `comptech-gw-test-`. No host port is used. Each run removes exactly what it made, never by name filter and never with `prune`. Docker's own address pools are used up on this server, so test networks take a small range inside `10.247.0.0/16` (set `COMPTECH_GW_TEST_SUBNET_POOL` to change it).

## Remaking `requirements.txt`

After `uv.lock` changes (for example after an upstream merge):

```sh
python gateway/comptech/make_requirements.py "$(which uv)" > gateway/comptech/requirements.txt
```

`test_requirements_match_lock` fails until this is done. Then rebuild and remake the package list:

```sh
docker run --rm --name comptech-gw-pkglist --network none --user 0 \
  -v "$PWD/tests/comptech/support:/support:ro" --entrypoint /app/.venv/bin/python \
  comptech-gw:<tag> /support/list_packages.py > gateway/comptech/image-packages.txt
```
