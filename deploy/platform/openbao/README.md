# OpenBao (namespace openbao)
Install: `helm repo add openbao https://openbao.github.io/openbao-helm && helm upgrade --install openbao openbao/openbao -n openbao -f values.yaml` (chart 0.30.5, app 2.7.2).
* HA Raft, 3 pods (anti-affinity, off GPU nodes), 5 Gi data + 5 Gi audit PVCs on `ocs-storagecluster-ceph-rbd`. UI/API: https://openbao.apps.ocp.comptech-lab.com (edge TLS; in-cluster listener is plain HTTP on 8200 — TODO: enable service-CA TLS).
* Init: 5 key shares, threshold 3; keys + root token saved only to `/home/box/.secrets/openbao.env`.
* **Unseal (after every pod restart):** `./unseal.sh` (streams keys over ssh stdin; nothing printed). PODS="openbao-1" to do one pod.
* Auto-unseal: not configured (no KMS/HSM/Transit in the lab). Options: a second small OpenBao/Vault for Transit auto-unseal, or a PKCS#11 HSM. Until then a sealed pod = manual `unseal.sh`; the other two keep serving.
* Config done: `kv-v2` at `secret/`, `auth/kubernetes`, policies `llm-gateway-read`, `valkey-read`, `langfuse-read`.
* Rollback: `helm uninstall openbao -n openbao` (PVCs remain). ExternalSecrets use `deletionPolicy: Retain`, so k8s secrets survive.
* Hardening TODO: revoke root token after creating an admin policy + Keycloak OIDC auth; enable audit device on the audit PVC.
