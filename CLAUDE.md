# Working on Comptech AI Gateway

Read this first in every session. Written on 12 December 2026 by DataMesh's master session, at the owner's request ("checkout the repo locally, put your guidance inside that"). The owner works on this repository from a terminal with another Claude account. The details of what DataMesh needs are in [docs/comptech/datamesh-integration.md](docs/comptech/datamesh-integration.md).

## What this repository is

- A rebranded fork of **LiteLLM**, the open-source gateway in front of many models. [BRANDING.md](BRANDING.md) lists every change made to upstream, and is kept small so that `git merge upstream/main` stays easy.
- **Two lives:**
  - It is a **product of its own**, the Comptech AI Gateway.
  - It becomes **DataMesh's AI gateway**: DataMesh's milestone 20, "one door to every model", joined as a removable DataMesh service. It is built standalone here first, the way CubeBI was.
- It is also **digidoc's "one governed AI gateway"** (the owner, 12 Dec 2026). digidoc is the owner's low-code platform for banks, at `/home/system/digidoc`. Each digidoc AI feature calls the gateway as a caller of its own. So the gateway must serve more than one platform, with each platform's callers kept apart: their own identities, limits, records and settings.
- The **Comptech Document Reader** (Bangla and English reading, a separate product to come) reaches its models through this gateway too.
- It is **private**. Keep it so while it holds anything about how DataMesh is wired.

## The owner's rules for this repository

1. **The licence.** Everything is MIT except the `enterprise/` folder, which is under BerriAI's commercial licence: no production use without a paid BerriAI subscription.
   - Never enable, import or depend on anything under `enterprise/`, and never ship it except as in the next point.
   - **Owner's decision, 17 December 2026:** the CD pipeline (`deploy/cd/`) and the DevSecOps pipeline (`deploy/devsecops/`) keep building LiteLLM's full image from the root `Dockerfile`, with `enterprise/` included as upstream ships it, and the live `llm-gateway` runs that image. The folder stays unmodified and its features stay switched off: turning any of them on still needs a paid BerriAI subscription. The gateway's own data-plane image (`gateway/comptech/Dockerfile`) still holds none of it.
   - LiteLLM also gates some features in its MIT code behind a paid check (`premium_user`). Treat a feature gated that way as not available.
   - Before using any LiteLLM feature, check that it is MIT code and not gated. Write down what you checked in `docs/comptech/feature-licences.md`.
   - Before a bank uses the gateway, a lawyer reads the licence.
2. **No route off the server.** Keep the offline settings that BRANDING.md lists. Hosted models (OpenAI, Anthropic and the rest) ship switched off. Turning one on is a recorded decision per sensitivity of data, never a default.
3. **Secrets** stay in `.env` files and are never committed, printed or put in a page or a chat.
4. **Model weights:** Apache 2.0 or MIT licences only. Some "open-weight" licences are not open source. Each download is the owner's word, named with its source, size and licence.
5. **Keep DataMesh's internals out:**
   - its open limits, reviews and security findings;
   - any bank's name or tender text;
   - its secrets.

   This repository holds only the contract in the integration page.
6. **Plain English** in every page, message and commit: short sentences, each term explained the first time.

## This server is shared with DataMesh

DataMesh runs three test labs here.

- Never stop, start or change a container, network or volume whose name begins with `datamesh-`.
- Never run `docker ... prune`.
- Never touch `/home/system/datamesh*` folders or the `LAB-HOLDER` files.
- **Names:** this repository's containers, networks and volumes begin with `comptech-gw-`.
- **Ports:** 127.0.0.1 only, outside 8300 to 8449 and away from 8340, which DataMesh uses. 4000 to 4009 are free today; check before you take one.
- **The GPU** (one NVIDIA RTX 4000 Ada, 20 GB) is for one small model. Ask the owner before anything changes the host itself, such as NVIDIA's container toolkit.

## How to work

- **Plans:** a plan before each piece of work, with numbered "done when" points and tasks.
- **Tests:** a test for each point. A test waits for a condition, never for a fixed time.
- **Reviews:** a Fable review of anything that decides what reaches a model: the sign-in, the model-rules check, the call record and the limits. Use the strictest level, `xhigh`, for those, and never `max`.
- **Commits:**
  - name the files (`git commit -m … -- <files>`);
  - no secret in any file or message;
  - the owner decides when to push.
- **Upstream merges:** take them on purpose, read their change notes for security fixes, and keep BRANDING.md current.

## The order of work

The integration page has the detail.

1. A data-plane-only image (`gateway/main.py`), built without `enterprise/`, offline, with a test proving both.
2. Sign-in by tokens from a standard OpenID Connect issuer (DataMesh uses Keycloak), one identity per calling application.
3. Limits per application (requests, tokens, budget), refused with a clear answer and an event.
4. A record of every call, without the prompt's text by default, sent to an outside record keeper.
5. The model-rules check before every call.
6. A model server behind the gateway (for example vLLM) with one small open model, reachable only through the gateway.
7. Joining DataMesh. This is DataMesh's milestone 20, built by DataMesh's own session after its milestone 19, which puts the model rules at its SQL door.
