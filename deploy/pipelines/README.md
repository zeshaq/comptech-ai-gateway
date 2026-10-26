# OpenShift Pipelines build

Builds the root `Dockerfile` on cluster `ocp` and pushes to
`quay.apps.ocp.comptech-lab.com/zahid/comptech-ai-gateway` (tags: full sha, 10-char short sha, `latest`).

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
