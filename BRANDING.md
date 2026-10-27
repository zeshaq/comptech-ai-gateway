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
`cd ui/litellm-dashboard && npm ci && npm run build` (needs Node >= 24.14), then copy `out/` to
`litellm/proxy/_experimental/out/` (the upstream `build_ui.sh` does this) before building the image.

## CI: OpenShift Pipelines

- `deploy/pipelines/` (namespace, Pipeline `comptech-ai-gateway-build`, PipelineRun template, README): Tekton build of the root Dockerfile on `ocp`, pushing to `quay.apps.ocp.comptech-lab.com/zahid/comptech-ai-gateway`.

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
