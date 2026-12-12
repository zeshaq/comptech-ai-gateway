# Plan: step 4, a record of every call

Written on 12 December 2026, after step 3 was finished (`77b476cd62`). Status: **draft; the recommended choices are taken under the owner's standing rule; to be reviewed by Fable, then built.**

The contract is `datamesh-integration.md`, section "4. A record of every call". Step 4 also carries out two things left by earlier steps: step 3's events (limit refusals, calls with no count), and step 2's last check (the application's name in LiteLLM's own record of the call).

Words used here:

- **Record keeper:** where records go. When joined, DataMesh's API, which writes them to its audit trail; standalone, a log file.
- **Fingerprint:** a keyed hash (HMAC-SHA256) of the prompt or the answer, made with a secret key held apart from the records. The same text always gives the same fingerprint, so it can be matched later, but the text cannot be read back from it.
- **Write-ahead record:** a short record written before a call is forwarded, so that no call can run unrecorded.

## The approach (recommended, taken)

**Each platform has its own record keeper.** Records and events of DataMesh's callers go only to DataMesh's keeper, and digidoc's only to digidoc's. The keeper is set per issuer in the sign-in file, beside the issuer's applications.

**Two records per call, both required:**

1. **Before the call (write-ahead):** written by the request filter, after sign-in, limits and the body check, just before the call is handed to LiteLLM: the call's number, the time, the application, the model, its kind, and the prompt's fingerprint. If it cannot be written, the call is refused with 503 and a plain sentence (the default), unless the issuer's settings say `on_keeper_failure: allow`, a recorded choice.
2. **After the call (final):** written when the call closes (at most 30 seconds after it ends, step 3's close): the outcome (answered, refused by the model, failed, timed out, caller left), the HTTP status, token counts (prompt, answer, total) and cost when known (from LiteLLM's record of the call), how long it took, the answer's fingerprint, and whether LiteLLM's own record named the same application (step 2's last check).

**Refusals are recorded too.** A call refused after sign-in (limits, body rules) gets one record with outcome `refused` and the reason's category. A call refused at sign-in has no trustworthy identity; it stays a log line (step 2) and is not sent to any platform's keeper.

**Events** from step 3 go to the same keeper as records, as their own entries (`"entry": "event"`), through `emit_event()`, re-pointed per issuer.

**If the final record cannot be written:** it is kept in memory and retried every few seconds. If records wait for more than 60 seconds, or more than 1,000 are waiting, the gateway stops serving (503, with the reason) until restarted: a gateway that cannot keep its record must not keep answering. Waiting records are written out at shutdown if possible.

**Fingerprints, not text, by default.** The prompt's fingerprint is taken over the body's model-facing content (the `messages`, `prompt` or `input`, in a fixed JSON form); the answer's over the answer text LiteLLM assembled (also for streams). Each issuer has its own key, from an environment setting it names (`COMPTECH_GW_RECORD_KEY_<LABEL>`, at least 32 characters, never the master key). Records name the key by a short label, so keys can be rotated.

**Keeping text** is a setting per application (`keep_text: true` under the issuer's `application_settings`), off by default. When on, the record holds the prompt and answer text as well as their fingerprints.

**The model's kind** is `own` for every model today: the guard allows only local model servers. Step 5 makes the kind a setting per model.

**Two kinds of keeper:**

- **File:** one JSON line per entry, appended to a file the issuer names (on a mounted `comptech-gw-` volume), written with `os.write` on a file opened for appending and flushed to disk (`fsync`) before the write counts as done. The guard checks the folder exists and can be written at start-up.
- **HTTP:** one POST per entry, JSON, to an address on the local network (judged like model addresses, and by the connection check), with a bearer token from an environment setting the issuer names, a 5-second timeout and no redirects. Success is a 2xx answer. DataMesh's milestone 20 points this at DataMesh's API; until then it is tested against the stub.

## Settings

In the sign-in file, per issuer:

```yaml
    record:
      file: /records/platform-a.jsonl          # or: url: http://records.platform-a.svc/v1/records
      # token_env: COMPTECH_GW_RECORD_TOKEN_PLATFORM_A   (url only)
      key_env: COMPTECH_GW_RECORD_KEY_PLATFORM_A        # the fingerprint key
      on_keeper_failure: refuse                 # or allow (a recorded choice)
    application_settings:
      report-writer: {keep_text: false}
```

Guard rules: `record` required (no platform without a record); exactly one of `file` or `url`; `token_env` only with `url`, and required with it; `key_env` names a `COMPTECH_GW_` setting that is set, at least 32 characters, and not the master key; `on_keeper_failure` `refuse` or `allow`; `application_settings` only for registered applications, only `keep_text`, true or false.

## What a record looks like

```json
{"entry": "call", "phase": "final", "call": 1834, "caller": "platform-a/report-writer",
 "model": "local-model", "model_kind": "own", "started": "2026-12-12T10:15:03Z", "duration_ms": 812,
 "outcome": "answered", "status": 200, "prompt_tokens": 210, "completion_tokens": 64, "total_tokens": 274,
 "cost": null, "prompt_fingerprint": "hmac-sha256:k1:3f9a…", "answer_fingerprint": "hmac-sha256:k1:a07c…",
 "litellm_named_caller": true}
```

No token, key, header or address text is ever in a record; text only when `keep_text` is on.

## "Done when" points

1. **Every model call has a write-ahead record and a final record** with the contract's fields, in its platform's keeper only.
2. **No call runs unrecorded:** when the keeper cannot take the write-ahead record, the call is refused (503) by default; with `allow`, it runs and an event says so. When final records cannot be written for 60 seconds, the gateway stops serving.
3. **Fingerprints, not text:** by default no prompt or answer text is in any record; fingerprints match for the same text and differ for different text or keys; `keep_text` adds text for that application only.
4. **Refusals after sign-in and step 3's events reach the keeper.**
5. **Step 2's last check:** the final record says whether LiteLLM's own record named the same application, and a test shows it does.
6. **Both keepers work:** file (appended, flushed) and HTTP (to the stub, with its token, refused when the keeper answers non-2xx or is down).
7. **Written down and reviewed:** README, BRANDING.md, this plan's results; a Fable review at `xhigh`.

## Tests

| Point | Test |
|---|---|
| 1 | Image: a chat call, a stream, a completion and an embedding each give two records in the file keeper with all fields; a second issuer's keeper gets none of them. |
| 2 | Image: a keeper file in a folder made read-only (or an HTTP keeper that answers 500) refuses the call with 503; with `allow` the call runs and an event is written; unit: the waiting queue's 60-second and 1,000-record limits stop serving (injected clock). |
| 3 | Unit: fingerprints (same text, different text, different key, fixed JSON form). Image: records hold no prompt or answer text by default; with `keep_text` on for one application, only its records hold text. |
| 4 | Image: a limit refusal gives a `refused` record and an event entry in the keeper. |
| 5 | Image: `litellm_named_caller` is true. |
| 6 | Unit: file keeper append and flush; HTTP keeper (status, timeout, no redirects, token). Image: the HTTP keeper against the stub. |

## Tasks

1. Unit tests first (`tests/comptech/test_records.py`).
2. `gateway/comptech/records.py`: keepers (file, HTTP), fingerprints, the call ledger (write-ahead, final, refusals), the waiting queue.
3. Connect: the request filter writes the write-ahead record and the refusal records; the usage recorder adds counts, cost, the answer's fingerprint and LiteLLM's caller name to the ledger; step 3's close writes the final record; `emit_event()` routes per issuer.
4. Guard rules for `record` and `application_settings`; the guard approves the keeper's host for lookup.
5. Image tests; README, BRANDING.md.
6. Fable review at `xhigh`; fix; commit and push.

## Risks

- **A slow keeper slows every call:** the write-ahead record is written before each call (5-second limit for HTTP). The README says to keep the keeper on the local network.
- **Disk flushes cost time** with the file keeper; acceptable at this gateway's scale.
- **LiteLLM's record of the call** may lack the answer for some streams (a caller who left); the final record then says the answer's fingerprint is missing.
- **Records in memory are lost** if the process is killed hard while the keeper is down; the 60-second limit bounds how many.

## Not in step 4

The model kinds per model and the model rules (step 5). Sending records anywhere outside the local network.
