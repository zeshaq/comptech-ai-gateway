#!/usr/bin/env bash
# Recreate the static-seal Secret from the on-box key file. Never prints the key.
set -euo pipefail
KEY="${STATIC_SEAL_KEY_FILE:-/home/box/.secrets/openbao-unseal-static-seal.key}"
[[ -f "$KEY" ]] || { echo "missing $KEY" >&2; exit 1; }
[[ $(wc -c <"$KEY") -eq 32 ]] || { echo "key must be exactly 32 bytes" >&2; exit 1; }
# oc on this box proxies to util; pipe YAML on stdin
python3 - "$KEY" <<'PY' | oc apply -f -
import sys, base64, pathlib, json
key = pathlib.Path(sys.argv[1]).read_bytes()
assert len(key) == 32
doc = {
  "apiVersion": "v1",
  "kind": "Secret",
  "metadata": {
    "name": "openbao-unseal-static-seal",
    "namespace": "openbao-unseal",
    "labels": {
      "app.kubernetes.io/name": "openbao",
      "app.kubernetes.io/instance": "openbao-unseal",
    },
  },
  "type": "Opaque",
  "data": {"unseal.key": base64.b64encode(key).decode()},
}
print(json.dumps(doc))
PY
echo "secret/openbao-unseal-static-seal applied ($(wc -c <"$KEY") bytes key)"
