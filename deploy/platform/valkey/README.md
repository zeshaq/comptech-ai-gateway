# Valkey (namespace valkey)
`oc create ns valkey && oc apply -f valkey.yaml` — Valkey 8.1 (docker.io/valkey/valkey), 1 primary + 2 replicas, Sentinel sidecars
(quorum 2, master name `mymaster`), AOF on 5 Gi RBD, PDB minAvailable 2. Password from OpenBao `secret/valkey/auth`.
* Gateway wiring (in -deploy repo): `REDIS_SENTINEL_NODES=[["valkey-sentinel.valkey.svc",26379]]`, `REDIS_SERVICE_NAME=mymaster`,
  `REDIS_PASSWORD` (ExternalSecret `litellm-valkey`), config `cache: true` with `cache_params: {type: redis, mode: default_off}`
  (shared rate limits/budgets across replicas; response caching only on request). Gateway now HPA 2–4, PDB minAvailable 1.
* Why not an operator: no Red Hat-supported Valkey/Redis operator without a Redis Enterprise subscription.
* Rollback: in the -deploy repo remove the REDIS_* env + cache block; `oc delete -f valkey.yaml`.
