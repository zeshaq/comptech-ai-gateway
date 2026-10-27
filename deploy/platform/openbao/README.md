# OpenBao (namespace openbao)
Install: `helm repo add openbao https://openbao.github.io/openbao-helm && helm upgrade --install openbao openbao/openbao -n openbao -f values.yaml` (chart 0.30.5, app 2.7.2).
* HA Raft, 3 pods (anti-affinity, off GPU nodes), 5 Gi data + 5 Gi audit PVCs on `ocs-storagecluster-ceph-rbd`. UI/API: https://openbao.apps.ocp.comptech-lab.com (edge TLS; in-cluster listener is plain HTTP on 8200 — TODO: enable service-CA TLS).
* Init: 5 key shares, threshold 3; keys + root token saved only to `/home/box/.secrets/openbao.env`.
* **Auto-unseal (Transit):** since 2026-10-27 the main cluster uses `seal "transit"` against the small instance
  `openbao-unseal` (see `../openbao-unseal/`), key `transit/keys/autounseal`. Its token (orphan, periodic 24h, auto-renewed by
  OpenBao, policy = encrypt/decrypt on that key only) is in secret `openbao/openbao-transit-seal` → env `BAO_TOKEN` in the server pods
  (copy in `/home/box/.secrets/openbao-unseal.env`). Migration was done standby-by-standby with `bao operator unseal -migrate`, then
  `step-down` of the leader; Raft quorum kept throughout; gateway checked healthy.
* **After a restart only `openbao-unseal` needs a manual unseal:** `./unseal.sh` (keys from openbao-unseal.env). Main pods then unseal themselves.
  The old Shamir keys of the main cluster are now **recovery keys** (`OPENBAO_RECOVERY_KEY_*` in openbao.env; for generate-root).
* **Admin access:** root token revoked. Log in with userpass `zahid-admin` (policy `admin`, 8h tokens); creds only in
  `/home/box/.secrets/openbao.env`. `bao-admin.sh` runs commands with that login. Emergency root: `bao operator generate-root` + 3 recovery keys.
* **Raft snapshots:** `raft-snapshot-cronjob.yaml` every 4h (xx:15 UTC) to PVC `openbao-snapshots`, keep 48; k8s-auth role `raft-snapshot`.
  Restore: `bao operator raft snapshot restore <file>` (needs admin). Tested: first snapshot written.
* Config done: `kv-v2` at `secret/`, `auth/kubernetes`, policies `llm-gateway-read`, `valkey-read`, `langfuse-read`.
* Rollback: `helm uninstall openbao -n openbao` (PVCs remain). ExternalSecrets use `deletionPolicy: Retain`, so k8s secrets survive.
* Hardening TODO: Keycloak OIDC auth for humans; enable an audit device on the audit PVC; in-cluster TLS.
