# openbao-unseal – Transit auto-unseal provider for the main OpenBao

`helm upgrade --install openbao-unseal openbao/openbao -n openbao-unseal -f values.yaml` (OpenBao 2.7.2, 1 pod, Raft on 1 Gi RBD, no route).

* **Static seal (auto-unseal):** AES-256 key in Secret `openbao-unseal-static-seal` (`unseal.key`, 32 raw bytes), mounted at `/openbao/secrets/unseal.key`. Key id `lab-20261028`. Recreate the Secret from `/home/box/.secrets/openbao-unseal-static-seal.key` with `./create-static-seal-secret.sh` if missing. Losing this key (and the raft data) makes the unseal instance unrecoverable and therefore the main cluster too.
* Recovery shares (former Shamir unseal keys) + root token only in `/home/box/.secrets/openbao-unseal.env`. Manual `../openbao/unseal.sh` is no longer required after restarts.
* Config: `transit/` engine, key `autounseal` (never delete/disable old key versions), policy `autounseal` (update on transit/encrypt|decrypt/autounseal), orphan periodic token → secret `openbao/openbao-transit-seal`.
* **Losing the transit key makes the main cluster unrecoverable.** Covered by daily OADP (include `openbao-unseal`) and raft snapshots under `/home/box/.secrets/openbao-unseal-raft-*.snap`.
* Alert: `prometheusrules.yaml` fires when the unseal pod (or any main OpenBao pod) stays NotReady, which is how a sealed node looks with the chart readiness probe.
