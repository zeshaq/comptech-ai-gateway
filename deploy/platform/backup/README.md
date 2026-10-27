# Backup and DR
* OADP 1.6.1 with DPA `dpa` and BSL `dpa-1` (AWS plugin, ODF bucket) already existed.
* `oadp-schedule.yaml`: Schedule `comptech-ai-gateway-daily`, 02:00 Asia/Dhaka, TTL 7 days, namespaces llm-gateway, openbao, langfuse,
  valkey, comptech-otel. Manual test backup: Completed, 1247 items, 1 warning.
* DB-consistent backups: pgBackRest (Crunchy) for litellm-pg and langfuse-pg → ODF RGW S3.
* OpenBao: also take Raft snapshots: `bao operator raft snapshot save` (TODO: CronJob to S3).
* Restore test: `velero restore create --from-backup <name> --namespace-mappings llm-gateway:llm-gateway-restore` (not yet run).

## DR plan with ACM (documented, not enabled)
1. On the hub (acm-dc), import ocp (dc) and the dr cluster as ManagedClusters; install ODF on dr; create a DRPolicy with
   ODF **Regional-DR** (async RBD mirroring, e.g. 5 min) via the ODF Multicluster Orchestrator; acm-dr is the passive hub
   (hub backup/restore via cluster-backup-operator).
2. Place llm-gateway, valkey, langfuse, openbao in an ACM Application/ApplicationSet (GitOps from the -deploy repo) + DRPlacementControl.
3. Postgres: prefer a Crunchy **standby cluster** on dr (pgBackRest repo in shared S3, `spec.standby.enabled`) over volume replication.
4. OpenBao: Raft snapshot restore on dr (or OpenBao DR replication when available); unseal keys from openbao.env.
5. DNS: llm/langfuse/sso hostnames on the dr ingress VIP; Keycloak must be available on dr (RHBK + its DB).
6. Failover runbook: DRPC `action: Failover` → promote Crunchy standby → unseal OpenBao → switch DNS → health check. Test twice a year.
