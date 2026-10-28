DevSecOps `prepare-nexus-auth` overwrites these files with Nexus `ci-pull` credentials during the pipeline build.
Placeholders stay empty in git so `Dockerfile.ubi` `COPY` always succeeds and local builds keep working without Nexus auth.
