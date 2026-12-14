# Plan: step 6, a model server behind the gateway

Written on 14 December 2026, after step 5 was finished (`57836c16f3`). Status: **plan, waiting for the owner's two decisions** (below). The parts that need neither decision can be built first.

The contract is `datamesh-integration.md`, section "7. A model server behind it", and DataMesh's milestone 20 point 3: "The model server cannot be reached around the gateway."

Words used here:

- **Model server:** a program that loads a model onto the GPU and answers calls in OpenAI's format. Here it is **vLLM**, an open-source model server under the Apache 2.0 licence.
- **Weights:** the files that hold a model. They are downloaded once and never change.
- **Revision:** the exact version of a model's files on Hugging Face, the public site that hosts them, written as a 40-character code. Naming the revision means the same files every time.
- **Internal network:** a Docker network with no route out of the server. Only the containers that join it can reach each other.
- **NVIDIA's container toolkit:** NVIDIA's package that lets a container use the GPU.
- **CDI (Container Device Interface):** a small file that tells Docker how to hand a device such as a GPU to a container.

## The owner's two decisions

CLAUDE.md says each download of weights is the owner's word, and that the owner is asked before anything changes the host. Neither can be taken on the owner's behalf.

### Decision 1: which model

All four have weights under Apache 2.0 or MIT, need no sign-up to download, and fit the 20 GB GPU with room for the working memory that calls need. Sizes are the download, read from Hugging Face on 14 December 2026.

| | Model (source on Hugging Face) | Licence | Download | Size of model | Bangla | Notes |
|---|---|---|---|---|---|---|
| **A (recommended)** | `Qwen/Qwen3.5-4B`, by Alibaba's Qwen team, February 2026 | Apache 2.0, licence file in the download | 9.3 GB | 4.7 billion parameters | Yes: 201 languages and dialects | The newest of the four. Reads up to 262,000 tokens (we would cap it lower). It can also read images; the gateway would switch that off and use text only. |
| B | `Qwen/Qwen3-8B-FP8`, by the same team, 2025 | Apache 2.0, licence file in the download | 9.4 GB | 8.2 billion parameters, stored compactly (FP8) | Yes: 119 languages | Bigger and text only, but a year older. Reads 32,000 tokens. |
| C | `ibm-granite/granite-4.2-8b-fp8`, by IBM, August 2026 | Apache 2.0, stated on the model's page; no licence file in the download | 9.6 GB | 8.8 billion parameters, FP8 | No: 12 languages, not Bangla | Made for businesses. |
| D | `microsoft/Phi-4-mini-instruct`, by Microsoft, 2025 | MIT, licence file in the download | 7.7 GB | 3.8 billion parameters | No: 23 languages, not Bangla | The smallest; trained on data up to June 2024. |

**Recommended: A.** It reads and writes Bangla as well as English, which the Comptech Document Reader and the banks need. Its licence file comes with the download, and it leaves the most GPU memory free for calls. B is the safe second choice if the owner prefers a text-only model.

Not offered: Meta's Llama and Google's Gemma models. Their licences are not open-source licences (rule 4). Mistral's `Ministral-3-8B` is Apache 2.0, but its download is 20.9 GB, because it holds two copies of the model.

The download is named in a lock file in this repository: the source, the revision, every file with its size and SHA-256 fingerprint, and the licence. The owner's "yes" is written into this plan, next to the lock file's commit.

### Decision 2: giving the model server the GPU

This server has NVIDIA's driver (580), but not the container toolkit. Docker (29.3) already reads CDI files from `/etc/cdi`.

- **A (recommended): install NVIDIA's container toolkit (version 1.20.2, from the package source this server already has), then write the CDI file once** (`nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml`). Docker's own settings (`/etc/docker/daemon.json`) are not changed, and Docker is **not** restarted, so DataMesh's containers are not touched. A container then asks for the GPU with `--device nvidia.com/gpu=all`. This is NVIDIA's supported way.
- **B: change nothing on the host.** Hand the model server the GPU's device files (`/dev/nvidia*`) and the driver's library files, read-only, by hand. This works, but it breaks silently when the driver is updated, and it is not a supported setup.

**Recommended: A.** Who runs the install: the owner, or this session with the owner's "yes" (it needs `sudo`).

## Decisions taken on the owner's behalf (the standing rule, recorded here)

1. **vLLM 0.35.0**, the latest release (9 December 2026), pinned by its exact image fingerprint, `vllm/vllm-openai@sha256:2bc6605febd23ee04e059289f098f85346c403fb43c674df16279ed1aeb7d9ff` (the x86_64 image, 10 GB). It needs CUDA 13.2, which driver 580 supports. vLLM is Apache 2.0 and is a separate program; no LiteLLM feature beyond the existing `hosted_vllm` provider is used.
2. **Shared memory of earlier calls (vLLM's "prefix caching") is off.** With it on, one application could tell from timing whether another application recently sent the same opening text, across platforms. Turning it on later, with a separate store per application (vLLM's `cache_salt`), is a later decision.
3. **Text only.** Even if the chosen model can read images, `--language-model-only` switches that off. The gateway's body rules do not pass images today.
4. **Calls are limited to 32,768 tokens** (prompt and answer together), so that a few long calls cannot use all the GPU memory.
5. **The gateway port** for the standalone stack is the first free one from 4000 to 4009 on 127.0.0.1, checked at build time.

## The approach

**The networks.** The stack has two networks:

- `comptech-gw-models`: internal. Members: the gateway and the model server, nothing else. The model server joins no other network and publishes no port.
- `comptech-gw-front`: the gateway's door for callers. The gateway's port is published on 127.0.0.1 only. When joined to DataMesh, DataMesh's applications network takes this place.

So a caller, a DataMesh container or anything else on the server can reach the model server only through the gateway. The model server cannot reach the internet either, so it cannot fetch anything or send anything out.

**The weights.** A small download program (`gateway/model-server/fetch_weights.py`) runs once, in a throwaway container (`comptech-gw-fetch`), and only:

- fetches the exact files listed in the lock file (`gateway/model-server/weights.lock`), at the named revision, over HTTPS from `huggingface.co`;
- checks each file's size and SHA-256 fingerprint against the lock file, and stops at the first difference;
- refuses a lock file that lists program files (`.py`), so the model server never runs code that came with the weights (`--trust-remote-code` is never set);
- checks that the licence file says Apache 2.0 or MIT, or for a model whose licence is stated only on its page, records that page's licence and stops unless the lock file names it;
- writes into the volume `comptech-gw-weights`. The model server mounts it read-only.

The lock file is written once, from Hugging Face's own record of the files (the revision and each file's fingerprint), and committed with the owner's "yes". Downloading again later gives the same files or stops.

**The model server container** (`comptech-gw-model`):

- vLLM 0.35.0 by image fingerprint; serves the weights under the name `local-model`, the name in the gateway's `config.yaml`;
- asks for the GPU through CDI and uses at most 85% of its memory (the server's screen uses about 1.2 GB);
- a shared key between the gateway and the model server (`COMPTECH_GW_MODEL_API_KEY` in the gateway, `VLLM_API_KEY` in vLLM), from the `.env` file. The network keeps others out; the key is a second lock;
- hardened as the gateway is: a user that is not root, a read-only file system with small scratch folders in memory, no extra Linux powers, no gaining of new powers;
- offline settings: `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, `VLLM_NO_USAGE_STATS=1`, `DO_NOT_TRACK=1`;
- prompts are not written to its log (vLLM's request log stays off), matching step 4's rule that prompt text is not kept by default.

**The gateway.** No change to its code is expected. Its `COMPTECH_GW_MODEL_API_BASE` points at `http://vllm:8000/v1` (`vllm` is the model server's name on the internal network). The rules file says `local-model: {kind: own, host: "vllm:8000"}`, as the README's example already does. A bank's own GPUs later are a change of address and rules file, which step 5 already checks.

**The stack file.** `gateway/model-server/compose.yaml` starts the two containers and two networks, each name beginning `comptech-gw-`, and names the weights volume as external, so the stack never downloads. DataMesh's milestone 20 uses the same settings under its own `datamesh-` names.

## "Done when" points

1. **The model server is reachable only through the gateway:** a container on the gateway's front network, or on no shared network, cannot connect to the model server; the internal network's members are exactly the gateway and the model server; the model server publishes no port.
2. **The model server has no route out:** from inside it, a connection to an outside address fails; its offline settings are set.
3. **The weights are the named ones:** the download program fetches only the lock file's files at its revision, stops on any size or fingerprint difference, refuses program files and licences other than Apache 2.0 and MIT; the model server reads them read-only.
4. **A call through the gateway is answered by the model on the GPU:** a call in English and one in Bangla, streamed and not, each get an answer; the call record says `model_kind: own` and `litellm_model_matches: true`.
5. **The model server keeps no prompt text:** a marker sent in a prompt does not appear in the model server's log.
6. **The model server is hardened and pinned:** image by fingerprint; not root; read-only file system; no extra powers; prefix caching off; text only; no `--trust-remote-code`; a shared key, and a call without it is refused.
7. **Nothing else on the server changes:** no `datamesh-` container restarts; Docker is not restarted; only `comptech-gw-` names are used; the port is from 4000 to 4009 on 127.0.0.1.
8. **Written down and reviewed:** README, BRANDING.md, `feature-licences.md`, this plan's results, a Fable review at `xhigh` of the build.

## Tests

Tests wait for a condition (an answer, a log line, a container's state), never for a fixed time. GPU tests are skipped, with a plain reason, when the GPU or the weights are missing; they run on this server.

| Point | Test |
|---|---|
| 1 | Image (no GPU): the stack with the existing stub model server in place of vLLM; a probe on the front network reaches the gateway but cannot connect to the stub; `docker network inspect` lists exactly two members; no published port on the model server. GPU: the same with vLLM. |
| 2 | Image: from inside the model server (stub and vLLM), a connection to 1.1.1.1:443 and a name lookup both fail. Unit (repository): the stack file's offline settings. |
| 3 | Unit: the download program against a local fake of Hugging Face: a wrong size, a wrong fingerprint, an extra file, a `.py` file, a GPL licence, a revision that is not 40 characters; each stops with a plain sentence and leaves no partial file in place. Unit (repository): the lock file's form; every file has a size and fingerprint; the licence is Apache 2.0 or MIT. |
| 4 | GPU: the four calls through the gateway each get a non-empty answer; the record of each call in the keeper. |
| 5 | GPU: a call holding a random marker; the model server's log, read after the answer, does not hold it. |
| 6 | Unit (repository): the stack file's image fingerprint, user, read-only, dropped powers, flags. GPU: a direct call from the gateway's network without the key gets 401. |
| 7 | Image and GPU tests record `datamesh-` containers' start times before and after, and Docker's start time; they must not change. Leftover `comptech-gw-test-` containers fail the run. |

## Tasks

1. **Before the owner's answers:** unit tests first; the download program and its fake; the stack file; the image tests with the stub on the two networks; README, BRANDING.md, `feature-licences.md`. Commit and push.
2. **After decision 1:** write the lock file from Hugging Face's record; commit it with the owner's word; download into `comptech-gw-weights`.
3. **After decision 2:** the toolkit and CDI file (by the owner, or by this session with the owner's "yes"); pull vLLM by fingerprint; start the stack.
4. The GPU tests; record the GPU memory used and the time to the first answer.
5. Fable review at `xhigh` of the build; fix; commit and push; this plan's results.

## Risks

- **vLLM is a large program (10 GB image) running next to the bank's data.** It sits on an internal network and has no route out, so a fault in it cannot send data anywhere. It sees prompts, as any model server must.
- **A model can say wrong things.** The model is small. It is a test of the whole path, not a choice for a bank's work; a bank chooses its own model later, through the same rules.
- **GPU memory.** The server's screen uses about 1.2 GB of the GPU's 20 GB. If something else takes more, the model server fails to start, with vLLM's own message. It never falls back to a hosted model.
- **The toolkit is a host change.** Option A changes no Docker setting and restarts nothing, but it adds a package that DataMesh's labs also see.

## Not in step 6

- Turning prefix caching on with a store per application.
- Reading images.
- More than one model, or more than one GPU.
- Personal-data masking (the contract's section 6).
