# Operating the Comptech AI Gateway

This guide is for the person or system that runs the gateway. It covers the settings, the rules file, the record of every call, what callers get back, and the model server. How the gateway is built and checked is in `README.md` in this folder.

Words used here:

- **Caller:** an application that calls the gateway, signed in with its own token.
- **Platform:** a system whose applications call the gateway (for example DataMesh or digidoc). Each platform has its own sign-in server, limits, record keeper and approved models.
- **Rules file:** one YAML file that holds each platform's sign-in, limits, record keeper and model rules.
- **Record keeper:** where the record of every call goes: a file on a volume, or an HTTP service.
- **Engine:** the part inside the gateway that passes a checked call to the model server. Operators never set it up: its settings are fixed inside the image.

## Build

From the repository root:

```sh
docker build -f gateway/comptech/Dockerfile -t comptech-gw:$(git rev-parse --short HEAD) .
```

The build needs the internet, to download packages. The running gateway does not.

## Settings

The gateway reads only these settings from its environment. Any other setting stops it, with a sentence that names the setting.

| Setting | What it is |
|---|---|
| `COMPTECH_GW_MASTER_KEY` | A random secret of at least 32 characters, for the gateway's own set-up. It never leaves the gateway, and callers can never use it. |
| `COMPTECH_GW_SIGNIN_FILE` | The rules file's path inside the container, for example `/signin/signin.yaml`. |
| `COMPTECH_GW_MODEL_API_BASE` | The model server's address, for example `http://10.248.1.20:8000/v1`. It must be on the local network. |
| `COMPTECH_GW_MODEL_API_KEY` | The key the model server expects. Never the master key. |
| One key per platform, named in the rules file | The secret for that platform's record fingerprints (`key_env`), and the token for an HTTP record keeper (`token_env`). At least 32 characters each. |
| `COMPTECH_GW_SIGNIN_EARLY_FETCH_SECONDS` | Optional: the shortest gap between early fetches of a sign-in server's keys (1 to 3600; 60 by default). |
| `COMPTECH_GW_MAX_BODY_BYTES` | Optional: the largest request body (10 MB by default). |
| `CONFIG_FILE_PATH` | Set by the image to the gateway's own settings file. Leave it as it is: the gateway checks that file, and stops if this names another. |

Keep secrets in a `.env` file on the host that is never committed. Values must be plain text, never references such as `os.environ/...`.

## Run

One gateway on its own, for trying it out. Pick a free port on 127.0.0.1:

```sh
docker run --rm --name comptech-gw-manual -p 127.0.0.1:4000:4000 \
  --env-file .env \
  -v /path/to/signin:/signin:ro \
  -v comptech-gw-records:/records \
  -e COMPTECH_GW_SIGNIN_FILE=/signin/signin.yaml \
  -e COMPTECH_GW_MODEL_API_BASE=http://<model-server>:8000/v1 \
  comptech-gw:<tag>
```

- **One process.** Limits are counted in the gateway's memory. Do not start it with several workers: it stops.
- **More than one network.** A gateway that joins two networks must not pass traffic between them. Start it with `--sysctl net.ipv4.ip_forward=0`, or it refuses to start.
- **Stopping.** Calls still running 20 seconds after a stop get a "stopped" final record. Give the container at least 60 seconds to stop (`docker stop -t 60`).
- **On Kubernetes,** set `enableServiceLinks: false`. The service settings Kubernetes would otherwise add stop the gateway.

## The rules file

One section lists the models, and one entry per platform says who may sign in and what they may do:

```yaml
models:
  local-model: {kind: own, host: "10.248.1.20:8000"}   # own: on the bank's own machines
issuers:
  - label: platform-a                       # letters, digits, hyphens; unique
    issuer: https://idp.platform-a.svc/realms/main   # the token's exact "iss"
    audience: comptech-gateway              # must appear in the token's "aud"
    jwks_file: /signin/platform-a-jwks.json # the sign-in server's public keys; or jwks_url: https://...
    application_claim: azp                  # azp (Keycloak) or client_id
    required_claims: {}
    max_token_lifetime_seconds: 3600
    applications: [report-writer, sql-helper]
    default_limits:
      requests_per_minute: 60
      tokens_per_minute: 20000
      tokens_per_day: 500000                # the UTC day
    default_max_tokens: 1024                # written into calls that give no answer limit
    models: [local-model]                   # this platform's approved models
    default_model_kinds: [own]              # never hosted
    record:
      file: /records/platform-a.jsonl       # or url: https://records.platform-a.svc/v1/entries, with token_env
      key_env: COMPTECH_GW_RECORD_KEY_PLATFORM_A
      key_id: k1
      on_keeper_failure: refuse
    application_settings:
      report-writer: {keep_text: false, model_kinds: [own], models: [local-model]}
```

- **Sign-in.** Each call carries `Authorization: Bearer <token>` from the platform's sign-in server, for a registered application. A bad token gets 401; an application that is not registered gets 403.
- **Limits.** A call past a limit gets 429. The gateway includes `Retry-After` only when waiting can help
- **Models.** Each model has a kind (`own` or `hosted`) and the host and port of its address. The gateway refuses to start if the address it is given does not match: change both together. Hosted models are switched off for every application. A call for a model the application may not use gets 403.
- **Changes** to the rules file need a restart. Replace the file in one step (write a new file, then rename it).

## The record of every call

- Each model call gets a record before it runs and a final record after it ends: the time, the application, the model and its kind, the outcome, the status, token counts, how long it took, and fingerprints of the prompt and the answer. The prompt's text is kept only for applications with `keep_text: true`.
- **Fingerprints** are keyed hashes: the same text gives the same fingerprint, but the text cannot be read back.
- **What the record says about the engine:** `engine_named_caller` (the engine saw the same application), `engine_prompt_matches` (it sent the checked messages) and `engine_model_matches` (it called the checked model, at that model's address). A `false` raises an event: `engine_named_another_caller` or `engine_called_another_model`.
- **Errors:** a final record keeps the status the caller got (`status`), the error's row in the table below (`error_kind`), and the engine's own status (`engine_status`).
- **Start notes** say `record_version: 3`. Records before 15 December 2026 had other names for the `engine_` fields and events
- If the record keeper cannot take the record before a call, the call is refused with 503 (unless `on_keeper_failure: allow`).

Version 3 separates `reserved_tokens`, `charged_minute_tokens` and
`charged_day_tokens` from reported usage. A cancellation before dispatch
refunds the request and both token charges. After dispatch a timeout or
disconnect keeps the estimate unless the gateway has a valid positive count.
The gateway keeps the original final. For a late text report it appends
`phase: usage_correction` with cumulative amounts. Join on `platform`,
`start_up_id` and `call`. Use the newest amounts once. Never add the
correction to the final. Investigate `conflicting_usage` before changing
a conservative charge. Text corrections expire 630 seconds after the call
ends. A correction belongs to the original UTC day. Once its minute has
expired, only an increase above the previous charge counts in the new
minute. Counts still live in one process and reset on restart

Give each file keeper its own regular file on a private volume. The
gateway opens it for each batch, checks it has a single link, sets mode
`0600` and flushes the write to disk. Symlinks and hard links fail the
write. Verify ownership before starting or rotating a file

## Private Reader test

The shipped settings do not enable images. The separate synthetic test
requires a private HTTPS gateway, a pinned test server, dedicated service
accounts, approved PNG digests and a separate file keeper for each issuer.
Use public signing keys. If a key specifies `key_ops`, its only operation
must be `verify`. Send uncompressed UTF-8 JSON with no extra media parameters
apart from the optional UTF-8 charset

Only the exact chat route accepts the signed page. Never send real pages.
The model server receives the checked page without the caller's token
or metadata. On success compare the two receipt headers with the record
pair. The test model revision identifies a stand-in. It says nothing about
production weights or reading accuracy

The gateway returns 408 for a deadline reached before dispatch, 503 if
busy or unable to record the request and 504 for a model timeout. A
failed TLS handshake gets 502. Before the gateway starts sending the
page body, a failure refunds the request and both token charges. A
timeout after dispatch keeps the reservation unless verified usage is
available. A public `status` of 499 means the caller left. An
`engine_status` of 499 alone means the model server returned that code

Read `outcome` alongside the status. The gateway records `answered`
only after handing the complete response to its HTTP server. A stop or
timeout after the headers can leave a 200 status with no usable body.
Check for `gateway_stopped`, `timed_out` or `caller_left`. The gateway
cannot prove that Reader received or accepted the evidence

To revoke a test application's access, set its `model_kinds` to `[]`,
remove both `models` and `reader`
from its settings, restart with admission closed and check its model list
is empty. See the [Reader plan](../../docs/comptech/plan-document-reader.md)
for quota recovery and rollback

## What callers get back when something fails

Errors from the model server are answered by the gateway itself, from a fixed table. The model server's own text never reaches a caller, because it can hold addresses or echo the prompt.

| `error_kind` | Status | `code` | Sentence |
|---|---|---|---|
| `context_too_long` | 400 | `context_length_exceeded` | The call is too long for the model. Send shorter messages, or ask for fewer answer tokens. |
| `call_not_accepted` | 400 | `invalid_request` | The model server could not accept this call's fields or values. |
| `model_server_refused` | 502 | `model_server_refused` | The model server refused this call. |
| `model_server_timeout` | 504 | `model_server_timeout` | The model server did not answer in time. |
| `model_server_unavailable` | 502 | `model_server_unavailable` | The model server could not be reached, or it failed. |
| `model_server_error` | 502 | `model_server_error` | The model server could not answer this call. |

A model server that refuses a call (401, 404 or 429) gives the caller 502: the fault is between the gateway and the model server, not in the caller's token, path or limits. A stream that breaks part-way ends with one error frame from the same table.

## Logs

- Each refusal is one line: `comptech-gateway: refused (<status>) caller=<platform/application>: <reason>`. Nothing a caller sends reaches the log.
- Warnings and errors from inside the gateway are logged without their text: which part and the kind of error only.
- Events (limit refusals, calls with no token count) are lines starting `comptech-event:`, and also go to the record keeper.
- A line holding `[engine]` should never appear. If one does, report it: it means a line was not worded as it should be.

## The model server

`model-server/compose.yaml` starts the gateway and the model server (vLLM, with one small open model) on two networks of their own. Only the gateway can reach the model server, and neither can reach the internet. Its files and checks are described in `model-server/` and in this folder's `README.md` ("The model server").

To start it: copy `model-server/env.example` to `model-server/.env`, fill it in, then run `docker compose up -d` from `model-server/`. Callers on the same server use `http://10.248.0.10:4000`.

**After an NVIDIA driver update without a reboot,** run `sudo systemctl start nvidia-cdi-refresh.service` once, so Docker can hand the GPU to the model server again.
