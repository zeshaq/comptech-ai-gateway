# openbao-aml — ClusterSecretStore for Comptech AML namespaces

Approved by Zahid 2026-10-28.

| Item | Value |
|---|---|
| ClusterSecretStore | `openbao-aml` (only namespaces labelled `comptech.io/secrets=openbao-aml`, via `spec.conditions`) |
| ServiceAccount | `external-secrets/openbao-aml` |
| OpenBao k8s auth role | `aml` (bound only to that SA/namespace, token TTL 15m, max 30m) |
| OpenBao policy | `aml-ro`: read `secret/data/comptech-aml/*`, read+list `secret/metadata/comptech-aml/*`, list `secret/metadata/comptech-aml`, read `secret/data/data-pipeline/trino-svc-aml` |

Egress ESO -> OpenBao is already allowed by `../external-secrets/netpol-eso-to-openbao.yaml`.

Apply: run `setup-openbao.sh` inside an openbao pod with an admin `BAO_TOKEN` (via `../openbao/bao-admin.sh`), then
`oc apply -f 10-serviceaccount.yaml -f 20-clustersecretstore.yaml`.

Use: label the namespace, put secrets under `secret/comptech-aml/<app>`, and create an ExternalSecret like `example-externalsecret.yaml`. Shared Trino login for AML is at `secret/data-pipeline/trino-svc-aml` (keys `TRINO_URL`, `TRINO_USER`, `TRINO_PASSWORD`). Do not create the `comptech-aml` namespace here — the AML bot owns that.

Placeholder: `secret/comptech-aml/README` (key `note`).

Smoke-tested 2026-10-28: ClusterSecretStore Ready=True; labelled namespace synced keys `note` and `TRINO_USER`; unlabelled namespace refused (`SecretSyncedError`). Test namespaces removed.
