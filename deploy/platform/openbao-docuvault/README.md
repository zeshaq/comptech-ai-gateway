# openbao-docuvault — ClusterSecretStore for Comptech DocuVault namespaces

Approved by Zahid 2026-10-30 (dedicated AI Gateway virtual key for DocuVault).

| Item | Value |
|---|---|
| ClusterSecretStore | `openbao-docuvault` (only namespaces labelled `comptech.io/secrets=openbao-docuvault`, via `spec.conditions`) |
| ServiceAccount | `external-secrets/openbao-docuvault` |
| OpenBao k8s auth role | `docuvault` (bound only to that SA/namespace, token TTL 15m, max 30m) |
| OpenBao policy | `docuvault-ro`: read `secret/data/docuvault/*` (+ metadata list/read); also read `secret/data/comptech-docuvault/*` (existing quay-push) |

Egress ESO -> OpenBao is already allowed by `../external-secrets/netpol-eso-to-openbao.yaml`.

Apply: run `setup-openbao.sh` inside an openbao pod with an admin `BAO_TOKEN` (via `../openbao/bao-admin.sh` or `/workspace/bao.sh`), then
`oc apply -f 10-serviceaccount.yaml -f 20-clustersecretstore.yaml`.
For the CI LLM key: `oc apply -f 30-externalsecret-docuvault-ci-llm-key.yaml` (requires `oc label ns docuvault-ci comptech.io/secrets=openbao-docuvault`).

OpenBao paths:
- `secret/docuvault/llm-key` — keys `LLM_BASE_URL`, `LLM_API_KEY` (gateway alias `comptech-docuvault`; models qwen2.5-7b-instruct, bge-m3, bge-reranker-v2-m3; 120 rpm / 200k tpm; no hard budget)
- `secret/comptech-docuvault/quay-push` — existing Quay push dockerconfig (kept readable)

Do not create DocuVault app namespaces here — Comptech DocuVault BOT owns those.

Smoke-tested 2026-10-30: ClusterSecretStore Ready=True; ExternalSecret `docuvault-llm-key` in `docuvault-ci` SecretSynced; chat (qwen2.5-7b-instruct) and embeddings (bge-m3) OK via the new virtual key. quay-push ExternalSecret remained SecretSynced after policy update.
