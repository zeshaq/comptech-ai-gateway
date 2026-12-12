# Plan: step 3, limits per application

Written on 12 December 2026, after step 2 was finished (`78d8bb9bae`). Status: **draft; the recommended choices are taken under the owner's standing rule; to be reviewed by Fable, then built.**

The contract is `datamesh-integration.md`, section "3. Limits per application": requests per minute, tokens per minute and a budget per day, per application; a refusal is HTTP 429 with a plain sentence; each refusal emits an **event** that DataMesh will turn into alerts (the call record, step 4, carries events out of the gateway).

Words used here:

- **Application:** the identity from step 2, `label/application` (for example `platform-a/report-writer`).
- **Window:** the last 60 seconds for "per minute" limits; the current day (UTC, 00:00 to 24:00) for the daily budget.
- **Reservation:** tokens set aside for a call before it runs, because the real count is only known afterwards; replaced by the real count when it arrives.
- **Event:** one line in the gateway's log, in JSON, describing something DataMesh must know about (here: a refusal for a limit).

## The approach (recommended, taken)

**Limits live in our own layer, not in LiteLLM's.** LiteLLM's per-key limiter and budgets are MIT, but its budgets need its database and skip models with no price (`feature-licences.md`, section 2), and its limits are tied to its key table. Ours sit in the request filter beside sign-in, with the same identity, and need no database.

**What is counted:**

1. **Requests per minute:** counted at sign-in, before the body is read. A call past the limit is refused at once, without reading or parsing the body.
2. **Tokens per minute** and **tokens per day:** each call reserves an estimate before it runs:
   - the prompt estimate: the body's size in bytes divided by 3, rounded up (deliberately generous for Bangla and other scripts, and needing no tokenizer);
   - plus the answer allowance: the call's `max_tokens` or `max_completion_tokens`, or 1,024 when it gives neither;
   - times `n` for chat and completions.

   If the reservation would take the application past either limit, the call is refused before it reaches the model.
3. **The real count replaces the reservation.** A small recorder of ours inside LiteLLM (a LiteLLM callback class, MIT, `gateway/comptech/usage.py`) receives each call's real token count from LiteLLM's own record of the call (`standard_logging_object`: prompt, completion and total tokens) and swaps it for the reservation. To match the two, the filter gives each call a reservation number; our sign-in hook puts it in the identity's metadata, which LiteLLM copies into that record (`litellm/proxy/litellm_pre_call_utils.py:2794`).
4. **A call that fails** before the model answers gives back its reservation (LiteLLM reports zero tokens). A reservation with no report after 10 minutes is kept at its estimate and closed; the estimate is never less than the truth for a call that never reported.

**The daily budget is in tokens.** Local models have no money price, and the contract says "budget". A money budget comes with hosted models, which are off and are a recorded decision per sensitivity of data (rule 2).

**Refusals:** HTTP 429, a plain sentence naming the limit ("This application has used its 60 requests for this minute."), a `Retry-After` header with the seconds until the window has room, and an event line:

```
comptech-event: {"type": "limit_refused", "caller": "platform-a/report-writer", "limit": "requests_per_minute", "limit_value": 60, "retry_after_seconds": 12, "at": "2026-12-12T10:15:03Z"}
```

Events are rate-limited per application and limit to one per 10 seconds, so a caller hammering a closed limit cannot flood the log; the count of refusals folded into the next event is included (`"folded": 37`).

**One process.** Counts are kept in the gateway's memory. More than one process (uvicorn workers, or several copies of the container) would each keep their own counts and multiply the limits. So the gateway refuses to start as a worker process, and the README says to run one copy per platform until a shared store is chosen (a later, recorded decision, for example when joining DataMesh).

## Settings

In the sign-in file, beside each issuer's applications (so every registered application has limits, and none is unlimited):

```yaml
issuers:
  - label: platform-a
    # ... step 2 settings ...
    applications: [report-writer, sql-helper]
    default_limits:                 # required
      requests_per_minute: 60
      tokens_per_minute: 20000
      tokens_per_day: 500000
    application_limits:             # optional, per application, any of the three
      sql-helper: {tokens_per_day: 2000000}
```

Guard rules: `default_limits` required with all three; each value a whole number from 1 to 1,000,000,000; `application_limits` may name only registered applications and only these three keys.

## "Done when" points

1. **Requests per minute:** the call past the limit gets 429 with a plain sentence and `Retry-After`, before its body is read; after the window moves on, calls pass again.
2. **Tokens per minute and per day:** a call whose reservation would pass either limit gets 429; real counts replace reservations; a failed call gives its reservation back; an unreported reservation is closed at its estimate.
3. **Applications are kept apart:** one application's use never counts against another, including the same application id under two issuers.
4. **Events:** every refusal emits an event line (rate-limited, with the folded count); the line holds no prompt, token or key text.
5. **One process:** the gateway refuses to start as a worker of a multi-worker server.
6. **Written down and reviewed:** README, BRANDING.md, this plan's results; a Fable review at `xhigh` (limits decide what reaches a model).

## Tests

Times are injected (a clock the test controls), never waited for.

| Point | Test |
|---|---|
| 1 | Unit: the limiter with an injected clock (edges at 59 and 60 seconds); the filter refuses before reading the body (a `receive` that fails if called). Image: a limit of 2 per minute; the third call gets 429 and `Retry-After`. |
| 2 | Unit: reservation sizes (bytes/3, `max_tokens`, `n`); swap for the real count; give-back on failure; closing after 10 minutes; daily reset at 00:00 UTC. Image: with the stub reporting usage, a tokens-per-minute limit refuses the call that would pass it; the recorder swaps real counts (checked through the next refusal's arithmetic). |
| 3 | Unit: two applications, and the same id under two issuers, count apart. |
| 4 | Unit: event lines, their rate limit and folded count, no secret text. Image: an event line appears for a refusal. |
| 5 | Image: starting with `--workers 2` stops start-up with a plain sentence. |

## Tasks

1. Unit tests first (`tests/comptech/test_limits.py`).
2. `gateway/comptech/limits.py`: windows, reservations, refusals, events.
3. `gateway/comptech/usage.py`: the recorder (a LiteLLM callback), registered at start-up; added to the pinned callback set in `checks.py`.
4. The sign-in hook puts the reservation number in the identity's metadata; the filter checks requests per minute at sign-in and tokens after the body is checked.
5. Guard rules for the limit settings; the one-process check at start-up.
6. Image tests; README, BRANDING.md.
7. Fable review at `xhigh`; fix; commit and push.

## Risks

- **The estimate is rough.** bytes/3 over-counts English and may under-count some scripts; it bounds calls in flight, and the real count replaces it within moments. If real counts run far above estimates, the per-minute limit can be passed by the calls already in flight; their real counts still count, so the next calls are refused.
- **The recorder depends on LiteLLM's record of the call.** If an upstream merge changes where tokens or metadata sit, the reservations would close at their estimates (safe, but less precise); the image test catches it.
- **Restarting the gateway clears the counts.** Accepted for now; a shared store is a later decision.
- **Clock jumps:** windows use the monotonic clock; the daily budget uses the wall clock (UTC day).

## Not in step 3

The call record and sending events out (step 4); model rules per application (step 5); money budgets (with hosted models, a recorded decision); a shared store across processes.
