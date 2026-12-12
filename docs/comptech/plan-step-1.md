# Plan: step 1, a data-plane-only image

Written on 12 December 2026. Revised the same day after a read-only Fable review. Approved by the owner on 12 December 2026. Status: **built; see "Results" at the end.**

Step 1 of "The order of work" in `CLAUDE.md`: a data-plane-only image from `gateway/main.py`, built without `enterprise/`, offline, with tests that prove both. The contract is in `datamesh-integration.md`, section "1. A data-plane-only image". What we may use is in `feature-licences.md`.

Words used here:

- **Data plane:** the routes that carry calls to models, such as `/v1/chat/completions`. The opposite is the **management plane**: key, user and team admin, settings, the web screens.
- **Image:** the container image Docker builds from a Dockerfile.
- **Build context:** the files Docker is allowed to read during a build.
- **Internal network:** a Docker network made with `--internal`. Containers on it can reach each other but nothing outside.

## What is there today

- `gateway/main.py` takes LiteLLM's full app and, at start-up, drops every route not on the allow-list in `gateway/routes/allowlist.py`. Both are upstream files.
- `gateway/Dockerfile` is upstream's image for it. It does **not** meet our rules:
  - it copies `enterprise/` into the image (`COPY … /app/enterprise`), and the `proxy` extra in `pyproject.toml:88` installs the `litellm-enterprise` package;
  - it copies the whole repository into the build stage (`COPY . .`);
  - it installs cloud extras we do not need (`extra_proxy`, `semantic-router`, `bedrock-realtime`, `admin-mcp`);
  - it installs system packages without fixed versions (`apk add` with no versions);
  - it downloads PgBouncer and builds a Rust extension, both from the internet, at build time.
- The upstream allow-list is wider than DataMesh allows. It keeps `/docs`, `/openapi.json`, `/redoc`, `/routes`, every `/health/…` path (including `/health/test_connection`, which makes outbound calls, and `/health/drain`), many provider pass-through routes (`/langfuse/`, `/{provider}/`, …), `/v1/a2a/`, `/v1/skills`, `/v1/memory`, `/v1/logs`, `/v1/traces` and `/api/event_logging/batch`.
- **Trimming once is not enough.** `gateway/main.py:68-69` trims the route table once, at start-up. But LiteLLM registers some features, admin ones included, the first time a request matches their path (`litellm/proxy/_lazy_features.py:325`, `:498-508`). So a dropped route can come back on its first request.
- **No master key means no sign-in at all.** With no master key and no JWT setting, LiteLLM runs in "no-auth dev mode" and answers anyone (`litellm/proxy/auth/user_api_key_auth.py:3380-3384`).
- **The licence is read on import.** `proxy_server.py:1109-1110` decides `premium_user` when the module is first imported, so any guard must run before `gateway.main` is imported.
- Upstream already has an image test that boots on an internal network (`tests/integration/database/image/test_component_image_serves_offline.py`). We borrow its shape, not its names.

## The approach

Leave upstream files alone, so upstream merges stay easy. Add our own files next to them:

- `gateway/comptech/guard.py`: the start-up guard. It runs **before** `gateway.main` is imported, and refuses to start, with a plain sentence, when:
  - `LITELLM_LICENSE` is in the environment, even empty;
  - the settings file has `environment_variables.LITELLM_LICENSE` or `general_settings.litellm_license`;
  - `litellm_enterprise`, `enterprise` or `litellm.proxy.enterprise` can be found by Python;
  - there is no master key (so "no-auth dev mode" can never happen).
- `gateway/comptech/main.py`: runs the guard, imports `gateway.main`'s app, then:
  - wraps it in an **outermost check on every request** that answers 404 for any path not on the Comptech allow-list, so routes that load on first use can never answer;
  - also trims the route table at start-up, as `gateway.main` does;
  - after start-up, checks that `proxy_server.premium_user` is false, and stops if not;
  - writes the final route table to the log.
- The image sets `LITELLM_DISABLE_LAZY_ROUTES=true`, so features register at start-up and are trimmed there (`_lazy_features.py:531-547`). The per-request check is the real guarantee; this is a second layer.
- `gateway/comptech/allowlist.py`: the narrower list.
- `gateway/comptech/requirements.txt`: the pinned package list with hashes, made from `uv.lock` without `litellm-enterprise` (assumption 2).
- `gateway/comptech/Dockerfile` and `gateway/comptech/Dockerfile.dockerignore`: our image, built without `enterprise/` and with only the files it needs.
- `gateway/comptech/config.yaml`: a default settings file with no hosted model in it.
- `tests/comptech/`: our tests.
- One new section in `BRANDING.md` listing these files.

### The Comptech allow-list (first draft, for review)

Kept:

- `/v1/chat/completions`, `/chat/completions`
- `/v1/completions`, `/completions`
- `/v1/embeddings`, `/embeddings`
- `/v1/models`, `/models`
- `/health/liveliness`, `/health/liveness`, `/health/readiness` (the probes; no other `/health/…`)

All exact paths, no prefixes. Dropped, with everything else: the web screens, `/docs`, `/openapi.json`, `/redoc`, `/routes`, all pass-through routes, files, batches, fine-tuning, assistants, MCP, agents, `/health/test_connection`, `/health/drain`, `/health/readiness/details`, `/health/license`.

`/metrics` is left out of step 1. It needs `prometheus-client`, which is in the `proxy-runtime` extra, not `proxy` (`pyproject.toml:183`), and the route only exists when a Prometheus callback is set (`proxy_server.py:6784-6791`). It comes back with step 4 if wanted.

More routes (for example `/v1/rerank` or `/v1/audio/`) are added only when a caller needs them, each with a test.

## Assumptions about the tools

Each one is checked in task 1 before anything else is built. If one is wrong, the plan comes back to the owner.

1. **uv can skip the enterprise package** (needed only if the requirements file in assumption 2 does not work). `uv sync --frozen --no-install-package litellm-enterprise --no-install-project --no-default-groups --no-editable --extra proxy` installs everything from `uv.lock` except that package. `--no-install-project` is needed because LiteLLM's own build uses maturin, the Rust build tool (`pyproject.toml:317-319`); `--no-default-groups` keeps out the `dev` group (`:375`). The source is used in place through `PYTHONPATH=/app`, as upstream does (`gateway/Dockerfile:87`, `:138`).
2. **No byte of `enterprise/` is needed at build time.** The preferred way: commit a requirements file with hashes, made by `uv export --frozen --no-emit-package litellm-enterprise --extra proxy`, and install from it. Then the build needs no uv workspace and never sees `enterprise/`. A test checks the file still matches `uv.lock`. Second choice: a stand-in `enterprise/pyproject.toml` written during the build. Last resort: bind-mount only the real `enterprise/pyproject.toml` (metadata, no code) into the build stage, never the image; the owner decides if that is acceptable.
3. **The `proxy` extra is enough.** `gateway.main` imports and serves chat calls with `--extra proxy` alone, with no database. The Prisma client (`extra_proxy`) is left out. Step 3 may bring it back if budgets need LiteLLM's database.
4. **The Rust extension is optional.** `litellm/rust_bridge/loader.py:18-22` returns `None` when it is missing, and LiteLLM falls back to Python. We leave it out of the image: less build-time downloading, a smaller supply chain. Upstream's image asserts it is present; ours does not.
5. **PgBouncer is not needed.** It pools database connections; step 1 has no database.
6. **Wolfi packages can be pinned.** The base image is pinned by digest already. We assume `apk add python-3.13=<version>` and so on works, and that Wolfi keeps old versions available long enough. If not, the fall-back is to pin only by base digest and record the package list in the image for comparison.
7. **Docker on this server can build it.** Docker 29.3 with buildx 0.32 is installed. Builds need the internet (package downloads). Only the running image must be offline.
8. **Tests need no new images.** The stub model server and the probe are small Python scripts run inside the gateway image itself on the test network.
10. **The screens can be left out.** The 21 MB of web screens in `litellm/proxy/_experimental/out` are not copied, if the gateway starts without them.
9. **`LITELLM_LICENSE` unset means no premium and no licence call.** Only unset is safe; empty still calls out (`feature-licences.md`; `litellm/proxy/auth/litellm_license.py:35`, `:122-127`).

## "Done when" points

1. **No enterprise code.** The image holds no file from `enterprise/`, no `litellm_enterprise` package and no `litellm/proxy/enterprise` link, and none of the three names `litellm_enterprise`, `enterprise`, `litellm.proxy.enterprise` can be imported inside it.
2. **No premium feature answers.** Inside the running gateway `premium_user` is false; a gated feature (built-in JWT sign-in) is refused; and the gateway refuses to start when a licence is offered by any of the three routes (environment, even empty, or either settings-file key), when any enterprise name can be imported, or when there is no master key.
3. **Data plane only.** Only the routes on the Comptech allow-list answer, at every request, including routes LiteLLM would load on first use. Every management, screen, docs and pass-through route answers 404. A chat call without a key gets 401.
4. **Offline.** On an internal network, the gateway starts, becomes ready, and answers a chat call through a stub model server. It tries to reach no address except the stub's while doing so. The offline settings in `BRANDING.md` are set in the image by default. The default settings file names no hosted model, and asking for one is refused.
5. **Pinned.** The base image is pinned by digest, Python packages come from `uv.lock` with `--frozen`, and system packages have fixed versions. Two builds of the same commit give the same lists of installed packages.
6. **Safe to run on this server.** The image runs as a non-root user, and also as an arbitrary user ID (the way OpenShift runs it). Everything the tests create is named `comptech-gw-…` and removed afterwards by the IDs the test recorded. Nothing is published on a host port during tests. A manual run binds to 127.0.0.1 only, on a free port from 4000 to 4009, checked first, never in 8300 to 8449.
7. **Written down.** `BRANDING.md` lists the new files; `gateway/comptech/README.md` says how to build, run and test; `feature-licences.md` is current.

## Tests, one or more per point

Image tests run only when `COMPTECH_GW_IMAGE` names a built image, as upstream does with `LITELLM_IMAGE`. Every wait is a poll for a condition with a deadline, never a fixed sleep.

| Point | Test |
|---|---|
| 1 | `test_no_enterprise_files`: hash every non-empty file under the repository's `enterprise/` (13 are empty and would match any empty file); hash every file in the image; no hash may match. Also: no path containing `litellm_enterprise`, no `*.dist-info` for it, no `litellm/proxy/enterprise` link, and no text "BerriAI Enterprise license" anywhere in the image. |
| 1 | `test_enterprise_names_not_importable`: `importlib.util.find_spec` finds none of `litellm_enterprise`, `enterprise`, `litellm.proxy.enterprise` in the image. |
| 2 | `test_premium_is_false`: in the running gateway, `proxy_server.premium_user` is false (the guard logs it after start-up). |
| 2 | `test_guard_refuses_settings_in_image`: `enable_jwt_auth: true` stops start-up, like every gated feature. (At first this was `test_jwt_sign_in_refused`, which showed a JWT got 403 "enterprise only"; the guard now refuses the setting before LiteLLM starts.) |
| 2 | `test_guard_*` (unit): the guard refuses each of: `LITELLM_LICENSE` set, `LITELLM_LICENSE` set but empty, either settings-file key, each enterprise name findable, no master key. Plus one image run with `LITELLM_LICENSE=""` that must exit with a plain message before any network use. |
| 3 | `test_allowlist_unit`: the Comptech filter keeps exactly the listed paths, with no `gateway.main` import side effects (borrowing upstream's technique in `tests/unit/proxy/test_component_allowlists.py`). |
| 3 | `test_request_filter_unit`: the per-request check answers 404 for a path added to the app *after* start-up. |
| 3 | `test_admin_routes_404`: in the image, a fixed list all answer 404: `/key/generate`, `/user/new`, `/team/new`, `/model/new`, `/config/update`, `/ui`, `/docs`, `/openapi.json`, `/routes`, `/health/test_connection`, `/health/drain`, `/health/readiness/details`, `/health/license`, `/mcp`, `/v1/mcp/server`, `/langfuse/x`, `/v1/a2a/x`, `/scim/v2/Users`, `/policies`, `/guardrails/list`, `/config_overrides`, `/lazy/warm/scim`, `/metrics`. The same list is asked twice, and the route table the gateway logs is read before and after, to show nothing loaded on first use. |
| 3 | `test_no_key_401`: a chat call with no key, and one with a wrong key, both get 401. The master key is made fresh for each test run. |
| 4 | `test_serves_offline`: gateway, stub model server and probe on an internal network named `comptech-gw-test-<id>-net`. The probe waits until `/health/readiness` answers, then sends a chat call; the stub's answer comes back. |
| 4 | `test_no_outbound_attempts`: three records must show nothing but the stub model server: a logging name server for outside names (with a canary lookup proving it works); the test's own audit hook, added before uvicorn and the gateway load (a "witness", not part of the image); and the gateway's own connection check (`egress.py`, `COMPTECH_GW_EGRESS_LOG=all`). (At first this used a mounted `sitecustomize.py` hook; see the review tables below.) |
| 4 | `test_offline_settings_baked`: every offline setting from `BRANDING.md` is set in the image's environment. |
| 4 | `test_hosted_model_refused`: a call naming a hosted model (for example `openai/gpt-4o`) is refused, because the default settings file does not list it. |
| 5 | `test_pins`: the Dockerfile's `FROM` lines all carry `@sha256:`; every `apk add` names versions; `uv sync` has `--frozen`. Plus a script, `gateway/comptech/check-reproducible.sh`, that builds twice without cache and compares `uv pip freeze` and `apk info -v`. It is slow, so it runs by hand and before each release, not on every test run. |
| 6 | `test_runs_as_nonroot` and `test_runs_as_arbitrary_uid` (`--user 12345:0`). |
| 6 | `test_cleanup`: after the suite, every container and network the run recorded is gone. Clean-up removes only the IDs it recorded (not a `--filter name=` match, which matches parts of names), never anything `datamesh-…`, and never uses `prune`. |
| 7 | `test_branding_lists_files`: every file under `gateway/comptech/` is named in `BRANDING.md`. `test_requirements_match_lock`: the committed requirements file equals a fresh `uv export` of `uv.lock`. The README itself is read by the owner. |

## Tasks

1. **Check the assumptions.** In a scratch build, try assumptions 1 to 6 and 10 one by one. Write what worked into this plan. Stop and ask if 2 or 6 fails.
2. **Write the tests first** (`tests/comptech/`), so they fail against today's upstream image for the right reasons: enterprise present, wide routes.
3. **Write `gateway/comptech/guard.py`, `allowlist.py` and `main.py`**: the guard (licence by any route, enterprise names, master key), the per-request 404 check, the start-up trim, the `premium_user` check after start-up, and the route-table log line.
4. **Write `gateway/comptech/config.yaml`**: one model entry pointing at the stub model server for tests, no hosted model, `telemetry: false`. The master key comes from the environment (`os.environ/LITELLM_MASTER_KEY`), never from the file.
5. **Write `gateway/comptech/requirements.txt`** (with hashes, from `uv export`, assumption 2), **`gateway/comptech/Dockerfile` and its `.dockerignore`.** Pinned base by digest; pinned `apk` versions; copy only `litellm/` (without `litellm/proxy/enterprise` and, if assumption 10 holds, without `_experimental/out`), `litellm-proxy-extras/`, `gateway/`; install from the requirements file; `PYTHONPATH=/app`; offline settings and `LITELLM_DISABLE_LAZY_ROUTES=true` as `ENV`; non-root user; entry point uvicorn on `gateway.comptech.main:app`, without upstream's ddtrace wrapper. The `.dockerignore` starts from "ignore everything" and lets in only those paths, so `enterprise/`, `.env` and secrets never enter the build context.
6. **Build** as `comptech-gw:<commit>` and run the unit and image tests until all pass.
7. **Write `check-reproducible.sh`** and run it once, on the owner's word, at a quiet time: two builds without cache load this shared machine.
8. **Update `BRANDING.md`, `feature-licences.md`, and write `gateway/comptech/README.md`.**
9. **Fable review** at `xhigh` of the start-up guard, the allow-list and the Dockerfile, since they decide what reaches a model.
10. **Commit by naming files.** The owner decides when to push.

## Risks

- **The stand-in for `enterprise/pyproject.toml` may not satisfy uv.** Then even metadata from `enterprise/` would be read at build time. It is not code, but a lawyer may care. The owner decides (assumption 2).
- **Upstream merges may add new enterprise imports or premium checks,** or new routes under prefixes we keep. Mitigation: the image tests re-run after each merge; the allow-list is exact paths, not broad prefixes.
- **MIT features that silently turn off without `enterprise/`.** `GenericAPILogger` is one (`feature-licences.md`, section 3). Others may exist. They do not hurt step 1 but could hurt later steps. Each later step tests the feature it uses in the real image.
- **Proving "no outbound attempt" covers Python only.** The audit hook sees every Python socket, but not a helper program the gateway might start (none is expected without Prisma and PgBouncer). The internal network is the hard guarantee; the audit hook is a second look.
- **Upstream may add new ways to load routes.** The per-request 404 check covers any route, however it was added, so this risk is small; the 404 test list is extended when upstream adds admin features.
- **The custom sign-in, budget and allow-list traps** in `feature-licences.md` (empty `models` means every model; per-key budgets not checked on the custom path; limits need `api_key`) do not touch step 1, but steps 2 and 3 must test each one.
- **Bit-for-bit identical images are hard** (timestamps, compiled `.pyc` files). The "done when" point asks for identical package lists, which is achievable. Identical image digests are a stretch goal.
- **Wolfi may drop old package versions,** which would break a pinned build later. Mitigation: record versions; if a pin breaks, the build fails loudly rather than quietly changing.
- **Leaving out the Prisma client** may make some data-plane code paths complain without a database. Assumption 3 checks this; step 3 may add the database back.
- **Build time and disk.** Builds download several hundred MB. The disk is 79 % full (2.8 TB free), which is enough. Old `comptech-gw` images are removed one by one with `docker image rm comptech-gw:<tag>`; the build cache is not cleared with `prune` or `builder prune`. If cache growth becomes a problem, we ask the owner.
- **Sharing the server with DataMesh.** Tests use internal networks and no host ports, and every name begins `comptech-gw-`, so they cannot collide with `datamesh-…` labs.

## Not in step 1

Sign-in (step 2), limits (step 3), the call record (step 4), the model-rules check (step 5), the model server (step 6). The image is shaped so each can be added in `gateway/comptech/` without touching upstream files.

## Results (12 December 2026)

### What task 1 found

| Assumption | Result |
|---|---|
| 1. uv skips the enterprise package | Not needed: assumption 2's requirements file was used instead. |
| 2. No byte of `enterprise/` at build time | **Holds.** `requirements.txt` is made from `uv.lock` without `litellm-enterprise`; the build context holds only `gateway/` and `litellm/`. |
| 3. The `proxy` extra is enough | **Partly wrong.** LiteLLM imports the `prisma` library (Apache 2.0) in its sign-in error path even with no database; without it, a refused key gave a 500. `prisma` and `nodeenv` were added. No database client is generated and no database is used. |
| 4. The Rust extension is optional | **Holds.** Left out. |
| 5. PgBouncer is not needed | **Holds.** Left out. |
| 6. Wolfi packages can be pinned | **Holds.** All 16 packages Python needs are pinned in `apk-packages.txt`. |
| 7. Docker can build it | **Holds** (about 90 seconds). But Docker's address pools on this server are used up (76 networks, almost all not ours), so test networks name their own small range inside `10.247.0.0/16`, which nothing else used. |
| 8. Tests need no new images | **Holds.** The stub, the probe and a logging name server all run in the gateway image. |
| 9. Unset licence means no premium | **Holds.** The start-up line reads `premium_user=False`. |
| 10. The screens can be left out | **Holds.** LiteLLM logs two "UI may not work" lines; nothing else. |

### Changes from the plan

- **Outbound check.** The audit hook sees connections but not name lookups, because uvicorn's event loop (uvloop) looks names up in C. So the test network also has a logging name server: Docker answers container names itself and passes every other name to it. The test requires it to receive no question at all.
- **Wrong key.** With no database, LiteLLM refuses a key that is not the master key with 400 "No connected db.", not 401. It is still refused, and the test checks that. Step 2's own sign-in answers 401.
- **Route table after the probes.** The gateway process cannot be asked for its route table once `/routes` is gone. Instead: the 404 list is asked twice, and a unit test shows the per-request filter blocks a route added after start-up.
- **The guard does more than planned.** It also refuses `WORKER_CONFIG`, `LITELLM_CONFIG_BUCKET_NAME`, `SERVER_ROOT_PATH`, an `include` or `environment_variables` section in the settings file, a master key written into the file, telemetry not off, and `allow_requests_on_db_unavailable` (which lets calls through without checking who sent them).
- **Hash test.** Three files in `enterprise/` are shorter than 64 bytes; one, `from . import *`, is also the whole of the MIT file `litellm/integrations/__init__.py`. Files under 64 bytes are skipped, and the three are named in the test so a new one fails it.

### Task status

Tasks 1 to 8 and 10 are done (commit `3edf83bf50`, pushed). Task 9, the Fable review, is under way.

Task 7, run on 12 December 2026 under the owner's standing rule to take the recommended answer: two builds without cache gave the **same system packages, Python packages and source files**. The image IDs differ (timestamps), which the plan allowed for. The first attempt failed at the package download step and passed on a re-run, most likely a passing network error; the script now prints the end of the build log when a build fails, so the cause is always visible.

### Fable review at `xhigh` (12 December 2026) and what was done

The review found that the path filter and the enterprise-free image held, but that a prompt or a start-up call could head for a hosted service with only the network to stop it. Every finding was fixed, with a test:

| # | Finding | Fix |
|---|---|---|
| 1 | A body field `custom_llm_provider` (not on LiteLLM's own block-list) sent a `local-model` call to Replicate, SageMaker and others, and other fields could add credentials. | New `request_filter.py`: model calls accept only the standard OpenAI fields, as JSON, uncompressed, within a size limit. Every name in `litellm.provider_list` is tested. Only a short list of headers reaches LiteLLM (it reads `x-litellm-model`, `x-litellm-user-id` and many more). No query strings, no websockets, wrong methods get 405. |
| 2 | With `COMPTECH_GW_MODEL_API_BASE` unset, the local model's calls went to api.openai.com. | The guard refuses any model whose address is empty, and checks again after the settings are loaded. |
| 3 | A settings file not ending in `.yaml` passed the guard and was silently ignored by LiteLLM. | The guard requires `.yaml` or `.yml`; after start-up, main.py checks LiteLLM loaded that very file. |
| 4 | The guard accepted `1`, `yes`, `on`; LiteLLM only honours `true`. | Exactly `true` is required. |
| 5 | A `.env` file in `/app` or `/` was a fourth way to offer a licence. | `LITELLM_MODE=PRODUCTION` (LiteLLM then never reads `.env`) is set and required; the guard also refuses any `.env` file LiteLLM could find, and runs again after import and at the end of start-up. |
| 6 | One-off test containers had no name. | Every container is named `comptech-gw-test-…`, recorded and removed in `finally`. |
| 7 | The outbound test could pass if the name-server logger was dead. | The logger prints a ready line that is waited for; a canary lookup at the end must reach it. |
| 8–9 | Tests too narrow; the 404 test could not tell the per-request filter from the start-up trim. | Provider, override and header tests added; OPTIONS with an `Origin`, trailing slashes and websockets tested; the probe no longer follows redirects. |
| 10 | The test master key appeared on command lines. | Passed by name through the environment; the probe reads tokens on stdin. |
| 11 | More names to refuse. | `SERVER_ROOT_PATHS`, `LITELLM_WORKER_STARTUP_HOOKS`, `LITELLM_DEV_ENV_HOT_RELOAD`, any name containing `LITELLM_LICENSE`; the settings `allow_client_side_credentials`, `configurable_clientside_auth_params`, `pass_through_all_models` at any depth. |
| 12 | Browsers could call it (`access-control-allow-origin: *`). | The `origin` header never reaches LiteLLM and OPTIONS gets 405, so no CORS header is ever sent. |
| 13 | `psycopg` (LGPL-3.0) and upstream sample settings files were in the image. | Both left out, with a test. |
| 14 | Small things. | `check-reproducible.sh` also compares with the committed `image-packages.txt`; the ignore-file test checks order; the stack waits for `/health/readiness`. |

Also: the package install failed twice at download, at random. The Dockerfile now gives uv longer timeouts and retries, and tries the install up to three times; the hashes keep every attempt identical.

Tests: 239 pass (unit, repository and image). Pushed as `53a02cdc54`.

### Second Fable review at `xhigh` (12 December 2026) and what was done

| # | Finding | Fix |
|---|---|---|
| 1 | A streamed chat call with a picture link made LiteLLM download the picture to count tokens. | New `body_rules.py`: messages may hold text only; pictures, audio and files are refused until a caller needs them. Tested with a stub that streams without usage numbers. |
| 2 | `litellm_license: false` passed the guard; LiteLLM checks presence only and called the licence server. | The settings file now has an allow-list (sections, keys, model settings), so the key is refused whatever its value. |
| 3 | The guard was a block-list: logging callbacks, providers that ignore `api_base`, public addresses and proxy settings still opened routes out. | Allow-lists: only `hosted_vllm/` model servers, only local addresses (one-word names, private addresses, or local suffixes; never link-local), no callbacks, and proxy settings refused. |
| 4 | `model` and `tools` values reached LiteLLM features (60 calls from one request with "a,a,a…"; `a2a/`; MCP tools). | `model` must be exactly one of our own model names; tools must be of type `function`. |
| 5 | The filter parsed JSON differently from LiteLLM; very deep nesting crashed it. | LiteLLM now gets a fresh copy of exactly what was checked; deep nesting is a 400. |
| 6 | Some tests could pass with the property broken. | The log prints the real `premium_user`; checks after start-up moved to `checks.py` with unit tests; provider and override tests check the filter's own sentence; containers are recorded by exact name before they start. |
| 7 | Answers named the model server's address. | Only a short list of answer headers goes back. |
| nits | `soundfile` bundles LGPL-2.1 code; README claimed too much; licence page not updated; `DATABASE_URL`. | `soundfile` has to stay (LiteLLM imports it at start-up) and is recorded for the lawyer; README and `feature-licences.md` updated; `DATABASE_URL` is refused until step 3. |

Tests: 353 pass. Pushed as `e08a68a5d9`.

### Third Fable review at `xhigh` (12 December 2026) and what was done

The request filter held: no body field caused an outside lookup or connection. The guard did not:

| # | Finding | Fix |
|---|---|---|
| 1 | Disguised addresses passed as local: `api。openai。com` (non-ASCII dots), `0xA9FEA9FE` and `2852039166` (numbers as host names), `metadata.google.internal`, 6to4 addresses. | Host names must be ASCII letters, digits and hyphens; a number as a host name is refused; addresses must be in named private ranges (not Python's broader `is_private`); cloud metadata names and user names in addresses are refused. |
| 2 | Environment settings opened routes with no settings-file entry: Redis, the Pyroscope profiler, a cloud database token fetched on import. | The environment has an allow-list (the image's own names, the master key, locale names and `COMPTECH_GW_*`). `pyroscope-io` is left out of the image. After start-up, no database, Redis, cache or named logging callback may be set up. |
| 3 | `os.environ/oidc/...` values fetch cloud tokens; `api_key` could name the master key; timing settings were unchecked. | Every settings value that reads the environment must be `os.environ/COMPTECH_GW_...` (the master key setting excepted); timing settings must be positive numbers. |
| 4 | Under uvloop the audit hook misses some connections. | The shared test gateway runs on Python's own event loop, so the audit hook sees everything; the other test gateways keep uvloop, and the name-server record covers both. |
| 5 | `test_hosted_model_refused` accepted any 4xx. | It requires 400 and the filter's own sentence. |
| 6 | Bodies were parsed before any key check, on the event loop. | A model call without an `Authorization` header is refused before the body is read; parsing runs off the event loop. |
| 7 | Deep nesting reached LiteLLM and crashed it. | Bodies nested more than 32 levels are refused. |
| nits | `NaN`; list lengths; clean-up ignored failures; `enable_jwt_auth` allowed. | `NaN` and `Infinity` refused; lists capped (2,048 inputs, 1,024 messages, 4 stop words); clean-up reports anything left behind; `enable_jwt_auth` is refused like any gated feature. |

The review also noted that CLAUDE.md says "the owner decides when to push", while pushes now follow the owner's standing instruction (12 December 2026) to commit, push and merge without waiting. CLAUDE.md is left as DataMesh's session wrote it; the owner can add the instruction there.

Tests: 424 pass. Pushed as `d5250be5b6`.

### Fourth Fable review at `xhigh` (12 December 2026) and what was done

| # | Finding | Fix |
|---|---|---|
| 1 | LiteLLM's httpx clients follow redirects, so a model server answering 307 made the gateway re-send the prompt to a public address. | New `egress.py`: an audit hook installed before anything else refuses every connection and datagram to an address outside the private ranges, to a cloud metadata address, or to a name. It also turns off httpx redirects. The image runs uvicorn with `--loop asyncio` (uvloop connects out of the hook's sight), and the gateway refuses to start on any other loop. Tested with a stub that redirects. |
| 2 | The value behind `COMPTECH_GW_MODEL_API_KEY` was never checked: `os.environ/oidc/...` fetched a cloud token, and the master key could be sent to the model server. | `COMPTECH_GW_*` values may not be references; the model key may not be the master key; both are checked again on what LiteLLM loaded. |
| 3 | A name's spelling does not make it local (`ws`, `cm` resolve publicly; AWS and Google metadata addresses sit inside `fc00::/7`). | Model host names are resolved at start-up and judged by their addresses; `egress.py` judges every connection; AWS and Google IPv6 metadata ranges and `instance-data`/`metadata` names are refused. |
| 4 | The callback check looked only at named callbacks. | The exact set of callback classes in a clean start-up is pinned; anything else stops the gateway. OpenTelemetry, alerting, a secret manager, a router Redis cache and extra loaded general settings are refused too. |
| 5 | Any non-blank `Authorization` let the body be read and parsed. | The key is compared with the master key (`hmac.compare_digest`) before the body is read; only the health probes need no key. |
| 6 | `1e999` gave a 500. | Infinite numbers are refused with a 400. |
| 7 | `PYTHONPATH`, `PATH`, `HOME`, `SSL_CERT_FILE` could point anywhere. | Their values are pinned to the image's own. The tests' old audit hook (which needed `PYTHONPATH`) is replaced by the gateway's own connection log. |
| 8 | Tests that could pass with the property broken. | The key test uses a `receive` that fails if called; the nesting limit is tested at 32 and 33; address tests assert the reason; the redirect case is tested. |
| nits | `http://[10.0.0.1]/` crashed the guard; `.inf`, `.nan` and huge retry counts passed; the plan listed a removed test. | A plain sentence instead; timing settings are bounded (up to 3,600 seconds, up to 10 retries); the test table is corrected. |

Tests: 503 pass. Pushed as `10c7d298a3`.

### Fifth Fable review at `xhigh` (12 December 2026) and what was done

The review found no way for a caller or the model server to make the gateway reach an outside address. It found gaps in the connection check itself and in some tests:

| # | Finding | Fix |
|---|---|---|
| 1 | `socket.sendmsg` with an address was not judged (UDP, and TCP fast open). | `sendmsg` is judged; sockets other than internet and unix sockets are refused. |
| 2 | Five guard image tests passed for the wrong reason: the "good" address could not resolve with no network. | The good address is a literal; each case asserts its own reason and that nothing else was refused. |
| 3 | Name lookups were not judged; on this server containers ask public name servers for names Docker cannot answer. | `getaddrinfo`, `gethostbyname` and `gethostbyaddr` are refused unless the name is an address or a model host the guard approved. |
| 4 | With `--lifespan off` the start-up checks never ran and the probes said "healthy". | The request filter answers 503 until the start-up checks have passed. `uvloop` and `granian` are left out of the image. |
| 5 | The outbound test read the connection check's own log. | The shared test gateway now starts under the test's own audit hook (a witness added before uvicorn loads); the test reads that. |
| 6 | Redirects: httpx2 and requests were not covered; the redirect test accepted a failed probe and tried only a public target. | Redirects are off in httpx, httpx2 and requests; the test tries a public and a private target, streamed and not, and requires an error answer from the gateway. |
| nits | A huge timeout crashed the guard; a model key holding the master key with a prefix passed; `LITELLM_MASTER_KEY=oidc/...`; IPv4 with a `%` zone; four callback lists unchecked; trailing dots; Kubernetes' fixed variables. | Bounds checked first; any key containing the master key refused; the master key may not be a reference; zone ids only for IPv6; the lists added; names resolved as LiteLLM asks for them; the eight fixed `KUBERNETES_*` names allowed. |

Tests: 527 pass. Pushed as `7d93dffea4`.

### Verification review at `xhigh` (12 December 2026)

A last, narrow review checked the fifth review's fixes and each "done when" point. **All seven points hold.** It found no way out and no regression in serving. What it found, and what was done:

| Finding | Fix |
|---|---|
| Three of the four redirect cases never reached the stub: after the first redirect, LiteLLM pauses the model for a few seconds, and the next cases got 429, which the test accepted. | Each case first waits until a plain call works again; the stub counts its requests, and the test requires the redirect to have been served and the private target never asked. |
| Reverse lookups (`gethostbyaddr`, `getnameinfo`) still reached the name server; a name given straight to `connect`, `sendto`, `sendmsg` or `bind` is looked up in C before the hook. | Reverse lookups are refused. The second limit is written down in `egress.py`; no code on the model path does it. |
| No test started the image's own command any more; the loop check had no test. | A test starts the image's own command to ready; the loop check moved to `checks.py` with a unit test. |
| Nits: trailing dots passed the lookup check; one callback list unchecked; two out-of-date lines. | Trailing dots count as different names; the list added; the lines corrected. |

Step 1 is done.

