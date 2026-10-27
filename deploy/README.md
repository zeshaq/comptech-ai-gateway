# Comptech AI Gateway – build & deploy (OpenShift `ocp`)

## Layout
| Path | What |
|---|---|
| `deploy/openshift/` | Live gateway manifests (Deployment, Service, Route, ServiceMonitor, `litellm-config` ConfigMap) for namespace `llm-gateway`. **Argo CD owns these.** Image is pinned by digest in `kustomization.yaml`. |
| `deploy/cd/` | CD: Tekton pipeline `comptech-ai-gateway-cd`, PipelineRun template, git poller CronJob, Argo CD Application. |
| `deploy/pipelines/` | Older build-only pipeline (`comptech-ai-gateway-build`), kept for ad-hoc image builds. |

Not managed by Argo (stay in the lab's `ocp-new/litellm/base.yaml`): namespace, Postgres + PVC, service account / RBAC, `litellm-secrets`, `quay-pull`, ConsoleLink.

## Flow
```
push to main ──(≤5 min)──> CronJob cd-git-poller (git ls-remote, read-only key)
   └─> PipelineRun comptech-ai-gateway-cd  (label cd.comptech-lab.com/sha=<sha10>, once per commit)
        clone → check-skip → buildah build+push :<full sha> → smoke-test (runs the built digest,
        /health/liveliness, /ui title "Comptech AI Gateway", Swagger title) → skopeo tag :<sha10>, :latest
        → bump-manifest: commit "cd: deploy <sha10> (<digest>) [skip ci]" to deploy/openshift/kustomization.yaml
          (write deploy key `tekton-cd-write`)
Argo CD app comptech-ai-gateway (openshift-gitops) auto-syncs deploy/openshift → rolls llm-gateway/litellm
```
* Bump commits (`cd: deploy …` / `[skip ci]`) are detected by `check-skip`, so there is no build loop.
* Builds run with `--jobs=1`, off GPU nodes (gpu-0/gpu-1) and masters.
* **Trigger choice:** polling, because GitHub can't reach the lab cluster for webhooks. If the cluster
  becomes reachable, a Tekton Triggers EventListener + GitHub webhook can replace the CronJob.

### Manual trigger
```
oc create -f deploy/cd/20-pipelinerun-cd.yaml          # or:
tkn pipeline start comptech-ai-gateway-cd -n comptech-ai-gateway-ci --use-pipelinerun <last-run>
tkn pipelinerun logs -f --last -n comptech-ai-gateway-ci
```
Pause / resume auto-deploy:
```
oc -n comptech-ai-gateway-ci patch cronjob cd-git-poller -p '{"spec":{"suspend":true}}'   # false to resume
```

## Secrets (never in git)
| Secret | Namespace | Purpose |
|---|---|---|
| `github-deploy-key` (`id_ecdsa`, `known_hosts`) | comptech-ai-gateway-ci | read-only GitHub deploy key (clone, poller) |
| `github-cd-write-key` (`id_ecdsa`, `known_hosts`) | comptech-ai-gateway-ci | write deploy key `tekton-cd-write` (bump commits only) |
| `quay-push` (dockerconfigjson) | comptech-ai-gateway-ci | robot `zahid+citest`, linked to SA `pipeline` (mount + pull) |
| `quay-pull` (dockerconfigjson) | llm-gateway | image pull, linked to SA `litellm` and `default` |
| `repo-comptech-ai-gateway` (label `argocd.argoproj.io/secret-type=repository`) | openshift-gitops | Argo CD repo creds (read-only key) |
| `litellm-secrets` | llm-gateway | master/salt key, DB password, SSO client secret (unchanged) |

Create them with `oc create secret … --from-file` from files kept off-repo (all ECDSA keys – the cluster is FIPS).
If you want them in git, use Sealed Secrets / External Secrets; plain Secrets must never be committed.

## One-time setup (already done on ocp)
```
oc label ns llm-gateway argocd.argoproj.io/managed-by=openshift-gitops
oc apply -f deploy/cd/10-pipeline-cd.yaml -f deploy/cd/30-poller.yaml
oc -n comptech-ai-gateway-ci create cm cd-pipelinerun-template --from-file=pipelinerun.yaml=deploy/cd/20-pipelinerun-cd.yaml
oc apply -f deploy/cd/40-argocd-application.yaml
```
Re-create the template ConfigMap whenever `20-pipelinerun-cd.yaml` changes.

## Rollback
**App only (same DB schema):** revert the bump commit and let Argo sync:
```
git revert <cd: deploy commit> && git push        # message contains [skip ci]? add it, so no rebuild
```
Or pin a previous digest in `deploy/openshift/kustomization.yaml` (`skopeo list-tags` / Quay UI show `:<sha10>` tags).
Emergency: `argocd app set comptech-ai-gateway --sync-policy none` (or suspend the poller) then
`oc -n llm-gateway rollout undo deploy/litellm`. Re-enable auto-sync afterwards, or Argo will self-heal back.

**Back to stock LiteLLM v1.106.4** (newer images run Prisma migrations, so restore the DB too):
1. Disable auto-sync on the Argo app and suspend the poller.
2. `oc -n llm-gateway scale deploy/litellm --replicas=0`
3. Restore the pre-cutover dump (kept off-cluster, e.g. `/workspace/backups/litellm-db-precutover-*.dump`):
   ```
   oc -n llm-gateway exec deploy/postgres -- sh -c 'dropdb litellm && createdb -O litellm litellm'
   oc -n llm-gateway exec -i deploy/postgres -- pg_restore -d litellm --no-owner --role=litellm < dump
   ```
4. `oc -n llm-gateway set image deploy/litellm litellm=ghcr.io/berriai/litellm:v1.106.4 ca-bundle=ghcr.io/berriai/litellm:v1.106.4`
   then scale back to 1 and check `/health/readiness`.

Take a fresh `pg_dump -Fc` before any deploy that bumps the upstream LiteLLM version.
