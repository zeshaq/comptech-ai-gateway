# NGC / Hugging Face secrets in OpenBao (L40s-BOT's model namespaces – metadata-only change, no pod restarts)
| OpenBao path (KV v2 `secret/`) | Content | k8s secrets produced (same name/type/keys, byte-identical) |
|---|---|---|
| `models/ngc` | `NGC_API_KEY` | `llm-models/ngc-api-key` (Opaque), `nim-demo/nvidia-nim-secrets` (Opaque) |
| `models/huggingface` | `HF_TOKEN` | `llm-models/hf-token` (Opaque) |
| `models/ngc-pull/llm-models` | `dockerconfigjson_b64` (exact original bytes, base64) | `llm-models/ngc-pull` (kubernetes.io/dockerconfigjson, nvcr.io `$oauthtoken`) |
| `models/ngc-pull/nim-demo` | `dockerconfigjson_b64` | `nim-demo/ngc-secret` (kubernetes.io/dockerconfigjson) |
| `models/lab-mirror-auth` | `dockerconfigjson_b64` (Quay + nvcr.io) | `llm-models/lab-mirror-auth` (kubernetes.io/dockerconfigjson) – `lab-mirror-auth.yaml` |
| `models/rhoai-nim/nvidia-nim-access` | `api_key_b64` (NGC key) | `redhat-ods-applications/nvidia-nim-access` (Opaque, label `opendatahub.io/managed=true` kept via template metadata) – `rhoai-nim.yaml` |
Box copies: `/home/box/.secrets/ngc.env`, `/home/box/.secrets/hf.env` (same values; verified by hash).
* Auth: k8s-auth role `eso-models` (SA `openbao-reader` in llm-models, nim-demo, redhat-ods-applications) → policy `models-read` (`secret/data/models/*`).
* ExternalSecrets use `creationPolicy: Owner`, `deletionPolicy: Retain`; pull secrets are rendered with a template that keeps type
  `kubernetes.io/dockerconfigjson` and `decodingStrategy: Base64`, so the bytes are exactly the originals.
* Verified 2026-10-27 ~14:20 Asia/Dhaka (UTC+6): sha256 of every secret's data identical before/after; no llm-models pod restarted.
* Pre-change backups: util:~/backups/model-secrets/*.yaml (600).
* Second batch (2026-10-27 ~14:30 Asia/Dhaka, Zahid approved): lab-mirror-auth and nvidia-nim-access migrated; data hashes identical
  before/after and again after 90 s (no controller rewrite); no pods restarted; NIM Account `odh-nim-account` conditions all True
  (APIKeyValidation True).
* **Not migrated (on purpose):** `redhat-ods-applications/odh-nim-account-pull` has an ownerReference with `controller: true` to the
  OpenShift AI `Account` odh-nim-account – the controller generates it from `nvidia-nim-access`, so it follows OpenBao indirectly.
  Managing it with ESO would fight the controller.
* Note: `lab-mirror-auth` and `nvidia-nim-access` carry a `kubectl.kubernetes.io/last-applied-configuration` annotation from their
  original `oc apply`; for lab-mirror-auth it embeds the base64 secret data. Left untouched (no metadata changes requested);
  removing it is safe if desired: `oc annotate secret lab-mirror-auth -n llm-models kubectl.kubernetes.io/last-applied-configuration-`.
* Rotation: `bao kv patch secret/models/ngc NGC_API_KEY=...` → ESO updates all copies within 1h (or `force-sync` annotation).
  Pods only pick up new env values when restarted – coordinate with L40s-BOT.
