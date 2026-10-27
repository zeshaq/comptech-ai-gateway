#!/usr/bin/env bash
# Build the pgBackRest S3 credentials secret from the OBC secret (in-cluster; nothing printed).
# usage: NS=llm-gateway OBC=litellm-pgbackrest SECRET=litellm-pgbackrest-s3 ./11-make-s3-secret.sh
set -euo pipefail
K=$(oc get secret $OBC -n $NS -o jsonpath='{.data.AWS_ACCESS_KEY_ID}' | base64 -d)
S=$(oc get secret $OBC -n $NS -o jsonpath='{.data.AWS_SECRET_ACCESS_KEY}' | base64 -d)
oc create secret generic $SECRET -n $NS --dry-run=client -o yaml \
  --from-literal=s3.conf="$(printf '[global]\nrepo1-s3-key=%s\nrepo1-s3-key-secret=%s\n' "$K" "$S")" | oc apply -f - >/dev/null
echo "secret $SECRET ok; bucket: $(oc get cm $OBC -n $NS -o jsonpath='{.data.BUCKET_NAME}')"
