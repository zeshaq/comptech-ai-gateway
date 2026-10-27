# openbao-data — shared ClusterSecretStore for data-pipeline namespaces

Approved by Zahid 2026-10-28.

| Item | Value |
|---|---|
| ClusterSecretStore | `openbao-data` (only namespaces labelled `comptech.io/secrets=openbao-data`, via `spec.conditions`) |
| ServiceAccount | `external-secrets/openbao-data` |
| OpenBao k8s auth role | `data-pipeline` (bound only to that SA/namespace, token TTL 15m, max 30m) |
| OpenBao policy | `data-pipeline-ro`: read `secret/data/data-pipeline/*`, read+list `secret/metadata/data-pipeline/*`, list `secret/metadata/data-pipeline` |

Egress ESO -> OpenBao is already allowed by `../external-secrets/netpol-eso-to-openbao.yaml`.

Apply: run `setup-openbao.sh` inside an openbao pod with an admin `BAO_TOKEN`, then
`oc apply -f 10-serviceaccount.yaml -f 20-clustersecretstore.yaml`.

Use: label the namespace, put secrets under `secret/data-pipeline/<app>`, and create an ExternalSecret like `example-externalsecret.yaml`.

Smoke-tested 2026-10-28: labelled namespace synced; unlabelled namespace refused ("denied by spec.condition"); path outside data-pipeline/ refused (403). Test namespaces and dummy secret removed.
