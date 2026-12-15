# Plan: step 6, a model server behind the gateway

Written on 14 December 2026, after step 5 was finished (`57836c16f3`). Revised on 15 December 2026 after a Fable review at `xhigh` (table at the end). Status: **built, run on the GPU, reviewed by Fable at `xhigh` three times, and done** (results and the review tables at the end). One thing waits for the owner: a one-line confirmation of the model and the lock file (see "The owner's word").

The contract is `datamesh-integration.md`, section "7. A model server behind it", and DataMesh's milestone 20 point 3: "The model server cannot be reached around the gateway."

Words used here:

- **Model server:** a program that loads a model onto the GPU and answers calls in OpenAI's format. Here it is **vLLM**, an open-source model server under the Apache 2.0 licence.
- **Weights:** the files that hold a model. They are downloaded once and never change.
- **Parameters:** the numbers a model has learnt. More parameters usually means a more capable model, and more memory.
- **FP8:** a compact way of storing those numbers, about half the size of the usual way, with a small loss of quality.
- **CUDA:** NVIDIA's software that lets programs use the GPU.
- **Revision:** the exact version of a model's files on Hugging Face, the public site that hosts them, written as a 40-character code. Naming the revision means the same files every time.
- **Fingerprint (SHA-256):** a short code computed from a file. Any change to the file changes the code.
- **Internal network:** a Docker network with no route out of the server. Only the containers that join it can reach each other, and, unless it is also **isolated**, the server itself.
- **Stub:** the small stand-in model server the tests already use. It answers like a model server, without a GPU.
- **NVIDIA's container toolkit:** NVIDIA's package that lets a container use the GPU.
- **CDI (Container Device Interface):** a small file that tells Docker how to hand a device such as a GPU to a container.
- **Thinking:** some models first write out their reasoning, then the answer. That reasoning counts against the answer's length.

## The owner's two decisions

CLAUDE.md says each download of weights is the owner's word, and that the owner is asked before anything changes the host. Neither can be taken on the owner's behalf.

### Decision 1: which model

All five have weights under Apache 2.0 or MIT, need no sign-up to download, and fit the 20 GB GPU with room for the working memory that calls need. Sizes are the download, read from Hugging Face on 14 and 15 December 2026. "Bangla" is what the maker claims; nobody here has measured it yet.

| | Model (source on Hugging Face) | Licence | Download | Parameters | Bangla | Notes |
|---|---|---|---|---|---|---|
| **A (recommended)** | `Qwen/Qwen3.5-4B`, by Alibaba's Qwen team, February 2026 | Apache 2.0, licence file in the download | 9.3 GB | 4.7 billion | Claimed: "201 languages and dialects", no list | The newest. It can also read images; that would be switched off. It thinks by default; that would be switched off too (decision 4 below). |
| B | `Qwen/Qwen3-4B`, by the same team, 2025 | Apache 2.0, licence file in the download | 8.1 GB | 4.0 billion | Claimed: 119 languages, Bengali listed | Text only. A year older. Also thinks by default. |
| C | `Qwen/Qwen3-8B-FP8`, by the same team, 2025 | Apache 2.0, licence file in the download | 9.4 GB | 8.2 billion, FP8 | Claimed: 119 languages, Bengali listed | Text only, twice the parameters of B. Reads 32,000 tokens. |
| D | `ibm-granite/granite-4.2-8b-fp8`, by IBM, August 2026 | Apache 2.0, stated on the model's page only; no licence file in the download | 9.6 GB | 8.8 billion, FP8 | No: 12 languages, not Bangla | Made for businesses. |
| E | `microsoft/Phi-4-mini-instruct`, by Microsoft, 2025 | MIT, licence file in the download | 7.7 GB | 3.8 billion | No: 23 languages, not Bangla | The smallest. Trained on data up to June 2024. Its settings point to program code in other repositories, which the download program refuses; it would need those settings removed by hand. |

**Recommended: A.** It is the newest, it is claimed to read and write Bangla as well as English (the Comptech Document Reader and the banks need both), and its licence file comes with the download. **B** is the choice if the owner prefers a text-only model.

Looked at and not offered:

- Meta's Llama and Google's Gemma 3 models. Their licences are not open-source licences (rule 4).
- Google's `gemma-4-E4B-it`. It is Apache 2.0, but at 16.0 GB it leaves too little of the GPU for calls.
- Mistral's `Ministral-3-8B-Instruct-2512`. It is Apache 2.0, but Bangla is not among its languages.

The download is named in a lock file in this repository: the source, the revision, every file with its size and fingerprint, the model's type, and the licence. The lock file's own fingerprint is written into this plan next to the owner's word.

### Decision 2: giving the model server the GPU

This server has NVIDIA's driver (580), but not the container toolkit. Docker (29.3) already looks for CDI files in `/etc/cdi` and `/var/run/cdi`. Neither folder exists yet.

- **A (recommended): install NVIDIA's container toolkit, version 1.20.2, from NVIDIA's package source that this server already has.** A trial run of the install adds four packages and upgrades none: `libnvidia-container1`, `libnvidia-container-tools`, `nvidia-container-toolkit-base` and `nvidia-container-toolkit`. Then make sure a CDI file exists: recent versions of the toolkit write `/var/run/cdi/nvidia.yaml` themselves and remake it after a driver update. If it does not, write it once with `nvidia-ctk cdi generate`. Docker's own settings (`/etc/docker/daemon.json`) are not changed.
  - **A checked step:** before and after, the start time of every container on the server is recorded. After it, `docker info` must list the GPU (`nvidia.com/gpu`) without Docker being restarted. If it does not, stop and ask the owner. A Docker restart would stop all of DataMesh's containers, because Docker's "live restore" is off.
  - A container then asks for the GPU with `--device nvidia.com/gpu=all`. This is NVIDIA's supported way.
- **B: change nothing on the host.** Hand the model server the GPU's device files (`/dev/nvidia*`) and the driver's library files, read-only, by hand. This works, but it breaks silently when the driver is updated, and it is not a supported setup.

**Recommended: A.** Who runs the install: the owner, or this session with the owner's "yes" (it needs `sudo`).

### The owner's word (15 December 2026)

The owner answered: "qweb and yes to everything", and later: "keep on building … if there is a question, take your recommended answer". Read as:

- **Decision 1: A, `Qwen/Qwen3.5-4B`.** "qweb" is taken to be "Qwen". Three options in the table are Qwen models (A, B and C), so it was read as A, the recommended one. The lock file and its fingerprint below did not exist when the owner answered; they were made afterwards from that answer. **The owner is asked to confirm both in one line** ("A and the lock file 567dfbc6… are right"). The download is:
  - source: `https://huggingface.co/Qwen/Qwen3.5-4B`, revision `851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a`;
  - size: 12 files, 9,342,828,238 bytes;
  - licence: Apache 2.0, in the download's `LICENSE` file. Its one line outside the standard text is "Copyright 2026 Alibaba Cloud";
  - the lock file `model-server/weights.lock`, SHA-256 `567dfbc626c11ee27bb3849fdb7541725a06ab023e6335739c69e9f13e37bfec`.
- **The chat template was read** (15 December 2026) before the download. `chat_template.jinja` and the copy in `tokenizer_config.json` are the same text. It only formats the messages: it runs no code and fetches nothing. With `enable_thinking: false` it writes an empty thinking block, so the model answers straight away.
- **Decision 2: A**, NVIDIA's container toolkit, installed by this session with `sudo` and the checked step.
- **Found while writing the lock file:** `make_lock.py` took every large file on the record's word, so it could not read Qwen's 12.8 MB `tokenizer.json` to check what it says. Now only the weights (`.safetensors`) are taken on the record's word; every other file is downloaded, checked against its fingerprint and read. Three tests were added.

### The toolkit install (15 December 2026, 08:09 server time)

- **What was installed:** NVIDIA's package source now offers **1.20.3**, a patch release after the 1.20.2 named above, so 1.20.3 was installed. Four packages were added and nothing was upgraded: `libnvidia-container1`, `libnvidia-container-tools`, `nvidia-container-toolkit-base` and `nvidia-container-toolkit`.
- **The install scripts were read first.** They write the toolkit's own settings file (`/etc/nvidia-container-runtime/config.toml`), and reload the rules of udev (the part of Linux that makes device files such as `/dev/nvidia0`) and of systemd (the part that starts the server's services). Then they start NVIDIA's service that writes the CDI file. They do not touch Docker's settings and do not restart Docker.
- **The CDI file** is `/var/run/cdi/nvidia.yaml`, written by that service (`nvidia-cdi-refresh.service`). Nothing was written to `/etc/cdi`. `/var/run` is emptied at each boot, and the service writes the file again at each boot.
- **The checked step passed.**
  - `docker info` lists `nvidia.com/gpu=all`.
  - Docker's and containerd's process numbers and start times are unchanged, so neither restarted.
  - The running containers kept their start times, except a container that was already restarting under its own restart policy before the install.
- **Two things to know:**
  - The package adds a boot-time rule: Docker and containerd start after the CDI service, which waits at most 90 seconds for the GPU. It changes nothing while the server runs.
  - The part that remakes the CDI file after a driver update (`nvidia-cdi-refresh.path`) could not start ("Too many open files": the server's limit on file watchers is used up), and shows in `systemctl --failed`. So after a driver update the CDI file must be remade by hand, or by a reboot; the README says how ("After a driver update"). This server installs updates by itself, so this matters. The limit was not raised: that is a change to the host beyond the owner's "yes".

## Decisions taken on the owner's behalf (the standing rule, recorded here)

1. **vLLM 0.35.0**, the latest release (9 December 2026), pinned by its exact image fingerprint, `vllm/vllm-openai@sha256:2bc6605febd23ee04e059289f098f85346c403fb43c674df16279ed1aeb7d9ff` (the x86_64 image, 10 GB). It needs CUDA 13.2, which driver 580 supports. vLLM is Apache 2.0. The image also holds NVIDIA's CUDA libraries, under NVIDIA's own licence; `feature-licences.md` notes this for the lawyer. No LiteLLM feature beyond the existing `hosted_vllm` provider is used.
2. **Shared memory of earlier calls (vLLM's "prefix caching") is off.** With it on, one application could tell from timing whether another application recently sent the same opening text, across platforms. Turning it on later, with a separate store per application (vLLM's `cache_salt`), is a later decision.
3. **Text only.** `--language-model-only` switches image reading off. The gateway's body rules do not pass images today.
4. **Thinking is off at the model server.** Callers cannot switch it themselves: the body rules refuse `chat_template_kwargs`. With thinking on, the gateway's default answer length of 1,024 tokens could be spent on reasoning and the answer would be empty. It is switched off by the server's default chat-template setting (`enable_thinking: false`) if vLLM 0.35.0 offers one, or else by a chat template kept in this repository and read by a person.
5. **Tool calls and embeddings are not served in step 6.** vLLM refuses a call that asks for tools with a 400 answer; the gateway records it as a failed call.
6. **Calls are limited to 32,768 tokens** (prompt and answer together), so that a few long calls cannot use all the GPU memory.
7. **Both networks are internal; the gateway publishes no port** (see "The networks"). The gateway gains no route out of the server, as step 1 requires.
8. **Fixed addresses.** The model server has a fixed address on its network, and the gateway calls it by that address, not by a name. Each network's range is named in the stack file, outside the tests' 10.247.0.0/16, and is checked to be free when the stack is made (Docker's own pool of ranges is used up on this server).
9. **The stack's files live in `model-server/`** at the top of the repository, not under `gateway/`, so they are not copied into the gateway image.
10. **Limits on the shared server:** the model server gets at most 32 GB of memory and 8 processor cores, and both containers keep at most 3 log files of 10 MB.

## The approach

**The networks.**

- `comptech-gw-models`: internal and **isolated** (`com.docker.network.bridge.gateway_mode_ipv4=isolated`), with IPv6 off and a named range. Members: the gateway and the model server, nothing else. "Isolated" means the server itself has no address on it either, so programs on the server cannot reach the model server, and the model server cannot reach programs on the server.
- `comptech-gw-front`: internal, IPv6 off, a named range. The gateway has a fixed address on it. Callers on this server reach the gateway at that address and port. No port is published, because a published port needs a network with a route out. When joined to DataMesh, DataMesh's applications network takes this place.
- The gateway's own routing of traffic between networks is off (`net.ipv4.ip_forward=0` inside it), checked at start.
- The front network is not isolated, because callers on the server must reach the gateway. So the server has an address on it, and the gateway could reach the server's other services there. The gateway's own check on outgoing connections (`egress.py`, step 1) today allows any private address. In this step it is narrowed to the addresses in the rules file: the model servers and the record keepers. Every other address is refused, the server's own included.

So a caller, a DataMesh container or any program on the server can reach the model server only through the gateway. Neither the gateway nor the model server can reach the internet or the server's other services.

**The weights.** Two small programs in `model-server/`, using Python's standard library only:

- **`make_lock.py`** writes the lock file (`model-server/weights.lock`) once, from Hugging Face's record at a named revision. Hugging Face gives a SHA-256 fingerprint only for large files. For small files (the settings, the tokenizer, the chat template, the licence) it gives git's own SHA-1 code. So `make_lock.py` downloads each small file, checks it against git's code, and then writes its SHA-256 into the lock.
- **`fetch_weights.py`** downloads the lock file's files and nothing else. It:
  - runs in a throwaway container (`comptech-gw-fetch`, Python image pinned by fingerprint, user not root) on its own short-lived network (`comptech-gw-fetch-net`), removed afterwards. It uses no Hugging Face token and no proxy;
  - asks for each file at the lock's revision, and stops unless Hugging Face's answer names that revision (its `X-Repo-Commit` header);
  - follows a redirect only to a host on a written list (Hugging Face's own file hosts);
  - checks each file's size and SHA-256, and stops at the first difference;
  - writes into a new, empty folder and follows no links. It moves the folder into the volume `comptech-gw-weights` only when every file has passed, so no partial download is ever in place.

**What the lock file may list** is an allow-list: exact names (`config.json`, `generation_config.json`, `tokenizer.json`, `tokenizer_config.json`, `vocab.json`, `merges.txt`, `chat_template.jinja`, `preprocessor_config.json`, `LICENSE`, the weights index) plus `*.safetensors`. Everything else is refused, including:

- program files (`.py`) and the older weight formats (`.bin`, `.pt`, `.ckpt`), which can run code when loaded;
- names with `/`, `..`, or anything outside letters, digits, `.`, `-` and `_`;
- a `config.json` that names code or other repositories (`auto_map`), or whose model type differs from the lock's.

The licence file must match, word for word apart from spacing, a standard Apache 2.0 or MIT text kept in this repository. The model page's licence tag must agree. A model with no licence file is accepted only if the lock names the page's licence and the owner's "yes" says so. A person reads the chat template once before the owner's "yes".

**Before every start** of the model server, a check-only run (`fetch_weights.py --check`, no network) compares the volume with the lock: every file, its size and fingerprint, and no extra files.

**The model server container** (`comptech-gw-model`):

- vLLM 0.35.0 by image fingerprint. It serves the weights under the name `local-model`, the name in the gateway's `config.yaml`. `--trust-remote-code` is never set.
- It asks for the GPU through CDI and uses at most 85% of its memory. The server's screen uses about 1.2 GB.
- **A key on every route.** vLLM's own key setting (`VLLM_API_KEY`) guards only some of its routes: in 0.35.0, `POST /invocations` runs the model without a key, and `/tokenize`, `/detokenize` and `/metrics` are open too. So a small guard kept in this repository (`model-server/key_guard.py`, loaded with vLLM's `--middleware` setting) requires the key on every route except `/health`. vLLM's documentation pages are off (`--disable-fastapi-docs`). The key comes from the `.env` file (`COMPTECH_GW_MODEL_API_KEY` in the gateway, `VLLM_API_KEY` in vLLM). The stack refuses to start with a missing key or one shorter than 32 characters; the README's example `none` is replaced.
- Hardened: a user that is not root, a read-only file system, no extra Linux powers, no gaining of new powers. It has two scratch folders in memory: `/tmp`, where nothing written can run (Docker's default, as for the gateway), and `/jit`, the one place that may hold code that runs (decision 15 below). Its own shared memory is set by size (`--shm-size`), never shared with the host (`--ipc=host` is never used, though vLLM's own guide uses it).
- Offline settings: `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, `VLLM_NO_USAGE_STATS=1`, `DO_NOT_TRACK=1`.
- Prompts are not written to its log: vLLM's request log stays off, and `VLLM_DEBUG_LOG_API_SERVER_RESPONSE` is not set. This matches step 4's rule that prompt text is not kept by default.

**The gateway.** One change to its code: the narrower check on outgoing connections, above. It is part of what decides what data leaves the gateway, so it is in the Fable review of the build. Its `COMPTECH_GW_MODEL_API_BASE` is `http://<the model server's fixed address>:8000/v1`, and the rules file names the same `host`. A bank's own GPUs later are a change of address and rules file, which step 5 already checks.

**The stack file.** `model-server/compose.yaml` starts the two containers and two networks, each name beginning `comptech-gw-`, and names the weights volume as external, so the stack never downloads. DataMesh's milestone 20 uses the same settings under its own `datamesh-` names.

## "Done when" points

1. **The model server is reachable only through the gateway:** by address, not name, a container on the front network, a container on no shared network, and a program on the server itself cannot connect to it; the models network's members are exactly the gateway and the model server; the model server is on one network, not the host's, publishes no port and does not share the host's memory; an impostor named like the model server on the front network receives nothing.
2. **Neither container has a route out:** from inside the model server and from a fresh process inside the gateway, connections to an outside address and to an IPv6 address fail, and a name lookup fails; from the model server, the server's own addresses cannot be reached; the gateway's own code refuses every address not in the rules file, the server's own included; their offline settings are set; routing between networks is off in the gateway.
3. **The weights are the named ones:** the programs fetch only the lock file's files at its revision, stop on any difference, refuse anything off the allow-list, and refuse licences other than Apache 2.0 and MIT; the volume is checked before every start; the model server reads it read-only.
4. **A call through the gateway is answered by the model on the GPU:** a call in English and one in Bangla, streamed and not, each get an answer (the Bangla answer contains Bangla letters); the call record says `model_kind: own` and `litellm_model_matches: true`, with real token counts on streamed calls too; a bad call from one application gets 400 while another application is still answered.
5. **The model server keeps no prompt text:** a marker sent in good and failed calls does not appear in its log.
6. **The model server is hardened and pinned:** image by fingerprint; not root; read-only file system; no extra powers; prefix caching off (shown by behaviour); text only; thinking off; no `--trust-remote-code`; the key is required on every route except `/health`, and appears in no log.
7. **Nothing else on the server changes:** no `datamesh-` container restarts, around the toolkit install and around every test run; Docker is not restarted; only `comptech-gw-` names are used; no port is published.
8. **Written down and reviewed:** README, BRANDING.md, `feature-licences.md`, this plan's results, a Fable review at `xhigh` of the build.

## Tests

Tests wait for a condition (an answer, a log line, a container's state), never for a fixed time. GPU tests are skipped, with a plain reason, when the GPU or the weights are missing. They run on this server.

| Point | Test |
|---|---|
| 1 | Image (no GPU): the stack with the stub in place of vLLM. A probe on the front network reaches the gateway but cannot connect to the stub's address. A probe on its own network, and a program on the server, cannot connect either. `docker inspect` of the running containers: two members, one network for the model server, not the host's network, no published port, no `--ipc=host`. An impostor container named `vllm` on the front network: a call through the gateway reaches the real stub, and the impostor's log shows nothing. GPU: the same with vLLM. |
| 2 | Image: from inside the model server, and from a process started inside the gateway with `docker exec`: connections to 1.1.1.1:443, to the server's own addresses on the Docker bridges, and to an IPv6 address fail, and a name lookup fails. `ip_forward` is 0 in the gateway. Image: the gateway, asked to call a model whose address is the server's own front-network address, refuses before connecting (its log names the refusal), and a listener there sees nothing. Unit (`egress.py`): the model and keeper addresses are allowed; another private address, the server's own, and a name are refused. Unit (repository): the stack file's offline settings. |
| 3 | Unit: both programs against a local fake of Hugging Face. Each of these stops with a plain sentence and leaves nothing in place: a wrong size; a wrong fingerprint; a wrong git code for a small file; a missing or wrong `X-Repo-Commit`; a redirect to a host off the list; an extra file; a `.py` or `.bin` file; a name with `../`; `auto_map` in the settings; a different model type; Apache text with an added clause; a GPL licence; a revision that is not 40 characters. The check-only run fails on a changed and on an extra file in the volume. Unit (repository): the lock file's form, and the committed lock file's fingerprint, source and revision equal the owner's word in this plan. |
| 4 | GPU: the four calls each get a non-empty answer, the Bangla one with Bangla letters; each call's record in the keeper, with token counts; a bad `json_schema` from one application gets 400 while another application's call is answered. GPU, the stack file itself: `compose.yaml` started with `docker compose` (only names, ranges and the rules file changed), its health check reaches "healthy", and a call through the gateway is answered. |
| 5 | GPU: a random marker in a good call, a call that is too long for vLLM itself (40,000 answer tokens, under the gateway's own limit; 400), a call with a bad schema (400) and a stream cut short. The test waits until the model server's log shows exactly those calls, then reads it: the marker is not there. |
| 6 | Unit (repository): the stack file's image fingerprint, user, read-only, dropped powers, flags, `VLLM_DEBUG_LOG_API_SERVER_RESPONSE` absent. Image: `docker inspect` confirms each of these on the running container. GPU: every route on vLLM 0.35.0's list, and two made-up paths, answer 401 without the key and with a wrong one, and `/health` alone answers without; the same prompt sent twice leaves vLLM's count of cache hits at zero; the key is not in either log; no answer holds `<think>` or `</think>`, and "Say OK." takes at most 10 tokens; a picture sent straight to vLLM is refused; the entry point's "passed their checks" line is in vLLM's log and the weights are mounted read-only; the model server's mounts and device files are exactly the expected ones. Unit: `key_guard.py` on its own. |
| 7 | Every image and GPU run records the start time of every `datamesh-` container, and Docker's own start time, before and after; they must not change. Leftover `comptech-gw-test-` containers or networks fail the run. |

## Tasks

1. **Before the owner's answers:** unit tests first; the narrower `egress.py`; `make_lock.py`, `fetch_weights.py`, `key_guard.py` and the fake Hugging Face; the stack file; the standard licence texts; the image tests with the stub on the two networks; README, BRANDING.md, `feature-licences.md`. Commit and push.
2. **After decision 1:** write the lock file with `make_lock.py`; a person reads the chat template; commit the lock file with the owner's word and its fingerprint; download into `comptech-gw-weights`.
3. **After decision 2:** the toolkit and CDI file (by the owner, or by this session with the owner's "yes"), with the checked step; pull vLLM by fingerprint; check that it offers the thinking-off setting; start the stack.
4. The GPU tests; record the GPU memory used and the time to the first answer.
5. Fable review at `xhigh` of the build; fix; commit and push; this plan's results.

## Built so far (task 1, 15 December 2026)

Task 1 is built (`db294eb524`), reviewed by Fable at `xhigh`, and its findings fixed (table at the end): everything that needs neither of the owner's decisions. Nothing was downloaded, no image was pulled, the host was not changed and the GPU was not used.

- **The gateway's connection check is narrowed** (`egress.py`, wired in `main.py`): after the rules are read, only the hosts and ports that `config.yaml` and the rules file name (models, key sets, record keepers) and loopback. A host given as a name is looked up once, at start, and its addresses are fixed; a later answer with any other address is refused and logged. `restrict_to` can be called once only. Then `main.py` proves the check is in force (an unlisted private address must be refused; the test uses a UDP socket, whose connect sends nothing) and logs the narrowed list. A gateway on more than one network also refuses to start unless traffic forwarding is off in its container.
- **`model-server/`**: `make_lock.py`, `fetch_weights.py`, `launch_model.py` (the model server's entry point), `key_guard.py`, `compose.yaml`, `licences/` (the Apache Software Foundation's own text, and MIT's), `env.example`.
- **Tests:** unit tests for all of it against a local stand-in for Hugging Face (`tests/comptech/support/fake_hub.py`); image tests of the two-network stack with the stub in vLLM's place, and of `compose.yaml` itself started with `docker compose` (`test_model_server_image.py`); GPU tests (`test_model_server_gpu.py`), skipped with the reason until the GPU, the lock file, the weights and the vLLM image are present.

Decided while building, and why:

1. **The download and the weights check run in the gateway's own image** (user 65532, standard-library Python, its certificate list), not a separate Python image. Nothing more is pulled, and the image is already pinned.
2. **The download's network** is a short-lived ordinary network, `comptech-gw-fetch-net`, made and removed by hand around the download (README). It is the only time anything here has a route out.
3. **The licence comparison** ignores spacing and quotation marks. For Apache 2.0, only the appendix's copyright line may differ: a year and a name of at most 60 letters, digits and simple punctuation; the appendix may also be left out. For MIT, the same fixed form for each copyright line, a title line, and a short line that is part of a copyright holder's name (Phi's "Microsoft." above "Copyright (c) Microsoft Corporation.") are allowed above the standard text. A short sentence could still be hidden in a holder's name, so `make_lock.py` prints every line of the licence that is not a line of the standard text, a person reads them, and the lock file fixes the licence's fingerprint.
4. **The key's length is checked by the model server's entry point** (`launch_model.py`), before vLLM starts: a key shorter than 32 characters stops the container. The key guard checks it too, but vLLM's web server builds the guard only at the first request, so on its own a short key would leave vLLM running and answering 500. The gateway itself still accepts any key, so earlier set-ups keep working.
5. **The thinking-off setting** is vLLM's `--default-chat-template-kwargs`, found in vLLM 0.35.0's source. Whether the chosen model's chat template reads `enable_thinking` is checked by the GPU tests (no `<think>` in an answer).
6. **The GPU tests' route list** is written out from vLLM 0.35.0's source, because the documentation pages that list routes are switched off. It includes `/openapi.json` and `/docs`, which must answer 401 too.
7. **The restart check** counts a `datamesh-` container that was started again during the run, by container ID. The one exception is a container already restarting under its own restart policy when the run began (Docker was restarting it, or it had restarted in the last 15 minutes). Any other restart is reported, even one by Docker's restart policy, since the run's load could have caused it.
8. **Confirmed on the GPU** (15 December 2026): Docker Compose passes `devices: ["nvidia.com/gpu=all"]` as a CDI device; vLLM runs as user 65532 with a read-only file system; `python3` in vLLM's image runs the entry point.
9. **The weights check is the model server's entry point** (`launch_model.py`), not a separate service. Docker restarts a container after a crash or a reboot without the stack file's start order, so a separate check would be skipped then. The entry point checks the key and the weights at every start, then replaces itself with `vllm serve`. It reads every file, so each start takes longer (about a minute for 9 GB).
10. **The gateway listens on its front address only** (`--host 10.248.0.10` in the stack file), so the model server finds nothing to call on the gateway. The gateway is also read-only, with a scratch folder in memory, 4 GB of memory, 4 processor cores and 512 processes at most. Both services have a limit on processes.
11. **The forwarding check applies only to a gateway on more than one network.** Kubernetes and OpenShift treat `net.ipv4.ip_forward` as an unsafe setting; with one network there is nothing to pass traffic to.
12. **The allow-list** is the plan's names, plus three plain JSON files that the models in the table need: `video_preprocessor_config.json` (A), `special_tokens_map.json` (D and E) and `added_tokens.json` (E). `tokenizer.model` (a binary file), `chat_template.json`, `processor_config.json` and `LICENSE.txt` were removed: no model in the table uses them, and one chat template file is easier to read. The check also refuses anything in the volume beside the model folder, and opens no file through a link.
13. **The plan's row 2 test** "the gateway, asked to call the server's own front-network address, refuses" is done in two parts. The running gateway cannot be asked to call another address without changing its rules file, and an address written in the rules file is allowed by design. So a new process inside the gateway's container runs the same check with the same list and is refused, and the running gateway's own self-test, read from its log, shows the check is in force there.
14. **The stack file is tested itself**, with `docker compose` and a second file that changes only names, address ranges, the rules file and the model service (the stub in vLLM's place). The second file uses Compose's `!override` and `!reset`, so it needs Docker Compose 2.24 or later (this server has 5.1).
15. **One scratch folder may hold code that runs.** Triton (the compiler vLLM uses for its GPU code) and vLLM's own compile step build code at start and then load it. Docker's scratch folders refuse that by default (`noexec`), and vLLM stopped. Only `/jit` allows it (2 GB, writable by vLLM's user only): Triton's, PyTorch's and vLLM's compile caches point there (`TRITON_CACHE_DIR`, `TORCHINDUCTOR_CACHE_DIR`, `VLLM_CACHE_ROOT`). `/tmp` keeps `noexec`. Why this is enough: the container is not root, cannot gain powers and has no route out, and its image already holds Python and a C compiler, so `noexec` never stopped someone who can already run code. What `/jit` adds is that a fault which can only write a file could plant code there; so it is a separate folder, and nothing else writes to it. Python also takes no code from the writable home folder (`PYTHONNOUSERSITE=1`, and `python3 -I` in the health check).
16. **The GPU tests were made able to fail** (Fable's review of the build): "thinking off" also looks for `</think>` (Qwen puts the opening tag in the prompt) and for a short answer to "Say OK."; the "too long" call is long for vLLM but not for the gateway, so vLLM itself refuses it; counts of records and log lines are exact, so they do not depend on earlier tests.
17. **The stack file runs vLLM on the GPU in a test** (`test_model_server_gpu_compose.py`): compose itself, with its health check, files and GPU hand-over unchanged. It runs after the other GPU tests' vLLM has stopped: the GPU has room for one vLLM at a time.
18. **The committed lock file is tested against the owner's word:** its fingerprint, source and revision must equal those written in this plan.
19. **`make_lock.py` reads at most 64 MB of any file other than the weights**, since it holds each in memory to check it.
20. **The GPU hand-over gives a little more than CUDA needs** (see Risks). A narrower CDI file is a host change, left for the owner to decide; a GPU test lists exactly what the model server gets, so any change is noticed.

## Results (15 December 2026)

Step 6 is done. Every "done when" point is shown by a test that fails when the property is broken:

- **On the GPU:** vLLM 0.35.0 serves `Qwen/Qwen3.5-4B` behind the gateway. It **used 16,373 MiB of the GPU's memory** (its 85% share of the 20 GB card holds the model, about 7.9 GB, and room for about 214,000 tokens of calls in progress). **The first answer came 145 seconds after the stack began**: the entry point's check of the 9.3 GB of weights, then loading and preparing the model.
- **Tests:** the GPU tests (`test_model_server_gpu.py`, `test_model_server_gpu_compose.py`) pass on this server: 18. The full suite with them, against the image built from this commit: 1,125 passed, 1 skipped (the old test that needs `uv`), in 19 minutes; nothing was left behind.
- **Found by running on the GPU, and fixed:**
  - vLLM stopped at start, because Triton could not load the GPU code it had built in a `noexec` scratch folder (decision 15).
  - The tests' probe cut every answer at 4,000 characters, so a streamed answer in Bangla (one chunk a letter, three bytes a letter) looked broken. Answers are now kept whole, up to 1 MB.
  - The prefix-cache test also read a time stamp as a count.

## Risks

- **vLLM is a large program (10 GB image) running next to the bank's data.** It sits on an isolated, internal network and has no route out, so a fault in it cannot send data anywhere. It sees prompts, as any model server must.
- **The key guard is our code inside vLLM's process.** It is small, tested on its own, and only refuses calls; the network remains the first lock.
- **A model can say wrong things.** The model is small. It tests the whole path; it is not a choice for a bank's work. A bank chooses its own model later, through the same rules.
- **GPU memory.** If something else on the server takes more of the GPU, the model server fails to start, with vLLM's own message. It never falls back to a hosted model.
- **The toolkit is a host change.** Option A changes no Docker setting and restarts nothing, which the checked step proves. But it adds four packages that DataMesh's labs also see.
- **Docker's ranges of addresses are used up on this server.** The stack names its own ranges, and stops with a plain sentence if one is taken.
- **The GPU hand-over (CDI, `nvidia.com/gpu=all`) gives the model server two things CUDA does not need:** the socket of NVIDIA's persistence program on the server (`/run/nvidia-persistenced/socket`), and the device files of the card that drives the server's screen (`/dev/dri/card0`, `/dev/dri/renderD128`). The network tests cannot see a mounted socket. A narrower CDI file, written for this stack in `/etc/cdi`, would remove them; that is a change to the host, so it is the owner's decision. Until then, a GPU test lists the model server's mounts and device files and fails on any change.
- **`/jit` can hold code that runs** (decision 15).

## Not in step 6

- Turning prefix caching on with a store per application.
- Reading images; tool calls; embeddings.
- More than one model, or more than one GPU.
- Personal-data masking (the contract's section 6).

## Fable review of the plan at `xhigh` (15 December 2026) and what was changed

The review found the shape right: two networks, a lock file, vLLM pinned by fingerprint, prefix caching off, no hosted fallback, both decisions left to the owner. What it found, and what was changed:

| # | Finding | Change |
|---|---|---|
| 1 | An internal network still gives the server itself an address, so programs on the server could reach the model server, and it could reach them. | The models network is also isolated, IPv6 off, its range named; tested in both directions. |
| 2 | vLLM's key guards only some routes: `/invocations` runs the model without one. | A key guard on every route except `/health`; documentation pages off; a short or missing key stops the stack; a test over vLLM's whole route list. |
| 3 | The name `vllm` could be answered by a container on the front network, which would then receive prompts and the key. | A fixed address for the model server, used by the gateway and the rules file; an impostor test. |
| 4 | A published port needs a network with a route out, so the gateway would gain one. | The front network is internal too; no port is published; callers use the gateway's fixed address; tested from inside the gateway; routing off. The front network cannot be isolated, so the gateway's check on outgoing connections is narrowed to the rules file's addresses. |
| 5 | Hugging Face gives SHA-256 only for large files; large files arrive by redirect. | `make_lock.py` checks git's code for small files, then records SHA-256; the revision header is required; redirects only to listed hosts; no token, no proxy; standard library only. |
| 6 | Refusing `.py` files only is a block-list: older weight formats can run code, and settings can name other repositories. | An allow-list of names; `auto_map` refused; model type in the lock; a new empty folder, no links; a check before every start; licence compared with standard texts. |
| 7 | Thinking was not decided; with it on, answers could be empty. | Thinking off at the server; tools and embeddings stated as not served; a bad call from one application does not stop another's. |
| 8 | Wrong facts in the model table. | Corrected: no claim about memory; Bangla "claimed"; Gemma 4 and Mistral's reasons; `Qwen3-4B` added; Phi's settings noted. |
| 9 | The toolkit install was understated. | The four packages named; the toolkit's own CDI file used; a checked step with start times and a stop if Docker would need a restart. |
| 10 | Some tests would pass with the property broken. | Probes by address; `docker inspect` checks; host and IPv6 addresses; failed calls in the log test; prefix caching shown off by behaviour; Bangla letters; token counts on streams. |
| 11 | Shared-server details. | Named ranges; memory, processor and log limits; files moved to `model-server/`. |
| 12 | Wording. | FP8, CUDA, parameters and stub explained; NVIDIA's CUDA licence noted. |

## Fable review of part 1 (`db294eb524`) at `xhigh` (15 December 2026) and what was changed

The review found no high finding. The shape held: two internal networks, a key guard that refuses by default, downloads checked by fingerprint, and a per-port connection list. What it found, and what was changed:

| # | Finding | Change |
|---|---|---|
| 1 | The weights check ran only on `docker compose up`; Docker's own restarts (after a crash, a reboot) started vLLM unchecked. | The check is the model container's entry point (`launch_model.py`), at every start; the separate service is gone. The GPU tests start vLLM the same way. Unit tests: a failed check or a short key never starts vLLM. |
| 2 | For a host given as a name, the list followed the name server and only grew. | The name is looked up once, at start, and its addresses are fixed; a later different answer is refused and logged. Unit tests with a name server whose answer changes. |
| 3 | No test showed that the running gateway was narrowed. | `main.py` proves it after narrowing (an unlisted private address must be refused, sending nothing) and logs the list; an image test reads both lines from the running gateway. Why the "asked to call the server's own address" test is done in a new process: decision 13 above. |
| 4 | "Cannot reach" tests counted "connection refused", which proves a route exists. | The probe now says how each attempt ended; "cannot reach" accepts only no route, no such address family, a silent drop or a failed lookup. docker0's address and the server's main address are tried too. |
| 5 | Any terms were accepted on an MIT line starting "Copyright"; `MIT.txt` was not pinned. | MIT copyright lines have the same fixed, short form as Apache's; `MIT.txt` is pinned by fingerprint; `make_lock.py` prints every non-standard licence line for a person to read. |
| 6 | A short key did not stop the stack: vLLM would run and answer 500. | The entry point checks the key's length before vLLM starts; a GPU test runs it with a short key and expects a stop. |
| 7 | The log test's wait was already true, and read one output stream. | It counts the lines in both streams just before the last call, then waits for one more. |
| 8 | The restart check excused any `datamesh-` container whose restart count rose. | Only one already restarting when the run began is excused (decision 7 above). |
| 9 | The gateway in the stack file was not read-only and had no memory limit; no process limits; the gateway listened on all addresses; nothing started the stack file itself; Docker 28 not stated. | All added (decision 10); the stack file is started with `docker compose` in an image test (decision 14); the README and stack file say Docker 28 or later. |
| 10 | The forwarding check stopped a gateway on one network, which Kubernetes would refuse to set. | It applies only with more than one network (decision 11); image tests: two networks with forwarding on refuses to start, one network without the setting starts. |
| 11 | The allow-list had seven names the plan did not; `check` ignored the rest of the volume and opened files after the link test. | Trimmed (decision 12); `check` refuses anything beside the model folder and opens files without following links. |
| 12 | A failing DataMesh lab container was described; the `chown` helper had no `comptech-gw-` name; "ASGI", "middleware" and "CDI" were not explained. | The description is gone; the helper is `comptech-gw-chown`; the words are explained where they are used. |

## Fable review of the build at `xhigh` (15 December 2026) and what was changed

The review found no high finding: the security shape held, the lock binds what vLLM loads, the toolkit record was accurate. But some proofs could not fail, and the stack file had not run as written. What it found, and what was changed:

| # | Finding | Change |
|---|---|---|
| 1 | The "thinking off" test looked for `<think>`, which Qwen puts in the prompt, not the answer. | It also looks for `</think>`, and "Say OK." must take at most 10 tokens (decision 16). |
| 2 | The "too long" call was refused by the gateway's own limit, so vLLM never saw a failed call; no status was checked; the log wait could be met early. | 40,000 answer tokens: too long for vLLM, not for the gateway; both failed calls must get 400; the test waits for exactly five more log lines. |
| 3 | The stack file's model service had never run as written: the GPU tests used a `docker run` copy. | A GPU test starts `compose.yaml` itself with vLLM on the GPU, waits for its health check, and makes a call (decision 17). |
| 4 | No test tied the committed lock file to the owner's word. | A repository test: the lock's fingerprint, source and revision equal those in this plan (decision 18). |
| 5 | The GPU hand-over also mounts a socket of a program on the server and the display card's device files. | Written under Risks; a GPU test lists the model server's mounts and device files exactly. A narrower CDI file is the owner's decision (decision 20). |
| 6 | `exec` on all of `/tmp`; a writable home folder Python could take code from. | Only `/jit` allows code that runs; `/tmp` is `noexec` again; `PYTHONNOUSERSITE=1` and `python3 -I` (decision 15). Checked on the GPU. |
| 7 | Documents behind: the status, the `exec` decision, "hardened as the gateway is", no results, "qweb", a count and a description of DataMesh's containers, unexplained words, the driver-update step, `feature-licences.md`, `BRANDING.md`. | All brought up to date; the owner is asked to confirm the model and the lock file in one line; the driver-update step is in the README. |
| 8 | Smaller gaps: routes only as written out; no check of the entry point's line or of read-only weights; a count that depended on test order; "text only" shown by the flag alone. | Two made-up paths and a wrong key must get 401 too; the entry point's line and read-only `/weights` are checked; counts are exact; a picture sent straight to vLLM is refused. |
| 9 | `make_lock.py` read a large non-weights file of any size into memory. | At most 64 MB (decision 19), with a test. |
