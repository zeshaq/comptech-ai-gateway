# What the gateway can reuse from LiteLLM

**Decision for the private trial, 17 December 2026.** Keep LiteLLM for
ordinary text traffic and use the existing OpenAI chat format for images.
Keep the [pinned Reader client](../../gateway/comptech/reader_backend.py)
for invented pages. It checks the original reply before any fields can
change. No new provider, OCR endpoint or second quota system is needed

## What we already use

| Capability | Decision for this build |
| --- | --- |
| Routing and vLLM | Keep the [built-in provider](../../gateway/comptech/config.yaml) for text. vLLM runs the weights. The Reader client only transports and checks the exchange |
| Application identity | Keep [custom_auth](../../gateway/comptech/signin_hook.py) for text. The [outer filter](../../gateway/comptech/request_filter.py#L400-L460) checks the signed identity and can refuse a caller before reading a page. Built-in [JWT validation](../../litellm/proxy/auth/user_api_key_auth.py#L2251-L2264) requires Enterprise |
| Model access | Keep one [policy](../../gateway/comptech/model_rules.py) for listing and calling models. An application with no grant sees none. An [empty list of models on a key](../../litellm/proxy/auth/auth_checks.py#L4858-L4868) permits all at that level. The gateway also checks model kind, host and port |
| Accounting | Keep LiteLLM [usage callbacks](../../gateway/comptech/usage.py) for text. Reader uses the checked reply once. The [ledger](../../gateway/comptech/records.py) can block one issuer before inference if its record keeper fails. A spend log after the call cannot do that |
| Document processing | The [OCR provider list](../../litellm-rust/crates/inference-ocr/src/provider_config.rs#L240-L288) and [extraction dispatch](../../litellm/utils.py#L9629-L9632) have no `hosted_vllm` mapping here. Keep both routes closed. Reader checks reading order, word positions, scores and the image copy version |

## Image calls

The [gateway parser](../../gateway/comptech/reader_body.py#L169-L202)
checked the [printed page](../../tests/comptech/fixtures/reader-page.json)
and removed application metadata before either client saw it. The Reader
client sent 5,431 bytes and LiteLLM's [hosted_vllm chat provider](../../litellm/main.py#L2594-L2633)
sent 5,450. The four JSON fields had identical values, including the image.
Both returned the scripted text and usage on the two valid controls

**Eight rejected replies produced the same LiteLLM `model_dump()` as the
valid control.** The trial depends on information that disappears during
[JSON parsing](../../litellm/llms/openai/chat/gpt_transformation.py#L750-L774)
and [conversion](../../litellm/litellm_core_utils/llm_response_utils/convert_dict_to_response.py#L802-L863)

| Scripted change to the valid HTTP 200 reply | Reader | LiteLLM SDK |
| --- | --- | --- |
| Omit the object type, choice index, finish reason or assistant role, or change index 0 to 4 | Rejected all five | Same public result as the control |
| Put a conflicting model key before the valid key, pad to 262,145 bytes or send JSON as plain text | Rejected all three | Same public result as the control |
| Omit ID, model, creation time, usage or total tokens. Change model, total or finish reason, or add a null `prompt_logprobs` | Rejected all nine | Returned objects distinguishable from the control |

Both clients stopped on a redirect and a 503. With a different peer
certificate neither sent an HTTP request. The SDK made two connection
attempts and Reader made one. The [HTTP handler](../../litellm/llms/custom_httpx/http_handler.py#L843-L869)
can retry a connection failure even with model retries off. This did
not send a second page

The direct SDK exposed a changed model name in the result. The
[proxy](../../litellm/proxy/common_request_processing.py#L1567-L1598)
can replace it with the requested name. Check the server's name on the
original reply. A name alone cannot establish which weights ran

**Could an adapter close the gap?** In a separate experiment I put the
existing Reader size, JSON and completion checks inside a single-use HTTPX
transport, before LiteLLM parsed the reply. Both valid controls passed.
The adapter rejected all 17 HTTP 200 replies outside the trial contract.
Only one connection reached the replacement peer. This design still
needed the Reader checks. Different failures surfaced as the same SDK
error. The experiment used temporary code and did not prove cancellation,
accounting or key isolation

## Limits

The [native minute limiter](../../litellm/proxy/hooks/parallel_request_limiter_v3.py#L4335-L4418)
already reserves tokens. I ran its pre-call hook with a fresh in-memory
cache and key for each limit. I compared the [Reader reservation](../../gateway/comptech/reader_route.py#L122-L131)
with the same 2,048-token answer cap

| Check on one ordinary chat call | Native v3 hook | Gateway |
| --- | --- | --- |
| Smallest tested minute limit that admitted the page | 2,139 tokens. Refused 2,138 | 4,912 tokens. Refused 4,911 |
| 80,000 tokens per minute and 1 token per day | Admitted | Refused |
| 80,000 tokens per minute and 4,911 per day | Admitted | Refused |
| 80,000 tokens per minute and 4,912 per day | Admitted | Admitted |

Removing the image left the native threshold unchanged. The [chat estimate](../../litellm/proxy/hooks/parallel_request_limiter_v3.py#L1256-L1294)
uses [366 text characters](../../litellm/litellm_core_utils/prompt_templates/common_utils.py#L168-L199)
divided by four, rounded down. The [gateway](../../gateway/comptech/limits.py#L202-L221)
uses all 5,727 incoming bytes divided by two, rounded up. Both add the
answer cap. Neither measures visual tokens. The native [daily token
setting](../../litellm/proxy/hooks/batch_rate_limiter.py#L270-L310) applies
to batches. Keep the rolling minute and UTC day together for synchronous
calls. The gateway's counters still need reconciliation after a restart

## How to repeat the comparison

The comparison used the local branch at `836d5dc2eb` and LiteLLM
`1.108.0`. The cached data-plane image `288c5d102733` supplied the
unchanged engine and dependencies. I mounted the branch's gateway code
read-only. A CPU container with networking disabled used a loopback
HTTPS stand-in, temporary credentials and the gateway's offline and
connection settings. I called `litellm.acompletion` with an
[`AsyncHTTPHandler`](../../litellm/llms/custom_httpx/http_handler.py#L625-L684)
using an injected HTTPX transport pinned to the test certificate,
redirects off and zero configured retries. These were SDK and hook
checks. The full proxy, real model quality and GPU costs were outside
this comparison

For the input use `json.dumps(fixture["request"]).encode()` and the
fixture digest from the [Reader test](../../tests/comptech/test_reader_route.py#L37-L45).
Run `parse_reader` and `estimate` as in the route. Send the resulting
body to the [HTTPS stand-in](../../tests/comptech/test_reader_backend.py#L84-L111)
with each client. For the SDK only, prefix the model with `hosted_vllm/`
and point `api_base` at the stand-in's `/v1`. Check the captured JSON
and compare the SDK's public response fields with the control after
changing one field or header at a time. Repeat the valid control last

For each limit use a fresh `UserAPIKeyAuth` with a unique test key,
`rpm_limit=10` and the two token limits. For minute checks set the daily
limit to 80,000. Pass the prepared body and `acompletion` to the
[v3 pre-call hook](../../litellm/proxy/hooks/parallel_request_limiter_v3.py#L4201-L4239)
using an in-memory `DualCache`. Compare admission with a fresh gateway
`Limiter` using `check_request` and `reserve` with `reader=True`

## Regression checks

The [route test](../../tests/comptech/test_reader_route.py#L231-L266)
requires a 502, the public error alone, no verified revision and one
linked pair of records. In four disposable copies I supplied a missing
finish reason, supplied a missing role, supplied a missing choice index
or renumbered an incorrect index. Each change failed its corresponding
case. With the original code all 1,212 selected CPU tests passed

## Next checks

1. Repeat the [signed private network test](plan-document-reader.md#signed-network-results)
   after any adapter change. Keep the model key out of the engine and charge each call once
2. Before replacing the client, run the same cases through the proposed
   adapter. Enforce the 256 KiB limit and reject ambiguous JSON before
   conversion. Recheck the peer and deadline before sending credentials
   and image data. Prove one dispatch, correct refunds and receipt recovery
   with the [transport](../../tests/comptech/test_reader_backend.py) and
   [route](../../tests/comptech/test_reader_route.py) tests
3. Check the [actual serving protocol](plan-document-reader.md#resolve-the-model-server-protocol-before-using-a-gpu)
   with Bengali AI before any GPU trial. The current client also rejects
   extra fields from the planned server. Review those fields individually
   against the approved release. Model approval and live access remain separate decisions
