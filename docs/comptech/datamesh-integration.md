# What DataMesh needs from the Comptech AI Gateway

Written on 12 December 2026 by DataMesh's master session for the owner. This page is the contract between this repository and DataMesh. It says what the gateway must do, but not how DataMesh is built inside. DataMesh's own milestone 20 does the joining, with its own plan and reviews.

## Two platforms use this gateway

DataMesh (this page) and digidoc, the owner's low-code platform for banks. digidoc's own needs are in its `docs/feature-plan/06-ai.md` §3 point 5 and §4.21–4.22: per-feature model choice, logging, retention, usage metering, cost limits, rights per feature and per sensitivity class, content safety and a kill switch. Design every piece below so that callers from both platforms are kept apart.

## Why DataMesh has a gateway

DataMesh is a governed data platform: every reading of data is decided by an access policy, as a named person, and recorded in an audit trail. AI must never get around that. DataMesh enforces its **model rules** (which sensitivity of data may go to which kind of model) in two places:

1. **First, at DataMesh's SQL door** (DataMesh's milestone 19). Each application is registered with the kind of model it feeds:
   - **none**;
   - **own**: a model on the bank's own machines;
   - **hosted**: a model run by an outside company.

   When the application reads, every column whose sensitivity may not go to that kind of model comes back masked.
2. **Second, at this gateway,** for the models DataMesh's own packages call. By the time data is in a prompt, it no longer says which table it came from, so the gateway checks what it can: who is calling, which model, its limits. It also masks personal data it can recognise.

Tools outside DataMesh, such as Cursor or Claude, use their own models and never pass through this gateway. DataMesh controls them only at the SQL door.

## What "done" means for DataMesh

These are DataMesh's milestone 20 points. Build so that each can be shown by a test.

1. **An application registered as feeding a hosted model gets masked columns** that the same person sees unmasked in a BI tool. Mostly DataMesh's SQL door. The gateway's part is to refuse a hosted model to an application not registered for one.
2. **A call to a model not on the approved list is refused.**
3. **The model server cannot be reached around the gateway.** It is on a network only the gateway joins.
4. **Hosted models ship as "none allowed".** Turning one on is a recorded decision, kept in DataMesh's audit trail.
5. **A call past an application's limit is refused and raises an alert.**

## The pieces, in order

### 1. A data-plane-only image
- Start from `gateway/main.py`, which keeps only the model-call routes. No admin screens and no management API reachable from outside the gateway's own network.
- Build without `enterprise/`. A test fails if anything from `enterprise/` is in the image, or if a premium feature answers.
- The offline settings in BRANDING.md are on.
- One pinned base image and pinned packages, so the same commit builds the same image.

### 2. Sign-in per application
- Each caller is an **application**, not a person. It sends a token from an OpenID Connect issuer: DataMesh's Keycloak when joined, any standard issuer standalone.
- The gateway checks:
  - the token's signature against the issuer's published keys;
  - its issuer;
  - its audience: the gateway's own name;
  - that it has not expired.
- The application is identified by a fixed claim in the token.
- No shared master key is used by callers. The gateway's master key stays inside the gateway's own network, for its own setup only.
- Check whether LiteLLM's built-in JWT sign-in is gated as a premium feature. If it is, write a small sign-in hook of your own in `gateway/` instead.

### 3. Limits per application
- Requests per minute, tokens per minute, and a budget per day, per application.
- A refusal is a clear HTTP answer (429 for limits) with a plain sentence.
- Each refusal emits an **event** (see 4). When joined, DataMesh turns these into its own alerts.

### 4. A record of every call
For each call, success or failure, the gateway sends a record to an **outside record keeper**: when joined, DataMesh's API, which writes it to the audit trail; standalone, a log file.
- **Fields:** the time, the application, the model, the model's kind (own or hosted), the outcome, token counts, cost if known, and how long it took.
- **The prompt and the answer are not kept by default.** Store a keyed fingerprint (HMAC with a secret key held apart) so the same text can be matched later without being readable. Keeping text is a setting per application that a bank must turn on.
- If the record keeper cannot be reached, the call is refused, not left unrecorded. Make this a setting, with refusing as the default.

### 5. The model-rules check
Before every call:
- look up the calling application's allowed model kinds (when joined, from DataMesh's register through its API; standalone, from a settings file);
- look up the requested model's kind (own or hosted);
- refuse if the kind is not allowed, and record the refusal.

The approved list and each model's kind are settings. When joined, they are set through DataMesh's API, and each change is in DataMesh's audit trail.

### 6. Personal-data masking
- Mask what the gateway can recognise in prompts, such as account numbers, phone numbers and national ID numbers, before a hosted model sees them.
- Check the licence and gating of whichever masking LiteLLM offers, for example Presidio.
- This is a second line. The first line is the SQL door.

### 7. A model server behind it
- One small open model with Apache 2.0 or MIT weights, served by a model server such as vLLM on this server's GPU.
- On a network that only the gateway joins.
- The same gateway must also front a bank's own GPUs later.

## How it joins DataMesh (DataMesh's milestone 20, built on DataMesh's side)

- DataMesh builds **its own image from one pinned commit** of this repository. It is never pulled from an outside registry.
- **Containers and networks:**
  - it runs as a DataMesh stack, with names beginning `datamesh-`;
  - it sits on its own internal network, with the model server behind it;
  - it is a **registered service door** on DataMesh's applications network.
- **People never reach the gateway's own pages or management API.** Settings are made through DataMesh's API and recorded in its audit trail.
- **Callers:** DataMesh's packages and registered applications call it with their DataMesh application tokens.
- **Cost of mistakes:** the gateway decides what data reaches a model, so DataMesh reviews it at its strictest level.

## What not to build here

- Nothing that reads DataMesh's data directly. The gateway sees only what callers send it.
- No agent and no MCP server: DataMesh's milestone 23 places those outside the gateway, as applications.
- No second user screen for people.
