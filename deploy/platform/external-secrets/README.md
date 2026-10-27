# External Secrets (Red Hat "External Secrets Operator for Red Hat OpenShift" 1.2.1, already installed)
* `netpol-eso-to-openbao.yaml`: the operator ships deny-all NetworkPolicies; this allows the controller → OpenBao:8200.
* `litellm-externalsecret.yaml`: SA `openbao-reader`, SecretStore `openbao`, ExternalSecret `litellm-secrets` (same name/keys as before:
  GENERIC_CLIENT_SECRET, LITELLM_MASTER_KEY, LITELLM_SALT_KEY, POSTGRES_PASSWORD, UI_USERNAME, UI_PASSWORD). Verified the data hash
  was byte-identical before/after takeover, so the pod saw no change. Original secret backed up to util:~/litellm-secrets.backup.yaml (600).
* Other gateway ExternalSecrets (litellm-valkey, litellm-metrics-token, litellm-langfuse) live in the -deploy repo `openshift/platform.yaml`.
* Rotate a value: `bao kv patch secret/llm-gateway/litellm KEY=...` then `oc annotate es litellm-secrets force-sync=$(date +%s) --overwrite` and roll the pods (via Argo).
  **Never rotate LITELLM_SALT_KEY.**
* Rollback: delete the ExternalSecret (secret is retained) and the SecretStore.
