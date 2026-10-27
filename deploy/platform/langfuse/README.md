# Langfuse (namespace langfuse) – https://langfuse.apps.ocp.comptech-lab.com
Order: `oc create ns langfuse` → `oc apply -f 10-base.yaml` (SecretStore/ExternalSecrets, RGW buckets, ClickHouse) →
`NS=langfuse OBC=langfuse-pgbackrest SECRET=langfuse-pgbackrest-s3 ./11-make-s3-secret.sh` → `20-postgrescluster.yaml` (bucket placeholder) →
`psql: ALTER DATABASE langfuse OWNER TO langfuse` → `helm upgrade --install langfuse langfuse/langfuse --version 2.1.6 -n langfuse -f values.yaml`.

* Langfuse 4.63.0 (v4, events-only mode); Postgres = Crunchy `langfuse-pg` (2×PG16, pgBackRest → RGW); ClickHouse 26.4 single node
  (StatefulSet, 50 Gi) — the chart's bundled ClickHouse needs the clickhouse.com operator, which is not on OperatorHub (only Altinity's);
  Valkey = chart-bundled (separate from the gateway's); blob storage = RGW bucket `langfuse-blob`.
* Login: Keycloak OIDC client `langfuse` in realm `comptech` (+ an initial local admin zahideshaque@gmail.com; password in langfuse.env).
  Self sign-up disabled. Org "CompTech", project "Comptech AI Gateway" created headlessly.
* Gateway: `success_callback/failure_callback: [langfuse]`, keys via ExternalSecret `litellm-langfuse` (OpenBao `llm-gateway/langfuse`),
  host `http://langfuse-web.langfuse.svc:3000`. Verified events land in ClickHouse (`events_full`).
* ⚠️ Prompts and responses are sent to Langfuse (self-hosted, in-cluster). Use `turn_off_message_logging: true` if that's not wanted.
* Gaps: ClickHouse is single-replica (no HA); OpenShift SCC required nulling the bundled Valkey's fixed UID.
* Rollback: remove callbacks in the -deploy repo; `helm uninstall langfuse -n langfuse`.
