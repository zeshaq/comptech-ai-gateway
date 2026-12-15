# OpenShift Pipelines build

Builds the gateway's own data-plane image (`gateway/comptech/Dockerfile`) on cluster `ocp` and pushes to
`quay.apps.ocp.comptech-lab.com/zahid/comptech-ai-gateway` (tags: full sha, 10-char short sha, `latest`).

Changed on 15 December 2026 (`docs/comptech/plan-no-litellm-name.md`, task 2). Until then this pipeline built
the `Dockerfile` at the top of the repository: LiteLLM's full image, which holds the `enterprise/` code under
BerriAI's commercial licence and LiteLLM's admin screens. CLAUDE.md, rule 1, says never to ship anything under
`enterprise/`. Images pushed before that date were built that way.

The run now has four tasks:

1. **clone** the repository.
2. **prepare:** put the gateway's own list of what may enter the build (`gateway/comptech/Dockerfile.dockerignore`)
   in place as `.dockerignore`, since buildah reads only that name. Stop unless the list starts by letting nothing
   in, and unless the Dockerfile copies only `gateway/`, `litellm/`, `LICENSE` and `NOTICE`.
3. **build-push:** buildah builds `gateway/comptech/Dockerfile` and pushes it under the full commit.
4. **check-and-tag:** read the image back, list every layer, and stop if any path holds an `enterprise` or
   `litellm_enterprise` folder. Only then are the short and `latest` tags written. (A failed check leaves the
   image under its full-commit tag only.)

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
