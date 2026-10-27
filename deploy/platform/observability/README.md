# Observability
Already present on the cluster (not installed by this work): Cluster Observability Operator 1.5.3 with UIPlugins (monitoring,
logging, distributed-tracing, troubleshooting-panel), OpenShift Logging 6.6.1 + LokiStack `logging-loki`, Tempo operator +
TempoStack `tracing/tempo` (2.10.8, tenant `dev`), Red Hat build of OpenTelemetry 0.158.

Added:
* `00-enable-uwm.yaml` – user-workload monitoring (for langfuse/valkey/other app namespaces). Note `llm-gateway` carries
  `openshift.io/cluster-monitoring=true`, so its ServiceMonitor/PrometheusRule are evaluated by the **platform** Prometheus.
* `/metrics` is **free** in LiteLLM (prometheus callback not enterprise-gated) but requires auth by default. Scraped with a key owned
  by a dedicated `proxy_admin_viewer` user `svc-prometheus` (read-only), not the master key. ~180 litellm_* series.
* `20-prometheusrules.yaml` – GatewayDown, GatewayHighErrorRate (>5%), GatewayHighLatency (p95>30s), GatewayPodNotReady,
  GatewayDatabaseDown, GatewayValkeyDown.
* `30-otel-collector.yaml` – collector `comptech-otel/gateway` → Tempo gateway (SA token auth). Gateway uses the `otel`
  callback (OTLP/HTTP). Verified spans exported to Tempo. View in Console → Observe → Traces (tenant dev).
* GPU: DCGM exporter metrics (`DCGM_*`) are in platform Prometheus (44 series).
* Gaps: no dashboards for LiteLLM spend yet (COO Perses dashboards or Grafana as next step).
Rollback: `oc delete -f` the files; gateway env/callback is reverted in the -deploy repo.
