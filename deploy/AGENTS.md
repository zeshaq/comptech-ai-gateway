Every pod spec under `deploy/` (Deployments, StatefulSets, CronJobs, operator CRs such as OpenTelemetryCollector, PostgresCluster `backups.pgbackrest.jobs`, EventListener `resources.kubernetesResource`, Helm values, Tekton `podTemplate`) must carry a required node affinity with `node-role.kubernetes.io/gpu` `DoesNotExist`. The GPU nodes gpu-0 and gpu-1 have no taint, so anything without that rule can land on them

Most objects here are applied by hand (`oc apply`, `helm upgrade`), not by Argo CD. Before applying a file, compare it with the live object and bring the file up to date first, so the apply only carries the change you mean. The PostgresCluster files keep `BUCKET_PLACEHOLDER`, so change those clusters with a field-level `oc patch` and mirror the same change in the file

`deploy/devsecops/31-tasks.yaml` holds `image-gate` and `smoke-test`, which CAIDP's `data-platform-devsecops` pipeline also uses. Coordinate before changing them
