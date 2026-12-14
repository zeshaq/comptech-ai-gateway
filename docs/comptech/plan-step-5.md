# Plan: step 5, the model-rules check

Written on 12 December 2026, after step 4 was finished (`4cd46be1ef`). Revised the same day after a Fable review at `xhigh` (table at the end). Status: **built, reviewed by Fable at `xhigh`, and done** (results at the end).

The contract is `datamesh-integration.md`, section "5. The model-rules check", and DataMesh's milestone 20 points 1, 2 and 4.

Words used here:

- **Model kind:** where a model runs. **own:** on the bank's own machines. **hosted:** run by an outside company (OpenAI, Anthropic and the rest), even when the gateway reaches it through a relay on the local network.
- **Model rules:** which kinds of model, and which models, each application may call.
- **Relay:** a server on the local network that passes calls on to a hosted model. The gateway only ever connects to local addresses, so a hosted model can only be reached this way. That is also why a model's kind cannot be worked out from its address: it must be a setting.
- **The rules file:** the file named by `COMPTECH_GW_SIGNIN_FILE`. It already holds the issuers, applications, limits and record settings; it now also holds the model kinds and model rules. One file, so that DataMesh (when joined) writes one file through its API.

## The approach (recommended, taken)

**Every model has a kind and an expected host, written in the rules file.** A new top-level section, `models`, describes each model in the LiteLLM settings file (`config.yaml`):

```yaml
models:
  local-model: {kind: own, host: vllm}
  relay-model: {kind: hosted, host: relay.models.svc}   # a hosted model reached through a relay
```

- The guard refuses to start unless `models` names exactly the models in `config.yaml`, each with exactly `kind` (`own` or `hosted`) and `host`. There is no default kind: a model with no kind is a mistake, not "own".
- `host` must equal the host name of the model's address in `config.yaml`, after the environment setting is read (lower case, no trailing dot). Re-pointing an "own" model at a relay in `config.yaml` or its environment therefore stops the gateway until the rules file is changed too. One host may not carry models of both kinds.
- LiteLLM's own settings are not changed (no `model_info`), so no LiteLLM feature is used for this step.
- Model names must fully match 1 to 64 ASCII letters, digits, dots, underscores, colons or hyphens, and no two may differ only in case. Today the guard accepts any name without a comma or slash, which lets a name such as `*` act as a LiteLLM wildcard.
- Records take `model_kind` from this table (step 4 wrote `own` for every model).

**The rules file is read strictly.** A repeated key (`relay-model` twice, an application twice) stops the gateway instead of the last one silently winning, as plain YAML loading does. Keys must be text; `kind`, kinds and model lists must be exact words, held as frozen sets. `config.yaml` is read by the guard with the same rule.

**Each platform has its own approved models.** Per issuer:

```yaml
    models: [local-model]               # required: this platform's approved list
    default_model_kinds: [own]          # required; [] means "feeds no model"
    application_settings:
      report-writer: {keep_text: false, model_kinds: [own], models: [local-model]}
      batch-loader:  {model_kinds: []}  # registered as feeding no model
```

- `models` per issuer is required, non-empty, and names models from the top-level table. A model may appear on both platforms' lists only if both list it.
- `default_model_kinds` is required: a list of kinds, possibly empty. It may never hold `hosted`: rule 2 says a hosted model is never a default.
- Per application, `model_kinds` replaces the default, and `models` (optional, non-empty when given) narrows the platform's list. Each model named there must be on the platform's list and of a kind in the application's kinds, or the guard refuses the file as contradictory.
- At start-up the gateway works out, once, a frozen set of allowed models for every application: the platform's list (or the application's), filtered to the application's kinds. The check and the model list both use that one set. The request filter must be given the rules; there is no "no rules means allow".
- How DataMesh's register maps on in this step: **none** → `[]`, **own** → `[own]`, **hosted** → `[own]` too, because hosted models are off (below). Once they can be turned on, **hosted** → `[own, hosted]`: an application registered for hosted models reads masked columns, so its data may also go to its own models.

**Hosted models stay switched off in this step.** The guard refuses any application whose `model_kinds` holds `hosted`, with the sentence: "Hosted models stay switched off until personal-data masking (the contract's section 6) is built; turning one on will also need a recorded decision." No environment or other setting changes this. Declaring a hosted model in `models` is allowed, so the refusal can be shown and tested. When masking is built, a later step adds `hosted_decision` (a reference to the recorded decision, written into the start note) as the condition for `hosted` in an application's kinds.

**The check, before every model call.** In the request filter, after sign-in and the body check, before the limits are reserved, the write-ahead record and LiteLLM:

1. An application whose allowed set is empty (kinds `[]`, or nothing on its list of its kinds) is refused before its body is read. Reason `no_models_allowed`; no model is known.
2. If the model is in the application's allowed set, the call goes on.
3. If the model is on the caller's platform list but its kind is not one the application may use: refused, reason `model_kind_not_allowed`, recorded with the model and its kind. Sentence: "This application may not use the model X: it is a hosted model, and this application may use own models only."
4. Otherwise (on the platform but not on the application's own list; on the other platform's list only; or not a model at all): refused, reason `model_not_approved`, with one sentence for every case: "model must be a model this gateway serves to this application; GET /v1/models lists them." The record names the model only when it is on the caller's platform list; otherwise the model is `null`, so a caller's text never reaches a record and a guess cannot tell another platform's model from a name that does not exist.

A refusal is HTTP 403, type `permission_error`. The body check no longer decides whether the model exists (it checks only that `model` is text); the model rules do, for every model-call path, streamed or not. The request counted against the per-minute limit is given back, as for every other refusal after sign-in. Nothing is reserved, so nothing reaches the model. The filter's present rule that skips records and log lines for every 403 is narrowed to sign-in refusals.

**Each refusal is recorded** in the platform's keeper as a refusal record (step 4), with the reason and, where known, `model` and `model_kind`. It is folded like other refusals (the first at once, then a count after 10 seconds), but per caller, reason **and model**. Fold keys stay few: the model in a key is always one of the caller's platform's models, or `null`. A log line names the caller, the reason and the model when it is known; never body text.

**After the filter, LiteLLM must call the model that was checked.**

- After start-up, `checks.py` also requires these to be empty: the router's `context_window_fallbacks`, `content_policy_fallbacks`, `model_group_alias`, `default_deployment` and wildcard patterns, and `litellm.model_alias_map`. Each would let LiteLLM call a model other than the one named. (Only the settings allow-list closes them today.)
- The final record compares LiteLLM's `model_group` (in its record of the call) with the checked model: `litellm_model_matches` is `true`, `false` or `null` (no report); `false` also raises an event, as step 4 does for the caller's name. LiteLLM's sensitive-data routing hook, which can rewrite the model, is inert without guardrails, and this comparison would show it.

**The model list answers per application.** `GET /v1/models` and `GET /models` are answered by the request filter itself: the application's allowed set, in OpenAI's shape (`{"object": "list", "data": [{"id", "object": "model", "created", "owned_by"}]}`). An application that feeds no model gets an empty list. LiteLLM's own `/models` routes are removed at start-up, so only the filter can answer them. Today LiteLLM lists every model to every caller.

**The start note records the rules in force, per platform.** Each platform's `gateway_started` entry gains `models` (that platform's models, with kind and host) and `model_rules` (its default kinds and each application's kinds and allowed models). Nothing about the other platform's models or applications goes in.

**Changes need a restart.** The rules file is read at start-up, as the issuers and limits are today. When joined, DataMesh writes the file through its API and restarts the gateway; a live reload is a later decision (see Risks).

**Not used:** LiteLLM's own model access per key (`UserAPIKeyAuth.models`, `can_key_call_model`, MIT and not gated). It is left unset: an empty list there means "every model", its wildcards, aliases and access groups would be a second set of rules, and it is not enforced on the custom sign-in path anyway without `custom_auth_run_common_checks`, which the guard does not allow. Nor is a LiteLLM pre-call hook used: the filter refuses before LiteLLM is called.

## "Done when" points

1. **Every model's kind and host are settings:** the guard refuses a missing, extra or unknown kind, a wrong host, one host with both kinds, a model name outside the allowed form or differing only by case, repeated keys and wrong types; records carry the kind from the setting.
2. **Each platform has its own approved models,** and an application's list is a subset of its platform's.
3. **Every model call is checked against the caller's allowed set:** another kind, another platform's model, a model off the application's list, or no model at all is refused with 403 and a plain sentence that names no other model; an application with no allowed model is refused before its body is read; nothing is reserved and the counted request is given back; the model server never sees a refused call. Every model-call path, streamed or not.
4. **Every refusal is recorded** in that platform's keeper only, with the reason and the model and kind when they are the platform's, folded per caller, reason and model; a log line says so without body text.
5. **LiteLLM calls the checked model:** renaming settings are empty after start-up; the final record says whether LiteLLM's model matched.
6. **Hosted models ship as none allowed:** `hosted` cannot be a default and cannot be given to an application in this step, by any setting; the image's settings list one model of kind `own`.
7. **The model list is per application,** answered by the filter, with LiteLLM's routes removed.
8. **The start note** holds that platform's models and rules only.
9. **Written down and reviewed:** README, BRANDING.md, `feature-licences.md` (its step 5 notes corrected), this plan's results; a Fable review at `xhigh` of the build.

## Tests

Unit tests use injected settings and clocks; image tests wait for a record or answer to appear, never for a fixed time.

| Point | Test |
|---|---|
| 1 | Unit (guard): `models` missing; no kind; kind `remote`; no host; a wrong host; one host with both kinds; an extra or missing model; `*`, a space, non-ASCII and case-only differences in names; a repeated model key, a repeated application, `model_kinds: own` (text, not a list), a number as a key; each refused with a plain sentence. Unit (records): with injected rules, a hosted model's write-ahead and final records say `hosted`, an own model's `own`. |
| 2 | Unit (settings): issuer `models` missing, empty, naming an unknown model; an application's `models` empty, off its platform's list, or of a kind outside its kinds; missing `default_model_kinds`; each refused. |
| 3 | Unit (rules and filter): own-only application calling a hosted model → 403, no reservation, request given back, inner app not called, on every path in `BODY_KINDS` with and without `stream`; the other platform's model and a made-up name give the same answer; off the application's list → 403; empty allowed set → 403 before the body is read (the receive function is never called); no 403 text holds another model's name. Image: with a second model of kind `hosted` pointing at the stub model server, an own-only application gets 403 and the stub sees no call; it calls the own model and is answered. |
| 4 | Unit: refusal records' reasons, models and kinds; `null` model for names off the platform; folding keys on the model (injected clock); the other platform's keeper gets nothing. Image: one refusal record in the keeper; a log line without the prompt's canary text. |
| 5 | Unit (checks): each renaming setting, when set, stops start-up. Unit (records): `litellm_model_matches` true, false (with an event), `null`. Image: `true` on an answered call. |
| 6 | Unit (guard): `hosted` in `default_model_kinds` or in an application's kinds refused, whatever the environment; a declared hosted model that no application may use accepted. Unit (repository): the image's `config.yaml` and the README example have one `own` model. |
| 7 | Unit: the model list per application, empty for no allowed models, inner app not called. Image: two applications see different lists; LiteLLM's `/models` routes are gone from the route table. |
| 8 | Unit: each platform's start note holds its own models and applications and none of the other's. Image: the start note in the keeper. |

## Tasks

1. Unit tests first: `tests/comptech/test_model_rules.py`, additions to `test_guard.py`, `test_request_filter.py`, `test_records.py`, `test_signin.py`, `test_checks.py`.
2. `gateway/comptech/model_rules.py`: the strict YAML loader; reading and checking `models` and the per-platform and per-application rules; `ModelRules` with a frozen allowed set per caller, `check(caller, model)` and `models_for(caller)`.
3. Settings: `signin.py` and the guard use the strict loader and accept the new keys; the guard cross-checks `models` against `config.yaml` (names, hosts) and tightens model names; `checks.py` requires the renaming settings to be empty.
4. The filter: the check, the 403 answer, the model list answer, the body check's model rule reduced to "text". Records: `model_kind` from the table; refusal records with model and kind; folding per model; `litellm_model_matches`; start notes per platform. `main.py`: build the rules, remove LiteLLM's `/models` routes.
5. Image tests (a test settings file with a second, hosted model pointing at the stub); README, BRANDING.md, `feature-licences.md`.
6. Fable review at `xhigh`; fix; commit and push.

## Risks

- **A kind can be set wrong.** The gateway cannot tell an own model from a hosted one behind a relay. The kind is the operator's word, recorded in every start note; when joined, DataMesh's audit trail records who set it. The expected host ties the word to an address: changing the address alone stops the gateway.
- **Restart to change rules.** Changes in DataMesh's register reach the gateway only at its next start. DataMesh's milestone 20 must restart the gateway after each change, or ask for a live reload (a later piece of work here, with its own review).
- **The model list differs from LiteLLM's.** The filter's answer has the fields OpenAI's clients need, not LiteLLM's extras.

## Not in step 5

- Personal-data masking (the contract's section 6) and turning on hosted models.
- A live reload of the rules file.
- A model server (step 6).

## Fable review of the plan at `xhigh` (12 December 2026) and what was changed

The review found the order of the check and keeping hosted models off sound. What it found, and what was changed:

| # | Finding | Change |
|---|---|---|
| 1 | One model table for both platforms: one platform's applications could call the other's models, and the different answers for "unknown" and "not allowed" let a caller confirm the other platform's model names. | Each platform has its own approved list; the other platform's models get the same answer as a name that does not exist; start notes hold only that platform's models. |
| 2 | Plain YAML loading lets a repeated key silently change a kind; text in place of a list matches part-words. | A strict loader refuses repeated keys; exact words in frozen sets; type tests. |
| 3 | The kind is tied to a name while the address is in another file. | Each model names its expected host, checked against `config.yaml`; one host cannot carry both kinds. |
| 4 | Nothing after the filter confirms which model LiteLLM called. | Renaming settings must be empty after start-up; the final record compares LiteLLM's model with the checked one. |
| 5 | The DataMesh mapping (hosted → `[own, hosted]`) contradicted the guard. | In this step hosted maps to `[own]`. |
| 6 | Tests that would pass with the property broken. | A unit test with injected rules where a hosted call's records say `hosted`; tests for each contradiction; every path, streamed or not; injected clocks and condition waits stated. |
| 7 | Smaller points: 403s skipped for records and logs; folding is 10 seconds, not 60; `no_models_allowed` has no model; an empty allowed set; "no rules means allow"; ASCII and case; the unknown model's reason; LiteLLM's `/models` routes; `feature-licences.md` said the hook must return a list. | All taken as written above. |

## Results (12 December 2026)

Built as planned.

- `gateway/comptech/model_rules.py`: the strict YAML loader; checks of the `models` section, each platform's approved models and default kinds, and each application's kinds and models; `ModelRules`, with one frozen allowed set per application, the check, the model list and the start note.
- The request filter refuses a model the application may not call with 403, before any limit is reserved; an application that may call no model is refused before its body is read; the model list is answered by the filter. The body check now only requires `model` to be text.
- Records take the model's kind from the rules; refusal records carry the model and kind when they are the platform's; folding is per caller, reason and model; final records carry `litellm_model_matches`; start notes hold the platform's models and rules.
- Guard: the `models` section is required and checked against `config.yaml`; model names are plain ASCII, with no case-only differences; both files are read strictly. `checks.py` requires every setting that could make LiteLLM call another model to be empty after start-up. LiteLLM's own `/models` routes are removed.

Changes from the plan:

- A model's `host` is its host name **and port** (`vllm:8000`), so moving a model to another port on the same machine is caught too; an IPv6 address is written in brackets.
- Final records compare LiteLLM's address with the model's host and port, not only its model name (review below).

### Fable review of the build at `xhigh` (12 December 2026) and what was done

The review found no way for a call to reach a model it should not: every model call that reaches LiteLLM has passed the check, on every path, streamed or not; caller text never reaches a record, a fold key or a log line; sign-in refusals stay unrecorded and model refusals are always recorded. What it found, and what was done:

| # | Finding | Fix |
|---|---|---|
| 1 | `litellm_model_matches` compared only the model group, which is the name LiteLLM was asked for: an alias, fallback or wildcard inside LiteLLM's router would still show `true`. | The final record also compares the address LiteLLM used with the model's host and port in the rules file. One host name never carries both kinds, so a call sent to another kind's model shows `false`. Unit test; the image test checks `true` for chat, a stream, completions and embeddings, and `true` or "not known" for a failed call. |
| 2 | The rules in use came from a second, unchecked read of the file: a file rewritten during start-up could give rules other than the ones checked. | `main.py` reads both files once more, checks exactly those objects (`guard.check_loaded`) and builds from them. `ModelRules` itself refuses to build with hosted kinds or models outside a platform's list. The README asks for the file to be replaced in one step. |
| 3 | The after-start-up checks passed when a setting could not be found, and missed four settings. | A setting that cannot be found is a problem; the proxy's model and address overrides for every call (`user_model`, `user_api_base`) and the router's `team_pattern_routers` and `provider_default_deployment_ids` are checked too. The image starts, so the real router has every setting named. |
| 4 | Test gaps: the kind handed from the filter to the record was tested only for `own`; `litellm_model_matches` only for one chat call; no unit test that sign-in refusals stay unrecorded; the guard's cross-check wiring tested only in the image; an image test that could race. | Tests for each, the hosted kind with the allowed kinds widened in memory only; the image test waits for every record. |
| 5 | A later report could turn a mismatch back to `true`. | Once `false`, a call stays `false`; the event is raised once. |
| 6 | A file that is not UTF-8, or nested too deeply, stopped the guard with a traceback. | A plain sentence for each. |
| 7 | The host tie ignored the port, and an IPv6 address could not be written. | Host and port; IPv6 in brackets. |
| 8 | Small points: an old docstring, an unused function, the records' docstring and the start note's hosts, mixed names for the rules file, this plan's status. | Fixed. |

### Verification review at `xhigh` (12 December 2026) and what was done

The fixes were confirmed, and no way was found for a call to reach a wrong model. Every setting the start-up checks name exists in this LiteLLM and is empty on a clean start. Gaps found, and what was done:

| Finding | Fix |
|---|---|
| A mismatch LiteLLM reports after the final record (it reports some attempts from a background worker) was dropped. | Finished calls are kept for 2 minutes; a late mismatch raises the event (`after_final: true`). The final record itself cannot change. |
| Two models of one kind on the same host and port could not be told apart; a later report with no address turned `true` back to "not known"; an empty report gave `false`. | Final records also compare LiteLLM's deployment id with the model's own (read from the router after start-up); `true` is never undone by a report that says nothing; a report without a model name or address is "not known". |
| Other odd YAML values (a date such as 2026-99-99, `!!int abc`, a huge number) and an alias referring to itself still ended in a traceback, some printing the value. | Aliases (`*name`) are refused by the strict loader; any value YAML cannot make gives one sentence, without the value. |
| The router's `fallbacks`, `num_retries` and `retry_policy` still passed when missing; four routing settings beside `auto_routers` were not checked. | Missing counts as set; `complexity_routers`, `quality_routers`, `adaptive_routers` and `routing_plugins` must be empty. |
| Tests that could not fail: the event raised once, the names checked (taken from the code under test), the names in real LiteLLM, `main.py`'s wiring. | Tests for each: the names are written out in the test, and a test reads LiteLLM's source for each one. |
| Nits: port 0; IPv6 and IPv4-mapped addresses spelled two ways; "sign-in file" in one message. | One spelling per address (the rules file must use it); fixed. |

The full image suite (92 tests) passed on the build before this round, and again after it (14 December 2026). Unit and repository tests: 858 passed.
