#!/bin/sh
# Idempotent Nexus CE repo bootstrap + read-only CI account.
# Usage: NEXUS_URL=... NEXUS_ADMIN_PASS=... NEXUS_CI_USER=... NEXUS_CI_PASS=... sh nexus-setup.sh
# Anonymous read is OFF. Consumers authenticate as NEXUS_CI_USER (nx-readonly).
set -u
N=${NEXUS_URL:-https://nexus.apps.ocp.comptech-lab.com}
c(){ curl -s -o /tmp/nx.out -w "%{http_code} $1 $2\n" -u "admin:$NEXUS_ADMIN_PASS" -H 'Content-Type: application/json' -X "$1" "$N/service/rest$2" ${3:+--data "$3"}; }
ST='"storage":{"blobStoreName":"default","strictContentTypeValidation":true}'
PX(){ echo "\"proxy\":{\"remoteUrl\":\"$1\",\"contentMaxAge\":1440,\"metadataMaxAge\":60},\"negativeCache\":{\"enabled\":true,\"timeToLive\":10},\"httpClient\":{\"blocked\":false,\"autoBlock\":true}"; }
# Realms needed for Docker token + local auth
c PUT /v1/security/realms/active '["NexusAuthenticatingRealm","DockerToken","rutauth-realm"]'
# Read-only role (idempotent recreate)
c POST /v1/security/roles '{"id":"nx-readonly","name":"nx-readonly","description":"CI read-only","privileges":["nx-search-read","nx-repository-view-*-*-read","nx-repository-view-*-*-browse"]}'
# CI user
if [ -n "${NEXUS_CI_USER:-}" ] && [ -n "${NEXUS_CI_PASS:-}" ]; then
  c POST /v1/security/users "{\"userId\":\"$NEXUS_CI_USER\",\"firstName\":\"CI\",\"lastName\":\"Pull\",\"emailAddress\":\"ci@comptech-lab.com\",\"password\":\"$NEXUS_CI_PASS\",\"status\":\"active\",\"roles\":[\"nx-readonly\"]}"
  # Update password/roles if user already exists (change-password + roles)
  c PUT "/v1/security/users/$NEXUS_CI_USER" "{\"userId\":\"$NEXUS_CI_USER\",\"firstName\":\"CI\",\"lastName\":\"Pull\",\"emailAddress\":\"ci@comptech-lab.com\",\"status\":\"active\",\"roles\":[\"nx-readonly\"]}"
  c PUT "/v1/security/users/$NEXUS_CI_USER/change-password" "\"$NEXUS_CI_PASS\""
fi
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
# Anonymous read OFF (CI uses NEXUS_CI_USER)
c PUT /v1/security/anonymous '{"enabled":false,"userId":"anonymous","realmName":"NexusAuthorizingRealm"}'
c GET /v1/repositories; cat /tmp/nx.out | tr ',' '\n' | grep '"name"'
