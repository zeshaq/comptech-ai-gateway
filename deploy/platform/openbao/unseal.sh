#!/usr/bin/env bash
# openbao-unseal now uses static seal and auto-unseals after restarts.
# This script is kept for emergency recovery (recovery keys = former Shamir shares)
# if the static seal key Secret is missing/corrupt. Prefer fixing the Secret first.
# Keys are read from /home/box/.secrets/openbao-unseal.env and never printed.
set -euo pipefail
source /home/box/.secrets/openbao-unseal.env
echo "NOTE: static seal should auto-unseal. Only use recovery unseal if migration/recovery is needed."
for k in "$OPENBAO_UNSEAL_KEY_1" "$OPENBAO_UNSEAL_KEY_2" "$OPENBAO_UNSEAL_KEY_3"; do
  printf '%s\n' "$k" | ssh util "KUBECONFIG=~/ctci/kubeconfig oc exec -i -n openbao-unseal openbao-unseal-0 -- sh -c 'read K; bao operator unseal \"\$K\" >/dev/null'" || true
done
ssh util "KUBECONFIG=~/ctci/kubeconfig oc exec -n openbao-unseal openbao-unseal-0 -- bao status" | grep -E 'Sealed|Seal Type'
for p in openbao-0 openbao-1 openbao-2; do
  echo "$p: $(ssh util "KUBECONFIG=~/ctci/kubeconfig oc exec -n openbao $p -- bao status" 2>/dev/null | grep -E '^Sealed' || echo unknown)"
done
