# OpenShift Pipelines build

Builds the gateway's own data-plane image (`gateway/comptech/Dockerfile`) on cluster `ocp` and pushes to
`quay.apps.ocp.comptech-lab.com/zahid/comptech-ai-gateway`, with tags that all begin `gateway-`:
`gateway-<full commit>`, `gateway-<10-character commit>` and `gateway-latest`.

Changed on 15 December 2026 (`docs/comptech/plan-no-litellm-name.md`, task 2). Until then this pipeline built
the `Dockerfile` at the top of the repository: LiteLLM's full image, which holds the `enterprise/` code under
BerriAI's commercial licence and LiteLLM's admin screens. CLAUDE.md, rule 1, says never to ship anything under
`enterprise/`. Images this pipeline pushed before that date were built that way.

**This is only one of three pipelines.** The CD pipeline (`deploy/cd/`, which Argo CD uses to deploy
`llm-gateway`) and the DevSecOps pipeline (`deploy/devsecops/`) still build LiteLLM's full image, with the
`enterprise/` code and admin screens, into the same Quay repository: the CD pipeline from `Dockerfile`, the
DevSecOps pipeline from both `Dockerfile` and `Dockerfile.ubi`. The CD pipeline writes the plain `latest`
tag, which is why this pipeline's tags begin `gateway-`. On 17 December 2026 the owner decided to keep those two
building the full image (`deploy/README.md`, CLAUDE.md rule 1).

The run now has four tasks:

1. **clone** the repository.
2. **prepare:** put the gateway's own list of what may enter the build (`gateway/comptech/Dockerfile.dockerignore`)
   in place as `.dockerignore`, since buildah reads only that name. Stop unless the list starts by letting nothing
   in, and unless the Dockerfile copies only `gateway/`, `litellm/`, `LICENSE` and `NOTICE`: any `ADD` line, and
   any `COPY` line other than the expected ones (in any letter case, or continued onto a next line), stops it.
3. **build-push:** buildah builds `gateway/comptech/Dockerfile` and pushes it as `unchecked-<full commit>`. No
   `gateway-` tag names it yet.
4. **check-and-tag:** read the image back and list every layer with `check_layers.py`, which fails closed. It
   stops the run if a layer cannot be read in full (including a layer compressed with zstd, which it cannot read),
   if any path holds an `enterprise` or `litellm_enterprise` folder, or if the gateway's own files
   (`app/gateway/comptech/main.py`, `app/LICENSE`) are not found. Only then are the `gateway-<full commit>`,
   `gateway-<10 characters>` and `gateway-latest` tags written. A failed check leaves the image under its
   `unchecked-<full commit>` tag only, which nothing deploys; delete it in Quay.

This version has not yet run on the cluster: run it once and check that all four tasks pass.

Setup (secrets are created out-of-band, never committed):

```sh
oc apply -f 00-namespace.yaml
oc -n comptech-ai-gateway-ci create secret generic github-deploy-key \
  --from-file=id_ecdsa=<read-only ECDSA deploy key; cluster is FIPS, no ed25519> --from-file=known_hosts=<github known_hosts>
oc -n comptech-ai-gateway-ci create secret docker-registry quay-push \
  --docker-server=quay.apps.ocp.comptech-lab.com --docker-username='zahid+citest' --docker-password=<token>
oc -n comptech-ai-gateway-ci secrets link pipeline quay-push --for=pull,mount
oc apply -f 10-pipeline.yaml
oc create -f 20-pipelinerun.yaml
```
Runs avoid GPU and master nodes via nodeAffinity.
