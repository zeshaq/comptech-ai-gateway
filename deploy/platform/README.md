# Comptech AI Gateway – production platform stack

Approved stack (Zahid, 2026-10-27): OpenBao, External Secrets (Red Hat), **Crunchy Postgres for Kubernetes**, Valkey,
Cluster Observability Operator + OpenShift monitoring/logging/tracing, Langfuse, Keycloak (RHBK), Compliance Operator, OADP.

Gateway objects in `llm-gateway` are owned by Argo CD from **zeshaq/comptech-ai-gateway-deploy** (`openshift/`:
`litellm.yaml`, `platform.yaml` = ExternalSecrets/PDB/HPA, `networkpolicy.yaml`, `config.yaml`). Never hand-edit them.
Everything here is installed into its own namespace.

| Order | Folder | Namespace | What |
|---|---|---|---|
| 1 | `openbao-unseal/` | openbao-unseal | Small OpenBao (Shamir) providing Transit key `autounseal` |
| 1 | `openbao/` | openbao | OpenBao 2.7.2 HA (Raft, 3 replicas), **Transit auto-unseal**, Raft snapshot CronJob, root revoked |
| 2 | `external-secrets/` | external-secrets, llm-gateway | Red Hat ESO 1.2.1 → OpenBao (k8s auth), `litellm-secrets` |
| 3 | `postgres-crunchy/` | llm-gateway | Crunchy PGO 5.8.9, `litellm-pg` 3×PG16, pgBackRest → ODF RGW S3 |
| 4 | `valkey/` | valkey | Valkey 8.1 primary + 2 replicas + Sentinel |
| 5 | `observability/` | llm-gateway, comptech-otel | UWM, PrometheusRules, OTel collector → TempoStack |
| 6 | `langfuse/` | langfuse | Langfuse 4.63 (chart 2.1.6), Crunchy PG, ClickHouse, Valkey, RGW S3, Keycloak OIDC |
| 7 | `security/` | – | NetworkPolicies (in -deploy repo), Compliance (ocp4-cis) |
| 8 | `backup/` | openshift-adp | OADP daily schedule + ACM DR plan |
| 2b | `model-secrets/` | llm-models, nim-demo | NGC API key, HF token, nvcr.io pull secrets from OpenBao `secret/models/*` |
| 9 | `guardrails/` | – | NeMo Guardrails / NemoGuard NIM plan (not deployed) |

## Secrets handling
* Source of truth: OpenBao KV v2 at `secret/`. Paths: `llm-gateway/litellm`, `llm-gateway/valkey`, `llm-gateway/metrics`,
  `llm-gateway/langfuse`, `valkey/auth`, `langfuse/app`, `models/ngc`, `models/huggingface`, `models/ngc-pull/<ns>`. Per-namespace policy + k8s-auth role `eso-<ns>` bound to SA `openbao-reader`.
* Main OpenBao recovery keys + admin (userpass) login: `/home/box/.secrets/openbao.env`; unseal instance keys + transit token: `/home/box/.secrets/openbao-unseal.env`. Langfuse secrets: `/home/box/.secrets/langfuse.env`.
* > ⚠️ **`LITELLM_SALT_KEY` MUST NEVER CHANGE.** It encrypts provider credentials stored in the DB; changing or losing it
  > makes every stored model credential unreadable. Never rotate it via OpenBao; back it up offline.
* Crunchy owns DB passwords in `<cluster>-pguser-<user>` secrets. litellm's password was set to the pre-existing value.
