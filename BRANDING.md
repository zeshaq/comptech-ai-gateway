# Branding changes (Comptech AI Gateway)

Kept deliberately small so `git merge upstream/main` stays easy. API paths, env vars,
Python module names and `enterprise/` are untouched.

Palette: navy `#0C0C1E`, mint `#01DA8C`. Fonts: Poppins (headings), Inter (body).

| File | Change |
|---|---|
| `ui/litellm-dashboard/src/app/layout.tsx` | Page title/description; load Poppins + Inter self-hosted via `next/font/local` (`src/app/fonts/*.woff2`, OFL; offline-safe builds) |
| `ui/litellm-dashboard/src/app/globals.css` | One appended block overriding theme tokens (primary, ring, sidebar, dark bg) + heading font |
| `ui/litellm-dashboard/src/app/login/LoginPage.tsx` | Login heading and copy say "Comptech AI Gateway" |
| `ui/litellm-dashboard/src/components/navbar.tsx` | Logo alt text and tooltip |
| `ui/litellm-dashboard/src/app/favicon.ico` | CompTech icon |
| `litellm/proxy/logo.png`, `logo_dark.png`, `cached_logo.jpg` | CompTech wordmark (navy / white) served by `/get_image` |
| `litellm/proxy/logo_monogram*.png` | CompTech icon |
| `litellm/proxy/swagger/favicon.{png,ico}` | CompTech icon for Swagger |
| `litellm/proxy/proxy_server.py` | Default Swagger/OpenAPI title "Comptech AI Gateway API" (`DOCS_TITLE` still works) |
| `README.md` | Header noting the fork + MIT |
| `NOTICE`, `BRANDING.md` | New |

Not changed: upstream "What's new in LiteLLM" news feed and doc links (they really are about upstream),
deep in-app help strings that mention LiteLLM.

## Rebuilding the UI
`ui/litellm-dashboard/next.config.mjs` sets `experimental.cpus: 8`. Next.js otherwise starts one build worker per CPU,
and on the 64-core lab nodes the build container runs out of threads (`OS can't spawn worker thread`).

`cd ui/litellm-dashboard && npm ci && npm run build` (needs Node >= 24.14), then copy `out/` to
`litellm/proxy/_experimental/out/` (the upstream `build_ui.sh` does this) before building the image.

## CI: OpenShift Pipelines

- `deploy/pipelines/` (namespace, Pipeline `comptech-ai-gateway-build`, PipelineRun template, README): Tekton build of the gateway's data-plane image (`gateway/comptech/Dockerfile`) on `ocp`, pushing to `quay.apps.ocp.comptech-lab.com/zahid/comptech-ai-gateway` under tags that begin `gateway-`.
- **Not changed, waiting for the owner:** the CD pipeline (`deploy/cd/`, which Argo CD uses to deploy `llm-gateway`) and the DevSecOps pipeline (`deploy/devsecops/`) still build LiteLLM's full image: the CD pipeline from the `Dockerfile` at the top of the repository, the DevSecOps pipeline from both `Dockerfile` and `Dockerfile.ubi`. Each of these images copies the `enterprise/` code (`/app/enterprise`) and holds LiteLLM's admin screens. Changing them changes a live deployment, so it waits for the owner's decision.

## Air-gapped / offline patch set

Everything the proxy or UI would fetch from the internet on its own is off. Backend uses upstream switches
(set in the deploy repo): `LITELLM_OFFLINE_MODE=true` (bundled model cost map, blog feed, release check,
policy templates, autorouter presets, Anthropic beta headers), `LITELLM_LOCAL_MODEL_COST_MAP=true`,
`LITELLM_LOCAL_BLOG_POSTS=true`, `LITELLM_DISABLE_LATEST_RELEASE_CHECK=true`, `LITELLM_TELEMETRY_DISABLED=true`,
`LITELLM_DONT_SHOW_FEEDBACK_BOX=true`, `litellm_settings.telemetry: false`.

UI patch, all behind `src/lib/comptechOffline.ts` (`COMPTECH_OFFLINE`, on unless built with
`NEXT_PUBLIC_COMPTECH_OFFLINE=false`):

| File | Change |
|---|---|
| `src/lib/comptechOffline.ts` | New flag |
| `app/(dashboard)/hooks/useDisableBlogPosts.ts` | Hides the "Updates" (LiteLLM blog) feed |
| `components/Navbar/CommunityEngagementButtons/...tsx` | Hides Slack/GitHub community buttons |
| `app/chat/layout.tsx` | Drops the Fontshare (General Sans) stylesheet/preconnects; system/bundled fonts used |
| `components/Navbar/ViewSwitcher.tsx` | Removes the "Moyai — Cloud Coding Agent" entry (external cloud service) from the product switcher. Chat stays: it only calls this proxy |
| `app/(dashboard)/mcp-servers/_components/OpenAPIQuickPicker.tsx` | Letter badges instead of cdn.simpleicons.org icons |

Poppins/Inter come from `next/font/google`, which downloads them at build time and serves them from
`/_next/static/media`, so nothing is loaded from Google at runtime. Plain doc/pricing links remain as links.

## Loading screen logo
| `ui/litellm-dashboard/public/assets/logos/comptech-loader-logo.svg` | CompTech logo (white on transparent, outlined text) shown on the initial loading screen; copied from `comptech-ai-gateway-white-transparent.svg`. **Stable filename: replace this file to change the logo**, then rebuild. Bundled into the UI (no external fetch). |
| `ui/litellm-dashboard/src/components/common_components/LoadingScreen.tsx` | Loader: navy `#0C0C1E` background, logo, mint spinner (replaces "🚅 LiteLLM"). |

## Stripped upstream UI (COMPTECH_OFFLINE)

All gated by `COMPTECH_OFFLINE` (`src/lib/comptechOffline.ts`; set `NEXT_PUBLIC_COMPTECH_OFFLINE=false` to restore upstream).
API paths, env vars, Python modules and internal identifiers are unchanged; `enterprise/` is untouched.
The MIT notice (LICENSE/NOTICE) stays in the repo; it is not linked from the UI.

- **Aria agent** removed: `LiteAdminFrame` renders children only (no panel, launcher or Cmd/Ctrl+J hotkey); the navbar
  trigger and the Home "Aria Agent" composer return null (`components/liteadmin/LiteAdmin.tsx`).
- **Docs** navbar link hidden (`components/Navbar/DocsLink/DocsLink.tsx`).
- **Sidebar** (`components/leftnav.tsx`): Learning Resources, Lens and any item with an `external_url` are dropped;
  the Beta badge next to Model Leaderboard is hidden (Leaderboard itself stays); the version badge no longer links to
  docs.litellm.ai release notes.
- **Navbar logo**: `public/assets/logos/comptech-navbar-logo-dark.svg` (light theme) and
  `comptech-navbar-logo-white.svg` (dark theme), bundled by static import, `h-8` (32px). Copied from
  `/workspace/shared/comptech-logos/comptech-ai-gateway-{dark,white-transparent}.svg`; replace the files (keep the
  names) to change it.
- **Account menu**: shows "Comptech AI Gateway", no 🌴 emoji, release-notes link removed.
- **Catch-all** `components/ComptechOfflineSanitizer.tsx` (mounted in `app/layout.tsx`): hides every `<a>` pointing at
  another origin, blocks `window.open` to other origins, and rewrites visible "LiteLLM" (text, title, placeholder,
  aria-label, alt, document title) to "Comptech AI Gateway". `<code>`/`<pre>`/inputs are left alone so code samples
  stay correct.
- **Branded 404** (`app/not-found.tsx`): unknown URLs (e.g. `/ui/settings`, which is only a sidebar group, not a
  page) show the Comptech navbar logo (32px), "Page not found", and links to Home / Router Settings instead of the
  bare Next.js 404. Logo only when `COMPTECH_OFFLINE`.

## Comptech data-plane image (`gateway/comptech/`)

New files only; upstream's `gateway/main.py`, `gateway/routes/allowlist.py` and `gateway/Dockerfile` are untouched.
Plan: `docs/comptech/plan-step-1.md`. Licence findings: `docs/comptech/feature-licences.md`. Tests: `tests/comptech/`.

| File | Change |
|---|---|
| `gateway/comptech/__init__.py` | New package |
| `gateway/comptech/main.py` | Entry point `gateway.comptech.main:app`: guard, upstream app, guard again, Comptech route trim, checks after start-up, request filter |
| `gateway/comptech/guard.py` | Start-up guard: no licence by any route, no enterprise modules, strong master key (`COMPTECH_GW_MASTER_KEY`), no engine setting (`LITELLM_*`) given from outside, the engine's settings exactly as set inside, no `.env`, no proxy settings, an allow-list for the settings file, local model servers at local addresses only |
| `gateway/comptech/engine_settings.py` | The engine's own settings (the offline settings, its mode, the `User-Agent` the model server sees), set inside the process before the engine loads, not in the image; keeps the environment as given from outside for the guard |
| `gateway/comptech/answers.py` | What callers get back from model calls: the engine's errors replaced by a fixed table of our own, and streams passed frame by frame, only frames in OpenAI's shape |
| `gateway/comptech/allowlist.py` | Exact data-plane paths |
| `gateway/comptech/request_filter.py` | Outermost layer: paths, methods, request and answer headers, and bodies checked at every request |
| `gateway/comptech/body_rules.py` | Allow-list for model-call bodies, field by field and value by value (text only, function tools) |
| `gateway/comptech/reader_policy.py` | Optional synthetic Reader grants bound to specific callers, fixture digests and one private deployment |
| `gateway/comptech/reader_body.py` | Strict Reader JSON, prompt, metadata and grayscale PNG checks |
| `gateway/comptech/reader_route.py` | Reader admission, deadlines, cancellation, usage and receipts |
| `gateway/comptech/reader_backend.py` | Separate private HTTPS client with a pinned certificate, verified model name and bounded replies |
| `gateway/comptech/model_rules.py` | The model-rules check: each model's kind and host, approved models per platform, allowed kinds and models per application; the strict YAML loader |
| `gateway/comptech/checks.py` | Checks run after start-up on what LiteLLM actually loaded |
| `gateway/comptech/signin.py` | Sign-in per application: issuers, key sets (file or local address, with its own fetcher), token checks, identity |
| `gateway/comptech/signin_hook.py` | LiteLLM's `custom_auth` hook: passes the checked identity to LiteLLM as a non-admin identity named `label/application` |
| `gateway/comptech/limits.py` | Limits per application: one-second windows, token reservations replaced by real counts, refusals |
| `gateway/comptech/events.py` | Events (one JSON line each) through `emit_event()`, and folded refusal bursts |
| `gateway/comptech/usage.py` | The usage recorder: a LiteLLM callback reading real token counts from LiteLLM's record of each call |
| `gateway/comptech/records.py` | The record of every call: file and HTTP keepers, per-platform queues and gates, the call ledger |
| `gateway/comptech/fingerprint.py` | Fingerprints of prompts and answers (version 1), and an offline tool to compute them |
| `gateway/comptech/logs.py` | Log filters: the engine's and uvicorn's lines without prompt text, addresses, query strings or tracebacks; the engine's loggers renamed "engine"; both output streams wrapped as the last line of defence against the engine's name |
| `gateway/comptech/egress.py` | Connection check: an audit hook judging every connection, datagram and name lookup (private addresses and approved model hosts only, then only the endpoints the rules file names, with names fixed at their first lookup and a self-test at start; reverse lookups refused), and no redirects in httpx, httpx2 or requests |
| `gateway/comptech/config.yaml` | Default settings, no hosted model |
| `gateway/comptech/Dockerfile` | Image built without `enterprise/`, pinned base, packages and hashes |
| `gateway/comptech/Dockerfile.dockerignore` | Build context limited to `gateway/`, `litellm/`, `LICENSE` and `NOTICE`, without upstream's sample settings files |
| `gateway/comptech/image-packages.txt` | The packages the image must hold; checked by tests and `check-reproducible.sh` |
| `gateway/comptech/apk-packages.txt` | Pinned Wolfi packages |
| `gateway/comptech/requirements.txt` | Hashed Python packages from `uv.lock`, without `litellm-enterprise` |
| `gateway/comptech/make_requirements.py` | Makes `requirements.txt` |
| `gateway/comptech/check-reproducible.sh` | Two no-cache builds compared |
| `gateway/comptech/README.md` | How it is built and checked (the engineering page) |
| `gateway/comptech/OPERATING.md` | The operator's guide: settings, the rules file, records, errors, the model server; names nothing of the engine |

## Comptech model server (`model-server/`, step 6)

New files only, outside `gateway/` so they never enter the gateway image. Plan: `docs/comptech/plan-step-6.md`.

| File | Change |
|---|---|
| `model-server/compose.yaml` | The stack: gateway and vLLM on two internal networks (the models network isolated), fixed addresses, no published port, both read-only with limits; needs Docker 28 or later |
| `model-server/launch_model.py` | The model server's entry point: checks the key's length and the weights against the lock file at every start, then becomes `vllm serve`; standard library only |
| `model-server/fetch_weights.py` | Downloads exactly the lock file's files, or checks a download; standard library only |
| `model-server/make_lock.py` | Writes the lock file from Hugging Face's record of one revision; standard library only |
| `model-server/key_guard.py` | Loaded into vLLM as a middleware (code its web server runs on every request first): a key on every route except `GET /health` |
| `model-server/weights.lock` | The lock file: the model the owner chose (`Qwen/Qwen3.5-4B`), its revision, every file with its size and SHA-256, and its licence |
| `model-server/licences/Apache-2.0.txt`, `MIT.txt` | The standard licence texts a model's licence file is compared with |
| `model-server/env.example` | The settings `model-server/.env` needs (never committed) |

## No visible "LiteLLM" (`docs/comptech/plan-no-litellm-name.md`)

The gateway's image shows LiteLLM's name nowhere a caller, the model server or an operator meets it, except the licence notice (`LICENSE`, `NOTICE`, copied unchanged into the image at `/app`). The package keeps its name `litellm` inside the code: the owner decided so (15 December 2026), to keep upstream merges easy.

| File | Change |
|---|---|
| `README.md` | Replaced by the Comptech AI Gateway's own front page, with a licence section naming LiteLLM and Berri AI |
| `.gitattributes` | `/README.md merge=ours` (the front page only): an upstream merge keeps our front page. Each clone needs, once: `git config merge.ours.driver true` |
| `deploy/pipelines/10-pipeline.yaml`, `check_layers.py`, `README.md` | The build-only pipeline builds `gateway/comptech/Dockerfile` (not upstream's full image with `enterprise/`), tags it `gateway-...`, and checks every layer for enterprise code before tagging, failing closed. The CD and DevSecOps pipelines are unchanged (see `deploy/README.md`) |
| Settings | `LITELLM_MASTER_KEY` became `COMPTECH_GW_MASTER_KEY`; `general_settings.master_key` must name it |
| Records | Version 2 renamed the caller, prompt and model checks and their events from `litellm_*` to `engine_*`. It added `error_kind` and `engine_status`. [Version 3](gateway/comptech/OPERATING.md#the-record-of-every-call) adds separate reservations and charges, late usage corrections and Reader receipts |
