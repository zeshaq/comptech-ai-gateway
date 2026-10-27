#!/usr/bin/env bash
# Unseal all OpenBao pods. Keys are read from /home/box/.secrets/openbao.env on the box and
# streamed over ssh stdin (never put on a command line or printed).
set -euo pipefail
source /home/box/.secrets/openbao.env
for p in ${PODS:-openbao-0 openbao-1 openbao-2}; do
  for k in "$OPENBAO_UNSEAL_KEY_1" "$OPENBAO_UNSEAL_KEY_2" "$OPENBAO_UNSEAL_KEY_3"; do
    printf '%s\n' "$k" | ssh util "KUBECONFIG=~/ctci/kubeconfig oc exec -i -n openbao $p -- sh -c 'read K; bao operator unseal \"\$K\" >/dev/null'" || true
  done
  ssh util "KUBECONFIG=~/ctci/kubeconfig oc exec -n openbao $p -- bao status -format=json" | python3 -c 'import json,sys;d=json.load(sys.stdin);print("'$p'","sealed=",d["sealed"])' || true
done
