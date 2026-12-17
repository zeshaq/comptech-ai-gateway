# Comptech gateway image (data plane only)

This folder builds the Comptech AI Gateway as a container image that:

- answers **model calls only** (chat, completions, embeddings, the model list, and the health probes);
- holds **no code from `enterprise/`** (BerriAI's commercial licence) and has LiteLLM's paid ("premium") features off;
- runs **offline**: its own connection check refuses every connection outside the private address ranges, and, once the rules file is read, every connection except to the model servers, key sets and record keepers it names (step 6); the guard refuses settings known to open a route out. The tests check every lookup and connection a test run makes. The network the gateway runs on stays the outer guarantee: give it no route out. The image runs uvicorn with `--loop asyncio`, because uvloop opens connections out of the check's sight; the gateway refuses to start on any other event loop.

The plan and its "done when" points are in `docs/comptech/plan-step-1.md`. What we may use from LiteLLM is in `docs/comptech/feature-licences.md`. This is the engineering page; the operator's guide, which names nothing of LiteLLM (the "engine"), is `OPERATING.md`.

**No visible "LiteLLM"** (`docs/comptech/plan-no-litellm-name.md`): the engine's settings are set inside the process (`engine_settings.py`), not in the image; the engine's errors reach callers only as rows of a fixed table, and streams only as frames in OpenAI's shape (`answers.py`); log lines call it "engine" (`logs.py`); record fields and events say `engine_*`; the licence notice (`LICENSE`, `NOTICE`) is in the image at `/app`.

## Files

| File | What it is |
|---|---|
| `main.py` | The entry point. Installs the connection check, runs the guard, loads upstream's `gateway/main.py`, runs the guard again, trims routes, checks once more after start-up (including that uvicorn runs on Python's own event loop), and puts the request filter in front. |
| `egress.py` | The connection check: every connection, datagram (`sendto`, `sendmsg`) and name lookup the process makes is judged. Connections must go to a private address that is not a cloud metadata address, and after start-up has read the rules only to the hosts and ports that `config.yaml` and the rules file name (and loopback); lookups may only ask for the host names the guard approved. Sockets other than internet and unix sockets are refused. Redirects are off in httpx, httpx2 and requests. `COMPTECH_GW_EGRESS_LOG=all` logs allowed connections too. |
| `guard.py` | Checks run before LiteLLM loads and again after. The gateway refuses to start if a LiteLLM licence is offered in any way, enterprise code can be found, the master key is missing or weak, any of the engine's own settings (`LITELLM_*`) is given from outside (engine_settings.py sets them inside the process) or no longer has the value set there, a `.env` file is present, the environment holds a name outside its allow-list (known names and `COMPTECH_GW_*`), the settings file holds anything outside its allow-list or reads the environment other than as `os.environ/COMPTECH_GW_...`, or a model is not a local model server (`hosted_vllm/`) at a local address. |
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
  --sysctl net.ipv4.ip_forward=0 \
  --env-file .env \
  -v /path/to/signin:/signin:ro \
  -e COMPTECH_GW_SIGNIN_FILE=/signin/signin.yaml \
  -e COMPTECH_GW_MODEL_API_BASE=http://<model-server>:8000/v1 \
  -e COMPTECH_GW_MODEL_API_KEY \
  comptech-gw:<tag>
```

The `.env` file holds `COMPTECH_GW_MASTER_KEY` and `COMPTECH_GW_MODEL_API_KEY` (the key the model server expects; at least 32 characters for the step 6 model server). A gateway that joins more than one network refuses to start unless traffic forwarding is off inside its container (`--sysctl net.ipv4.ip_forward=0`; Docker turns it on by default). With one network, as here, the setting does not matter; it is shown so that the command also works on two. A published port like this one needs a network with a route out; the step 6 stack (`model-server/compose.yaml`, below) publishes none.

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

Any other environment setting stops the gateway: only the names the image sets (with their image values for `PATH`, `HOME`, `SSL_CERT_FILE` and `PYTHONPATH`), and `COMPTECH_GW_*` are allowed; no `LITELLM_*` setting may be given from outside. `COMPTECH_GW_*` values must not be references such as `os.environ/...` or `oidc/...`, and the model's key must not be the master key. The model server's host name must resolve, at start-up, to private addresses only, so start the model server first. On Kubernetes, set `enableServiceLinks: false`, or the service variables it adds will stop the gateway; the fixed `KUBERNETES_*` names Kubernetes always adds are allowed. `.env` here is a file on the host that Docker reads; it is never copied into the image, and the guard refuses to start if one is found inside. It must set `COMPTECH_GW_MASTER_KEY` to a random secret of at least 32 characters. To use other settings, mount a file ending in `.yaml` and set `CONFIG_FILE_PATH`; the guard checks it. `COMPTECH_GW_MAX_BODY_BYTES` sets the largest request body (10 MB by default).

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

- Every model call gets a record before it runs (the call waits until the keeper has it) and a final record once it has ended: the time, the application, the model and its kind, the outcome, the status, token counts, cost if known, how long it took, fingerprints of the prompt and the answer, and whether the engine (LiteLLM) named the same application and called the same model (`engine_named_caller`, `engine_model_matches`). `status` is what the caller got. When the engine answered with an error, the final record also holds `error_kind` (the row of the gateway's error table, `answers.py`) and `engine_status` (the engine's own status): a model server's 429, for example, is `status` 502, `engine_status` 429, `error_kind` `model_server_refused`. The outcome and the limits follow `engine_status`.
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
  local-model: {kind: own, host: "10.248.1.20:8000"}   # own: on the bank's own machines (the model server's fixed address)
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
- **LiteLLM calls the checked model:** the gateway refuses to start if LiteLLM loaded any alias, fallback, wildcard or default model, or a model or address override for every call (and if one of those settings can no longer be found, after an upstream merge). Each final record says whether LiteLLM's record names the checked model at that model's host and port (`engine_model_matches`: `true`, `false`, or `null` when the record gives no address, as for some failures). `false` raises an event and stays `false` for that call; a mismatch reported after the final record still raises the event. Within one host and port, LiteLLM's deployment id must be the model's own.
- The rules file is read at start-up, and strictly: a key written twice is an error, not "the last one wins"; aliases (`*name`) are refused; a file that is not UTF-8 or is nested too deeply is refused with a sentence. The gateway checks the very copy it builds the rules from, so a file rewritten during start-up cannot slip through; still, replace the file in one step (write a new file, then rename it). Changing the rules needs a restart.

## The model server (step 6)

The plan is `docs/comptech/plan-step-6.md`. The model server is vLLM (Apache 2.0), in its own container, on a network that only the gateway joins. Its files are in `model-server/` at the top of the repository, not under `gateway/`, so they are not copied into the gateway image.

| File | What it is |
|---|---|
| `model-server/compose.yaml` | The stack: the gateway and the model server, on two internal networks. Needs Docker 28 or later, since older versions may ignore the "isolated" setting without a word. `comptech-gw-models` (10.248.1.0/24) is also isolated: only the gateway (10.248.1.10) and the model server (10.248.1.20) are on it, and the server itself has no address there. `comptech-gw-front` (10.248.0.0/24) is the callers' side: the gateway is at 10.248.0.10, port 4000. No port is published. |
| `model-server/fetch_weights.py` | Downloads exactly the lock file's files (`fetch`), or checks a download (`check`). Standard library only. |
| `model-server/make_lock.py` | Writes the lock file once, from Hugging Face's own record of one revision. Standard library only. |
| `model-server/weights.lock` | The lock file: source, revision, every file with its size and SHA-256, model type, licence. Written after the owner chooses the model; it is the owner's word. |
| `model-server/launch_model.py` | The model server's entry point. At every start, whoever starts it, it checks the key's length and the weights against the lock file, with no network, and only then becomes `vllm serve`. |
| `model-server/key_guard.py` | Loaded into vLLM as a "middleware" (a small piece of code vLLM's web server runs on every request before its own): the key on every route except `GET /health`. |
| `model-server/licences/` | The standard Apache 2.0 and MIT texts that a model's licence file is compared with. |
| `model-server/env.example` | The settings the stack needs in `model-server/.env` (never committed). |

**What the stack guarantees.**

- **Only the gateway reaches the model server**, by its fixed address, never by a name (a container named like it on another network cannot answer instead). Programs on the server and other containers cannot reach it.
- **No route out** for either container. The gateway passes nothing between its two networks (`net.ipv4.ip_forward=0`, checked at start). The front network cannot be isolated, since callers on the server must reach the gateway, so the gateway's own connection check refuses every address that the rules file does not name, the server's own included.
- **A key on every route** of the model server (`COMPTECH_GW_MODEL_API_KEY` in `.env`, at least 32 characters; the model server's entry point stops before vLLM starts otherwise). vLLM's own key setting leaves `/invocations`, `/tokenize`, `/detokenize` and `/metrics` open; `key_guard.py` closes them.
- **The weights are the named ones**, checked at every start of the model server by its entry point, with no network: after `docker compose up`, after a crash and after a reboot alike. Anything else in the volume, such as a folder left by a stopped download, stops it too.
- **The gateway listens on its front address only**, so the model server finds nothing to call on the gateway. The gateway is read-only too, with limits on memory, processor cores and processes.
- **The gateway proves its narrowed connection check at start:** it tries an unlisted private address in a way that sends nothing, stops unless that is refused, and then logs the list it may connect to. A host in the rules file given as a name is looked up once, at start; a later answer with any other address is refused and logged.
- **vLLM runs hardened and pinned:** its image by fingerprint, user 65532, read-only, no extra Linux powers, two scratch folders in memory (`/tmp`, where nothing written can run, and `/jit`, the one place for the GPU code that Triton and vLLM build at start and load; plan-step-6.md, decision 15), its own shared memory, at most 32 GB of memory, 8 processor cores and 85% of the GPU, logs of at most 3 × 10 MB. Prefix caching (shared memory of earlier calls between applications) is off; reading images is off; the model's "thinking" is off; prompts are not logged; no code that came with the weights is run.

**Getting the weights, once** (after the owner's word on the model; plan-step-6.md, decision 1):

```sh
python3 model-server/make_lock.py --repo <owner>/<model> --revision <40 characters> --licence apache-2.0 \
  --out model-server/weights.lock          # prints the lock file's fingerprint for the owner's word
docker volume create comptech-gw-weights
docker network create comptech-gw-fetch-net   # a short-lived network with a route out, for this download only
docker run --rm --name comptech-gw-fetch --network comptech-gw-fetch-net --user 65532 \
  --cap-drop ALL --security-opt no-new-privileges:true \
  -v "$PWD/model-server/fetch_weights.py:/model-server/fetch_weights.py:ro" \
  -v "$PWD/model-server/weights.lock:/model-server/weights.lock:ro" \
  -v "$PWD/model-server/licences:/model-server/licences:ro" -v comptech-gw-weights:/weights \
  --entrypoint /app/.venv/bin/python comptech-gw:<tag> -I /model-server/fetch_weights.py fetch \
  --lock /model-server/weights.lock --dest /weights
docker network rm comptech-gw-fetch-net
```

The volume must be writable by user 65532 the first time (`docker run --rm --name comptech-gw-chown --user 0 -v comptech-gw-weights:/weights --network none --entrypoint chown comptech-gw:<tag> 65532 /weights`). Only the three things the program needs are mounted, never the folder, which holds `.env`.

**Starting the stack** (after the GPU is reachable through CDI, the Container Device Interface: a small file that tells Docker how to hand the GPU to a container; plan-step-6.md, decision 2): copy `model-server/env.example` to `model-server/.env`, fill it in, then from `model-server/` run `docker compose up -d`. Callers on this server use `http://10.248.0.10:4000`. The rules file names the model server as `local-model: {kind: own, host: "10.248.1.20:8000"}`.

**After a driver update.** Docker hands the GPU over using the CDI file `/var/run/cdi/nvidia.yaml`, which names the driver's files by version. NVIDIA's service remakes it at every boot. On this server the part that would remake it right after a driver update cannot start (its limit on file watchers is used up; plan-step-6.md, "The toolkit install"), and this server installs updates by itself. So after a driver update, either reboot, or remake the file once with `sudo systemctl start nvidia-cdi-refresh.service`, then restart the model server (`docker compose restart model` from `model-server/`). Until then the model server may fail to start, with an error naming a missing file; it never falls back to another model.

## Optional synthetic Reader test

See the [plan](../../docs/comptech/plan-document-reader.md) and the
[image test](../../tests/comptech/test_reader_image.py) for a complete
temporary configuration. The default text stack stays unchanged. Never
use the step 6 Compose file or its GPU tests for Reader on shared servers.
The isolated test creates two internal networks and an unrelated peer
network. It uses temporary TLS keys and JWTs, sends the synthetic page
and replaces each server to check that credentials and pixels stay private.
Run only the stand-in with a locally built image

```sh
COMPTECH_GW_IMAGE="comptech-gw:${tag:?set a local image tag}" pytest tests/comptech/test_reader_image.py
```

To include the [signed network trial](../../docs/comptech/plan-document-reader.md#signed-network-results),
point the test at a local Document Reader repository containing commit
`a600ef3`. It verifies the committed files before starting containers
and ignores uncommitted work. Allow about four minutes for the signed
test. It waits for three real quota windows to clear

```sh
COMPTECH_GW_IMAGE="comptech-gw:${tag:?set a local image tag}" \
COMPTECH_GW_READER_REPO="$HOME/comptech-document-reader" \
  python3 -m pytest --confcutdir=tests/comptech tests/comptech/test_reader_image.py -k signed_reader
```

The temporary grant allows 10 requests and 80,000 tokens per rolling
minute and 240,000 tokens per UTC day for each test application. The
test reads the records again after restarting with both grants disabled.
It removes its keys and records on exit. Never reuse these grants for
live traffic

The test gateway serves one `own` model named `reader-synthetic-<revision>`.
The revision is 40 lowercase hexadecimal digits. Match that exact served
name under `hosted_vllm/` and set the base to `https://<private IPv4>:<port>/v1`.
Set `general_settings.disable_model_info_refresh: true` to stop the
engine from probing the model. Omit `api_key` from the model settings.
Only the private client reads `COMPTECH_GW_MODEL_API_KEY` for this trial.
In the rules file, the model's `reader` mapping supplies `revision`,
`certificate_pem` and the SHA-256 of the leaf certificate's DER bytes as
`certificate_sha256`. Use a non-CA leaf with the IP in its subject
alternative names. The gateway verifies the sole served name at startup
and on every response. It checks the certificate on every connection

Use one issuer per installation and product, separate local signing key
sets, 60 to 300 second maximum token lifetimes, required claims
`typ: Bearer` and `service_account: true`, empty default kinds and
file keepers that refuse calls on failure. Each enabled application grants
only this name and kind, leaves text retention off and maps `reader` to
`installation`, `product`, `feature` and `fixtures`. Each fixture key maps
to a nonempty list of approved lowercase SHA-256 hashes of the raw PNGs.
No request reaches the text engine. The private client sends only the
validated model, messages, JSON response format and configured answer cap

The direct client records validated usage once. Ordinary text calls
reconcile engine callbacks by caller and attempt, including late reports.
See [version 3 records](OPERATING.md#the-record-of-every-call) before
updating a consumer

## Test

Tests live in `tests/comptech/`. Use the image's Python version and
dependencies with `pytest`, including `starlette`, `httpx`, `pyyaml`,
`PyJWT` and `cryptography`. Leave `COMPTECH_GW_IMAGE` unset for unit tests

```sh
env -u COMPTECH_GW_IMAGE COMPTECH_UV="$(command -v uv)" pytest tests/comptech
```

For the CPU image tests, name a local build and select the stand-ins
explicitly. Setting `COMPTECH_GW_IMAGE` for the whole directory can launch
the GPU tests on a prepared server

```sh
COMPTECH_GW_IMAGE="comptech-gw:${tag:?set a local image tag}" pytest \
  tests/comptech/test_image.py tests/comptech/test_no_engine_name_image.py \
  tests/comptech/test_model_server_image.py tests/comptech/test_reader_image.py
```

They start containers on an internal Docker network (no route out) with a stub model server, a logging name server and a probe. `test_model_server_image.py` builds the step 6 stack instead (two networks, the stub in vLLM's place), starts `model-server/compose.yaml` itself with `docker compose` (with a second file that renames everything for the test run), and checks that no `datamesh-` container or Docker itself restarted during the run. `test_model_server_gpu.py` runs vLLM with the real model, as the stack file does; it is skipped, with the reason, until the GPU is reachable through CDI, the lock file and the weights volume exist and the vLLM image is present (it never pulls or downloads). Every name begins `comptech-gw-test-`. No host port is used. Each run removes exactly what it made, never by name filter and never with `prune`. Docker's own address pools are used up on this server, so test networks take a small range inside `10.247.0.0/16` (set `COMPTECH_GW_TEST_SUBNET_POOL` to change it).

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
