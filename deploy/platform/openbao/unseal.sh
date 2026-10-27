#!/usr/bin/env bash
# The main `openbao` cluster AUTO-UNSEALS via Transit on `openbao-unseal`. Only the small `openbao-unseal`
# instance (Shamir) needs a manual unseal after it restarts; until then main pods that restart stay sealed.
# Keys are read from /home/box/.secrets/openbao-unseal.env and streamed over ssh stdin (never printed).
set -euo pipefail
source /home/box/.secrets/openbao-unseal.env
for k in "$OPENBAO_UNSEAL_KEY_1" "$OPENBAO_UNSEAL_KEY_2" "$OPENBAO_UNSEAL_KEY_3"; do
  printf '%s\n' "$k" | ssh util "KUBECONFIG=~/ctci/kubeconfig oc exec -i -n openbao-unseal openbao-unseal-0 -- sh -c 'read K; bao operator unseal \"\$K\" >/dev/null'" || true
done
ssh util "KUBECONFIG=~/ctci/kubeconfig oc exec -n openbao-unseal openbao-unseal-0 -- bao status" | grep -E 'Sealed|Seal Type'
# Main cluster pods sealed because the unseal instance was down retry automatically; to hurry: oc delete pod -n openbao <pod>
for p in openbao-0 openbao-1 openbao-2; do
  echo "$p: $(ssh util "KUBECONFIG=~/ctci/kubeconfig oc exec -n openbao $p -- bao status" 2>/dev/null | grep -E '^Sealed' || echo unknown)"
done
