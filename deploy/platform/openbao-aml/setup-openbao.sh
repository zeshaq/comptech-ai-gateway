#!/bin/sh
# Run inside an openbao pod with BAO_TOKEN set (admin). Idempotent.
set -e
bao policy write aml-ro - <<'HCL'
path "secret/data/comptech-aml/*" { capabilities = ["read"] }
path "secret/metadata/comptech-aml/*" { capabilities = ["read", "list"] }
path "secret/metadata/comptech-aml" { capabilities = ["list"] }
path "secret/data/data-pipeline/trino-svc-aml" { capabilities = ["read"] }
HCL
bao write auth/kubernetes/role/aml \
  bound_service_account_names=openbao-aml \
  bound_service_account_namespaces=external-secrets \
  token_policies=aml-ro token_no_default_policy=false \
  token_ttl=15m token_max_ttl=30m
