# Comptech AI Gateway – DevSecOps pipeline

GitHub stays the source of truth. GitLab CE gets a read-only mirror and drives the security pipeline;
OpenShift Pipelines (Tekton) runs it; Quay stores images; RHACS gates them; OpenShift GitOps deploys
(see `deploy/README.md` for the CD/Argo part owned by `deploy/cd`).

```
GitHub zeshaq/comptech-ai-gateway (PRs/reviews here)
  └─(CronJob */5, read-only deploy key, shallow depth 20: lab→GitHub ≈40 KB/s)─> GitLab CE comptech/comptech-ai-gateway (main protected)
        └─ webhook (Push Hook main, Merge Request Hook) ─> EventListener route devsecops-hook.apps.ocp…
              └─ PipelineRun comptech-ai-gateway-devsecops (ns comptech-devsecops)
                   clone (from GitLab, in-lab) → [gitleaks | semgrep | trivy-fs] → buildah ×2 (Dockerfile, Dockerfile.ubi)
                   → unit tests inside the built image
                   → per image: Syft SBOM (+cosign attach) and cd-image-gate (RHACS, Trivy CRITICAL, cosign, all blocking)
                   → smoke test (/health/liveliness, UI + Swagger title) → tag :<sha10>-secure / :<sha10>-ubi
                   finally: commit status "devsecops" on GitLab
Tekton Chains (cluster-wide) signs every buildah image (cosign, ECDSA P-256) + in-toto provenance → Quay.
Builds pull through Nexus CE (npm, PyPI, cargo, Docker proxies).
```

## Components and where they run
| What | Where |
|---|---|
| GitLab CE 19.5.1 (no pull mirroring in CE) | https://gitlab.ocp.comptech-lab.com/comptech/comptech-ai-gateway |
| Mirror CronJob `github-to-gitlab-mirror` | ocp ns `comptech-devsecops` (`10-mirror-cronjob.yaml`) |
| Nexus Repository CE 3.97.2 (UBI image) | https://nexus.apps.ocp.comptech-lab.com, Docker: `nexus-docker.apps.ocp.comptech-lab.com` (ns `nexus`, 200Gi ontap-nas) |
| Pipeline / tasks / triggers | ns `comptech-devsecops` (`30-`, `31-`, `40-*.yaml`) |
| Webhook endpoint | https://devsecops-hook.apps.ocp.comptech-lab.com (lab-internal) |
| Images | `quay.apps.ocp.comptech-lab.com/zahid/comptech-ai-gateway:<sha>-dso` (upstream Dockerfile) and `:<sha>-ubi`. CD builds `:<sha>`, so the two pipelines never overwrite each other's tag |
| RHACS Central | https://central.apps.ocp.comptech-lab.com |

## Stages and tools
| Stage | Tool | Vendor | Blocking? |
|---|---|---|---|
| Orchestration | OpenShift Pipelines 1.24 (Tekton) + Triggers | Red Hat | – |
| Mirror | git CronJob (pipelines git-init image) | Red Hat image | – |
| Secret scan | Gitleaks 8.30 (new commits only, `gitleaks.toml`) | external | yes |
| SAST | Semgrep 1.181 (p/python, p/typescript, p/secrets; ERROR; new findings vs. baseline) | external | yes (on push with baseline) |
| Dependency vuln + license | Trivy fs 0.76 (uv.lock, package-lock), DB via Nexus ghcr proxy | external | no, report only. Lockfiles list packages the image never installs (other Python versions, dev groups, cookbook, litellm-rust), so the blocking checks run on the built image |
| Unit tests | pytest fast subset (`unit-tests.txt`) run inside the built image | – | yes |
| Build | buildah ClusterTask | Red Hat | yes |
| SBOM | Syft 1.55 (SPDX JSON, attached with cosign) | external (RHTPA not installed – see below) | no |
| Signing + provenance | Tekton Chains + cosign key (ECDSA P-256) | Red Hat (Chains); RHTAS not installed | – |
| Image vuln + policy gate | RHACS 5.0 `roxctl image scan` / `image check` in `cd-image-gate`, shared with CD | Red Hat | yes, any scan error also blocks |
| Image vuln (2nd opinion) | Trivy image | external | yes (CRITICAL; HIGH warn-only) |
| Registry + Clair scan | Quay 3.18 | Red Hat | – |
| Artifact proxy | Nexus Repository CE | external (no Red Hat equivalent) | – |
| Deploy | OpenShift GitOps (Argo CD) via digest bump | Red Hat | – |
| Commit status | GitLab API (`devsecops`) | – | – |

## Allowlists (reviewed, with expiry)
* `cve-allowlist.txt` – CVEs exempt from the RHACS fixable-critical gate (`CVE  reason  owner  review-by`).
* `trivyignore.yaml` – Trivy exceptions (statement + `expired_at`).
* `gitleaks.toml` – path allowlist for upstream fixtures; add `.gitleaksignore` fingerprints for single findings.
* RHACS policy exceptions are managed in RHACS (Policy → Exclusions).

## Nexus repositories
`pypi-proxy`→`pypi-group` (`/repository/pypi-group/simple`), `npm-proxy`→`npm-group`, `apt-debian-proxy`,
`yum-ubi9-proxy`, `cargo-proxy` (crates.io, used by Dockerfile.ubi via CARGO_REGISTRY), Docker proxies `docker-dockerhub-proxy`, `docker-ghcr-proxy`, `docker-cgr-proxy`,
`docker-redhat-access-proxy` → `docker-group` (connector :8082 behind route `nexus-docker`).
**Anonymous read is OFF.** CI uses the read-only `ci-pull` account (`nx-readonly`):
secret `nexus-ci` (username/password) and `nexus-pull` / `build-registries` (dockerconfig)
in `comptech-devsecops` and `comptech-ai-gateway-ci`. Pipelines set `PIP_NO_INPUT=1` so a
401 fails closed. Admin creds only in `/home/box/.secrets/nexus.env`; CI creds in
`nexus-ci.env`. Re-run `nexus-setup.sh` (with `NEXUS_CI_USER`/`NEXUS_CI_PASS`) to recreate
repos and keep anonymous disabled.
Limits: Wolfi `apk` has no Nexus CE format (upstream Dockerfile apk stays direct); `uv.lock` pins
`files.pythonhosted.org` URLs, so uv-based builds only partially use the PyPI proxy. npm (`NPM_REGISTRY`) and the
pip-based unit tests go fully through Nexus. The upstream `Dockerfile` is unchanged; only base images are redirected via `--build-arg`.

## UBI variant
`Dockerfile.ubi` (repo root): ubi9 builder, ubi9/nodejs-22 UI build, **ubi9/ubi-minimal** runtime, Python 3.12, RHEL OpenSSL (FIPS),
non-root uid 1001 / gid 0. Omits the optional LiteAdmin agent (`--web` mode). Built as `:<sha>-ubi`, scanned and smoke-tested
like the upstream image. Production stays on the upstream image unless Zahid decides otherwise.

## Secrets (never in git) – ExternalSecret-ready
| Secret | ns | keys | future OpenBao path (suggested) |
|---|---|---|---|
| `github-mirror-key` | comptech-devsecops | id_ecdsa, known_hosts | `kv/ci/github-mirror` |
| `gitlab-mirror-token` | comptech-devsecops | token (project token, write_repository, Maintainer) | `kv/ci/gitlab-mirror` |
| `gitlab-ci-token` | comptech-devsecops | token (project token, api+read_repository, Developer) | `kv/ci/gitlab-ci` |
| `gitlab-webhook` | comptech-devsecops | secretToken | `kv/ci/gitlab-webhook` |
| `quay-push` | comptech-devsecops | .dockerconfigjson (robot zahid+citest) | `kv/ci/quay-robot` |
| `build-registries` | comptech-devsecops + ci | Quay push + Nexus ci-pull dockerconfig (buildah workspace) | `kv/ci/build-registries` |
| `nexus-ci` | comptech-devsecops + ci | NEXUS_CI_USER, NEXUS_CI_PASS | `kv/ci/nexus-ci` |
| `nexus-pull` | comptech-devsecops + ci | dockerconfig for nexus-docker (imagePullSecrets) | `kv/ci/nexus-pull` |
| `rhacs-ci-token` | comptech-devsecops + ci | ROX_API_TOKEN, ROX_CENTRAL_ENDPOINT (role Continuous Integration) | `kv/ci/rhacs` |
| `signing-secrets` | openshift-pipelines | cosign.key/.password/.pub (Chains) | `kv/ci/cosign` |

Pipelines reference secrets only by name, so switching to the External Secrets Operator is a drop-in: create an
`ExternalSecret` per row with the same `target.name` (and `template.type: kubernetes.io/dockerconfigjson` for quay-push),
then delete the hand-made Secret. Public verification key: `cosign.pub` in this directory.

Verify a signature: `cosign verify --key deploy/devsecops/cosign.pub --insecure-ignore-tlog quay.apps.ocp.comptech-lab.com/zahid/comptech-ai-gateway@<digest>`

## Deploy gate (CD + DevSecOps)

A release is **blocked** when any of the following fail. HIGH findings warn only.

| Check | Where | Override |
|---|---|---|
| Fixable CRITICAL CVE (RHACS) or enforced build policy | `cd-image-gate` in CD and DevSecOps | `cve-allowlist.txt` |
| CRITICAL CVE (Trivy image) | `cd-image-gate` in CD and DevSecOps | `trivyignore.yaml` |
| Gitleaks secret finding | CD `gitleaks` (every commit since the live release) + DevSecOps `gitleaks` (push range) | `gitleaks.toml` / `.gitleaksignore` |
| Semgrep ERROR, DevSecOps failure | CD `devsecops-status` blocks unless the GitLab `devsecops` status is success. A missing token, a missing status or a 90 min timeout also block | rule baseline |
| Cosign signature verify | `cd-image-gate` in CD and DevSecOps (retries while Tekton Chains signs) | – |

`cve-allowlist.txt` and `trivyignore.yaml` stay the documented, reviewed overrides (reason + expiry).
roxctl needs `GRPC_ENFORCE_ALPN_ENABLED=false` (Central route is reencrypt).

## Lab network notes
Lab → GitHub is ~30–40 KB/s, so: the mirror is shallow (depth 20, no tags; gitaly has `receive.shallowUpdate=true`
in /etc/gitlab/gitlab.rb), pipelines clone from GitLab, Nexus routes have a 10 min timeout for cold blob fetches.

## Relation to CD (deploy/cd) – gate, not a second deploy path
`deploy/cd` (poller → `comptech-ai-gateway-cd` → bump in `zeshaq/comptech-ai-gateway-deploy` → Argo CD) is the only
deploy path. This pipeline never deploys; it publishes scanned/signed `:<sha10>-secure` and `:<sha10>-ubi` tags and a
GitLab commit status `devsecops` (success/failed) on the same commit sha. CD's gates (`deploy/cd/15-gate-tasks.yaml`)
enforce RHACS/Trivy/cosign on the CD-built digest, run Gitleaks over every commit since the live release, and require
the GitLab `devsecops` status to be success.
The poller walks the last 30 commits on main and builds the latest code commit (skips `[skip ci]` and
`cd: deploy ...`), so a later docs-only commit no longer blocks deploying an earlier UI/code change.
Docs-only commits: use `[skip ci]` (skips CD); `[skip devsecops]` skips this pipeline.
A skipped run reports `skipped` and any failed required task reports `failed`, so CD will not release that commit.
The UBI build and its gate are informational and do not change the reported status.

## Operate
```
oc apply -f deploy/devsecops/10-mirror-cronjob.yaml -f deploy/devsecops/20-nexus.yaml
oc apply -f deploy/devsecops/30-pipeline-devsecops.yaml -f deploy/devsecops/31-tasks.yaml -f deploy/devsecops/40-triggers.yaml
oc -n comptech-devsecops create job mirror-now --from=cronjob/github-to-gitlab-mirror     # mirror immediately
tkn pipelinerun logs -f --last -n comptech-devsecops
```
Skip the pipeline for a commit: put `[skip devsecops]` in the subject.

## Not installed (needs a new operator subscription – Zahid's call)
* **Red Hat Trusted Artifact Signer** (`rhtas-operator`, in catalog): keyless signing + Rekor transparency log. Today: Chains + key-based cosign.
* **Red Hat Trusted Profile Analyzer** (`rhtpa-operator`, in catalog): SBOM/VEX store and analysis. Today: Syft SBOMs attached to images.
Both are part of Red Hat Trusted Software Supply Chain (separate subscription).
- UBI variant: optional mirrors via UBI_MIRROR / CARGO_REGISTRY / NPM_REGISTRY / PIP_INDEX_URL build args.

