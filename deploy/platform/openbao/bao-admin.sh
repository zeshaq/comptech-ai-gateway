#!/usr/bin/env bash
# usage: echo 'script' | bao.sh -- runs script in openbao-0 with an admin token (userpass zahid-admin); nothing printed
source /home/box/.secrets/openbao.env
{ printf '%s\n' "$OPENBAO_ADMIN_PASSWORD"; cat; } | ssh util "KUBECONFIG=~/ctci/kubeconfig oc exec -i -n openbao openbao-0 -- sh -c 'read P; BAO_TOKEN=\$(unset BAO_TOKEN; printf %s \"\$P\" | bao login -method=userpass -field=token username=zahid-admin password=- 2>/dev/null); export BAO_TOKEN; sh -s'"
