#!/bin/sh
# Run inside an openbao pod with BAO_TOKEN set (admin). Idempotent.
set -e
bao policy write data-pipeline-ro - <<'HCL'
path "secret/data/data-pipeline/*" { capabilities = ["read"] }
path "secret/metadata/data-pipeline/*" { capabilities = ["read", "list"] }
path "secret/metadata/data-pipeline" { capabilities = ["list"] }
HCL
bao write auth/kubernetes/role/data-pipeline \
  bound_service_account_names=openbao-data \
  bound_service_account_namespaces=external-secrets \
  token_policies=data-pipeline-ro token_no_default_policy=false \
  token_ttl=15m token_max_ttl=30m
