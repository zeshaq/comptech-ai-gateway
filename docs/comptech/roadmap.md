# Comptech AI Gateway roadmap

**Goal.** Give digidoc, DataMesh and Document Reader one private way to
call approved AI models. Each application signs in under its own identity.
It gets only its approved models, uses its own quota and leaves a record
its platform can verify. Applications cannot go around the gateway to
reach a model. Hosted access stays off

**Where we are on 18 December 2026.** The six foundation steps and the
signed Reader trial are on `main` at `07886659c9`. The six steps cover the
restricted gateway image, application sign-in, limits, records, model
permissions and private text serving.
[The six-step review](plan-document-reader.md#what-the-six-steps-give-us)
explains the guarantees and limitations. The shipped settings still accept
text only. The separate Reader trial uses invented pages and scripted
answers. The [live deployment](../../README.md#licence) is a different build

See the [session handoff](session-handoff.md) for the tested revisions,
open checks and the next Gateway task

## First end-to-end milestone

An authorised application submits an invented page with printed Bangla
and English. Reader returns the words in reading order, their positions
on the original page and scores. A reviewer can select a word and see
the original ink. For example, a printed reference of `০০৭` should retain
its Bangla digits and both leading zeroes. A suggested correction stays
separate from the original reading

The application can match each model call to a gateway receipt, the
exact release and its usage. A refused or incomplete page returns no
partial reading. Another application cannot retrieve its text or spend
its quota

The [signed network trial](plan-document-reader.md#signed-network-results)
passed with scripted line readings for both applications. Reader kept
receipts when a page hit its request limit. Gateway kept the full charge
for each interrupted crop with unknown usage. Both grants stayed closed
after restart. No real documents or GPUs were involved

The [LiteLLM comparison](litellm-reuse.md) found that its private chat
provider can carry the page. Reader still needs checks on the original
reply and a daily token limit for ordinary calls. Keep one set of charges
per application

| Stage | Owner | Evidence needed to move on |
| --- | --- | --- |
| Now, model evaluation | Bengali AI with the owner | Confirm a candidate and its licence. Agree minimum accuracy with callers before testing held-out pages. Measure Bangla, English, mixed lines and word positions separately. Require actual usage, scores and the correct copy version |
| Now, recovery before reopening | Gateway and application owners | Agree who reconciles interrupted jobs, saves the result once and restores each balance. The private trial recovered the receipts from files. Restart still clears the counters |
| Next, one verified release | Gateway with Bengali AI | Pin the weights, processor, template, serving image, settings and certificate together. Reject a changed lock or endpoint before sending a page. Withhold replies until the model identity and response format match |
| Then, a supervised trial | Gateway and the GPU operator | Reserve one L40S on one host. Run synthetic pages through the whole path. Measure quality, latency, memory and cancellation. Demonstrate rollback and return the device |
| Before live use | Product and platform owners | Approve data classes, callers, limits, retention and recovery. Record the approved image, model and rollback target. Repeat the checks on that deployment. Require legal review of licences before bank use |

## Decisions that matter next

**Which model goes first?** I recommend evaluating the existing
[Qwen3.5-4B snapshot](plan-document-reader.md#model-handoff-with-bengali-ai)
after owner confirmation. Its local files match the lock and include
vision weights. The text service disables vision. The two Bangla OCR
models remain offline under the weight policy. Scripted scores and boxes
cannot qualify any candidate

**What should one page cost?** Each of the six printed examples took four
or five requests. In the trial, each application had 10 requests and
80,000 tokens per rolling minute, plus 240,000 tokens per UTC day.
Every pair fit an empty minute. A third page could run out of requests
partway through. Measure usage on the approved candidate before setting
live limits or adding another pass. The shipped limits have not changed

**How do we use the two servers?** Start on a single released device.
Check the full GPU identity, current jobs and lock with Bengali AI first.
Leave the other cards available to their owners. Expand only if
measurements justify it. The current text stack requests every GPU and
must stay off these shared servers. Follow the
[private trial and rollback plan](plan-document-reader.md#commission-one-private-trial)

## Product handoffs

| Product | Responsibility |
| --- | --- |
| Document Reader | Prepare images, validate model evidence and map positions back to the original. Keep the reading service separate from storage and verdicts |
| digidoc | Own the job, original, searchable reading, quality rules, human review and final decision. Prove a retry produces one saved result |
| DataMesh | Apply sensitivity rules at the SQL boundary in milestone 19, then connect the gateway to application identity, the model register, audit and alerts in [milestone 20](datamesh-integration.md). Joining Reader to governed storage and permission-filtered search belongs to milestone 26 |

The DataMesh gateway work can proceed on its own schedule after milestone
19. It does not depend on a successful vision trial. Field extraction,
handwriting and other Reader operations each need their own evidence and
release decision

This sequence aligns with Document Reader's `docs/roadmap.md` at
`a600ef3` and Bengali AI's `docs/ROADMAP.md` at `0a9cbe6`.
For implementation details see the [Reader acceptance checks](plan-document-reader.md#done-when),
[operating guide](../../gateway/comptech/OPERATING.md) and
[feature and weight licences](feature-licences.md)
