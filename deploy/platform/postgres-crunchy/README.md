# Crunchy Postgres for Kubernetes (certified operator 5.8.9, channel v5)
> Production use of Crunchy Postgres for Kubernetes requires a **Crunchy Data subscription**. CloudNativePG was not used
> (the cluster's existing CNPG operator belongs to Keycloak's `kcdb` and was left untouched).

1. `00-subscription.yaml` (openshift-operators). 2. `05-obc.yaml` ODF RGW bucket. 3. `11-make-s3-secret.sh` builds the pgBackRest S3
secret from the OBC (in-cluster, nothing printed). 4. `10-postgrescluster.yaml` (replace BUCKET_PLACEHOLDER with the OBC bucket).

* `litellm-pg`: PG 16.15, 3 instances (Patroni), 20 Gi RBD each, TLS-only. Service `litellm-pg-primary.llm-gateway.svc`.
* pgBackRest repo1 → `s3://litellm-pgbackrest-…` on ODF RGW; full Sun 01:00 UTC, diff Mon–Sat; keep 7 full. Initial backup completed.
* After bootstrap: `ALTER DATABASE litellm OWNER TO litellm` (PG16 public-schema perms).

## Migration done 2026-10-27 12:47–12:52 Asia/Dhaka (~5 min write outage)
Argo auto-sync paused → litellm scaled 0 → `pg_dump -Fc` from old `postgres` → `pg_restore --no-owner --role=litellm` →
counts verified (110 tables, 9 keys, 39 spend logs, identical) → DATABASE_URL switched in the -deploy repo → auto-sync re-enabled.
Old `deploy/postgres`, `svc/postgres` and PVC `postgres-data` were **deleted** 2026-10-27 ~13:52 Asia/Dhaka (Zahid's decision).
Dumps kept: util:~/backups/litellm-202610270647.dump and box /workspace/backups/ (same sha256).

## Rollback
Old DB is gone: restore into litellm-pg from pgBackRest, or `pg_restore` the dump into a fresh DB. Restore from backup: `PostgresCluster.spec.backups.pgbackrest.restore`.
