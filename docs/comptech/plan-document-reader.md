# Document Reader and private multimodal inference

**Local status on 17 December 2026.** The gateway can now send an approved
synthetic page to a private HTTPS stand-in with a signed application token,
a receipt and one charge. The stand-in receives a separate model key.
The shipped rules still allow text only. Reader stays in its scripted lab.
Live integration needs an authenticated Reader client, an approved vision
release, real word evidence and an agreed GPU window

This is a gateway follow-up to steps 1 through 6. [Step 7 in the original
order](../../CLAUDE.md#the-order-of-work) belongs to [DataMesh milestone
20](datamesh-integration.md). Joining Reader to DataMesh is separate work
in milestone 26

## What the six steps give us

I reviewed the results and implementation at `bd35eb84c6` on
`codex/reader-gateway`. These guarantees apply to the
[Comptech data-plane image](../../gateway/comptech/Dockerfile)

| Step | Keep | What changes for Reader |
| --- | --- | --- |
| [1. Offline gateway](plan-step-1.md) | Exact routes, strict startup checks, no management or paid features, restricted headers, destinations and redirects | One opt-in chat request shape. Keep ordinary calls text-only. Image links can trigger a download even during token counting |
| [2. Sign-in](plan-step-2.md) | Check the bearer token before reading the body. Only the verified issuer label and application establish identity | Bind each installation, product and feature to a registered service account. The loopback lab sends no token |
| [3. Limits](plan-step-3.md) | Requests and tokens per minute, tokens per UTC day, reservations, usage corrections and refusal events per application | Reserve against the full wire size including base64. Bound decoding and GPU work separately. Counts live in one process and reset on restart |
| [4. Records](plan-step-4.md) | Separate record keepers, queues, keys and failure handling per issuer. Keyed fingerprints, write-ahead and final entries | Link the Reader and gateway calls. Require the write-ahead acknowledgement and prohibit text retention for Reader. A hard stop can still lose queued finals |
| [5. Model rules](plan-step-5.md) | Per-application model lists, matching private host and port, no aliases, retries or fallbacks. Hosted grants fail startup | Require an explicit vision grant and a verified release. The engine's deployment ID does not identify the weights |
| [6. Private serving](plan-step-6.md) | Locked weights checked at every start, offline vLLM, separate model key, isolated network and no published ports | The tested stack used one 20 GB card, text only. Its Compose file requests every GPU. It proves neither vision support nor isolation on a shared L40S host |

Keep the [later error, logging and branding controls](plan-no-litellm-name.md),
including safe error messages, filtered streams and licence notices. The
owner's decision in `ae5bda992c` on `origin/main` keeps the full image in CD
and DevSecOps with paid features off. The live `llm-gateway` is a different
build. Leave it alone. Use a separately verified data-plane image by
digest for Reader

## Baseline before the Reader changes

The starting contract is `comptech-document-reader/docs/gateway-development.md`
at `8b8bd53`.
I checked Reader at `528dd6a` using its `tests/fixtures/request.json`,
`reader.engine.payload` and `config/gateway-signin.dev.example.yaml`. I used
temporary signing keys, two issuers, the [request filter](../../gateway/comptech/request_filter.py),
in-memory keepers and a stand-in for the inner app. Nothing reached a model

| Offline check | Observed result |
| --- | --- |
| Lab request without a token, then a signed token for an unregistered application | 401, then 403 |
| Valid token with the original, contrast copy and all three quarter-turn copies | All five returned 400 on `metadata`. Removing just that field exposed a second 400 on the image |
| Text-only control with `scripted-ocr`, then `local-model` | 403 on the fake name. Both issuers reached the stand-in with the allowed name and a write-ahead entry. The upstream `x-request-id` was dropped |
| Text control with one keeper down | 503 for that issuer. The other still got 200 |
| Fresh sample quota, padded text control | 155,904 bytes passed. One more byte got 429 without `Retry-After` |

Reader needs both the metadata and the image. I also ran Bengali AI's
`eval/reader_gateway.py` at `5df4d308` in synthetic mode against its
pinned Reader `f3cbe4e` and this gateway. It paired the records for six
admitted calls, rejected plain text as Reader evidence and made zero
network attempts. The drill used a text lookup by fixture digest and
joined IDs in memory. Neither shortcut belongs in the live path.
Both checks bypassed normal gateway startup

## What the local trial supports

The [isolated image test](../../tests/comptech/test_reader_image.py) creates
temporary keys, a private file keeper, a TLS caller and a pinned TLS
stand-in. It publishes no port and uses no GPU. The
[test page](../../tests/comptech/fixtures/reader-page.json) comes from
Reader `fec1994`, `tests/fixtures/request.json` through `reader.engine.payload`,
and the scripted evidence in `tests/fixtures/gateway.json`. Only the model
name and two trace IDs change on input. Use 32 lowercase hexadecimal
digits for each ID. The new name and Reader's JSON spacing give 5,727
bytes on the wire and a reservation of 4,912 with the 2,048-token cap

The [Reader policy](../../gateway/comptech/reader_policy.py) runs in a
dedicated gateway process with one model, `reader-synthetic-<40 lowercase hex digits>`.
The name and certificate identify a stand-in. They cannot prove what
weights or processor a server loaded. No release or application grant is
shipped. The [body checks](../../gateway/comptech/reader_body.py) and
[private transport](../../gateway/comptech/reader_backend.py) bypass
the general text engine. Only the checked messages, fixed model, JSON
response format and gateway answer cap reach the private server.
Automatic model discovery must be off. The gateway checks
`general_settings.disable_model_info_refresh: true` before and after loading
the Reader settings. The engine has no model credential configured. Only
the pinned client queries the private server for its model list

The same sign-in, model rules, quotas, record keepers and error table
apply. The [route](../../gateway/comptech/reader_route.py) allows two
pending requests per issuer, two decodes overall and one inference
at a time. A busy trial returns 503 without queuing more work

Reader still needs its own client to pin the gateway on each connection,
attach a signed service token and an absolute deadline, validate both
receipt headers and reject missing or invalid evidence. Keep the scripted
client unchanged. Reader owns the page-wide limits for line calls,
including preflight before the first crop, grouping and coordinate checks.
Gateway checks one explicitly granted crop per request and accounts for
each independently. A digest for a full page grants no crop access

## Implementation and acceptance criteria

Keep tasks 1 through 4 offline with the [private stand-in](../../tests/comptech/support/reader_stub.py)
while Reader builds an authenticated client and Bengali AI prepares the
evaluation. Test both clients with the stand-in before trying a GPU.
Keep the default configuration
and every non-Reader application unchanged. Check any new engine feature
for licence and paid access restrictions and record the result in
[feature licences](feature-licences.md)

### 1. Bind the caller and the route

Start with a failing integration test using Reader's real payload builder.
Keep `X-Test-Caller`, `scripted-ocr` and `fake-1` in the scripted lab. Reader
adds a separate client that authenticates the caller and selects a short-lived
OpenID Connect service token for its feature. Verify the gateway's TLS
identity before sending the token or page. Gateway verifies signature,
issuer, audience, time bounds, service claims and registration with the existing
[sign-in checks](../../gateway/comptech/signin.py)

Use one issuer per installation and product, one application per feature.
The sample bindings are `digidoc-north/reader-aix-020` for
`north / digidoc / AIX-020` and `datamesh-south/reader-aix-021` for
`south / DataMesh / AIX-021`. Configure the tuples explicitly. Never parse
identity out of a name or trust the body to select an account

Extend [model rules](../../gateway/comptech/model_rules.py),
[configuration checks](../../gateway/comptech/guard.py) and
[startup checks](../../gateway/comptech/checks.py) together. Use empty
default kinds and explicitly grant a single dedicated `own` vision model
to each trial application. A general `own` grant must never inherit it.
Require the same served name, private address and port in the engine and
rules. The `hosted_vllm/` adapter grants no hosted access. Reject mismatched
or duplicate settings, `keep_text: true` for these applications and
`on_keeper_failure: allow` for their issuers. Keep `local-model` unchanged

### 2. Pass exactly one checked image

Keep the early keeper, request limit and empty-grant checks. Select the
Reader rules from the verified application. Require the existing
route `POST /v1/chat/completions` with uncompressed JSON and one non-streaming answer.
Reject duplicate keys at every depth and unknown fields. Authorise the
model before decoding pixels. Block other inference routes for this grant,
text-only bypasses, tools, files, remote URLs, provider options and
caller-selected destinations

| Field | First private contract |
| --- | --- |
| `model` | The one approved private vision name |
| `metadata` | Exactly `installation`, `product`, `feature`, `call_id`, `correlation_id`, `reader_version`, `copy_version`, `model_policy` and `sensitivity`. Match the configured tuple, pinned versions, `offline` and `synthetic`. Use random 32-character lowercase hex trace IDs. This is a strict subset of Reader's identifier format |
| `messages` | One user message. One fixed text part followed by one `image_url` part containing only `url` with the literal prefix `data:image/png;base64,` |
| `response_format` | Only `{"type":"json_object"}`. Use the configured answer cap. No other top-level fields |

Start with Reader `lab-2` and `original-v1`, then `contrast-v1` and its
`-cw90`, `-cw180` and `-cw270` variants. For each approved synthetic
fixture, pin the PNG digest, copy version and Reader's exact instruction
together. A sensitivity label alone cannot certify the pixels. Strip
metadata before rebuilding the engine request. Only the fixed instruction
includes the copy version. Keep the caller's credentials, identity, trace
and policy out of the forwarded request. Preserve the existing internal
sign-in and reservation context

Count actual bytes in the [request filter](../../gateway/comptech/request_filter.py),
even without a declared length. Enforce the smaller of the configured limit
and the 3,000,000-byte Reader ceiling. This leaves room for the largest
prepared PNG in base64 and its JSON envelope. Keep [text rules](../../gateway/comptech/body_rules.py)
separate. The [Reader parser](../../gateway/comptech/reader_body.py) needs
to bound the encoded length before strict canonical base64 decoding. Match Reader's narrow PNG
format, one 8-bit greyscale image, no interlace or row filters, exactly
`IHDR`, one `IDAT` and `IEND`, valid lengths and checksums. Validate dimensions
before inflation. Require exactly `(width + 1) * height` inflated bytes,
one complete stream and no trailing data, ancillary chunks or extra frames

Limit original PNGs to 1,048,576 bytes and prepared PNGs to 2,008,192 bytes.
Both must have positive dimensions and at most 2,000,000 pixels. Apply a
4,096-pixel side limit to both in the private trial. This is tighter than
Reader's original path, which applies that side limit only during preparation.
Decode off the event loop with bounded concurrency. Check the model's own
pixel, image-token, context and memory limits before dispatch

### 3. Keep admission and accounting together

Keep [the existing reservation](../../gateway/comptech/limits.py) for one
answer, `ceil(received JSON bytes / 2) + answer cap`. Count the original
wire bytes. With the sample's 2,048-token cap and 80,000 tokens per minute,
the original 5,630-byte request would reserve 4,863. Reader's rotated-copy
regression produced a 2,002,678-byte PNG and 2,671,076-byte request. Its
1,337,586-token reservation exceeds both the minute and 240,000 daily limits

Keep the small fixtures and demonstrate the large-call refusal first.
Measure real usage, latency and memory before changing any per-feature
quota. Highly compressed images can be expensive despite a small byte
count. Start with one in-flight inference. Refuse excess work without
building an unbounded queue. Never split a call to avoid a limit

**Cancellation.** Reader's two-second lab deadline can expire during a
five-second keeper wait. In a signed text control I queued a disconnect
while the write was blocked, then let the keeper acknowledge it. The
stand-in ran once without polling the pending disconnect. Test this
sequence with a stand-in that never polls for a disconnect itself

Agree a live budget from measurements. The local trial requires one Reader-only
`X-Comptech-Deadline-Ms` header with the absolute expiry in Unix milliseconds.
Require exactly one valid, unexpired value after sign-in and before reading
the body. Cap it to 30 seconds, convert to a monotonic deadline and
strip it. Never extend it per stage. Watch for expiry and disconnect
throughout, including a blocked write-ahead.
Before dispatch, cancel unused reservations and close any started record.
After dispatch, propagate cancellation and measure when GPU work stops

**Usage before the fix.** The ledger forgot a call 120 seconds after its final. The
limiter could still adjust it for 600 seconds after closure. I simulated
one 100-token report and repeated it 152 seconds after the call ended.
The daily charge rose to 200 while the final stayed at 100. A first
report arriving that late charged 100 with no count on the final. These
tests injected reports directly. They do not show how often reports repeat

Use validated backend usage as the primary count for each Reader reservation.
Reconcile the [usage callback](../../gateway/comptech/usage.py) before
adjusting the limiter and ledger. Never add the same work twice. On
conflict, flag the discrepancy and retain the conservative charge pending
reconciliation. A missing or zero count alone cannot reduce a reservation.
Preserve the existing timeout, disconnect and missing-count rules using
engine status. A later rejection of bad evidence does not undo model work

Record the reservation, charge and reported usage separately. Keep a
minimal link to the receipt for the entire correction window. Append
corrections against the original attempt without rewriting its final.
Test duplicates after the 120-second mark and across UTC midnight
without charging the new day

### 4. Give Reader a trustworthy receipt

Generate a random `gateway_call_id` per admitted attempt before write-ahead.
Use 32 lowercase hexadecimal digits so the ID fits Reader's current parser.
In [records](../../gateway/comptech/records.py), version the new fields in
the start note and keep the existing platform, `start_up_id`, `call` and
unique keeper entry IDs. Put the gateway ID, validated Reader fields and
expected revision on both entries. Store the confirmed revision separately
on the final, unknown if unproven. Keep outcome, public status, `engine_status`,
`error_kind`, duration, usage, cost when known and the existing engine checks

Use separate file keepers on persistent storage for the trial. Wait for
the write-ahead record to reach disk before sending the model any bytes.
Preserve the single refused final if the write might have landed. Keep
sign-in failures out of keepers and authenticated early refusals folded by
the existing keys. Never invent a per-call record for a folded refusal.
Never store PNGs, base64, prompts, readings, credentials or raw errors in
records, events or logs. Use the application-keyed HMAC fingerprints over
checked content. The [logging callback](../../litellm/litellm_core_utils/logging_utils.py)
can replace base64 with a size marker. Keep that redaction. Compare full
messages in memory where observable and report `engine_prompt_matches` as
unknown when only a marker remains. Prove the actual bytes at the model
boundary with two different same-length images

The trial returns `X-Comptech-Call-ID` on acknowledged attempts, including model
errors, and `X-Comptech-Model-Revision` carrying the full 40-character
test revision only on success. A real release must derive it from the
verified lock. Generate both after
filtering upstream headers. Reader requires them on success and
maps them to `gateway_call_id` and `model_version`. Reject spoofed or
conflicting values. Neither `x-request-id` nor a completion `id` joins
records. The [engine can rewrite the response model](../../litellm/proxy/common_request_processing.py),
so that field cannot establish the revision either

The [answer guard](../../gateway/comptech/answers.py) currently passes a
non-streaming success straight through. For Reader, bound the read to
256 KiB before the model client buffers it. Withhold headers and body
until the full JSON envelope and release are verified. Emit only approved
fields, including the approved model name, one non-refused assistant
choice with text content and `finish_reason=stop`, and integer counts
with `prompt_tokens + completion_tokens = total_tokens`.
Require each count in [0, 2147483647]. Preserve the fixed error mapping.
Redirects, unexpected streams, embedded errors, malformed or oversized
successes and unverifiable replies get a safe 502 with the call ID, no
revision and no partial content

Reader checks strict JSON, matching page and copy, scripts, nonempty lines
and words, each word inside its line, and top-left pixel bounds with
exclusive right and bottom edges. Require scores in [0, 1] without lossy
rounding. Reject Markdown fences and missing evidence. Never invent boxes
or scores. Check plausible errors against independent labels. Preserve
original script and digits, trace and valid usage. Confidence is uncalibrated.
digidoc owns verdicts, thresholds and verification. DataMesh owns governed
ingestion, access and storage

### 5. Add line calls only after the single-page checks pass

Follow the scripted `lab-3` contract for `printed-lines` in Reader's
`docs/plan-2.md`. Reader prepares at most 32 disjoint crops and
maps their coordinates back to the reading copy and original. Keep the
page call and correlation IDs. Only this version adds a zero-based
`line_index` to metadata. Bind each approved crop to its index and
`copy_version`, such as `contrast-v1-cw90-line-v1-<32 hex>-0`. The random
part is shared within a page attempt. Check the digest against the approved
crop, rotation and index. Match the suffix to `line_index`, an integer from
0 to 31. Validate the fixed instruction with
only this bounded copy identifier substituted. Require the same version
and exactly one line in the reply. Reject line breaks in line and word text

I captured `read_lines` requests for both sample applications using
`scripted-ocr`, 32-character call and correlation IDs and a 2,048-token
answer cap per crop. The results match Bengali AI's `eval/reader_preflight.py`
at `5df4d308` with Reader `95ab266`

| Initial token reservations including base64 | Per page in four or five calls | All 28 calls before corrections |
| --- | ---: | ---: |
| digidoc north | 16,782 to 22,974 | 121,754 |
| DataMesh south | 16,786 to 22,979 | 121,782 |

Each page fits the token limits. With a fresh minute for each page, the
[limiter](../../gateway/comptech/limits.py) refused call four every time
at three requests per minute. That check used the limiter directly.
The shipped text rules still reject every crop. Bengali AI measured 5,330 tokens for the
28 printed base calls with its shorter prompt and plain answers. That
figure cannot predict usage with structured evidence

With the dedicated synthetic model name and Reader `fec1994` formatting,
the six pages take 16,874, 20,691, 18,560, 23,089, 21,869 and 21,315
tokens respectively in manifest order. That is 122,398 tokens per caller
before corrections. The per-request checks recognise these crops only
when their specific digests are registered under keys like
`contrast-v1-cw90-line-v1-0`. Omit the nonce from the key, keep it on the
wire. No crop quota is granted by this calculation

Before the first crop, check the whole page's request and token needs
against the agreed test budget using the real model name and wire sizes.
Skip pages that cannot fit. This check reserves nothing. Keep the gateway
limits on each call. Agree a dedicated test grant or review a separate
batch contract before trying these pages live

Send one crop at a time. Check the remaining shared deadline and 256 KiB
reply budget before each connection. Require distinct gateway IDs, verified
revisions and usage per crop. Check the revision stays the same. Sum
validated usage for the page. Stop at the first failure, retain available
IDs and validated usage and discard partial text. Never fall back to a
whole page. The caller owns storage and idempotency. A retry gets a fresh
Reader call ID under the same correlation ID

## Model handoff with Bengali AI

The Bengali AI evaluation team reported the following handback at
10:14 UTC on 17 December. It supersedes the tentative split in
`comptech-bengali-ai-codex/docs/MODEL-OPERATIONS.md`. Gateway holds no
reservation. Recheck with Bengali AI before scheduling any work

| Ubuntu host | Work assigned to its two L40S cards | Gateway decision |
| --- | --- | --- |
| GPU-0 | Both cards released after Gemma text evaluation. Bengali AI reported idle devices and free locks | First option for a single-card trial after release approval and a fresh job and lock check. No assumption of one-card fit or vision support |
| GPU-1 | Both cards reserved for offline OCR | Leave the printed and handwriting work alone. Wait for an explicit handback before scheduling any trial here |

**The two Gemma snapshots also remain ineligible.** Bengali AI's
`results/GEMMA-GPU-20261217.md` at `70d3860` reports that the Bangla
checkpoint `85e877da` omits two words in section 4(d) of its licence file.
The existing gateway checker refused it. Google's `842da379` snapshot
has no separate licence file. The model cards and the text benchmarks
do not qualify either checkpoint. Keep the licence check unchanged

**Neither staged OCR checkpoint is eligible.** Bengali AI's
`docs/OCR-BENCH.md` at `f8c3cd8` records CC BY-SA 4.0 for the printed base
(`1429249a`) and handwriting v1 (`89dff80b`). The upstream Apache notice
does not satisfy the [weight policy](feature-licences.md) or
[lock checker](../../model-server/fetch_weights.py). Both produce plain
transcriptions in the experiment. Keep them in offline evaluation. Do not
reuse the scan service's direct calls, retries or remote-code launcher

**Why try lines next.** After the exploratory four-page run, Reader froze
six new layouts at `1237a40`. Its `bench/line_pages/README.md` at
`b7b2178` reports the following for Bengali AI `5ea3074`. These are raw
transcriptions using image first and `OCR:`, a different prompt and order
from Reader. No word positions or scores were measured

| Printed base | Bangla grapheme edits | English word edits | Mixed line edits | Exact mixed pages |
| --- | ---: | ---: | ---: | ---: |
| Six whole pages | 64/116 | 40/46 | 8/10 | 0/2 |
| Their 28 crops | 0/116 | 0/46 | 0/10 | 2/2 |

Only 81 of 110 reference words on these clean single-column pages paired
uniquely with a local region, including 12 of 30 Bangla words. I reproduced
Reader's `bench.line_pages.word_regions` at `528dd6a`. Never assign regions
to the transcription by list position or treat overlap as confidence

Handwriting v1 changed Bangla digits on four mixed lines. Both early
Gemma Bangla text replies (`85e877da`) failed strict JSON in Reader's
`bench/gpu-trials.md`. Evaluate extraction separately with source spans
and absent fields. For the first offline vision comparison, ask the owner
to confirm the existing [step 6 lock](../../model-server/weights.lock)
and authorise a separate evaluation by Bengali AI. Its current use is a
text control with `--language-model-only`. No new download, transfer,
GPU allocation or vision deployment has been approved

**Bengali AI supplies the release evidence.** Obtain the owner's approval
before any download or transfer, naming the source, full immutable revision,
size and verified Apache 2.0 or MIT terms for the weights and derivatives.
Require notices, per-file sizes and SHA-256 hashes, code revision, serving
image digest, reviewed template and processor, input order, colour conversion,
decoding settings, usage semantics, limits and rollback target. Demonstrate
the exact Reader prompt and real structured evidence offline. Include split
and scorer versions, failures and resource measurements. Keep weights, keys,
private data and raw outputs outside Git. Approval for a synthetic trial
does not authorise application traffic

**Gateway verifies what will serve.** Use a separate opt-in vision stack.
Bind the approved lock digest, read-only weights path and single served
name to the launch configuration. [The launcher](../../model-server/launch_model.py)
currently passes independent arguments through to vLLM. Reject overrides,
alternate weights, unreviewed code or templates, extra files and links.
Recheck the lock and every file offline on every start. Derive the sole
served name from the verified revision. Issue a server certificate unique
to this approved deployment and pin it on every inference connection before
sending credentials or images. The existing HTTP model key authenticates
only the caller. Forbid downgrade. Verify the sole served name on readiness
and the backend reply before the engine can replace it. Reject missing or
conflicting identity even after a successful readiness check

## Commission one private trial

1. **Obtain the handback.** Recheck maintenance status, driver, container
   runtime, topology, host memory and disk, running jobs and free GPU
   memory. After maintenance, requalify the runtime. Coordinate a window
   with Bengali AI. Take its nonblocking `flock` on
   `~/bangla-eval-20261217/<full GPU UUID>.lock` in the same host account.
   Recheck jobs and hold the lock through teardown. Stop on conflict.
   Disable automatic restarts,
   stop the model on loss of supervision and require a fresh allocation
   after interruption. No host changes or reboots in this plan
2. **Isolate one device.** Use the selected UUID only. The [original
   stack](../../model-server/compose.yaml) and its GPU tests need a separate
   single-device variant before use here. Verify actual devices, mounts and
   processes. Leave other GPUs, training and existing services alone.
   Run non-root, read-only, with limited CPU, memory, processes and scratch
   space, private shared memory, no added privileges and no model repository code.
   Disable telemetry, downloads, request logging, shared prefix and image
   caches, remote media fetches and local file access for image inputs
3. **Keep the trial on one host.** Isolate both internal networks, including
   the front network that normally allows host access. Put the synthetic
   client and Reader only on the front. Bind one gateway process there.
   Only that gateway and its model join the back network. Disable forwarding,
   IPv6 and published ports. Limit Reader to the gateway and pin the gateway's
   [egress](../../gateway/comptech/egress.py) to the private model. Mount
   public verification keys read-only and provision short-lived synthetic
   tokens without an issuer route. Separate master, record and model keys.
   Require [model authentication](../../model-server/key_guard.py) everywhere
   except `GET /health` and `HEAD /health`. Keep SSH for administration.
   No cross-host bridge or second gateway sharing these in-memory quotas
4. **Measure before expanding.** Start with one invented page, then a pair
   differing in a visible word. Check that the answer follows the pixels.
   Record cold start, warm p50 and p95 latency, throughput, peak memory,
   tokens, failures, cancellations and headroom under increasing concurrent
   load. Agree thresholds before running a release evaluation. Score held-out
   Bangla grapheme errors and English word errors separately. Score ordered
   mixed lines and exact mixed pages separately. Count omissions, extra text,
   truncations, wrong boxes, missing scores and invalid replies. Keep
   holdouts out of training and prompt selection. Separate scripted, raw
   model and end-to-end Reader results
5. **Prove rollback.** A keeper outage returns 503 only for its issuer.
   Block dispatch and replies immediately if data leaks, isolation breaks,
   the release changes or records go missing or reach the wrong issuer.
   Isolate the model, cancel work and flush only safe records under a
   deadline. For performance misses, stop admission and drain outstanding
   calls. Revoke access and the release key. Replace exposed credentials.
   On the first trial stop
   the stack and leave Reader offline. Verify teardown and an idle device
   before handback

To disable a grant set `model_kinds: []` and remove both `models` and
`reader` from that application's settings. Confirm its model list is empty.
For later trials restore the approved image, weights, lock, credentials
and rules together. Restart with access closed. Reconcile outstanding calls
and missing records before reopening. Restore quota usage or wait for
both 60 seconds after the last possible charge and the next UTC midnight

If the model cannot fit with headroom on one card, stop and return the
device. Review a smaller approved release or schedule a separate two-card
benchmark on one host. Before adding a separate host for text extraction, require
its own release decision, source-span tests and an isolation review for
any route between hosts. Keep a single authority for each caller's limits

OpenShift follows only after a separate deployment review. Confirm actual
node identities, image and policy by digest. Keep support workloads off GPU
nodes. Repeat the denial and rollback checks with enforced network policy
and observed traffic. Do not assume the Ubuntu hosts are cluster nodes.
Reader's proposed hosted comparison is outside this private track. Even
synthetic hosted access still needs the separate masking work and recorded
decision in [step 5](plan-step-5.md). No relay or hosted fallback

## Done when

Write the failing cases first. Extend the relevant [gateway tests](../../tests/comptech/)
and Reader's own tests. Wait for observed conditions with deadlines. Have
independent Codex reviewers check each implementation and verify fixes.
Pass gates 1 through 5 and 7 with the stand-in before the first GPU trial.
Gate 6 applies only to the separate line experiment

| Gate | Evidence required to proceed |
| --- | --- |
| 1. Access | Missing or invalid tokens, including expiry beyond clock leeway, give 401. Unregistered or conflicting identity and wrong model give 403. Sign-in failures and empty grants stop before reading. Model lists and identical application names on different issuers stay isolated. Unsafe settings fail startup |
| 2. Input | Approved fixtures arrive once with identical pixels and no metadata. Test 400 on duplicate keys, changed fixtures, bad PNGs, extra parts, streams, URLs or overrides, 413 beyond the byte limit and 415 on compression. Test exact limits and one over, including chunked bodies. No model calls or address lookups on rejection |
| 3. Accounting | Prove 429, conditional `Retry-After`, folded events, 503 on lost write-ahead and refunds before dispatch. Expire or disconnect during a blocked write and during inference. Fail one keeper and verify success and correct billing for the other issuer. Missing, malformed, duplicate, conflicting and late reports leave one auditable charge |
| 4. Trace and privacy | Join both records and the reply by attempt across overlapping calls, retries and failures. Check fingerprints, caller, prompt, model and revision. Search logs, records, events, errors and storage for distinctive input, output and key markers after success, failure and cancellation |
| 5. Replies | The data-plane image and private stand-in pass the single-page contract. Redirects, streams, malformed 200s, embedded errors, oversize chunks and wrong revisions expose no success headers or partial output. Reader rejects invalid evidence. Ordinary text and stream behaviour stays unchanged |
| 6. Lines | An impossible page budget stops before the first crop. Test 32 and 33 lines, the shared deadline and reply budget, duplicate IDs, mismatched versions, failure midway and simultaneous pages. Check totals and coordinate transforms. No partial text, retries or fallback |
| 7. Isolation | Swap either server after readiness. The impostor gets no token, model key or pixels. Deny host and unrelated peer access on both networks. Reader cannot bypass the gateway. Prove no outside DNS, traffic or cache sharing |
| 8. Private release | Only with approved weights and a released GPU. Verify the one assigned device and unchanged neighbouring jobs. Test wrong weights, lost supervision, restart and model outage. Require safe failure with no automatic restart or reroute. Demonstrate rollback and report measured quality, resource use and cost |

## Review and local checks on 17 December 2026

Three parallel Codex reviews checked the six steps, Reader and the GPU
handoff. Three independent reviews of the draft led to checks for server
identity on every connection, reply buffering, late accounting, cancellation
during write-ahead and loss of GPU supervision

At `bd35eb84c6`, 1,103 local gateway tests passed, including the frozen
dependency export. Reader `528dd6a` passed 64 tests, the 28 crop geometry
checks and the three-page archived replay. Bengali AI `5df4d308` passed five
fixture tests and the synthetic drill. These checks used local Python
environments. Those baseline checks did not exercise the new route
