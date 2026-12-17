# Document Reader and private multimodal inference

**Local status on 17 December 2026.** The six gateway steps are complete.
Reader `a600ef3` and Gateway runtime `b4fc4563b1` passed the
[signed network trial](#signed-network-results). Both applications read
six invented pages through the isolated gateway. The model stand-in
returned prewritten answers. The shipped rules still allow text only

**The next decision is which vision release to evaluate offline.** None
of the four staged snapshots qualifies. Keep live traffic closed

## Next development plan

The [LiteLLM assessment](litellm-reuse.md) tested the built-in chat provider
and minute limiter against the printed fixture. Keep the existing text route
and the pinned trial client. Any replacement has to check the raw reply
before the provider fills in missing fields

The [gateway roadmap](roadmap.md) covers the product handoffs and the
decisions for the first release. Use the [local checks](#review-and-local-checks-on-17-december-2026)
as the baseline for each change. Keep the stand-in until the owner and
Bengali AI qualify a candidate

| Order and owner | Work | Ready to proceed when |
| --- | --- | --- |
| 1A. Owner and Bengali AI | Select an eligible candidate and repeat the [offline evaluation](#model-handoff-with-bengali-ai) | The approved package, actual usage and native Reader answers pass the licence, word position, score, copy version and quality checks |
| 1B. Reader and Gateway | Signed network and development budget checks completed with the stand-in | Repeat [gates 1 through 7](#done-when) on the intended deployment. Agree on recovery and limits before reopening access |
| 2. Gateway and Bengali AI | Bind the verified lock, launcher, serving image, certificate and [response format](#resolve-the-model-server-protocol-before-using-a-gpu) to one release | A changed file, name, peer, launch argument or reply fails closed. The stock text stack stays separate |
| 3. Gateway and GPU operator | Run a supervised [one-card trial](#commission-one-private-trial) with synthetic pages on one host | Measured quality, resource use, isolation, cancellation and rollback pass. The operator confirms teardown and returns the device |
| 4. Product and platform owners | Review the intended data, deployment, application grants, record retention and quota recovery | A separate release decision names the approved image and model, callers, limits and rollback target. The synthetic grant never authorises real data |

This is a gateway follow-up to steps 1 through 6. [Step 7 in the original
order](../../CLAUDE.md#the-order-of-work) belongs to [DataMesh milestone
20](datamesh-integration.md). Joining Reader to DataMesh is separate work
in milestone 26

### Task 1B, signed client on the private test network

Use Reader `a600ef3` unchanged. Keep its two-second page deadline, leaf
pin and loopback address check. Use separate isolated networks, temporary
keys, invented pages and a scripted model. Keep the shipped settings,
live grants and GPU servers unchanged

| Task | Done when |
| --- | --- |
| 1. Connect the signed client | Verify the local Reader export before running it. Both identities work over TLS. A wrong identity, trust anchor or pin cannot send a page. Reader cannot reach the model directly |
| 2. Exercise a development budget | Test 10 requests and 80,000 tokens per rolling minute and 240,000 tokens per UTC day per application. Check exact limits and one over, all six pages for each caller, a mid-page 429 and a fresh attempt. Retain completed receipts without partial text |
| 3. Recover after cancellation | Cancel during a confirmed fourth crop. Observe the model connection close. Match each attempt to its own file entries, including the full reservation for an unresolved call. Restart with grants closed, verify the original records and refuse further dispatch |
| 4. Review the evidence | Check logs, records and denials for content and credentials. Review the tests independently and repeat them after fixes. Document which results require a real model or persistent quotas |

### Signed network results

The [image test](../../tests/comptech/test_reader_image.py) at
`38b6b327f4` verifies a
27-file export from Reader commit
`a600ef3062d30e434b1e46a37263ea1dcc478d2d`. It reads local Git objects
without fetching or importing the checkout. Reader runs in its own
container. Its loopback TCP listener copies encrypted bytes to exactly
one address on the application network. Gateway terminates TLS. Reader
checks the gateway certificate for `127.0.0.1` and verifies the original
leaf fingerprint. An untrusted leaf failed the handshake. A trusted
replacement passed the handshake and received no HTTP bytes

I ran the [local command](../../gateway/comptech/README.md#optional-synthetic-reader-test)
on a CPU image built offline from the cached `bd35eb84c6` image with
the current gateway package recompiled. All 24 gateway Python sources
matched `b4fc4563b1`. The signed client also passed its nine standalone
checks in a container with no network

Both applications used separate caller and service signing keys. Wrong
audiences, a conflicting caller and all 12 page attempts at the sample
limit of three requests stopped before connection. Only Gateway could
reach the private HTTPS stand-in. A separate observer read the two files
without a network. No ports were published

All 72 ordered pairs of the six pages, including repeats, fit the
development budget in Reader preflight with an empty minute. The network
run used four real rolling windows in one Gateway process. Each caller
completed the six pages in 28 calls, reserving 122,398 tokens before
corrections. Reader returned all 110 labelled words per caller. The
test rotated the original word rectangles back to the prepared page
and matched each label. The totals below include partial pages and retries

| Caller | Model calls | Scripted usage on 38 answers | Reservation held on the fourth crop | Charged tokens |
| --- | ---: | ---: | ---: | ---: |
| digidoc | 39 | 456 | 4,659 on cancellation | 5,115 |
| DataMesh | 39 | 456 | 4,187 at the deadline | 4,643 |

Each caller completed two four-line pages, then two more crops. The
eleventh request got 429 without a model call. Reader returned those two
receipts and no partial text. The next attempt kept the correlation ID
and used a fresh call ID and crop versions. A separate clock-controlled
[route test](../../tests/comptech/test_reader_route.py#L416-L491) at
`5a5df26a7b` checked exact request, minute and UTC day limits, one over
each limit, refunds on refusal and a rolling minute across midnight

The observer saw each fourth crop's write-ahead entry before interruption.
Both upstream connections closed. Gateway records 499 if Reader leaves
first. When the gateway deadline expires first, it records 504 for the
caller and 408 for the upstream operation. An externally cancelled Reader
task returns no receipt list. Match its caller, call ID, correlation ID and line
index in that issuer's file to recover the gateway IDs. Keep a missing
usage report charged at the reservation. A new attempt incurs new charges

All 78 model calls had distinct gateway IDs and 156 matching entries.
The test matched the keyed fingerprints and found no credential, image
or line text markers in the logs or records.
The observer verified the original files were intact after a clean stop
and restart. Both applications got 403 after revocation. The only new
model request was the startup model list. The files survive this restart.
The limiter starts empty. Keep grants closed until balances are restored
or both the previous rolling minute and UTC day have expired. A hard
stop can still lose queued final records

In a separate disposable check, the stand-in padded its JSON answers
with spaces. Each application accepted four Gateway replies totalling
262,144 bytes. One extra byte in the fourth reply produced
`invalid_reply` with no partial reading. Reader retained all four IDs
and three usage reports. The fourth ID matched the charge in the file.
The scripted usage says nothing about real model cost or OCR accuracy

## What the six steps give us

I reviewed the results and implementation at `bd35eb84c6` on
`codex/reader-gateway`. These guarantees apply to the
[Comptech data-plane image](../../gateway/comptech/Dockerfile)

| Step | Keep | What changes for Reader |
| --- | --- | --- |
| [1. Offline gateway](plan-step-1.md) | Exact routes, strict startup checks, no management or paid features, restricted headers, destinations and redirects | One opt-in chat request shape. Keep ordinary calls text-only. Image links can trigger a download even during token counting |
| [2. Sign-in](plan-step-2.md) | Check the bearer token before reading the body. Only the verified issuer label and application establish identity | Bind each installation, product and feature to a registered service account. Keep Reader's original unsigned lab separate |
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
pending requests per issuer, two decodes overall and one active model
request at a time. A busy trial returns 503 without queuing more work.
Closing a request releases the slot. Only a model-side check can establish
when GPU work stops

Reader has a separate loopback client in `bench/bridge/client.py`.
It checks the incoming caller, pins the gateway before sending a distinct
signed service token, supplies one deadline and checks both receipt headers
and the evidence. The original scripted lab is unchanged. The signed client
accepts only `127.0.0.1` and a synthetic revision of 40 lowercase `a` digits.
The [network test](#signed-network-results) preserves that restriction
with a fixed TCP listener. Before using a real model, Reader must
independently pin its approved name and revision, bind the service to
the approved gateway address, provision both identities and repeat the
pin and audience checks

Reader owns the page limits, grouping and coordinate checks. Gateway checks
and accounts for one explicitly granted crop per request. A digest for a
full page grants no crop access. Neither side grants access to real pages

### Repeat the gateway half of task 1B

Use the CPU image test's isolated networks, HTTPS stand-in and an invented
page. Start the packaged gateway with two issuers sharing an application
name and key ID. Give each its own signing key, record key and file.
Change the grants only while the gateway is stopped

1. **Independent access.** Try both enabled, each enabled alone and both
   disabled. Compare each signed model list with the permitted names.
   A revoked caller must get 403 before uploading the page. A caller with
   the wrong installation must get 403 without reaching the model
2. **Separate records.** Match every successful receipt to one write-ahead
   record and one final in its own file and startup. Check the charge,
   fingerprints and absence of the other caller's trace. Refusals get no
   receipt or model call
3. **Private connections.** Account for one authenticated readiness check
   per startup plus accepted model requests. Verify no DNS or other
   outbound traffic, published ports, or content or credentials in logs.
   Keep the independent Reader client trial as a separate requirement

The [packaged revocation test](../../tests/comptech/test_reader_image.py)
passed all four grant states. The gateway contacted the stand-in eight
times, once per startup for readiness and once for each of four accepted
pages. Swapping the complete installation, product and feature between
callers gave 403. Revoked callers received 403 after declaring the page
length without sending its body

After each shutdown a separate container with no network read both files
from a read-only mount. The test checked that every receipt and trace
stayed with its caller and verified each prompt fingerprint with that
caller's record key. It caught four faults in disposable builds, a shared key,
a copied correlation ID, acceptance of another issuer's identity and a
model still visible after revocation. The test uses a gateway probe.
The [separate signed test](#signed-network-results) uses Reader's
own client and two distinct application names

## Implementation and acceptance criteria

The following checks describe the synthetic contract and the remaining
work for private inference. Repeat them with the
[private stand-in](../../tests/comptech/support/reader_stub.py)
before trying a GPU. Keep default access and every non-Reader grant
unchanged. Check any new engine feature
for licence and paid access restrictions and record the result in
[feature licences](feature-licences.md)

### 1. Bind the caller and the route

Keep `X-Test-Caller`, `scripted-ocr` and `fake-1` in the original lab.
Use separate signing keys and audiences on the two hops. The gateway
[sign-in checks](../../gateway/comptech/signin.py) verify signature, issuer,
audience, time bounds, service claims and registration. The trial requires
`typ: Bearer` and `service_account: true`, a configured maximum token life
of 60 to 300 seconds and local public keys. When present, `key_ops` must
contain only `verify`. Refuse duplicate fields or conflicting identity

Use one issuer per installation and product, one application per feature.
The sample bindings are `digidoc-north/reader-aix-020` for
`north / digidoc / AIX-020` and `datamesh-south/reader-aix-021` for
`south / DataMesh / AIX-021`. Configure the tuples explicitly. Never parse
identity out of a name or trust the body to select an account

Keep [model rules](../../gateway/comptech/model_rules.py),
[configuration checks](../../gateway/comptech/guard.py) and
[startup checks](../../gateway/comptech/checks.py) in agreement. Use empty
default kinds and explicitly grant a single dedicated `own` vision model
to each trial application. A general `own` grant must never inherit it.
Require the same served name, private address and port in the engine and
rules. The `hosted_vllm/` adapter grants no hosted access. Reject mismatched
or duplicate settings, `keep_text: true` for these applications and
`on_keeper_failure: allow` for their issuers. Keep `local-model` unchanged

### 2. Pass exactly one checked image

Keep the early keeper, request limit and empty-grant checks. Select the
Reader rules from the verified application. Require direct HTTPS on the
exact route `POST /v1/chat/completions` with uncompressed UTF-8 JSON and
one non-streaming answer. Reject duplicate headers and every `X-` header
except `X-Comptech-Deadline-Ms`. Do not trust forwarding headers.
Reject duplicate keys at every depth and unknown fields. Authorise the
model before decoding pixels. Block other inference routes for this grant,
text-only bypasses, tools, files, remote URLs, provider options and
caller-selected destinations

| Field | Synthetic whole-page contract |
| --- | --- |
| `model` | The one approved private vision name |
| `metadata` | Exactly `installation`, `product`, `feature`, `call_id`, `correlation_id`, `reader_version`, `copy_version`, `model_policy` and `sensitivity`. Match the configured tuple, pinned versions, `offline` and `synthetic`. Use random 32-character lowercase hex trace IDs. This is a strict subset of Reader's identifier format |
| `messages` | One user message. One fixed text part followed by one `image_url` part containing only `url` with the literal prefix `data:image/png;base64,` |
| `response_format` | Only `{"type":"json_object"}`. Use the configured answer cap. No other top-level fields |

Allow Reader `lab-2` and `original-v1`, then `contrast-v1` and its
`-cw90`, `-cw180` and `-cw270` variants. For each approved synthetic
fixture, pin the PNG digest, copy version and Reader's exact instruction
together. The original and unrotated contrast copies share the same PNG
bytes. A sensitivity label alone cannot certify the pixels. Strip
metadata before rebuilding the engine request. Only the fixed instruction
includes the copy version. Keep the caller's credentials, identity, trace
and policy out of the forwarded request. Preserve the existing internal
sign-in and reservation context

Count actual bytes in the [request filter](../../gateway/comptech/request_filter.py),
even without a declared length. Enforce the smaller of the configured limit
and the 3,000,000-byte Reader ceiling. This leaves room for the largest
prepared PNG in base64 and its JSON envelope. Keep [text rules](../../gateway/comptech/body_rules.py)
separate. The [Reader parser](../../gateway/comptech/reader_body.py) bounds
the encoded length before strict canonical base64 decoding. Match Reader's narrow PNG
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
the old 5,630-byte request would reserve 4,863. Using the synthetic model
and 32-digit traces, Reader `fec1994` produced a 2,002,678-byte rotated
PNG in a 2,671,173-byte request for north. Its 1,337,635-token reservation
exceeds both the minute and 240,000 daily limits. The route returned 429
without `Retry-After`. A 3,000,001-byte body got 413. Neither reached the
stand-in and a small approved page still passed

Keep the small fixtures and demonstrate the large-call refusal first.
Measure real usage, latency and memory before changing any per-feature
quota. Highly compressed images can be expensive despite a small byte
count. Start with one in-flight inference. Refuse excess work without
building an unbounded queue. Never split a call to avoid a limit

**Cancellation.** Reader's two-second lab deadline can expire during a
five-second keeper wait. A baseline text control still dispatched after
a disconnect during the write. The Reader route watches the connection
itself, including during write-ahead and model calls

Agree a live budget from measurements. The local trial requires one Reader-only
`X-Comptech-Deadline-Ms` header with the absolute expiry in Unix milliseconds.
Require exactly one valid, unexpired value after sign-in and before reading
the body. Cap it to 30 seconds, convert to a monotonic deadline and
strip it. Never extend it per stage. Check the connection, deadline and
gateway serving state after the TLS handshake and immediately before
sending the body. Before dispatch return
the request and both token allowances and close any started record.
After dispatch close the model connection on cancellation. A disconnect
or timeout retains the estimate unless verified positive usage is available.
Measure when GPU work actually stops in the later trial

**Usage before the fix.** The ledger forgot a call 120 seconds after its final. The
limiter could still adjust it for 600 seconds after closure. I simulated
one 100-token report and repeated it 152 seconds after the call ended.
The daily charge rose to 200 while the final stayed at 100. A first
report arriving that late charged 100 with no count on the final. These
tests injected reports directly. They do not show how often reports repeat

Reader counts verified backend usage directly. A malformed 200 retains
the estimate. So does an upstream 504 without a valid count. A later
Reader rejection of bad evidence does not undo model work. Keep the
model server's response code separate from the caller's status. A recorded
caller status of 499 means disconnect or cancellation. No HTTP 499 reply
is sent. An engine status of 499 alone does not prove a disconnect

Text calls use the [usage callback](../../gateway/comptech/usage.py).
The limiter and ledger now use the same 630-second correction window
after the call ends. Version 3 records separate the estimate, usage and
minute and day charges. Late corrections are cumulative and belong to the
original day. Use the last totals once. A conflicting report flags the
call and keeps the higher of the reservation and the sum of the largest
counts per attempt. See the
[operator instructions](../../gateway/comptech/OPERATING.md#the-record-of-every-call)
for matching corrections to the original call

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
the write-ahead record to reach disk before sending a page. The gateway
requires a regular single-link file for each keeper, sets mode `0600`
and flushes each batch to disk. Check ownership and protect the directory.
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

The ordinary [answer guard](../../gateway/comptech/answers.py) passes a
non-streaming success straight through. Reader bounds both the model
reply and the rebuilt answer to 256 KiB each. Withhold headers and body
until the full JSON envelope and release are verified. Emit only approved
fields, including the approved model name, one non-refused assistant
choice with text content and `finish_reason=stop`, and integer counts
with `prompt_tokens + completion_tokens = total_tokens`.
Require each count in [0, 2147483647]. Preserve the fixed error mapping.
Redirects, unexpected streams, embedded errors, malformed or oversized
successes and unverifiable replies get a safe 502 with the call ID, no
revision and no partial content

Check the front network with Reader's actual client. It requires HTTP/1.1,
a response head of at most 16 KiB, one explicit `Content-Length`, no
transfer encoding, uncompressed JSON and connection close after exactly
that many body bytes. An intermediary that changes the framing can make
an otherwise valid reading unusable

Check `outcome` as well as `status`. The gateway records `answered`
only after handing the whole body to its HTTP server. A stop or deadline
after headers can leave a 200 with no usable body. Neither the status nor
the gateway's handoff proves that Reader received or accepted the result

Reader checks strict JSON, matching page and copy, scripts, nonempty lines
and words, each word inside its line, and top-left pixel bounds with
exclusive right and bottom edges. Require scores in [0, 1] without lossy
rounding. Reject Markdown fences and missing evidence. Never invent boxes
or scores. Check plausible errors against independent labels. Preserve
original script and digits, trace and valid usage. Confidence is uncalibrated.
digidoc owns verdicts, thresholds and verification. DataMesh owns governed
ingestion, access and storage

### 5. Check each line and the whole page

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

Reader `6471416`, `docs/plan-5.md`, documents 26 possible swaps among
approved crops with matching rotation and index. The gateway cannot infer
the source page from that pair. Reader's `bench/bridge/contract.py`
checks the source, rotation and ordered digests from `line_inputs.py` before
sending anything. Keep this check in the service client. A trace ID cannot
prove page membership. Other versions, including `lab-4`, have no grant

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
Skip pages that cannot fit. Reader's preflight reserves nothing. Keep the
gateway limits on each call. The six pages need up to five calls in a
fresh minute. The development allowance of ten requests cannot cover an
11-line page. Agree a live budget or review a separate batch contract
that preserves crop identities and charges before trying longer pages

Send one crop at a time. Check the remaining shared deadline and 256 KiB
reply budget before each connection. Require distinct gateway IDs, verified
revisions and usage per crop. Check the revision stays the same. Sum
validated usage for the page. On a returned failure retain available IDs
and validated usage and discard partial text. External cancellation of
Reader's task propagates `CancelledError` without returning those receipts.
For a private client that needs them after cancellation, persist completed
receipts as they arrive and reconcile against gateway records. Never fall
back to a whole page. The caller owns storage and idempotency. A retry
gets a fresh Reader call ID under the same correlation ID

## Model handoff with Bengali AI

The Bengali AI evaluation team reported this handback at 10:14 UTC on
17 December and confirmed it again at 11:23 UTC. This is their report.
Gateway holds no reservation and did not poll either host. Check
`comptech-bengali-ai-codex/docs/MODEL-OPERATIONS.md` and confirm the
allocation with Bengali AI before scheduling any work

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

**The inventories are useful for comparison.** Bengali AI
`3fdba20`, `results/SNAPSHOT-EVIDENCE.md`, records a fresh read of 62
files across all four pinned snapshots. All matched the saved hashes.
Thirteen filenames fail the step 6 allowlist, including
`processor_config.json` in every package. Preserve the originals. Review
the proposed file set, processor and licence notices together before
making a new lock. A matching inventory does not grant serving rights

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

The separate `Spotting:` experiment on 28 new synthetic pages
(`f2fba96`, `results/OCR-SPOTTING.md`) located 106 of 120 lines and cells
with the printed base and 82 with handwriting v1. Of the 120, the first
pass also matched the normalized text exactly in 102 and 49 respectively.
Both returned malformed answers on blank controls. Four corners around a
line still leave the word boxes, scores, copy version and native JSON unproven

Handwriting v1 changed Bangla digits on four mixed lines. Both early
Gemma Bangla text replies (`85e877da`) failed strict JSON in Reader's
`bench/gpu-trials.md`. Evaluate extraction separately with source spans
and absent fields

**The gateway already has a separate candidate.** On 17 December I
checked all 12 local `Qwen/Qwen3.5-4B` files at `851bf6e8` against the
[step 6 lock](../../model-server/weights.lock) using the existing checker
on a read-only volume without a GPU. The sizes and hashes matched. The
configuration includes an image token and vision settings, and the weight
index lists 297 visual tensors. The text stack uses `--language-model-only`.
No image was sent to Qwen. Ask the owner to confirm the
[lock and revision](plan-step-6.md) before a separate offline vision
evaluation by Bengali AI. No new download, transfer, GPU allocation or
vision deployment follows from this check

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

### Resolve the model server protocol before using a GPU

The [step 6 image](../../model-server/compose.yaml) pinned at
`sha256:2bc6605febd23ee04e059289f098f85346c403fb43c674df16279ed1aeb7d9ff`
cannot be substituted directly for the stand-in. I inspected its packaged
Python sources without starting it. Under `vllm/entrypoints/`,
`openai/models/serving.py` builds cards with `root`, `max_model_len` and
`permission`. The models and chat routers serialize with `model_dump()`.
`serve/engine/protocol.py` and `openai/chat_completion/protocol.py`
declare more fields than the synthetic contract

I replayed those field shapes one at a time over local TLS. The
[private client](../../gateway/comptech/reader_backend.py) requires
`{"object":"list","data":[{"object":"model","id":"<approved name>"}]}`.
Adding even `created` failed readiness. Adding `prompt_logprobs`,
`token_ids`, `audio` or `completion_tokens_details` with a null value at
its respective level failed chat validation. The minimal controls passed.
These were synthetic responses, with no vLLM process or weights

Before a real trial, pin the proposed server build and have Bengali AI
record the native model list, reply and usage field shapes without
content. Review an explicit mapping in a separate private profile. Test
valid examples and conflicting model names, extra choices, tool calls,
reasoning, echoed prompts and inconsistent counts. Only expose the
reviewed fields. Keep the strict synthetic profile unchanged. Require
the same release identity at readiness and on every reply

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
   single-device variant before use here. The original requests
   `nvidia.com/gpu=all`, restarts automatically, uses HTTP and sets
   `--language-model-only`. Verify actual devices, mounts and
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

To revoke access, block admission first. Set `model_kinds: []` and remove
both `models` and `reader` from the application's settings. The running
process retains its loaded rules. Restart behind the closed front network.
Confirm the revoked caller sees an empty model list and gets 403 before
sending a page. Keep the affected route closed throughout. Even with every
application disabled, startup still makes an authenticated model-list
request. For a suspect model, isolate it and stop the stack. Never restart
against that server just to check revocation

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
decision in [step 5](plan-step-5.md). No model relay or hosted fallback

## Done when

Write the failing cases first. Extend the relevant [gateway tests](../../tests/comptech/)
and Reader's own tests. Wait for observed conditions with deadlines. Have
independent Codex reviewers check each implementation and verify fixes.
Pass gates 1 through 5 and 7 with the stand-in before the first GPU trial.
Add gate 6 before any trial that includes line crops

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

**Baseline.** At `bd35eb84c6`, 1,103 local gateway tests passed, including
the frozen dependency export. Reader `528dd6a` passed 64 tests, 28 crop
geometry checks and the three-page archived replay. Bengali AI `5df4d308`
passed five fixture tests and the synthetic drill

**Synthetic implementation.** The opt-in route landed at `de75435d9a`.
Independent Codex reviews and local trials led to `b4fc4563b1`. It
rechecks the connection, deadline and serving state before sending
credentials and pixels. It refunds failed connections before dispatch and
preserves usage through interrupted response delivery. At that revision
1,407 non-image tests passed, including the
frozen dependency export. Tests caught all 73 selected fault injections
in disposable copies of the input, policy, sign-in, startup, transport,
route, limit and record modules. That check covered selected cases only

**Cross-project checks.** Reader `6471416` passed nine signed client tests.
Its `bench.bridge.drill` passed 12 checks on each gateway revision without
attempting any off-loopback connection. It uses temporary keys, in-memory
keepers and scripted positions. It marks the filter ready explicitly and
skips normal startup and external ingress. Repeat in a clean export of
that Reader revision with its test dependencies and the local gateway repository
available at `$GATEWAY_REPO`

```sh
python3 -B -m unittest bench.bridge.test_client
python3 -B -m bench.bridge.drill "$GATEWAY_REPO" --baseline
python3 -B -m bench.bridge.drill "$GATEWAY_REPO"
```

Bengali AI's `1e9ac7f` parser probe accepted all 68 registered inputs
across two callers and denied the wrong caller. I repeated the probe
in a temporary copy with the gateway source revision changed from
`de75435d9a` to `b4fc4563b1` and got the same results.
`c49646d`, `results/READER-BODY-PROBE.md`, independently confirms the
signed trial and strict reply checks

**Packaged gateway.** I used the existing local `bd35eb84c6` data-plane
image, replaced the gateway files and recompiled them without downloads.
The saved image passed the 19-layer check. Its 3,171 shipped source files,
licence, notice and package list matched the checkout. This was a local
test build. A clean build and digest check remain required for release

All 137 [CPU image tests](../../gateway/comptech/README.md#test) at
`b4fc4563b1` passed, including teardown. They include TLS leaf replacement
after readiness and checks between isolated networks. Earlier teardown
checks noticed start times changing on the shared server. I left the
guard and those workloads alone. I also repeated 1,391 of the non-image
checks with the packaged Python 3.13 runtime. One UDP negative control
needed a route to its test address. Assigning that address to the test
container on an isolated network with no default route let all 1,391 pass

I ran additional disposable trials with normal gateway startup, temporary
file keepers and loopback TLS on both hops inside a network-disabled CPU
container. Reader `db155d3` checked five page versions and rejected a
plain-text answer while retaining the receipt and usage. Adding a second
link to one keeper file stopped that issuer with 503 before dispatch.
The other caller succeeded. Restoring the file allowed three fresh calls
before 429. Aborting an active call and expiring a separate model request
closed both upstream connections and retained both reservations.
Across three starts I enabled both callers, then one, then neither.
Each revoked caller saw an empty list and received 403 in response to
`Expect: 100-continue` before sending any body. The three permitted
calls each matched their own record pair and startup ID

Reader `4aa4064` ran against the packaged gateway across seven real minute
windows. All 12 page preflights stopped at three calls per minute. With
five allowed only inside that trial, the first six windows completed
56 crop calls and 220 scripted word rectangle checks. In the seventh,
two earlier calls left one issuer room for three crops. The fourth got
429. Reader kept three receipts and no partial text. The other issuer
completed all five. All 66 model calls had distinct IDs and 132 matching
records in total. I found no test credentials or image markers in the
gateway logs or records. No GPU, live application or real document was
involved
