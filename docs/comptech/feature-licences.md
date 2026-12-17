# Feature licences: what we may use from LiteLLM

Checked on 12 December 2026, at commit `1b0e38053b`, by reading the code. Reviewed the same day by Fable (read-only, high effort); its corrections are folded in. Line numbers are for that commit; they move when upstream changes, so check again after each upstream merge.

## The three kinds of code

- **Plain MIT code.** Anything outside `enterprise/`. The root `LICENSE` file says so. We may use it.
- **Enterprise code.** Everything under `enterprise/`, which is under BerriAI's commercial licence (`enterprise/LICENSE.md`). We never use it. It reaches Python under **three names**:
  - the package `litellm_enterprise` (the `proxy` extra installs it, `pyproject.toml:88`);
  - the top-level name `enterprise` (`litellm/proxy/hooks/__init__.py:69`; `litellm/proxy/common_utils/callback_utils.py:236`, `:271`, `:300`, `:315`; `litellm/proxy/proxy_server.py:1086-1094`);
  - `litellm.proxy.enterprise`, which is only a link to `../../enterprise` (`proxy_server.py:1088`).
- **Gated MIT code.** MIT code that only works when `premium_user` is true. `premium_user` is true only with a paid BerriAI licence key. We treat gated code as not available.

How `premium_user` is decided: `litellm/proxy/proxy_server.py:1109-1110` calls `LicenseCheck().is_premium()` when the module is first imported. That function (`litellm/proxy/auth/litellm_license.py:100-131`) returns false without a network call **only when `LITELLM_LICENSE` is unset**. An empty value is not the same as unset (`:35`, `:122`): it falls through to `_verify`, which calls `https://license.litellm.ai` (`:32`, `:60-78`, `:124-127`). So any value at all, even an empty one, both risks a paid feature and sends a call off the server.

A licence can also arrive from the settings file, in two ways, and is checked again at start-up:

- `environment_variables.LITELLM_LICENSE` (`proxy_server.py:6506-6508`);
- `general_settings.litellm_license` (`proxy_server.py:7214-7216`);
- the second check at start-up is `proxy_server.py:1486-1487`.

Our gateway must refuse to start if any of these is present, even empty.

How the enterprise package is picked up: MIT code tries to import `litellm_enterprise` in many places. Each import is wrapped in `try … except`, so the gateway still starts when the package is absent. But some MIT features quietly turn off when it is absent (see "logging" below). Example: `proxy_server.py:1097-1106` loads enterprise routes only if the import works.

## Summary

| Feature | Answer | Where |
|---|---|---|
| Built-in JWT sign-in | **Gated.** Refused with 403 without a licence. | `litellm/proxy/auth/user_api_key_auth.py:2251-2264` |
| Built-in OAuth2 token check | **Gated.** | `user_api_key_auth.py:2235-2245`, `litellm/proxy/auth/oauth2_check.py:129-133` |
| Custom sign-in hook (`custom_auth`) | **MIT, not gated.** Use this. | `user_api_key_auth.py:2182-2194`, `proxy_server.py:7097-7099` |
| Per-key requests and tokens per minute | **MIT, not gated.** Counted only if the sign-in sets `api_key`. | `litellm/types/proxy/management_endpoints/request_base.py:39-40`, `litellm/proxy/hooks/parallel_request_limiter_v3.py:849`, `:3709` |
| Per-key budget and budget period | MIT. Our sign-in configuration leaves the built-in spend checks off. See section 2 | `request_base.py:33`, `:42`, `litellm/proxy/auth/auth_checks.py:6667` |
| Tokens per day (`tpd_limit`) | MIT. Applies to batch submissions in this checkout. Ordinary chat calls need separate daily limits | [Batch limiter](../../litellm/proxy/hooks/batch_rate_limiter.py#L270-L310) |
| Per-key budget *per model* (`model_max_budget`) | **Gated.** | `litellm/proxy/management_endpoints/key_management_endpoints.py:8414-8419` |
| Per-key limits per model, per tag | MIT fields, not on the premium list. Not needed now. | `request_base.py:51-54`, `litellm/proxy/_types.py:4567-4588` |
| Logging through our own callback class | **MIT, not gated.** Use this. | `litellm/integrations/custom_logger.py:190-193` |
| The ready-made "generic API" logger | **MIT code, but off without `enterprise/`.** Silently becomes a do-nothing logger. | `litellm/litellm_core_utils/litellm_logging.py:258-275`, `litellm/litellm_core_utils/custom_logger_registry.py:126-150` |
| Logging settings per key (`logging`) | **Gated.** | `_types.py:4597`, `key_management_endpoints.py:2705-2709` |
| Turning callbacks off per request or per key | **Gated.** | `litellm/proxy/litellm_pre_call_utils.py:1281-1284` |
| Request size limit (`max_request_size_mb`) | **Gated.** Silently not checked. | `litellm/proxy/auth/auth_utils.py:1099-1106` |
| IP allow-list (`allowed_ips`) | **Gated.** Start-up fails if set. | `proxy_server.py:7154-7158` |
| Pre-call hooks (`async_pre_call_hook`) | **MIT, not gated.** | `custom_logger.py:417` |
| Model allow-list per key (`models`) | **MIT, not gated.** An empty list means *every* model. Not used: step 5's check is our own code. | `request_base.py:31`, `auth_checks.py:4892`, `:4988`, `:5485` |
| Model access group on a wildcard model | **Gated.** | `key_management_endpoints.py:4989-5007` |
| Presidio masking, switched on for every call | **MIT, not gated.** Needs a separate Presidio service. | `litellm/proxy/guardrails/guardrail_hooks/presidio.py:240`, `:344-362` |
| Presidio (any guardrail) chosen per key | **Gated.** | `_types.py:4591-4592` |
| Guardrails chosen by tag | **Off without `enterprise/`.** Fails with an error. | `litellm/integrations/custom_guardrail.py:1217-1225`, `:1246-1254` |
| Settings sent per request to a guardrail | **Gated.** Ignored with a warning. | `custom_guardrail.py:1314-1322` |
| Built-in pattern filter (`litellm_content_filter`) | **MIT, not gated.** Can mask by regular expression. | `litellm/proxy/guardrails/guardrail_hooks/litellm_content_filter/content_filter.py:216`, `:302-307` |
| The `hosted_vllm` provider (our local model server) | **MIT, not gated.** No `premium_user` check or `litellm_enterprise` import in its folder. | `litellm/llms/hosted_vllm/` |

## Detail, feature by feature

### 1. Sign-in

- **Built-in JWT sign-in is gated.** A JWT (JSON Web Token) is the signed token an OpenID Connect issuer such as Keycloak hands out. With `enable_jwt_auth: true` and no licence, a JWT gets a 403 that says "JWT Auth is an enterprise only feature" (`user_api_key_auth.py:2251-2264`). The code that reads the token is in `litellm/proxy/auth/handle_jwt.py`; it is MIT, but it only runs after that check.
- **The built-in OAuth2 check is gated** too (`user_api_key_auth.py:2235-2245`).
- **The custom sign-in hook is not gated.** The setting `general_settings.custom_auth` names a Python function. `proxy_server.py:7097-7099` loads it. `user_api_key_auth.py:2182-2194` calls it for each request and uses the identity it returns. There is no `premium_user` check on this path. **Step 2 uses it as the second of two layers** (`plan-step-2.md`): our request filter checks the token against the issuer's published keys with the MIT library PyJWT (already a dependency, `pyproject.toml:76`; it needs `cryptography`, Apache 2.0 or BSD), and this hook only reads the checked identity from the request and hands LiteLLM a non-admin identity named after the application. LiteLLM's own model and budget checks stay off on this path; our filter and steps 3 to 5 do them.
- **Two switches affect custom sign-in.** On the plain hook path, `litellm.enable_post_custom_auth_checks` enables [checks on the returned identity](../../litellm/proxy/auth/user_api_key_auth.py#L2182-L2194), including expiry. The [per-key model check inside that function](../../litellm/proxy/auth/user_api_key_auth.py#L4605-L4613) also requires `custom_auth_run_common_checks`. The latter enables [common checks](../../litellm/proxy/auth/user_api_key_auth.py#L3534-L3539). Our gateway leaves both off and enforces expiry, permissions and quotas outside the engine
- When `enterprise/` is installed, it wraps the custom hook (`user_api_key_auth.py:193-201`, `:2162-2181`). Without it, the plain path at `:2182` runs. Our image will not have it.

### 2. Limits per application

- **Requests and tokens per minute per key are MIT and not gated.** The fields are `rpm_limit` and `tpm_limit` (`request_base.py:39-40`). The limiter is `parallel_request_limiter_v3.py` (class at `:849`); it refuses with `ProxyRateLimitError`, which is an HTTP 429 (`:3709`, `litellm/proxy/common_utils/proxy_rate_limit_error.py:129`).
- **Per-key limits** require the native limiter to have a key identity. Our [text hook](../../gateway/comptech/signin_hook.py#L36-L49) supplies the application identity and reservation reference. The [gateway limiter](../../gateway/comptech/limits.py) holds the limits for both text and Reader
- The hooks folder has no `premium_user` check, but `litellm/proxy/hooks/dynamic_rate_limiter_v3.py:134` looks at `LITELLM_LICENSE` directly. We do not use that limiter.
- **A budget and a budget period per key are MIT and not gated** (`max_budget`, `budget_duration`; `request_base.py:33`, `:42`). The check is `virtual_key_max_budget_check` (`auth_checks.py:6667`). (`auth_checks.py:918` is a different check: the budget for the whole gateway, `:909-923`.)
- **An unknown price differs from a zero price.** Our custom sign-in settings skip the common spend checks. When enabled, [confirmed zero pricing](../../litellm/proxy/auth/auth_checks.py#L537-L645) can [skip spend checks](../../litellm/proxy/auth/user_api_key_auth.py#L3975-L3993). Missing pricing does not establish zero cost. A missing or nonpositive estimate can still leave a request [without a monetary reservation](../../litellm/proxy/spend_tracking/budget_reservation.py#L266-L286). Step 3 counts tokens independently of price
- **The native minute limiter reserves tokens.** Its [chat estimate](../../litellm/proxy/hooks/parallel_request_limiter_v3.py#L1256-L1294) counts text and the answer allowance. A key's daily token setting replaces minute controls for that scope on the [batch path](../../litellm/proxy/hooks/batch_rate_limiter.py#L270-L310). The [Reader comparison](litellm-reuse.md#limits) checks ordinary chat requests at both boundaries
- **The budget refusal is HTTP 422 by default, not 429.** `litellm/__init__.py:393` sets `budget_exceeded_status_code = 422`. The contract wants 429. Not relevant now: step 3's own limits answer 429 themselves, and LiteLLM's budgets are not used.
- **Gated:** budgets per model per key (`key_management_endpoints.py:8414-8419`), and putting tags on keys (`:1667-1670`).

### 3. Logging and callbacks

- **Our callback uses the MIT `CustomLogger` interface.** [Startup](../../gateway/comptech/main.py#L165-L171) registers [UsageRecorder](../../gateway/comptech/usage.py) in code for text success and failure reports. Reader accounts for its checked reply directly. Both paths require the gateway's separate record of the attempt before dispatch under the default policy
- **The ready-made "generic API" logger is MIT code but needs `enterprise/` to load.** Its import sits inside the same `try` block as two enterprise imports (`litellm_logging.py:258-275`, and again in `custom_logger_registry.py:126-150`). Without `enterprise/`, `GenericAPILogger` becomes a plain `CustomLogger` that does nothing, and only a debug line says so. We must not rely on it: a record keeper that silently records nothing breaks the "refuse rather than leave unrecorded" rule.
- **Gated:** logging settings per key (`logging` is on the premium list, `_types.py:4597`; enforced at `key_management_endpoints.py:2705-2709`), and turning callbacks off per request or key (`litellm_pre_call_utils.py:1281-1284`).
- **Enterprise only:** PagerDuty and e-mail alerting (`litellm_logging.py:285-298`, `litellm/proxy/utils.py:98-115`).
- **Off without `enterprise/`:** extra request headers copied into the call record (`requester_custom_headers`, `litellm_logging.py:6621-6625`). Our own logger must take what it needs from the request itself.

### 4. Pre-call hooks

- **MIT and not gated.** `CustomLogger.async_pre_call_hook` (`custom_logger.py:417`) runs before each call and may change or refuse it. It was the planned route for step 5, but step 5 does not use it: the model-rules check runs in our own request filter, before LiteLLM is called at all (`gateway/comptech/model_rules.py`, `plan-step-5.md`).
- Some ready-made hooks are gated or enterprise only: Llama Guard, secret detection, LLM Guard, OpenAI moderation, Google moderation, blocked users, banned keywords (`litellm/proxy/common_utils/callback_utils.py:206-324`). We need none of them.

### 5. Model allow-lists

- **The allow-list per key is MIT and not gated.** The field is `models` (`request_base.py:31`). **Trap:** it defaults to an empty list, and an empty list means every model. The check is `_can_object_call_model` (`auth_checks.py:4892`); its refusal reads "not allowed to access model" (`:4988`). `can_key_call_model` is at `:5485`.
- **Not used (step 5).** Our sign-in hook leaves `models` unset. On the custom sign-in path LiteLLM does not enforce it without `custom_auth_run_common_checks`, which the guard does not allow; its wildcards, aliases and access groups would be a second set of rules. Our request filter refuses a model the application may not call before LiteLLM is reached, and answers the model list itself; LiteLLM's own `/models` routes are removed at start-up.
- **Gated:** an access group on a wildcard model (`key_management_endpoints.py:4989-5007`).
- Step 5 needs more than this list: each model's kind (own or hosted) and each application's allowed kinds. That is our own code (`model_rules.py`), with no LiteLLM feature involved.

### 6. Personal-data masking

- **Presidio switched on for every call is MIT and not gated.** The hook is `presidio.py` (class at `:240`). Presidio itself is Microsoft's open-source service, run as two separate containers (an analyzer and an anonymizer). The hook needs their addresses in `PRESIDIO_ANALYZER_API_BASE` and `PRESIDIO_ANONYMIZER_API_BASE` (`:344-362`). Microsoft's Presidio is under the MIT licence, but its images and language models must be checked before use, as with model weights.
- **Gated:** picking guardrails per key (`guardrails` and `disable_global_guardrails` are on the premium list, `_types.py:4591-4592`), and settings sent per request (`custom_guardrail.py:1314-1322`).
- **Off without `enterprise/`:** guardrails chosen by tag (a "mode" setting). They fail with "only available in litellm-enterprise" (`custom_guardrail.py:1217-1225`, `:1246-1254`). So we only use guardrails that are on for every call, and decide per application inside our own hook.
- **An option with no extra service:** the built-in pattern filter `litellm_content_filter` is MIT and has no `premium_user` check. It can mask matches of a regular expression (`content_filter.py:216`). Its bundled patterns cover e-mail, US and Brazilian phone numbers and cards (`patterns.json`), not Bangladeshi account, phone or national ID numbers, so we would add our own. Use it in `pre_call` mode; `during_call` with masking is unreliable (`content_filter.py:302-307`).

## Found while building step 1 (12 December 2026)

Not licence gates, but behaviour of MIT code that decides what reaches a model. Each is now handled in `gateway/comptech/`, with a test.

- **Callers can pick another provider.** LiteLLM's own block-list of body fields (`litellm/proxy/auth/auth_utils.py:392`) does not include `custom_llm_provider`, so a call naming our local model could be sent to a hosted provider. Other values steer it too: `model` with several names separated by commas, a provider prefix, or `a2a/`; tools of type `mcp`.
- **Picture links are downloaded.** When a streamed answer has no usage numbers, LiteLLM counts tokens itself and downloads any picture link to measure it (`litellm/litellm_core_utils/token_counter.py:232-248`). Only private addresses are blocked.
- **`litellm_license` is checked by presence.** Any value, even `false`, makes LiteLLM ask the licence server (`litellm/proxy/proxy_server.py:7214-7216`).
- **A `.env` file is read** unless `LITELLM_MODE` is something other than `DEV` (`litellm/_process_defaults.py:23-24`).
- **Offline settings need exactly `true`** (`litellm/litellm_core_utils/offline_mode.py:7`).
- **Only `.yaml` or `.yml` settings files are loaded**; any other name is silently ignored (`litellm/proxy/proxy_server.py:5738-5743`).
- **A model with no address goes to the provider's public service.** For example `hosted_vllm` with an empty `api_base` called api.openai.com. Some providers ignore `api_base` altogether (SageMaker, watsonx, Azure sign-in).
- **Logging callbacks and proxy settings open routes out** (`success_callback`, `callbacks`; `AIOHTTP_TRUST_ENV`, `DISABLE_AIOHTTP_TRANSPORT` with `HTTP_PROXY`).
- **Answers name internals.** Answer headers such as `x-litellm-model-api-base` give the model server's address.
- **Environment settings open routes with no settings-file entry.** For example `REDIS_HOST` (a connection at start-up, `litellm/proxy/proxy_server.py:6179`), `LITELLM_ENABLE_PYROSCOPE` (a profiler that sends data out), `DATABASE_HOST` with `IAM_TOKEN_DB_AUTH` (a cloud token fetched on import by upstream `gateway/main.py`). So the environment has an allow-list.
- **`os.environ/oidc/...` fetches cloud tokens.** LiteLLM resolves every settings value of that form (`litellm/secret_managers/main.py:266-382`), not only secrets. So settings may read only `os.environ/COMPTECH_GW_...`.
- **httpx follows redirects.** LiteLLM's httpx clients set `follow_redirects=True` (`litellm/llms/custom_httpx/http_handler.py:635`, `:682`, `:714`), so a model server answering 307 made the gateway re-send the prompt elsewhere. Its aiohttp client does not follow them (`aiohttp_transport.py:390`).
- **Values are resolved again.** A `COMPTECH_GW_*` value of `os.environ/...` or `oidc/...` is itself resolved by LiteLLM (`litellm/proxy/proxy_server.py:7241`, `litellm/router.py:10979`, `litellm/types/utils.py:4343`), for example by fetching a cloud token, or by handing the master key to the model server.
- **A one-word name is not always local.** Public DNS answers some one-word names (country-code top-level domains such as `ws` or `cm`). So model host names are resolved at start-up and judged by their addresses, and every connection is judged again by `egress.py`.
- **Disguised addresses.** Host names with non-ASCII dots, numbers written as host names (`0xA9FEA9FE`, `2852039166`) and cloud metadata names all reach outside or metadata addresses. So addresses are checked strictly.
- **`prisma` is imported even with no database.** It is the database library (Apache 2.0); without it a refused key becomes a 500.

## The model server (step 6, checked 14 and 15 December 2026)

- **vLLM** is a separate program in its own container, under **Apache 2.0** (its image label and source say so). The gateway reaches it over HTTP with LiteLLM's `hosted_vllm` provider (MIT, not gated, above). No LiteLLM feature beyond that is used, and no vLLM code enters the gateway image.
- **The vLLM image (`vllm/vllm-openai:v0.35.0`, pinned by fingerprint) also holds NVIDIA's CUDA libraries**, under NVIDIA's own licence (the CUDA end-user licence agreement), not an open-source one. That licence lets some of its parts be passed on with an application; which parts, and on what terms, is for the lawyer to read with the rest. This repository does not hold or ship the image: it names it by fingerprint, and each server pulls it from vLLM's own registry.
- **Model weights** are a separate decision of the owner's (rule 4): Apache 2.0 or MIT only, named in `model-server/weights.lock` with their source, revision, size and licence. `fetch_weights.py` compares the licence file with the standard texts in `model-server/licences/`.
- **NVIDIA's container toolkit** (Apache 2.0), installed on this server on the owner's word (15 December 2026, version 1.20.3), is used only to hand the GPU to the container.

## Synthetic Reader trial on 17 December 2026

The [reuse assessment](litellm-reuse.md) also exercised the MIT
[`hosted_vllm` chat path](../../litellm/main.py#L2594-L2633),
[async HTTP handler](../../litellm/llms/custom_httpx/http_handler.py#L625-L684)
and [minute limiter](../../litellm/proxy/hooks/parallel_request_limiter_v3.py#L4201-L4239)
at `836d5dc2eb` without enterprise code or a licence key. This was an
offline comparison. No new provider or permission was enabled

The optional [private client](../../gateway/comptech/reader_backend.py)
uses the existing Python TLS stack, `cryptography` and `httpx`. It uses
the trace extension in the pinned `httpcore` 1.0.9 package to close
a socket if the TLS handshake is cancelled. The package includes its
BSD licence. The callback keeps no request data and emits no log. The
[PNG checks](../../gateway/comptech/reader_body.py) use standard library
base64, hashing and bounded zlib decompression. The gateway adds no package,
paid engine feature, image fetcher or hosted provider. The image includes
LiteLLM's provider adapters. This trial adds no OCR engine or weights and
exposes no OCR route. The scripted response comes from Reader `fec1994`

Reader requires `general_settings.disable_model_info_refresh: true`.
The [proxy startup code](../../litellm/proxy/proxy_server.py#L1759-L1776)
checks this boolean without a licence gate. It stops the
[router](../../litellm/router.py#L11782-L11839) from making a second
model-list request outside the pinned client. The engine receives no
model key in the Reader configuration

The [Bengali AI handoff](plan-document-reader.md#model-handoff-with-bengali-ai)
records why neither OCR checkpoint nor either staged Gemma snapshot
qualifies. Keep the existing lock and licence checker unchanged. A test
certificate, revision string or model card cannot approve weights

## Licences of third-party packages in the image, for the lawyer

- `soundfile` bundles `libsndfile` under **LGPL-2.1**. LiteLLM imports it at start-up (`litellm/proxy/pass_through_endpoints/llm_provider_handlers/transcribe_passthrough_logging_handler.py:16`), so it cannot be left out without changing upstream code. It is loaded as a separate shared library, not built into our code.
- `psycopg` and `psycopg-binary` (**LGPL-3.0**) are left out until a database is needed (step 3).
- The full list of packages in the image is `gateway/comptech/image-packages.txt`.

## Other gates found on the way

These matter for the data-plane image.

- `max_request_size_mb` is gated. Without a licence the limit is **not checked at all**, with only a warning (`litellm/proxy/auth/auth_utils.py:1099-1106`). The same goes for `max_response_size_mb` (`:1161-1171`). If we want a size limit, we write it ourselves.
- `admin_only_routes` is gated and ignored (`litellm/proxy/auth/route_checks.py:414-423`).
- Extra `public_routes` are gated and ignored (`auth_utils.py:883-887`).
- `allowed_routes` is labelled an enterprise feature (`auth_utils.py:846-852`). The code still enforces it while logging an error, but under rule 1 we treat it as **not available**.
- `allowed_ips` is **gated**: without a licence the gateway refuses to start when it is set (`proxy_server.py:7154-7158`). The check itself is at `auth_utils.py:832-842`.
- `DISABLE_ADMIN_ENDPOINTS` and `DISABLE_LLM_API_ENDPOINTS` are **ignored without `enterprise/`**: the check lives in `litellm_enterprise` and its import failure is swallowed (`litellm/proxy/auth/route_checks.py:119-126`). We must not rely on them to hide admin routes.
- **Routes that load on first use.** LiteLLM registers some features, including admin ones (guardrails, policies, MCP management, config overrides, tools, vector stores, agents), the first time a request matches their path (`litellm/proxy/_lazy_features.py:325`, `:498-508`, list at `:71-208`; attached at `proxy_server.py:21609`). This is not a licence matter, but it means trimming routes once at start-up is not enough. `LITELLM_DISABLE_LAZY_ROUTES=true` makes them all register at start-up instead (`_lazy_features.py:531-547`).

## Next checks

- Re-run these checks after each upstream merge. A simple test can help: count imports of `litellm_enterprise` and `enterprise`, `premium_user` checks and reads of `LITELLM_LICENSE`, and fail when a count changes.
- Before a bank uses the gateway, a lawyer reads the licence (owner's rule 1).

## No visible "LiteLLM" (15 December 2026)

Checked for `docs/comptech/plan-no-litellm-name.md`. No new LiteLLM feature is used; these are plain MIT code, not gated:

- **`LITELLM_USER_AGENT`** (`litellm/llms/custom_httpx/http_handler.py:147-166`): the `User-Agent` the engine's own HTTP client sends, read once while the engine loads (`headers` at line 166). Set to `comptech-ai-gateway/1` by `gateway/comptech/engine_settings.py` before the engine is imported; `checks.py` confirms after start-up that the client took it. Chat and embedding calls to the model server carry it. Completions go through the OpenAI client inside the engine, which sends its own `AsyncOpenAI/Python <version>`: it names no engine, and was left as it is.
- **The offline settings and `LITELLM_MODE`** are the same settings as before (see "Offline settings" in BRANDING.md), now set inside the process instead of in the image's `ENV`. The engine reads them from the process environment, so the effect is the same; the guard refuses any of them given from outside.
- **`general_settings.master_key: os.environ/COMPTECH_GW_MASTER_KEY`**: the settings file may name any environment setting for the master key (`litellm/proxy/proxy_server.py`, where the settings file's `master_key` is read). Without the setting, the engine reads `LITELLM_MASTER_KEY` itself (`litellm/proxy/auth/master_key_boot_check.py:17`), so the guard requires it.
- **Error answers and streams** are judged by the gateway's own request filter (`gateway/comptech/answers.py`), outside the engine: no engine feature is used or changed. The engine's stream error shapes were read from `litellm/proxy/proxy_server.py` (`async_data_generator`, from line 10422): a raw `data: <error text>` frame, an error object, and a fallback event. None of them passes.
