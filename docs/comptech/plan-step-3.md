# Plan: step 3, limits per application

Written on 12 December 2026, after step 2 was finished (`78d8bb9bae`). Revised the same day after a Fable review (high effort). Status: **approved under the owner's standing rule to take the recommended choices; being built.**

The contract is `datamesh-integration.md`, section "3. Limits per application": requests per minute, tokens per minute and a budget per day, per application; a refusal is HTTP 429 with a plain sentence; each refusal emits an **event** that DataMesh turns into alerts. The events leave the gateway with the call record in step 4; until then they are written to the gateway's log through one function that step 4 re-points.

Words used here:

- **Application:** the identity from step 2, `label/application`.
- **Window:** the last 60 seconds, kept as 60 one-second counters, for "per minute" limits; the UTC day for the daily budget.
- **Reservation:** tokens set aside for a call before it runs, because the real count is known only afterwards.
- **Event:** one JSON line describing something DataMesh must know about.

## The approach (recommended, taken)

**Limits live in our own layer**, beside sign-in, with the same identity and no database. A monetary reservation depends on the cost estimate. The gateway needs a daily token limit for ordinary chat regardless of price. See the [comparison with the native limiter](litellm-reuse.md#limits)

**Requests per minute** are counted at sign-in, before the body is read. A call past the limit is refused at once. Refused calls are not counted, so a caller that retries recovers when the window moves on.

**Tokens per minute and per day** use reservations:

1. **Before the call:** the filter estimates the call and checks both limits:
   - prompt: the body's size in bytes divided by 2, rounded up (a rough, generous figure needing no tokenizer); for embeddings given as token numbers, the count of numbers;
   - answer: `max_tokens` (or `max_completion_tokens`) times `max(n, best_of)` times the number of prompts; embeddings have no answer;
   - **when a chat or completion call gives no answer limit, the filter writes one into the copy it hands on**: the issuer's `default_max_tokens` (1,024 by default). The model then cannot write more than was reserved.
2. **During the call:** the reservation counts against both limits.
3. **Real counts:** a small recorder of ours inside LiteLLM (a LiteLLM callback class, MIT, `gateway/comptech/usage.py`, registered at start-up and part of the pinned callback set) reads each report from LiteLLM's record of the call: the top-level `prompt_tokens`, `completion_tokens` and `total_tokens` of `standard_logging_object`, and the reservation number our sign-in hook put in the identity's metadata, which arrives at `standard_logging_object["metadata"]["user_api_key_auth_metadata"]`. Every report is added, success or failure; once the sum is above zero it replaces the reservation, and a sum of zero never lowers it. (LiteLLM's own retries are switched off, because it reported each failed attempt as 0 tokens.)
4. **The end of the call is known by the filter** (`try/finally` around the call into LiteLLM). When it ends:
   - if any report arrived, the reports' sum replaces the reservation, in the minute window (charged to the second the call started) and the day (charged to the day it started);
   - if no count above zero arrived within 30 seconds of the end, the minute keeps the estimate; the day keeps it too, unless the answer shows no model work was possible (a refusal such as 400 or 429, or a model-server failure, 5xx). A timeout (408), a caller who left (499) or an answer with no count keeps it for the day;
   - a report arriving later still counts, the same way.
5. **The day never goes backwards**, and a correction after midnight changes only the day the call started, never the new day.

**The daily budget is in tokens.** Local models have no price. A money budget comes with hosted models, a recorded decision (rule 2). Using tokens for "budget" needs DataMesh's and digidoc's agreement; it is listed as an open point for the owner.

**Refusals:** HTTP 429, error type `rate_limit_error`, a plain sentence naming the limit ("This application has used its 60 requests for this minute."), and `Retry-After` in whole seconds (at least 1) until the window has room. A call whose estimate alone is more than the whole limit gets its own sentence ("This call alone needs more tokens than this application's limit per minute.") and no `Retry-After`.

**Events** go through one function, `emit_event()` in `gateway/comptech/events.py`, which step 4 re-points to the record keeper:

```
comptech-event: {"type": "limit_refused", "caller": "platform-a/report-writer", "limit": "requests_per_minute", "limit_value": 60, "retry_after_seconds": 12, "at": "2026-12-12T10:15:03Z", "folded": 0}
```

The first refusal of a burst is sent at once; further refusals for the same application and limit within 10 seconds are folded; a background task sends a closing event with the folded count when a burst has been quiet for 10 seconds. No prompt, token or key text is ever in an event.

**One process.** Counts live in the gateway's memory. At start-up the gateway binds an abstract unix socket (a name that exists only inside the container's network space). A second process in the same container (uvicorn workers, gunicorn) cannot bind it: it logs a plain sentence, asks its parent process to stop, and exits, so the container stops. Several containers cannot be detected from inside; the README says to run one copy per platform until a shared store is chosen. A restart clears the counts; keeping the day's count in a small file on a `comptech-gw-` volume is an open point for the owner.

## Settings

In the sign-in file, beside each issuer's applications:

```yaml
    default_limits:                 # required
      requests_per_minute: 60
      tokens_per_minute: 20000
      tokens_per_day: 500000
    default_max_tokens: 1024        # optional; written into calls that give no answer limit
    application_limits:             # optional, per registered application
      sql-helper: {tokens_per_day: 2000000}
```

Guard rules: `default_limits` with all three; each a whole number from 1 to 1,000,000,000; `default_max_tokens` from 1 to 1,000,000; `application_limits` naming only registered applications and only the three keys.

## "Done when" points

1. **Requests per minute:** the call past the limit gets 429, `Retry-After` and a plain sentence, before its body is read; refused calls do not count; after the window moves on, calls pass again.
2. **Tokens:** a call whose reservation would pass the minute or day limit gets 429; a call bigger than a whole limit gets its own sentence; an answer limit is written into calls without one; reports replace reservations by the rules above (retries, failures, late reports, no report, midnight).
3. **Applications kept apart**, including the same id under two issuers.
4. **Events** for refusals, folded and closed as above, through `emit_event()`, with no secret text.
5. **One process:** a container started with more than one worker stops, or never serves.
6. **Written down and reviewed:** README, BRANDING.md, `feature-licences.md` section 2, this plan's results; a Fable review at `xhigh`.

## Tests

Times are injected (a clock the test controls); image tests wait for conditions.

| Point | Test |
|---|---|
| 1 | Unit: buckets at 59/60 seconds; refused calls not counted; the filter refuses before reading the body. Image: limit 2 per minute; the third call gets 429 with `Retry-After`. |
| 2 | Unit: estimates (bytes/2, `max_tokens`, `n`, `best_of`, prompt lists, embeddings by text and by token numbers); written answer limit; too-big call; reports summed (failure then success on one reservation); no report within 30 seconds; late report; midnight. Image: the stub reports usage; a tokens-per-minute limit refuses the next call once real counts arrive (polled until refused, not timed); timeout; a caller leaving mid-stream; a completions stream; embeddings. |
| 3 | Unit: two applications and the same id under two issuers count apart. |
| 4 | Unit: first event at once, folding, closing event, no secret text. Image: an event line for a refusal. |
| 5 | Image: `--workers 2` never serves and the container stops. |

## Tasks

1. Unit tests first (`tests/comptech/test_limits.py`, `test_usage.py`, `test_events.py`).
2. `gateway/comptech/limits.py` (buckets, reservations, refusals), `events.py`, `usage.py`.
3. The sign-in hook adds the reservation number to the identity's metadata; the filter checks requests at sign-in, tokens after the body is checked, writes the answer limit, and closes the call in `try/finally`; 429 is labelled `rate_limit_error` and not logged as a body refusal.
4. Guard rules; the one-process socket; the recorder in the pinned callback set, and start-up stops if it is missing.
5. Image tests; README, BRANDING.md, `feature-licences.md`.
6. Fable review at `xhigh`; fix; commit and push.

## Risks

- **Estimates are rough.** They bound calls in flight; real counts follow within moments. Calls already in flight can carry a caller past the per-minute limit; their real counts then block the next calls.
- **LiteLLM's own count on some streams is a guess.** For completions streams and callers who leave mid-stream, LiteLLM counts the tokens itself; that count is what we charge.
- **Upstream changes** to LiteLLM's record of the call would leave reservations unreported (minute window keeps the estimate, the day gets it back); the image tests catch it.
- **Counts are per process and cleared by a restart** (open points above).

## Open points for the owner

- A daily budget in tokens, not money: needs DataMesh's and digidoc's agreement.
- Keeping the day's count across restarts (a small file on a `comptech-gw-` volume), and a shared store for several copies.

## Not in step 3

The call record and sending events out (step 4); model rules per application (step 5); money budgets.

## Results (12 December 2026)

Built as planned. 708 tests pass (unit, repository and image).

- `gateway/comptech/limits.py`: one-second windows, reservations with separate minute and day charges, reports summed, closing without a report, late reports, midnight, refusals with `Retry-After`, a request handed back when its call is refused later.
- `gateway/comptech/events.py`: `emit_event()` and folded refusal bursts with closing events.
- `gateway/comptech/usage.py`: the usage recorder, registered in `main.py` before start-up and required by `checks.py`.
- The request filter counts requests at sign-in, reserves tokens once the body is checked, writes the answer limit in, and closes each call in `try/finally`; 429 answers carry `rate_limit_error` and `Retry-After`.
- `main.py`: the one-process socket (a second process stops its supervisor, so a `--workers` container exits), and a housekeeping task closing reservations and refusal bursts.

Changes from the plan:

- Image tests cover requests per minute, real counts replacing estimates (chat, completions, embeddings), events, and the one-process rule.

### Fable review at `xhigh` (12 December 2026) and what was done

| # | Finding | Fix |
|---|---|---|
| 1 | A completions stream whose caller leaves early was free for the day: LiteLLM sends no report at all there, and a call with no report gave the day its estimate back. | A call with no count keeps its estimate for the minute and the day, unless the model refused it (4xx); a `usage_unreported` event names the caller. Image test: a completions stream left after its first chunk still blocks the next call for the day, after the call has closed. |
| 2 | A report of 0 wiped the reservation: LiteLLM reports 0 for a failed attempt and then retries twice; a model server leaving `usage` out was charged nothing. | A sum of zero never lowers the charge. LiteLLM's retries are off (`num_retries` 0, checked after start-up). Image test: a failing model is called exactly once per call. |
| 3 | A huge `max_tokens` gave a 500. | `max_tokens` and `max_completion_tokens` go up to 1,000,000. |
| 4 | Both answer limits together reserved the smaller one. | Refused together. |
| 5 | The embeddings test allowed as many calls as estimates alone would need. | One test per route, closing by the fourth call. |
| 6 | Sweeping ran three times per call over every remembered call. | Sweeping runs only in housekeeping. |
| 7 | A count above the estimate arriving after the call's minute never reached the window. | The extra is charged to the current second. |
| 8 | The callback check was loose. | The recorder must be in both of LiteLLM's async callback lists. |
| nits | A launcher that forks after import; an event sink that raises; closing events lost at shutdown; a refusal after `reserve()` would skip `end()`. | The process number is compared at start-up; `emit_event()` never raises; bursts and unreported counts are flushed at shutdown; the reservation is now the last step before the call. A wall clock stepped back over midnight, and the one-second edge of the window, are accepted as they are. |

Tests: 720 pass.

### Verification review at `xhigh` (12 December 2026) and what was done

Seven of the eight rows were confirmed fixed. Row 1 was only partly fixed, and the new "keep the estimate" rule had a side effect:

| Finding | Fix |
|---|---|
| A timeout (408) or a caller hanging up before the first chunk (499) gave the day back after the model had worked: every 4xx was treated as "the model refused". | The day is given back only for refusals before any model work (400, 401, 403, 404, 413, 422, 429) and for model-server failures (5xx); 408, 499 and answers with no count keep it. Image tests: a timeout, and a hang-up before the first chunk, both keep the day charged. |
| A model server that is down drained applications' days: each failed call kept its full estimate. | Model-server failures (5xx) give the day back; the minute keeps the estimate, so retrying still has a cost per minute. Image test: after an outage, the day has room again. |
| Some normal calls are charged their whole estimate (a cancelled completions stream; a server that leaves out usage). | Accepted and written down: vLLM sends usage on plain answers; callers should set a realistic `max_tokens`. |
| The router's own retry settings were not checked; `max_retries` was still accepted. | `checks.py` requires the router's `num_retries` 0, no retry policy and no fallbacks; the guard no longer accepts `max_retries`. |
| If housekeeping failed every round, reservations would never close. | After three failed rounds in a row, it stops and the gateway stops serving. |
| Refusing both answer limits refused clients for nothing. | Both are accepted; the larger is reserved. |
| The plan still stated the old rules. | Corrected above. |

Tests: 738 pass. These last fixes were not reviewed again; they are covered by the new tests.

**Step 3 is done.** Open points for the owner remain as listed: a token budget instead of money needs DataMesh's and digidoc's agreement; counts are per process and cleared by a restart.

