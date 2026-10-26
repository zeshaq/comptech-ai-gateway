# Branding changes (Comptech AI Gateway)

Kept deliberately small so `git merge upstream/main` stays easy. API paths, env vars,
Python module names and `enterprise/` are untouched.

Palette: navy `#0C0C1E`, mint `#01DA8C`. Fonts: Poppins (headings), Inter (body).

| File | Change |
|---|---|
| `ui/litellm-dashboard/src/app/layout.tsx` | Page title/description; load Poppins + Inter via `next/font` |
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
