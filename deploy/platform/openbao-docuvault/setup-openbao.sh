#!/bin/sh
# Run inside an openbao pod with BAO_TOKEN set (admin). Idempotent.
# Keeps secret/comptech-docuvault/* (existing quay-push) and adds secret/docuvault/*.
set -e
bao policy write docuvault-ro - <<'HCL'
path "secret/data/docuvault/*" { capabilities = ["read"] }
path "secret/metadata/docuvault/*" { capabilities = ["read", "list"] }
path "secret/metadata/docuvault" { capabilities = ["list"] }
path "secret/data/comptech-docuvault/*" { capabilities = ["read"] }
path "secret/metadata/comptech-docuvault/*" { capabilities = ["read", "list"] }
path "secret/metadata/comptech-docuvault" { capabilities = ["list"] }
HCL
bao write auth/kubernetes/role/docuvault \
  bound_service_account_names=openbao-docuvault \
  bound_service_account_namespaces=external-secrets \
  token_policies=docuvault-ro token_no_default_policy=false \
  token_ttl=15m token_max_ttl=30m
