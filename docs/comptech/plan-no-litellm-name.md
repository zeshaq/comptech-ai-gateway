# Plan: no visible "LiteLLM" in the Comptech AI Gateway

Written on 15 December 2026, at the owner's request: "I want to remove all visible reference to litellm". Status: **plan**. It is built after step 6's last fixes land, so the two pieces of work do not edit the same files at once.

Words used here:

- **Upstream:** LiteLLM's own repository, which this one is a fork of. Its changes are merged in from time to time (CLAUDE.md, "Upstream merges").
- **Caller:** an application that calls the gateway. **Operator:** the person or system (DataMesh) that runs it.
- **Package:** the folder of Python code that the gateway is built on, today named `litellm`.

## What "visible" means here, and what cannot change

The owner's standing rule is to take the recommended answer, so the scope below is the recommended one. It is set out so the owner can widen or narrow it.

**Removed (recommended):** every place where a caller, the model server, an operator or a reader of the product's pages meets the name:

1. **Answers to callers:** answer bodies (error texts such as `litellm.BadRequestError: ...`), answer headers, the model list, every page the gateway serves.
2. **What the model server sees:** the `User-Agent` header (today `litellm/<version>`) and any other header or field naming LiteLLM.
3. **What operators see:**
   - the gateway's log lines (LiteLLM's own logger names and start-up text);
   - the record of every call. Today its fields and events say `litellm_model_matches`, `litellm_called_another_model`, `litellm_named_another_caller`. They become `model_matches`, `model_server_called_another_model` and `model_server_named_another_caller`. DataMesh has not joined yet, so the contract can still change. `datamesh-integration.md` is updated in the same commit;
   - the image's settings shown by `docker inspect`: environment names such as `LITELLM_MASTER_KEY` and `LITELLM_OFFLINE_MODE`, and image labels. The operator's names become `COMPTECH_GW_...`. The offline settings that LiteLLM's code reads by name are set inside the gateway's start-up program instead of the image's settings, so they no longer show.
4. **The product's pages:** the repository's front page (`README.md`, today LiteLLM's own) becomes the Comptech AI Gateway's. `gateway/comptech/README.md`, the operator's guide, names no LiteLLM setting once step 3's renames are done.

**Kept, and why:**

- **The licence notice.** LiteLLM's MIT licence requires its copyright notice ("Copyright (c) 2023 Berri AI") to stay with every copy of the software. `LICENSE` stays in the repository and in the image, and the image's notice file names LiteLLM as the source. Removing it would break the licence. The lawyer reads this too.
- **The package's own name inside the code.** The code says `import litellm` in thousands of places, upstream's and ours. Renaming it would make every upstream merge a large conflict, and upstream's security fixes would arrive late or not at all. Only someone who opens the image's files sees the name (as `/app/litellm`). **The owner decided (15 December 2026): not renamed** ("answer is no"), so that upstream merges, and their security fixes, stay easy.
- **The engineering records.** These name LiteLLM because their job is to record what was checked in LiteLLM's code, for the lawyer and for reviews: `BRANDING.md`, `docs/comptech/feature-licences.md`, the step plans and `CLAUDE.md`. `CLAUDE.md` is DataMesh's brief and is not edited here.
- **Upstream's own folders** (`docs/`, `litellm/`, `ui/` and the rest) are LiteLLM's documentation and code as merged. They are not part of the image's pages, since the image serves no documentation.

The repository is not marked as a fork on GitHub (checked: `isFork: false`), so GitHub shows no "forked from" line.

## The approach

- **Error answers.** The request filter already turns every refusal into a plain answer of its own. Errors that LiteLLM raises (the model server is down, a bad answer from it, a timeout) are now also rewritten. The status and the OpenAI-style type stay. The text becomes a plain sentence of the gateway's own, such as "The model server did not answer in time." No exception name and no part of LiteLLM's text is passed on, so no detail of the model server (such as its address) leaks either. The call record keeps the error's kind, for operators.
- **Streams.** An error in the middle of a stream is rewritten the same way.
- **User-Agent.** Set to `comptech-ai-gateway/<image version>` through LiteLLM's own setting for it (`LITELLM_USER_AGENT`, MIT and not gated; to be written in `feature-licences.md`).
- **Logs.** A log filter, set up in `main.py` before LiteLLM loads, renames LiteLLM's loggers in each line (`LiteLLM`, `LiteLLM Proxy`, `LiteLLM Router`) to `gateway`, and drops LiteLLM's start-up banner. The gateway's logs already go through `logs.py`.
- **Settings' names.**
  - The gateway's `config.yaml` reads `COMPTECH_GW_MASTER_KEY` and the like.
  - `launch.py` sets the offline settings in its own process before LiteLLM is imported.
  - The guard refuses to start if any `LITELLM_` setting is given from outside. One given from outside could undo an offline setting; today the image's own value is the only line of defence there.
- **Records.** The renames above. A record keeper that reads the old names gets the new ones: this is a change to the contract, written in `datamesh-integration.md`.

## "Done when" points

1. **No answer names LiteLLM.** Across every route the filter passes, refusals and LiteLLM's own errors (model server down, timeout, bad answer, error mid-stream), no answer's body or header contains "litellm", in any case.
2. **The model server never sees the name.** The stub model server records every header it receives; none contains "litellm".
3. **The logs never show it.** A full image test run's gateway logs contain no "litellm", in any case.
4. **The records never show it.** No field or event name in the records contains "litellm".
5. **`docker inspect` never shows it.** No environment name, label or command of the image contains "litellm"; a `LITELLM_` setting given from outside stops the gateway with a plain sentence.
6. **The product's pages never show it**, except the licence notice: the front `README.md` and `gateway/comptech/README.md`.
7. **The licence notice is kept,** in the repository and in the image, and a test checks that it is there.
8. **Written down and reviewed:** `BRANDING.md` (every rename), `feature-licences.md` (`LITELLM_USER_AGENT`), `datamesh-integration.md` (the record's names), a Fable review at `xhigh` of the build. The request filter decides what reaches callers, and the records are in the contract.

## Tests

Image tests search what they collect for "litellm" in any case. Each search is shown to work first, on a sample that holds the word, so a search that finds nothing proves something.

| Point | Test |
|---|---|
| 1 | Image: every route the filter passes, with good and bad calls; the stub made to fail in four ways (down, slow, a broken answer, an error in mid-stream). Every body and header searched. |
| 2 | Image: the stub keeps every header it is sent; searched. |
| 3 | Image: the gateway's whole log, after the whole image suite, searched. Unit: the log filter on LiteLLM's real logger names. |
| 4 | Unit and image: the record's fields and events. |
| 5 | Image: `docker inspect` of the built image and of a running gateway, searched; a gateway given `LITELLM_LOG=DEBUG` stops at start. |
| 6 | Repository: the two pages searched, the licence section of the front page excepted. |
| 7 | Repository and image: `LICENSE` holds the Berri AI notice; the image holds it too. |

## Risks

- **An error text from LiteLLM that the rewrite does not know** falls back to a general sentence for its status: "The model server could not answer this call." No text is ever passed through.
- **Upstream merges.** Each new LiteLLM error, logger or setting name could show the name again. The image tests in points 1 to 5 catch it at the next merge.
- **The package's name** stays visible inside the image's files (see above).

## Not in this piece of work

- Renaming the Python package (the owner decided against it, see above).
- Upstream's own documentation and code folders.
