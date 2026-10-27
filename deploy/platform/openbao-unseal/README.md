# openbao-unseal – Transit auto-unseal provider for the main OpenBao
`helm upgrade --install openbao-unseal openbao/openbao -n openbao-unseal -f values.yaml` (OpenBao 2.7.2, 1 pod, Raft on 1 Gi RBD, no route).
* Shamir 5/3; keys + root token only in `/home/box/.secrets/openbao-unseal.env`. **Must be unsealed manually after any restart**:
  `../openbao/unseal.sh`. While it is sealed, running main pods keep working; only restarting main pods can't unseal.
* Config: `transit/` engine, key `autounseal` (never delete/disable old key versions), policy `autounseal` (update on
  transit/encrypt|decrypt/autounseal), orphan periodic token → secret `openbao/openbao-transit-seal`.
* **Losing the transit key makes the main cluster unrecoverable.** It is covered by the daily OADP backup (add `openbao-unseal`) and its own Raft snapshots.
