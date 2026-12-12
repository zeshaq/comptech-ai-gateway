# Plan: step 4, a record of every call

Written on 12 December 2026, after step 3 was finished (`77b476cd62`). Revised the same day after a Fable review (high effort). Status: **approved under the owner's standing rule to take the recommended choices; being built.**

The contract is `datamesh-integration.md`, section "4. A record of every call". Step 4 also carries out step 3's events (limit refusals, calls with no count) and step 2's last check (the application's name in LiteLLM's own record of the call).

Words used here:

- **Record keeper (keeper):** where entries go. When joined, DataMesh's API, which writes them to its audit trail; standalone, a file.
- **Entry:** one JSON object sent to a keeper: a call record, a refusal record, an event, or a start or stop note.
- **Fingerprint:** a keyed hash (HMAC-SHA256) of text, made with a secret key held apart from the records. The same text always gives the same fingerprint, so it can be matched later; the text cannot be read back.
- **POST, 2xx, bearer token:** an HTTP request that sends data; an answer code from 200 to 299, meaning "done"; a secret sent in the `Authorization` header to prove who is sending.

## The approach (recommended, taken)

**Each platform (issuer) has its own keeper, queue and gate.** Entries about DataMesh's callers go only to DataMesh's keeper, and digidoc's only to digidoc's. A keeper outage affects only that platform's callers. Nothing about records ever fails the health probes, so the container platform does not restart the gateway (and lose waiting entries) because a keeper is down.

**Every entry has a unique id:** `<start-up id>-<platform label>-<number>`, where the start-up id is random for each gateway start and the number counts per keeper. The HTTP keeper also gets it as an `Idempotency-Key` header: the keeper must store an id once, even if it arrives twice. Call numbers inside one keeper never reveal another platform's volume.

**A start note opens each keeper.** At start-up the gateway writes a `gateway_started` entry to every keeper, holding the start-up id, the gateway's version, and the platform's settings that matter (`on_keeper_failure`, which applications keep text). If any keeper cannot take it, start-up stops. It also explains write-ahead records left without a final record by a crash.

**Two records per model call:**

1. **Write-ahead,** by the request filter after sign-in, limits and the body check, just before the call goes to LiteLLM: the id, the time, the application, the model, its kind, the prompt's fingerprint. The call waits until the keeper has it (flushed to disk, or a 2xx answer). If the keeper cannot take it:
   - with `on_keeper_failure: refuse` (the default), the call gets 503 and a plain sentence, the limiter gives back the call's request, minute and day, and a final record `refused (keeper unavailable)` is queued in case the write-ahead was in fact stored;
   - with `allow`, a recorded choice, the call runs, and an event says so.
2. **Final,** once the call has ended and LiteLLM has reported, or 30 seconds after the end if no report comes: outcome, HTTP status, token counts, cost if known, how long it took, the answer's fingerprint, and whether LiteLLM's own record named the same application (`true`, `false`, or `null` with no report; `false` also raises an event).

**At shutdown,** the gateway stops taking calls, writes a final record for every open call (outcome `gateway_stopped`), then writes out waiting entries for up to 10 seconds, and writes a `gateway_stopped` note.

**The queue and gate, per platform:** entries the keeper could not take wait in memory and are retried every few seconds. While any entry has waited more than 60 seconds, or more than 1,000 entries or 50 MB wait, that platform's calls are refused with 503 ("this platform's record keeper cannot be reached"); retries continue and calls resume by themselves once the queue drains. Under `allow`, the oldest waiting entries are dropped past those limits instead, with a count logged and written once the keeper is back.

**Refusals and events** go through the same queue. A call refused after sign-in (limits, body rules) is recorded with outcome `refused` and the reason's category; refusal records are folded like step 3's events (the first of a burst at once, then a count). A call refused at sign-in has no trustworthy identity: it stays a log line and goes to no keeper.

**Outcomes:**

| Outcome | When |
|---|---|
| `answered` | 2xx status and LiteLLM reported success |
| `stream_failed` | 2xx status, but LiteLLM reported a failure (a stream that broke midway) |
| `caller_left` | the caller disconnected before the answer was complete (seen by the filter) |
| `timed_out` | 408 |
| `model_refused` | another 4xx from LiteLLM or the model |
| `model_failed` | 5xx |
| `refused` | refused by the gateway after sign-in (limits, body, keeper) |
| `gateway_stopped` | the gateway shut down during the call |
| `unknown` | none of the above (for example no status and no report) |

**Fingerprints (version 1):**

- Key: for each application and field, a key derived from the platform's secret: `HMAC-SHA256(platform key, "comptech-fp-v1|" + application + "|" + field)`. One application's fingerprints cannot be tested against another's, even by someone with access to both records.
- Input: `"comptech-fp-v1\0" + field + "\0"` followed by the canonical JSON of the content: keys sorted, separators `,` and `:`, `ensure_ascii` on (so any odd character becomes an escape and never breaks encoding).
- Prompt content: for chat, `messages` plus `tools`, `tool_choice` and `response_format` when present; for completions, `prompt` and `suffix`; for embeddings, `input`. Settings such as `temperature`, `max_tokens` or `user` are left out. Text given as a plain string and as text parts fingerprints differently.
- Answer content: the list of choices LiteLLM assembled (for chat, each choice's `content` and `tool_calls`; for completions, each choice's `text`), so `n` above 1 is covered. Embeddings have no answer fingerprint, and vectors are never kept.
- Records carry `fingerprint_key_id` from the settings (`key_id`), so keys can be rotated.
- A small offline tool, `python -m gateway.comptech.fingerprint`, computes a fingerprint from a body, the application, the field and a key, so a bank can match text later.

**Keeping text** is a setting per application (`keep_text: true`), off by default. When on, the record also holds the prompt and answer content.

**What never reaches a record:** records are built from a closed list of keys. Never copied: tokens, keys, headers, LiteLLM's error strings, model addresses, the caller's address or user agent. The model's kind is `own` for every model today (only local model servers are allowed); step 5 makes it a setting.

**Cost** is LiteLLM's `kwargs["response_cost"]` when it is a number; otherwise `null` (LiteLLM's record turns an unknown cost into 0.0).

**LiteLLM settings that would blind the record** are checked after start-up: `litellm.turn_off_message_logging` must be off; "no-log" calls cannot happen (the body rules refuse the field).

**Two kinds of keeper:**

- **File:** one JSON line per entry, appended. A writer runs off the event loop and flushes to disk (`fsync`) once per batch; a write-ahead record counts as written only after its batch is flushed. The file is opened for appending, created with mode 0600, never through a symbolic link, regular files only, and reopened if it was moved away (rotation). The image creates `/records`, owned by the gateway's user and writable by group 0, for a mounted volume.
- **HTTP:** one POST per entry, JSON, to an `https` address on the local network (or `http` with `allow_plain_http: true`, as for sign-in), with a `ca_file` for a bank's own certificate authority, a bearer token from an environment setting, a total time limit of 5 seconds, one pooled connection, no redirects, no query string. Only 2xx counts; any other answer (including 400 or 401) keeps the entry waiting and is logged.

## Settings

Per issuer in the sign-in file:

```yaml
    record:
      file: /records/platform-a.jsonl            # or url: https://records.platform-a.svc/v1/entries
      # ca_file, allow_plain_http, token_env      (url only; token_env required with url)
      key_env: COMPTECH_GW_RECORD_KEY_PLATFORM_A  # the fingerprint secret
      key_id: k1
      on_keeper_failure: refuse                   # or allow (a recorded choice)
    application_settings:
      report-writer: {keep_text: false}
```

Guard rules: `record` required; exactly one of `file` or `url`; `file` under `/records`; `token_env` with `url` only; `key_env` a set `COMPTECH_GW_` setting, at least 32 characters, not the master key; files, URLs, tokens and keys all different between platforms; `key_id` short text; `on_keeper_failure` `refuse` or `allow`; `application_settings` only registered applications, only `keep_text`, true or false.

## "Done when" points

1. **Every model call has a write-ahead and a final record** with the contract's fields, in its platform's keeper only, with unique ids.
2. **No call runs unrecorded:** a keeper that cannot take the write-ahead refuses the call (503) by default and gives back its limits; with `allow` the call runs and an event says so; waiting finals gate that platform only and recover by themselves; the probes never fail for records.
3. **Fingerprints, not text:** no prompt, answer or secret text in any record or log by default; fingerprints match for the same text, differ for different text, application, field or key; the offline tool reproduces them; `keep_text` adds text for that application only.
4. **Refusals after sign-in and events reach the keeper,** folded.
5. **Step 2's last check:** the final record says whether LiteLLM named the same application.
6. **Both keepers work,** including retries stored once, rotation, and a crash leaving an explained orphan.
7. **Start, shutdown and outcomes** behave as in the tables above.
8. **Written down and reviewed:** README, BRANDING.md, this plan's results; a Fable review at `xhigh`.

## Tests

| Point | Test |
|---|---|
| 1 | Image: chat, stream, completion and embedding calls each give two records with all fields in the file keeper; the other platform's keeper gets none (both directions). |
| 2 | Image: a read-only keeper folder or an HTTP keeper answering 500 refuses calls with 503 and gives back limits; the other platform keeps working; the probes stay 200; with `allow` the call runs with an event. Unit: gate limits (60 seconds, 1,000 entries, 50 MB) with an injected clock, and recovery. |
| 3 | Unit: fingerprint definition, per-application keys, the offline tool. Image: canary strings in the prompt, answer, `user` field, token and a model error body appear in no keeper entry and no log line; with `keep_text` on, only that application's records hold text. |
| 4 | Image: a limit refusal flood gives one refusal record and a folded count. |
| 5 | Image: `litellm_named_caller` is true. |
| 6 | Unit: file keeper (append, batch flush, rotation, 0600, no symbolic link); HTTP keeper (2xx only, time limit, no redirects, token, idempotency key). Image: the HTTP keeper against the stub, a retried entry stored once; a killed gateway leaves a write-ahead explained by the next start note. |
| 7 | Unit: the outcome table. Image: a caller leaving a stream gives `caller_left`; a shutdown gives `gateway_stopped` finals. |

## Tasks

1. Unit tests first (`tests/comptech/test_records.py`, `test_fingerprint.py`).
2. `gateway/comptech/records.py` (keepers, queue, gate, entries, outcomes) and `fingerprint.py` (definition and offline tool).
3. Connect: the filter writes write-ahead and refusal records and notices callers leaving; the usage recorder adds counts, cost, the answer's fingerprint and LiteLLM's caller name; the limiter gains a cancel; finals at report or close; events routed per issuer; start and stop notes.
4. Guard rules; `checks.py` assertions; `/records` in the Dockerfile.
5. Image tests; README, BRANDING.md.
6. Fable review at `xhigh`; fix; commit and push (the owner's standing instruction of 12 December 2026; CLAUDE.md still says the owner decides, and the owner can align it).

## Risks

- **A slow keeper slows calls:** the write-ahead is waited for (5 seconds at most). Keep keepers on the local network.
- **A hard kill loses waiting entries** (at most 60 seconds' worth while a keeper is down); the next start note explains the orphans.
- **LiteLLM's report is best effort:** a final record without counts says so (`null`), and step 3's estimate stays charged.

## Not in step 4

Model kinds per model and the model rules (step 5).

## Results (12 December 2026)

Built as planned.

- `gateway/comptech/records.py`: file and HTTP keepers; per-platform queues, gates and unique ids; the call ledger (write-ahead, final, refusals folded, outcomes, shutdown finals); events routed to each platform's keeper.
- `gateway/comptech/fingerprint.py`: fingerprints version 1, with keys per application and field, and the offline tool.
- The request filter writes the write-ahead record (refusing with 503 and giving limits back if the keeper cannot take it), records refusals after sign-in, and notices callers who leave; the usage recorder feeds counts, cost (`kwargs["response_cost"]`), the answer's fingerprint and LiteLLM's caller name; `main.py` writes start and stop notes and drains queues at shutdown; `/records` is in the image.
- Guard: `record` required and checked (keys, tokens, files and addresses different per platform; secrets at least 32 or 16 characters and not the master key; the folder writable); `checks.py` requires LiteLLM's message logging to stay on.

Changes from the plan:

- A crash leaving a write-ahead record without a final is explained by the next start note (a new start-up id); there is no image test that kills the gateway mid-call.
- The two-platform separation is tested at unit level (records and events go only to their own platform's keeper); the image tests use one platform.

### Fable review at `xhigh` (12 December 2026) and what was done

The review confirmed the core: no model call ran without a write-ahead record; refused calls gave their limits back; one platform's keeper outage left the other platform and the probes working; no token, key, keeper address or answer text reached a record or log. What it found, and what was done:

| # | Finding | Fix |
|---|---|---|
| 1 | Streamed completions all got the same answer fingerprint: LiteLLM records them in chat shape, so `text` was empty. | The answer falls back to the message content; chat answers also include `reasoning_content`. Image test: the gateway's fingerprint equals one computed from the definition, and two streamed completions differ. |
| 2 | LiteLLM's and uvicorn's error lines can quote a model error that echoes the prompt, and the model's address. | Warnings and errors from those loggers keep only where they happened; no message text, no traceback. Image test: a model error echoing a canary prompt leaves neither the prompt nor the address in the log. |
| 3 | Call numbers came from one counter shared by both platforms, and ids were the same in both keepers. | Calls are numbered per platform; ids are `<start-up id>-<label>-<number>`. |
| 4 | A healthy keeper closed the gate under load: the writer slept 3 seconds between batches even with no failure. | It sleeps only after a failure; more waiting is written at once (also at shutdown). |
| 5 | The write-ahead wait had no limit while calls queued on a lock. | No shared lock (the file keeper serialises in its own thread; the HTTP keeper pools 4 connections); one 5-second deadline per write-ahead; a failed write-ahead closes the gate until a write succeeds again (the writer checks the keeper every few seconds). |
| 6 | The guard compared setting names, not values. | Keys, tokens, files and keeper addresses (normalised) are compared by value across platforms. |
| 7 | A full disk left half a line. | A failed write is cut back to the earlier size. |
| 8 | Shutdown waited without limit for open calls, and drained platforms one after another. | uvicorn's graceful stop is limited to 20 seconds (`gateway_stopped` finals for calls still running); platforms drain together. README: give the container a stop grace period of at least 40 seconds. Image test: a stop during a call writes a `gateway_stopped` final. |
| 9 | `litellm_named_caller` proved little on its own. | Final records also say whether the messages LiteLLM recorded match the write-ahead's (`litellm_prompt_matches`, chat calls). |
| 10 | Cost was always 0.0. | 0.0 (a model with no price) is recorded as unknown (`null`). |
| 11 | Calls refused by the keeper's gate left no record; `/records` passed with no volume mounted. | Gate refusals are recorded (folded) once the keeper is back; the guard requires a separate volume at `/records`. |
| 12 | Tests that passed with the property broken. | Answer fingerprints checked against the definition; the shutdown test has an open call; the HTTP keeper test forces retries and counts posts; unit tests for the deadline, the gate, pacing, per-platform numbers, the prompt comparison, the half-line cut, value comparisons and the volume check. |
| nits | Passed values could replace `id`; errors in the usage recorder were silent; an existing file's mode was not corrected. | Fixed keys are set last; a short log line names the error type; the file is set to 0600 on opening. |

### Verification review at `xhigh` (12 December 2026) and what was done

The fixes were confirmed; no call ran unrecorded and no prompt, answer or model address reached a record or log. One regression and some smaller points were found:

| Finding | Fix |
|---|---|
| The file keeper wrote in the shared thread pool: a record disk that hangs (rather than failing) could fill the pool and stall the other platform's keeper and name lookups. | Each file keeper has a thread of its own; a hung disk blocks only that keeper. Unit test: many waits on a hung disk leave the shared pool free. |
| A slow batch, after its time limit, was written by its thread and then written again. | A started batch is never abandoned or started again: the writer waits for the same write. Unit test. |
| Shutdown could pass 40 seconds. | Each batch gets only the time left; stop notes go together; the README asks for a 60-second stop grace period. |
| The log filter hid what operators need (a port in use) and missed uvicorn's access lines (caller address, query string). | Exception types and uvicorn's own messages are kept (without tracebacks); access lines drop the address and the query; the asyncio logger and Python warnings are filtered too. The filters are in `logs.py`, with unit tests. |
| A call refused for a failed write-ahead was recorded twice. | Recorded once (its own final record). |
| A record file owned by another user leaked a descriptor. | It is closed, with a plain sentence. |
| Seen during the review: after model failures, LiteLLM's router answered 429 for some seconds (its cooldown). | Cooldowns are off, set on the router after start-up and checked by `checks.py`. |
| Nits: default ports in the URL comparison; old id form in the pages; `keeper_check` undocumented; a "stored once" assertion that could not fail; no image test of the volume refusal. | Fixed; the stub keeper now keeps duplicates, so the assertion can fail; an image test for the volume refusal. |

