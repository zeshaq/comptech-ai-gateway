# Security
## NetworkPolicies (-deploy repo `openshift/networkpolicy.yaml`, Argo-managed)
* `litellm-egress` (app=litellm): DNS, litellm-pg:5432, valkey 6379/26379, model namespaces `nim-demo` + `llm-models`, langfuse:3000,
  comptech-otel 4317/4318, ingress VIP 10.50.0.28 + router pods :443/:80 (Keycloak). Verified: SSO + Langfuse reachable, internet blocked,
  all models healthy. **Add new model namespaces to this policy.**
* `litellm-ingress`: router, monitoring, same namespace → :4000. ⚠️ Ineffective while the namespace-wide
  `cis-baseline-allow-ingress` (allow-all, created by the CIS baseline work in 37 namespaces) exists — policies are additive.
* ESO → OpenBao egress: `../external-secrets/netpol-eso-to-openbao.yaml`.
## Compliance Operator 1.10.0
ScanSettingBinding `cis-compliance` (ocp4-cis, ocp4-cis-node) already existed. ocp4-cis: 217 PASS, 2 FAIL, 21 MANUAL;
node scans COMPLIANT. FAILs: `ocp4-cis-openshift-api-server-audit-log-path` (high), `ocp4-cis-scc-limit-container-allowed-capabilities` (medium).
No auto-remediation applied.
