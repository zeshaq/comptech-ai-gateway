# Plan: step 5, the model-rules check

Written on 12 December 2026, after step 4 was finished (`4cd46be1ef`). Status: **written; to be reviewed by Fable, then built under the owner's standing rule to take the recommended choices.**

The contract is `datamesh-integration.md`, section "5. The model-rules check", and DataMesh's milestone 20 points 1, 2 and 4.

Words used here:

- **Model kind:** where a model runs. **own:** on the bank's own machines. **hosted:** run by an outside company (OpenAI, Anthropic and the rest), even when the gateway reaches it through a relay on the local network.
- **Model rules:** which kinds of model, and which models, each application may call.
- **Relay:** a server on the local network that passes calls on to a hosted model. The gateway only ever connects to local addresses, so a hosted model can only be reached this way. That is also why a model's kind cannot be worked out from its address: it must be a setting.
- **The rules file:** the file named by `COMPTECH_GW_SIGNIN_FILE`. It already holds the issuers, applications, limits and record settings; it now also holds the model kinds and model rules. One file, so that DataMesh (when joined) writes one file through its API.

## The approach (recommended)

**Every model has a kind, written in the rules file.** A new top-level section, `models`, gives the kind of each model in the LiteLLM settings file (`config.yaml`):

```yaml
models:
  local-model: {kind: own}
  relay-model: {kind: hosted}   # a hosted model reached through a relay on the local network
```

- The guard refuses to start unless `models` names exactly the models in `config.yaml`, each with `kind` `own` or `hosted`. There is no default kind: a model with no kind is a mistake, not "own".
- LiteLLM's own settings are not changed (no `model_info`), so no LiteLLM feature is used for this step.
- Model names must be 1 to 64 letters, digits, dots, underscores, colons or hyphens. Today the guard accepts any name without a comma or slash, which lets a name such as `*` act as a LiteLLM wildcard.
- Records take `model_kind` from this table (step 4 wrote `own` for every model).

**Every application has model rules.** Per issuer:

```yaml
    default_model_kinds: [own]          # required; [] means "feeds no model"
    application_settings:
      report-writer: {keep_text: false, model_kinds: [own], models: [local-model]}
      batch-loader:  {model_kinds: []}  # registered as feeding no model
```

- `default_model_kinds` is required for each issuer. It is a list of kinds, possibly empty. It may never hold `hosted`: rule 2 says a hosted model is never a default.
- Per application, `model_kinds` replaces the default, and `models` (optional) narrows the approved list to named models. Each named model must exist, and its kind must be in the application's kinds, or the guard refuses the file as contradictory.
- How DataMesh's register maps on: **none** → `[]`, **own** → `[own]`, **hosted** → `[own, hosted]`. An application registered for hosted models reads masked columns, so its data may also go to its own models.

**Hosted models stay switched off in this step.** The guard refuses any application whose `model_kinds` holds `hosted`, with the sentence: "Hosted models stay switched off until personal-data masking (the contract's section 6) is built; turning one on will also need a recorded decision." Declaring a hosted model in `models` is allowed, so the refusal can be shown and tested. When masking is built, a later step adds `hosted_decision` (a reference to the recorded decision, written into the start note) as the condition for `hosted` in an application's kinds.

**The check, before every model call.** In the request filter, after sign-in and the body check, before the limits are reserved and before LiteLLM:

1. An application whose kinds are `[]` is refused before its body is read.
2. Look up the requested model's kind. If the kind is not in the application's kinds, refuse.
3. If the application has a `models` list and the model is not in it, refuse.

A refusal is HTTP 403, type `permission_error`, with a plain sentence that names the requested model and its kind but no other model. The request counted against the per-minute limit is given back, as for every other refusal after sign-in. Nothing is reserved, so nothing reaches the model.

**Each refusal is recorded** in the platform's keeper, as a refusal record (step 4) with three reasons: `no_models_allowed`, `model_kind_not_allowed`, `model_not_approved`. Model-rules refusals also carry `model` and `model_kind`. They are folded like other refusals (the first at once, then a count every 60 seconds), but per caller, reason **and model**, so a record shows each model an application tried. A log line names the caller, the model and the reason; never body text.

**The model list answers per application.** `GET /v1/models` and `GET /models` are answered by the request filter itself, not LiteLLM: the models this application may call, in OpenAI's shape (`{"object": "list", "data": [{"id", "object": "model", "created", "owned_by"}]}`). An application that feeds no model gets an empty list. Today LiteLLM lists every model to every caller.

**An unknown model's message names no models.** The body check today says "model must be one of the models this gateway serves: a, b", which shows one platform's callers the other platform's models. It becomes: "model must be a model this gateway serves to this application; GET /v1/models lists them."

**The start note records the rules in force.** Each platform's `gateway_started` entry gains `models` (each model's kind) and `model_rules` (each application's kinds and approved models, and the default kinds). The keeper then shows which rules applied to every call after it.

**Changes need a restart.** The rules file is read at start-up, as the issuers and limits are today. When joined, DataMesh writes the file through its API and restarts the gateway; a live reload is a later decision (see Risks).

**Not used:** LiteLLM's own model access per key (`UserAPIKeyAuth.models`, `can_key_call_model`, in MIT code, not gated). It is left unset: an empty list there means "every model", and its wildcards, aliases and access groups would be a second set of rules to keep in step. The filter refuses before LiteLLM is called.

## "Done when" points

1. **Every model's kind is a setting:** the guard refuses a missing, extra or unknown kind and a model name outside the allowed form; records carry the kind from the setting.
2. **Every model call is checked against the caller's model rules:** a model of a kind the application may not use, or outside its approved list, is refused with 403 and a plain sentence; an application that feeds no model is refused before its body is read; nothing is reserved and the counted request is given back; the model server never sees a refused call.
3. **Every refusal is recorded** in that platform's keeper only, with the reason, model and kind, folded per caller, reason and model; a log line says so without body text.
4. **Hosted models ship as none allowed:** `hosted` cannot be a default and cannot be given to an application in this step; the image's settings list one model of kind `own`.
5. **The model list is per application,** and an unknown model's message names no models.
6. **The start note** holds the models' kinds and every application's rules.
7. **Written down and reviewed:** README, BRANDING.md, `feature-licences.md`, this plan's results; a Fable review at `xhigh` of the build.

## Tests

| Point | Test |
|---|---|
| 1 | Unit (guard): `models` missing; a model without kind; a kind `remote`; an extra model; `*` or a space in a name; each refused with a plain sentence. Image: a record's `model_kind` is `hosted` for the relay model and `own` for the local one. |
| 2 | Unit (rules and filter, injected settings): own-only application calling a hosted model → 403, no reservation, request given back, inner app not called; `models` list excludes a model → 403; kinds `[]` → 403 before the body is read (the receive function is never called). Image: with a second model of kind `hosted` pointing at the stub model server, an own-only application gets 403 and the stub sees no call; the same application calls the own model and is answered. |
| 3 | Unit: refusal records carry reason, model and kind; folding keys on the model; the other platform's keeper gets nothing. Image: one refusal record in the keeper, a log line without the prompt's canary text. |
| 4 | Unit (guard): `hosted` in `default_model_kinds` refused; `hosted` in an application's kinds refused; a declared hosted model with no application allowed accepted. Unit (repository): the image's `config.yaml` and README example have one `own` model. |
| 5 | Unit and image: `GET /v1/models` lists only the caller's models; empty for kinds `[]`; no LiteLLM call. Image: an unknown model's 400 message holds no model name. |
| 6 | Unit: the start note's `models` and `model_rules`. Image: the start note in the keeper. |

## Tasks

1. Unit tests first: `tests/comptech/test_model_rules.py`, additions to `test_guard.py`, `test_request_filter.py`, `test_records.py`, `test_signin.py`.
2. `gateway/comptech/model_rules.py`: reading and checking the `models` section and each application's rules; `ModelRules.check(caller, model)` returning a refusal reason or nothing; `models_for(caller)`.
3. Settings: `signin.py` accepts `models`, `default_model_kinds`, and `model_kinds` / `models` in `application_settings`; the guard cross-checks `models` against `config.yaml` and tightens model names.
4. The filter: the check, the 403 answer, the model list answer, the new unknown-model sentence. Records: `model_kind` from the table; refusal records with model and kind; folding per model; start notes.
5. Image tests (a test settings file with a second, hosted model pointing at the stub); README, BRANDING.md, `feature-licences.md`.
6. Fable review at `xhigh`; fix; commit and push.

## Risks

- **A kind can be set wrong.** The gateway cannot tell an own model from a hosted one behind a relay. The kind is the operator's word, recorded in every start note; when joined, DataMesh's audit trail records who set it.
- **Restart to change rules.** Changes in DataMesh's register reach the gateway only at its next start. DataMesh's milestone 20 must restart the gateway after each change, or ask for a live reload (a later piece of work here, with its own review).
- **The model list differs from LiteLLM's.** The filter's answer has the fields OpenAI's clients need, not LiteLLM's extras.

## Not in step 5

- Personal-data masking (the contract's section 6) and turning on hosted models.
- A live reload of the rules file.
- A model server (step 6).
