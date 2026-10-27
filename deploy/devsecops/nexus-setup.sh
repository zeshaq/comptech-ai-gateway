#!/bin/sh
# Idempotent Nexus CE repo bootstrap. Usage: NEXUS_URL=... NEXUS_ADMIN_PASS=... sh nexus-setup.sh
set -u
N=${NEXUS_URL:-https://nexus.apps.ocp.comptech-lab.com}
c(){ curl -s -o /tmp/nx.out -w "%{http_code} $1 $2\n" -u "admin:$NEXUS_ADMIN_PASS" -H 'Content-Type: application/json' -X "$1" "$N/service/rest$2" ${3:+--data "$3"}; }
ST='"storage":{"blobStoreName":"default","strictContentTypeValidation":true}'
PX(){ echo "\"proxy\":{\"remoteUrl\":\"$1\",\"contentMaxAge\":1440,\"metadataMaxAge\":60},\"negativeCache\":{\"enabled\":true,\"timeToLive\":10},\"httpClient\":{\"blocked\":false,\"autoBlock\":true}"; }
c PUT /v1/security/anonymous '{"enabled":true,"userId":"anonymous","realmName":"NexusAuthorizingRealm"}'
c PUT /v1/security/realms/active '["NexusAuthenticatingRealm","DockerToken","rutauth-realm"]'
c POST /v1/repositories/pypi/proxy "{\"name\":\"pypi-proxy\",\"online\":true,$ST,$(PX https://pypi.org)}"
c POST /v1/repositories/pypi/group "{\"name\":\"pypi-group\",\"online\":true,$ST,\"group\":{\"memberNames\":[\"pypi-proxy\"]}}"
c POST /v1/repositories/npm/proxy "{\"name\":\"npm-proxy\",\"online\":true,$ST,$(PX https://registry.npmjs.org)}"
c POST /v1/repositories/npm/group "{\"name\":\"npm-group\",\"online\":true,$ST,\"group\":{\"memberNames\":[\"npm-proxy\"]}}"
c POST /v1/repositories/apt/proxy "{\"name\":\"apt-debian-proxy\",\"online\":true,$ST,$(PX http://deb.debian.org/debian),\"apt\":{\"distribution\":\"bookworm\",\"flat\":false}}"
c POST /v1/repositories/yum/proxy "{\"name\":\"yum-ubi9-proxy\",\"online\":true,$ST,$(PX https://cdn-ubi.redhat.com/content/public/ubi/dist/ubi9/9)}"
c POST /v1/repositories/cargo/proxy "{\"name\":\"cargo-proxy\",\"online\":true,$ST,$(PX https://index.crates.io/)}"
for r in dockerhub:https://registry-1.docker.io ghcr:https://ghcr.io cgr:https://cgr.dev redhat-access:https://registry.access.redhat.com; do
  n=${r%%:*}; u=${r#*:}; idx=REGISTRY; [ $n = dockerhub ] && idx=HUB
  c POST /v1/repositories/docker/proxy "{\"name\":\"docker-$n-proxy\",\"online\":true,$ST,$(PX $u),\"docker\":{\"v1Enabled\":false,\"forceBasicAuth\":false},\"dockerProxy\":{\"indexType\":\"$idx\"}}"
done
c POST /v1/repositories/docker/group "{\"name\":\"docker-group\",\"online\":true,$ST,\"docker\":{\"v1Enabled\":false,\"forceBasicAuth\":false,\"httpPort\":8082},\"group\":{\"memberNames\":[\"docker-dockerhub-proxy\",\"docker-ghcr-proxy\",\"docker-cgr-proxy\",\"docker-redhat-access-proxy\"]}}"
c GET /v1/repositories; cat /tmp/nx.out | tr ',' '\n' | grep '"name"'
