# NGC / Hugging Face secrets in OpenBao (L40s-BOT's model namespaces – metadata-only change, no pod restarts)
| OpenBao path (KV v2 `secret/`) | Content | k8s secrets produced (same name/type/keys, byte-identical) |
|---|---|---|
| `models/ngc` | `NGC_API_KEY` | `llm-models/ngc-api-key` (Opaque), `nim-demo/nvidia-nim-secrets` (Opaque) |
| `models/huggingface` | `HF_TOKEN` | `llm-models/hf-token` (Opaque) |
| `models/ngc-pull/llm-models` | `dockerconfigjson_b64` (exact original bytes, base64) | `llm-models/ngc-pull` (kubernetes.io/dockerconfigjson, nvcr.io `$oauthtoken`) |
| `models/ngc-pull/nim-demo` | `dockerconfigjson_b64` | `nim-demo/ngc-secret` (kubernetes.io/dockerconfigjson) |
Box copies: `/home/box/.secrets/ngc.env`, `/home/box/.secrets/hf.env` (same values; verified by hash).
* Auth: k8s-auth role `eso-models` (SA `openbao-reader` in llm-models, nim-demo) → policy `models-read` (`secret/data/models/*`).
* ExternalSecrets use `creationPolicy: Owner`, `deletionPolicy: Retain`; pull secrets are rendered with a template that keeps type
  `kubernetes.io/dockerconfigjson` and `decodingStrategy: Base64`, so the bytes are exactly the originals.
* Verified 2026-10-27 ~14:20 Asia/Dhaka (UTC+6): sha256 of every secret's data identical before/after; no llm-models pod restarted.
* Pre-change backups: util:~/backups/model-secrets/*.yaml (600).
* **Not migrated (on purpose):** `redhat-ods-applications/nvidia-nim-access` and `odh-nim-account-pull` (managed/owned by the
  OpenShift AI NIM `Account` controller – same NGC key) and `llm-models/lab-mirror-auth` (a combined mirror auth with Quay creds,
  maintained by L40s-BOT's mirror job). They can be added later (`models/...`) once their owners agree.
* Rotation: `bao kv patch secret/models/ngc NGC_API_KEY=...` → ESO updates all copies within 1h (or `force-sync` annotation).
  Pods only pick up new env values when restarted – coordinate with L40s-BOT.
