# Plan: no visible "LiteLLM" in the Comptech AI Gateway

Written on 15 December 2026, at the owner's request: "I want to remove all visible reference to litellm". Revised the same day after a Fable review at `xhigh` (table at the end). Status: **built and tested** (15 December 2026; results at the end), waiting for a Fable review of the build at `xhigh`. Task 1 is a licence fix that was needed whatever else was decided.

Words used here:

- **Upstream:** LiteLLM's own repository, which this one is a fork of. Its changes are merged in from time to time (CLAUDE.md, "Upstream merges").
- **Engine:** the LiteLLM code inside the gateway that passes a checked call to the model server. The gateway's own layer (sign-in, limits, model rules, records) sits in front of it. This plan uses "engine" wherever an operator needs to tell the two apart.
- **Caller:** an application that calls the gateway. **Operator:** the person or system (DataMesh) that runs it.
- **Package:** the folder of Python code that the engine is, named `litellm`.
- **The data-plane image:** the gateway's own image, built from `gateway/comptech/Dockerfile`. It is the only image this plan covers.

## What the result will be, in one sentence

**The data-plane image shows the name LiteLLM nowhere that a caller, the model server or an operator meets it, except the licence notice that the MIT licence requires.** Anyone who opens the image's files or this repository will still see it. That is listed under "Kept", with the reasons.

## What is removed

1. **Answers to callers:** every answer body and header, on every route the filter passes, on success and on error, streamed or not; the model list; the gateway's other answers.
2. **What the model server receives:** the `User-Agent` header (today `litellm/<version>`), other headers, and the body and path of each call.
3. **What operators see:**
   - **The logs:** every line on both output streams, including start-up, start-up failures and tracebacks. This covers LiteLLM's own logger names, its `print()` lines, file names in tracebacks, and the gateway's own sentences: about twenty in `guard.py` and `checks.py` say "LiteLLM" today.
   - **The record of every call:** the three fields `litellm_named_caller`, `litellm_prompt_matches` and `litellm_model_matches`, and the events `litellm_called_another_model` and `litellm_named_another_caller`. They become `engine_named_caller`, `engine_prompt_matches`, `engine_model_matches`, `engine_called_another_model` and `engine_named_another_caller`. "Engine" keeps the meaning: the gateway's own inner layer called another model, not the model server. The start note gains `record_version: 2`, so a record keeper can tell old records from new.
   - **The image's settings,** as `docker inspect` and `docker history --no-trunc` show them: environment names, labels, and the build steps. The master key's setting becomes `COMPTECH_GW_MASTER_KEY`. The offline settings that the engine reads by name are set in the first lines of `gateway/comptech/main.py`, not in the image.
   - **The operator's settings file** (`gateway/comptech/config.yaml`): its section names `litellm_params` and `litellm_settings` are the engine's and cannot be renamed. They are hidden by keeping the engine's settings inside the image: the operator gives only the model's address, key and name, through `COMPTECH_GW_` settings and the rules file. The guard's sentences no longer quote the engine's section names.
   - **The stack's files:** `model-server/compose.yaml` and `env.example`.
4. **The product's pages:**
   - the repository's front page, `README.md` (today LiteLLM's own), becomes the Comptech AI Gateway's;
   - a new operator's guide, `gateway/comptech/OPERATING.md`, names nothing of the engine;
   - `gateway/comptech/README.md` stays as the engineering page and keeps its mentions (see "Kept");
   - `datamesh-integration.md` drops its three mentions where the contract does not need them. Its line about the engine's own masking stays: masking must be checked in LiteLLM's code.

## What is kept, and why

- **The licence notice.** LiteLLM's MIT licence requires its copyright notice ("Copyright (c) 2023 Berri AI") to go with every copy of the software. `LICENSE` and `NOTICE` stay in the repository, and task 1 puts them in the image. Anyone who reads them sees the name. The lawyer reads this too.
- **The package's name inside the code** (`import litellm`, `/app/litellm` in the image, `name = "litellm"` in `pyproject.toml`). **The owner decided on 15 December 2026: not renamed** ("answer is no"), so that upstream merges, and their security fixes, stay easy.
- **The repository's history and upstream's folders.** It carries upstream's history: about 55,000 commits by about 1,800 authors. It also carries upstream's `litellm/`, `docs/`, `ui/` and the rest. None of these is part of the data-plane image.
- **The engineering records.** These name LiteLLM because their job is to record what was checked in LiteLLM's code, for the lawyer and for reviews. They are `BRANDING.md`, `feature-licences.md`, `gateway/comptech/README.md`, the step plans and `CLAUDE.md` (DataMesh's brief, not edited here).
- **The health routes' answers.** The engine answers `/health/liveliness` with "I'm alive!". The filter does not pass these routes from callers today; they serve the container's health check only. Anyone who knows LiteLLM's routes could recognise them, and renaming them would mean changing the engine.
- **Other images.** The root `Dockerfile` builds LiteLLM's full image. That is upstream's, with admin screens, API pages and the `enterprise/` code (task 2).

## The approach

- **Errors to callers: a fixed table, not a rewrite of text.** Each engine error class and status maps to our own sentence, our status and OpenAI's `code`. No text from the engine is ever passed on. For example:
  - the call is too long for the model: 400, `context_length_exceeded`, kept;
  - the model server answered 401, 404 or 429: **502**, "The model server refused this call." Passing those statuses on would tell the caller their own token, path or limit was at fault;
  - the model server is down, or did not answer in time: 502 or 504;
  - anything not in the table: 502, "The model server could not answer this call."

  The call record gains `error_kind` (the table's row) and `model_server_status`, so an operator can still see the real reason.
- **Streams: an allow-list of frames.** The filter rejoins each frame across body messages. It passes only these: a chunk in OpenAI's shape, `[DONE]`, and comment pings. Anything else is replaced by one error frame of our own, built from the same table, and the stream ends. LiteLLM writes errors in at least two shapes (`data: {"error": ...}` and raw text), and both are caught by this. Nothing inside an answer is searched or replaced: a model may itself say "LiteLLM".
- **User-Agent.** Set to `comptech-ai-gateway/<image version>` through the engine's own setting for it (`LITELLM_USER_AGENT`). That is plain MIT code (`litellm/llms/custom_httpx/http_handler.py:154`), read while the engine loads, so it is set before the engine is imported.
- **Settings.**
  - The first lines of `gateway/comptech/main.py` take a copy of the environment, then set the engine's offline settings. `gateway/launch.py` is upstream's and is not used by the image.
  - The guard judges the copy, so any `LITELLM_` setting given from outside stops the gateway. That includes `LITELLM_OFFLINE_MODE=true`, which is accepted today. The guard keeps its present exact-value checks on the live environment.
  - After start-up, `checks.py` confirms what the engine actually holds, for the settings it reads while loading.
  - `master_key` becomes required in `config.yaml`, read from `COMPTECH_GW_MASTER_KEY`. Without it, the engine falls back to reading `LITELLM_MASTER_KEY`. `COMPTECH_GW_MASTER_KEY` is refused by name in every other `os.environ/` reference in the settings.
- **Logs: four layers.**
  1. Our own sentences are reworded.
  2. A log filter renames the engine's loggers. The test lists them from the engine after import, not from a fixed list.
  3. `logs.py` stops printing the source file's name (`record.module`) and exception class names.
  4. As the last line of defence, `main.py` wraps both output streams and `sys.excepthook` first thing. A line that still holds the name, in any case, has the word replaced with "engine" and is counted. A count above zero fails the image tests. Two exceptions are stated, and no other (changed after Fable's review of the build, finding 4): a refusal to start may name an operator's `LITELLM_...` setting so it can be fixed, and the gateway's own security lines (`comptech-egress:` and the like) show a refused name exactly.
- **The front page.** `README.md` is ours. Upstream merges keep ours through `.gitattributes` (`/README.md merge=ours`, the front page only) and a merge driver, recorded in `BRANDING.md`.

## Tasks

1. **The licence notice in the image (now, on its own).** `Dockerfile.dockerignore` admits `LICENSE` and `NOTICE`; the Dockerfile copies them unchanged to `/app/LICENSE` and `/app/NOTICE`. An image test checks that their bytes equal the repository's.
2. **The owner's build pipeline** (`deploy/pipelines/10-pipeline.yaml`).
   - It builds the root `Dockerfile` and pushes it as `latest`. That image holds the `enterprise/` code, installs its package, and serves LiteLLM's admin screens. CLAUDE.md rule 1 says never to ship anything under `enterprise/`.
   - **Recommended, taken under the standing rule:** build `gateway/comptech/Dockerfile` instead. It must use the gateway's own ignore list, because buildah reads `.dockerignore` from the context, not `Dockerfile.dockerignore`. So the pipeline copies it into place first, and a check fails the build if `enterprise/` is in the context.
   - It must be run once on the cluster by the owner to confirm. It cannot be run from this server.
   - **Built (15 December 2026):** a `prepare` task puts the ignore list in place and checks the Dockerfile's `COPY` and `ADD` lines; a `check-and-tag` task reads the pushed image back, lists every layer with `deploy/pipelines/check_layers.py`, and stops before tagging if a layer cannot be read, if any path holds an `enterprise` or `litellm_enterprise` folder, or if the gateway's own files are not found. Its tags all begin `gateway-` (see below). The checks were tried here against the real image (passes) and against a planted `enterprise/` layer, an unreadable layer, a zstd layer and an empty image (each stops). The cluster's own tasks (`git-clone`, `buildah`) and the `ubi9` images were not run from here. **The owner must run the pipeline once on the cluster** and check that all four tasks pass.
   - **What this does not cover (found by Fable's review of the build, finding 1):** this is the older, build-only pipeline. The CD pipeline (`deploy/cd/`, which Argo CD uses to deploy `llm-gateway`) and the DevSecOps pipeline (`deploy/devsecops/`) still build LiteLLM's full image from the root `Dockerfile`, with the `enterprise/` code and the admin screens, into the same Quay repository; the CD pipeline writes the plain `latest` tag. Changing them changes a live deployment, so they are **not changed: that waits for the owner's decision.** Images any pipeline built from the root `Dockerfile` hold the `enterprise/` code.
3. Errors and streams (the table, the frame allow-list, `error_kind`, `model_server_status`, built as `engine_status`).
4. Settings (the environment copy, the guard, `COMPTECH_GW_MASTER_KEY`, the after-start-up check, the operator's settings kept inside the image).
5. Logs (the four layers) and our own sentences.
6. Records (`engine_*`, `record_version: 2`), `datamesh-integration.md`, `gateway/comptech/README.md` and the step plans' mentions of the old field names.
7. Pages: `README.md`, `OPERATING.md`, `.gitattributes`; the stack's files.
8. Tests (below); `BRANDING.md` and `feature-licences.md`; a Fable review at `xhigh` of the build; commit and push.

## "Done when" points

1. **No answer names LiteLLM**, on any route the filter passes, refusals and engine errors included, streamed or not.
2. **The model server never sees the name**, in headers, body or path.
3. **The logs never show it**, on both streams of every container, refused starts included, except the stated exception.
4. **The records never show it,** in field names, event names or values.
5. **`docker inspect` and `docker history` never show it**, and a `LITELLM_` setting given from outside stops the gateway.
6. **The product's pages never show it:** `README.md` (except its licence section), `OPERATING.md` and the stack's files.
7. **The licence notice is in the image,** byte for byte.
8. **Errors keep their meaning:** each row of the table gives its status, `code` and sentence, and the record holds `error_kind` and `model_server_status`.
9. **Written down and reviewed.**

## Tests

Every search looks for "litellm" and "berri", in any case. A search is trusted only if a positive check on the same collection passes: proof that the collection holds what was meant to be searched.

| Point | Test (positive check first) |
|---|---|
| 1 | Image: the stub sends good answers and fails in each way in the table (down, slow, 401, 404, 429, a broken answer, an error mid-stream in both shapes). Each failure must produce our sentence. Then every body and header is searched. |
| 2 | Image: the stub keeps every header, path and body it receives. It must have seen `comptech-ai-gateway/` as `User-Agent` on chat and completion calls. Then all are searched. |
| 3 | Image: both streams of every container in the run are read; the known start line must be there. Then they are searched, and the "engine" replacement count must be zero. Unit: the log filter on the engine's loggers as listed after import; the output-stream wrapper. |
| 4 | Unit and image: every record's names and values, after records with a mismatch event were made on purpose. |
| 5 | Image: `docker inspect` and `docker history --no-trunc` of the built image, and `docker inspect` of a running gateway, searched. A gateway given `LITELLM_OFFLINE_MODE=true` from outside stops, with a sentence that names the setting. |
| 6 | Repository: the pages searched. |
| 7 | Image: `/app/LICENSE` and `/app/NOTICE` equal the repository's files. |
| 8 | Unit: every row of the table. Image: the records of the failures in row 1. |

## Risks

- **Upstream merges.** Each new engine error, logger, setting or log line could show the name again. The image tests in points 1 to 5 catch it at the next merge. An unknown error gets the general sentence; it never passes through.
- **The record names change the contract.** DataMesh has not joined, so this is the cheapest moment. `record_version` marks it.
- **The output-stream wrapper** edits log text. It is the last line of defence, not the first, and its count is tested to be zero.
- **The pipeline change** is untested here (task 2).

## Not in this piece of work

- Renaming the Python package (the owner decided against it).
- Upstream's own documentation, code folders and history.
- The engine's health routes.

## Fable review of the plan at `xhigh` (15 December 2026) and what was changed

| # | Finding | Change |
|---|---|---|
| 1 | The licence notice is not in the image today: the image's file list admits only `gateway/` and `litellm/`. | Task 1, on its own and first, with a byte-for-byte test. |
| 2 | The record renames named one field of three, and "model server" put the blame on the wrong layer. | All three fields and both events, renamed to "engine"; `record_version: 2`; values searched too. |
| 3 | A log filter alone cannot pass point 3: `print()`, file names, exception names, tracebacks and our own sentences. | Four layers, with the output streams wrapped as the last one; our sentences reworded. |
| 4 | `launch.py` is upstream's and unused; the guard already refuses wrong values; "outside" was not defined; `master_key` may be absent. | Settings set in `main.py`'s first lines; the guard judges a copy taken before; after-start-up check; `master_key` required. |
| 5 | Rewriting error text loses the reason, and passing on the model server's 401/404/429 misleads callers. | A fixed table with our statuses and codes; `error_kind` and `model_server_status` in the record. |
| 6 | Streams carry errors in two shapes. | An allow-list of frames, rejoined across messages; nothing searched inside answers. |
| 7 | Missed: the operator's settings file, the engineering README, the contract page, bodies and paths to the model server, `docker history`, the stack's files. | Each added to "removed" or "kept", with the reason. |
| 8 | "All visible" was not honest about the repository, the pipeline's image and the health routes. | The one-sentence result; each listed under "Kept"; the pipeline is task 2. |
| 9 | A search proves only that the word is absent from what was collected. | A positive check before each search; "berri" searched too; loggers listed after import. |
| 10 | Merges of `README.md`; wording; no numbered tasks. | `.gitattributes` merge rule; tasks numbered. |

## Decided while building (15 December 2026, taken under the owner's standing rule)

1. **The record field for the engine's status is `engine_status`, not `model_server_status`.** The engine answers with its own status even when the model server never answered (a connection failure is the engine's 500), so "model server status" would claim more than it knows. The record's `status` is what the caller got; `outcome` still follows the engine's status, so a timed-out call is still `timed_out`, and limits are unchanged.
2. **The error rows** are `context_too_long` (400, `context_length_exceeded`), `call_not_accepted` (400, for a model server that refuses a call's fields or values, such as a bad JSON schema), `model_server_refused` (502), `model_server_timeout` (504), `model_server_unavailable` (502) and `model_server_error` (502). A 400 from the model server stays 400: the call's own fields were at fault, and the gateway's earlier GPU test expects it.
3. **Only model calls are judged by the table and the frame allow-list.** The health probes' answers ("I'm alive!", `{"status": "healthy", ...}`) name nothing and pass as before.
4. **The `User-Agent` is `comptech-ai-gateway/1`.** Chat and embedding calls carry it. Completions go through the OpenAI client inside the engine, which sends `AsyncOpenAI/Python <version>`: it names no engine, so it was left; changing it would mean changing the engine.
5. **The last line of defence marks what it replaces as `[engine]`** in place of keeping a separate count: an operator sees a clean word, and the tests search every gateway's log for `[engine]`. `replacements()` counts too, for unit tests.
6. **Every image test's gateway is checked.** `Stack.close()` and `ComposeStack.close()` read the gateway's whole log before removing it and fail the test if the engine's name or `[engine]` shows. So point 3 is tested by every image test, not by one.
7. **Refusals that name a setting an operator gave** (`LITELLM_...`, in capitals) are the one exception. They print before the output streams are wrapped, so the name is shown as given. The same holds for a refusal that names a file the operator must remove (such as a `.env` file inside the engine's folder).
8. **The engine's own start-up line** ("LiteLLM: Proxy initialized with Config, Set models: ...", printed in colour) is reworded to "engine: settings loaded; models: ...", keeping its colour.
9. **`datamesh-integration.md`:** its line about the master key no longer names LiteLLM. Its two engineering checks (whether LiteLLM's built-in sign-in is gated; the licence of LiteLLM's masking) keep the name: they are about LiteLLM's code.
10. **The cluster pipeline** (task 2) checks the image's layers after the push under the full commit tag, and stops before the short and `latest` tags. A failed check leaves that image under its commit tag only.

## Results (15 December 2026)

- **Commits:** `f0ee5e18d1` (task 1, the licence notice in the image), `cdbb5d8254` (task 2, the cluster pipeline), `59136a284a` (tasks 3 to 7).
- **Tests:** the whole suite against the image built from `59136a284a` (tagged `comptech-gw:59136a284a`), GPU tests included: 1,212 passed, 1 skipped (the test that needs `uv`, skipped as before), in 19 minutes. No test container or network was left.
- **Every "done when" point has its test,** with a positive check before each search:
  1. Answers: every route, good and bad calls, and nine ways for the model server to fail (`test_no_engine_name_image.py`). Each failure gives a row of the table, and nothing holds the name or the model server's address.
  2. The model server: the stub keeps every call's path, headers and body. Chat and embeddings carry `comptech-ai-gateway/1`; completions carry the OpenAI client's own agent (decision 4 above). Nothing holds the name.
  3. Logs: every image test's gateway log is searched at clean-up (decision 6), and a refused start names only the operator's setting.
  4. Records: no field, event or value holds the name; start notes say `record_version: 2`.
  5. `docker inspect` and `docker history` of the image hold neither name. An engine setting given from outside stops the gateway, even with the right value.
  6. The pages: a repository test.
  7. The licence notice: an image test compares `/app/LICENSE` and `/app/NOTICE` byte for byte.
  8. Errors keep their meaning: unit tests of every row; image tests of the records' `error_kind` and `engine_status`.
- **Not done here:** the cluster pipeline has not run on the cluster (task 2); the owner runs it once. The CD and DevSecOps pipelines wait for the owner's decision (task 2).
- **"The gateway never ships enterprise code" was not true of the repository as a whole,** and was written so in four places before Fable's review of the build. Corrected: the claim is now about the gateway's own image, and the other two pipelines are named where it is made (`README.md`, `BRANDING.md`, `deploy/README.md`, `deploy/pipelines/README.md`).

## Fable review of the build at `xhigh` (15 December 2026) and what was changed

The review found no weakening of sign-in, limits, model rules, write-ahead records, offline settings or the connection check, and no leak through the error table or the frame allow-list in the cases it tried.

| # | Finding | Change |
|---|---|---|
| 1 | Two other cluster pipelines (`deploy/cd/`, `deploy/devsecops/`) still build and ship LiteLLM's full image with `enterprise/`, and the CD one writes `latest` in the same Quay repository; four documents said the gateway never ships it. | Not changed: they serve a live deployment, so it is the owner's decision (asked). The four claims corrected. The build-only pipeline's tags now all begin `gateway-` (`gateway-<commit>`, `gateway-<sha10>`, `gateway-latest`), so `latest` no longer switches between two products. |
| 2 | The pipeline's layer check failed open (an unreadable layer listed as empty) and had no positive check; the copy check missed `ADD` and lower case. | `check_layers.py`: layers from `manifest.json`, an unreadable or zstd layer stops the run, the gateway's own files must be found. The copy check refuses `ADD`, any letter case, and lines continued onto the next. Tried on the real image and on four bad ones; unit tests. |
| 3a | No positive check on completion, streamed completion and embedding answers; the engine's `text_completion.chunk` would have been cut. | Each answer's content is checked; streamed answers must carry their whole text and end with `[DONE]`; `text_completion.chunk` passes. |
| 3b | The too-long row was tested only on a hand-written string. | The stub gives vLLM's own too-long answer, word for word as vLLM 0.35.0 gave it here; the image test and the GPU test require `context_length_exceeded` for a prompt too long for the model. The GPU run showed that asking for more answer tokens than the model allows (`max_tokens=40000`) is worded by vLLM as a wrong field value ("cannot be greater than max_model_len"), so it rightly gets the general 400 row (`invalid_request`); the earlier GPU test, which checked only the status, had hidden that. Both cases are now tested. |
| 3c | Records were matched by row on a shared stack; `engine_status` only had to be a number. | Each call's own record is found by its call number; exact `status`, `engine_status` and `error_kind`. |
| 3d | No unit test of the filter's wiring to the limiter and the ledger. | Unit tests: the limiter and the ledger get the engine's status, the caller's status and the row. |
| 3e | Clean-up passed on an empty log; the `LITELLM_` exception applied to every line. | An empty gateway log fails clean-up; the exceptions are only the two stated ones. |
| 4 | The last line of defence rewrote the gateway's own security lines (`license.litellm.ai` became `license.[engine].ai`) and late refusals. | Refusals print on the real error stream, unchanged; lines with the gateway's own prefixes pass unchanged. Tests. |
| 5 | No cap on a rejoined frame, and the work grew with the square of its size (9 MB took 13 s). | A frame or a run past 1 MB ends the stream with our error frame; each byte is searched once; the buffer grows in place. Now 9 MB of frames takes 0.4 s; a test counts the bytes searched. |
| 6 | The error row could be chosen by caller text echoed anywhere in the body. | The row is read only from the start of the error's own message (`error.message`, or the frame's text). Test with echoed text. |
| 7 | `guard.enforce()` silently skipped the outside check if `apply()` had not run. | That is now a refusal; a repository test pins `apply()` before the first engine import. |
| 8 | An unknown callback was named by its class only. | Its full module path (the refusal prints unchanged). |
| 9 | A start-up crash lost its traceback; thread errors and ignored errors were not covered; the engine's module loggers did not hide details. | The traceback is kept with the engine's name reworded as "engine"; threads and ignored errors print their type only (they can happen during calls); every engine logger gets `HideDetails`. |
| 10 | `README.md merge=ours` matched every `README.md`. | `/README.md merge=ours`; checked with `git check-attr` in a test. |
| 11 | `NOTICE` spoke of `enterprise/` content the image does not hold. | One sentence added: the gateway's image holds none of it. |
| 12 | Documents: the record list, the settings list, the stop time. | README lists `error_kind`, `engine_status` and what `status` means; `CONFIG_FILE_PATH` added to the operator's settings; the stop grace period is 60 seconds everywhere (the Dockerfile and the stack file said 40). |

**Decided while fixing (taken under the owner's standing rule):**

1. **The CD and DevSecOps pipelines are left as they are** until the owner decides: changing them changes the live `llm-gateway` deployment. Only the documents' claims were corrected, and the build-only pipeline's tags were moved to `gateway-...`.
2. **The stop grace period is 60 seconds,** the larger of the two values found: 20 seconds for calls, 10 for writing what waits, and room to spare.
3. **Errors in other threads, and errors Python ignores, print their type only,** never their text or traceback: unlike a start-up crash, they can happen while a call is served, so their text could hold a prompt.
4. **A frame longer than 1 MB ends the stream** with the general row (`model_server_error`): a chunk is a few hundred bytes, so only a broken engine or model server would send one.
