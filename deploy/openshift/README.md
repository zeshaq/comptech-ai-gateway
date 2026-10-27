# deploy/openshift
The Argo CD-managed manifests for the live gateway live in
https://github.com/zeshaq/comptech-ai-gateway-deploy (`openshift/`), not here: Argo CD could not fetch
this 1.4 GB fork within its timeouts, and a small config repo keeps CD bump commits out of app history.
See ../README.md for the full flow and rollback.
