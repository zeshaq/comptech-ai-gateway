# Comptech gateway image (data plane only)

This folder builds the Comptech AI Gateway as a container image that:

- answers **model calls only** (chat, completions, embeddings, the model list, and the health probes);
- holds **no code from `enterprise/`** (BerriAI's commercial licence) and has LiteLLM's paid ("premium") features off;
- runs **offline**: it reaches nothing but the model server it is given.

The plan and its "done when" points are in `docs/comptech/plan-step-1.md`. What we may use from LiteLLM is in `docs/comptech/feature-licences.md`.

## Files

| File | What it is |
|---|---|
| `main.py` | The entry point. Runs the guard, loads upstream's `gateway/main.py`, trims routes, and answers 404 for any other path at every request. |
| `guard.py` | Checks run before LiteLLM loads. The gateway refuses to start if a LiteLLM licence is offered (even empty), enterprise code can be found, the master key is missing or weak, an offline setting is off, or the settings file does something the guard cannot check. |
| `allowlist.py` | The exact paths the gateway answers, and the per-request 404 filter. |
| `config.yaml` | Default settings: one local model, no hosted model, telemetry off. No secrets. |
| `Dockerfile`, `Dockerfile.dockerignore` | The image. The ignore file lets in only `gateway/` and `litellm/`, so `enterprise/` and `.env` files never reach the build. |
| `apk-packages.txt` | System packages, with fixed versions. |
| `requirements.txt` | Python packages with hashes, made from `uv.lock` by `make_requirements.py`. Never edit by hand. |
| `make_requirements.py` | Makes `requirements.txt`: the `proxy` extra plus `prisma` (Apache 2.0, which LiteLLM imports even with no database), without `litellm-enterprise`. |
| `check-reproducible.sh` | Builds twice without cache and compares the contents. Slow; run by hand. |

## Build

From the repository root:

```sh
docker build -f gateway/comptech/Dockerfile -t comptech-gw:$(git rev-parse --short HEAD) .
```

The build needs the internet (it downloads packages). The running image does not.

## Run (by hand, on this shared server)

Pick a free port from 4000 to 4009 first (`ss -ltn`), never one from 8300 to 8449. Bind to 127.0.0.1 only. Keep the master key in a `.env` file that is never committed:

```sh
docker run --rm --name comptech-gw-manual -p 127.0.0.1:4000:4000 \
  --env-file .env \
  -e COMPTECH_GW_MODEL_API_BASE=http://<model-server>:8000/v1 \
  -e COMPTECH_GW_MODEL_API_KEY=none \
  comptech-gw:<tag>
```

`.env` must set `LITELLM_MASTER_KEY` to a random secret of at least 32 characters. To use other settings, mount a file and set `CONFIG_FILE_PATH`; the guard checks it.

## Test

Tests live in `tests/comptech/`. Unit and repository tests need only Python with `pytest`, `starlette`, `httpx` and `pyyaml`:

```sh
COMPTECH_UV=$(which uv) pytest tests/comptech
```

The image tests run when `COMPTECH_GW_IMAGE` names a built image:

```sh
COMPTECH_GW_IMAGE=comptech-gw:<tag> pytest tests/comptech
```

They start containers on an internal Docker network (no route out) with a stub model server, a logging name server and a probe. Every name begins `comptech-gw-test-`. No host port is used. Each run removes exactly what it made, never by name filter and never with `prune`. Docker's own address pools are used up on this server, so test networks take a small range inside `10.247.0.0/16` (set `COMPTECH_GW_TEST_SUBNET_POOL` to change it).

## Remaking `requirements.txt`

After `uv.lock` changes (for example after an upstream merge):

```sh
python gateway/comptech/make_requirements.py "$(which uv)" > gateway/comptech/requirements.txt
```

`test_requirements_match_lock` fails until this is done.
