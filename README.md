# Comptech AI Gateway

The Comptech AI Gateway is one door between applications and AI models. Each application signs in with its own identity, may call only the models it is allowed, stays within its own limits, and every call is recorded. Prompts and answers stay on the bank's own machines unless a hosted model is turned on as a recorded decision.

It serves more than one platform from one gateway, with each platform's callers kept apart: their own identities, limits, records and settings.

## What it does

- **One door for model calls.** Applications call it in OpenAI's format: chat, completions, embeddings and the model list. It answers nothing else: no admin pages and no management functions.
- **Sign-in.** Every call carries a token from a standard OpenID Connect sign-in server (such as Keycloak), one identity per calling application.
- **Limits per application.** Requests per minute, tokens per minute and per day. A call past a limit is refused with a plain answer and raises an event.
- **A record of every call.** Each call is written to the platform's record keeper, before and after the call. The prompt's text is not kept unless an application is set up to keep it.
- **Model rules.** Each platform has its approved models, and each application the kinds of model it may use. A model run by an outside company ("hosted") is switched off for everyone.
- **Offline.** The gateway connects only to the model servers, sign-in servers and record keepers its settings name. It sends nothing anywhere else.
- **A model server behind it.** The repository includes a model server set-up (vLLM, with one small open model) that only the gateway can reach.

## Where to start

- The [gateway roadmap](docs/comptech/roadmap.md) covers the current milestone, owners, release decisions and product handoffs
- **Running it:** [gateway/comptech/OPERATING.md](gateway/comptech/OPERATING.md), the operator's guide.
- **The model server:** `model-server/` and the operator's guide.
- **How it is built and checked:** [gateway/comptech/README.md](gateway/comptech/README.md), the engineering page, and the plans in `docs/comptech/`.
- See the [Document Reader integration plan](docs/comptech/plan-document-reader.md) for private image calls, model approval and the two L40S servers
- **What changed from the code it is built on:** [BRANDING.md](BRANDING.md).

## Licence

The Comptech AI Gateway is built on LiteLLM (https://github.com/BerriAI/litellm), Copyright (c) 2023 Berri AI, under the MIT licence. That licence and its copyright notice are kept unchanged in [LICENSE](LICENSE), and our own notice is in [NOTICE](NOTICE). Both go with every copy of the software, including the gateway's image.

The `enterprise/` folder is under Berri AI's own commercial licence. The gateway's own image (`gateway/comptech/Dockerfile`) uses nothing in it and holds none of it, and a test checks that.

**The full images include `enterprise/`.** On 17 December 2026 the owner decided to keep these builds with the paid features switched off (`ae5bda992c` on `origin/main`)

- **The CD pipeline** (`deploy/cd/`) builds the `Dockerfile` at the top of the repository, which copies the `enterprise/` code into the image (`/app/enterprise`) along with LiteLLM's admin screens. Argo CD deploys that image as the live `llm-gateway`.
- **The DevSecOps pipeline** (`deploy/devsecops/`) builds two such images, from `Dockerfile` and `Dockerfile.ubi`. Both copy `/app/enterprise`.

These pipelines are not the gateway's image and are not changed here: changing them changes a live deployment. See `deploy/README.md`. What the gateway uses of the MIT code, and why each part is allowed, is written down in [docs/comptech/feature-licences.md](docs/comptech/feature-licences.md). A lawyer reads the licences before a bank uses the gateway.
