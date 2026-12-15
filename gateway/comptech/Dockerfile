# Comptech AI Gateway: data-plane-only image, built without enterprise/.
# Build from the repository root:
#   docker build -f gateway/comptech/Dockerfile -t comptech-gw:<commit> .
# Pins: base images by digest, system packages in apk-packages.txt,
# Python packages (with hashes) in requirements.txt, made from uv.lock.
ARG BASE_IMAGE=cgr.dev/chainguard/wolfi-base@sha256:360896efb0753a5701c48f860e17130c205eae5a264797aa3e7ea126ee2923a7
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.11.7@sha256:240fb85ab0f263ef12f492d8476aa3a2e4e1e333f7d67fbdd923d00a506a516a

FROM $UV_IMAGE AS uvbin

# ---------- Builder: the Python packages ----------
FROM $BASE_IMAGE AS builder
USER root
COPY gateway/comptech/apk-packages.txt /tmp/apk-packages.txt
RUN apk add --no-cache $(cat /tmp/apk-packages.txt)
COPY --from=uvbin /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=0 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_HTTP_TIMEOUT=120 \
    UV_HTTP_RETRIES=5
COPY gateway/comptech/requirements.txt /tmp/requirements.txt
# Wheels only: nothing is compiled, so no compiler is needed. Downloads have
# failed now and then on this server, so the install is tried up to three times;
# the hashes make every attempt install exactly the same files.
RUN uv venv --python /usr/bin/python3.13 /app/.venv && \
    for i in 1 2 3; do \
      uv pip install --python /app/.venv/bin/python --require-hashes --no-deps \
          --only-binary :all: -r /tmp/requirements.txt && break; \
      [ $i = 3 ] && { echo "package install failed after 3 tries" >&2; exit 1; }; \
      echo "package install failed, trying again" >&2; \
    done
COPY litellm /app/litellm
COPY gateway /app/gateway
RUN /app/.venv/bin/python -m compileall -q --invalidation-mode unchecked-hash /app/litellm /app/gateway

# ---------- Runtime ----------
FROM $BASE_IMAGE AS runtime
USER root
COPY gateway/comptech/apk-packages.txt /tmp/apk-packages.txt
RUN apk add --no-cache $(cat /tmp/apk-packages.txt) && rm /tmp/apk-packages.txt
COPY --from=builder /app /app
# LiteLLM's MIT licence ("Copyright (c) 2023 Berri AI") and our notice, unchanged: the MIT licence
# requires the notice to go with every copy of the software.
COPY LICENSE NOTICE /app/
# Readable by any user: OpenShift runs images as an arbitrary user ID in group 0.
# /records: where the file record keeper writes (mount a volume there); writable by the
# gateway's user and by group 0, for an arbitrary user ID.
RUN chmod -R a+rX /app && mkdir -p /records && chown 65532:0 /records && chmod 0770 /records

# Offline settings from BRANDING.md, lazy routes registered at start-up, and
# LITELLM_MODE=PRODUCTION so LiteLLM never reads a .env file.
# The guard (gateway/comptech/guard.py) refuses to start if any is not true.
ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONPATH="/app" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/home/nonroot \
    CONFIG_FILE_PATH=/app/gateway/comptech/config.yaml \
    LITELLM_OFFLINE_MODE=true \
    LITELLM_LOCAL_MODEL_COST_MAP=true \
    LITELLM_LOCAL_BLOG_POSTS=true \
    LITELLM_DISABLE_LATEST_RELEASE_CHECK=true \
    LITELLM_TELEMETRY_DISABLED=true \
    LITELLM_DONT_SHOW_FEEDBACK_BOX=true \
    LITELLM_DISABLE_LAZY_ROUTES=true \
    LITELLM_MODE=PRODUCTION

WORKDIR /app
USER 65532:65532
EXPOSE 4000/tcp
ENTRYPOINT ["/app/.venv/bin/python", "-m", "uvicorn", "gateway.comptech.main:app"]
# Python's own event loop: uvloop opens connections out of sight of the connection check (egress.py).
# --timeout-graceful-shutdown: calls still running after 20 seconds of a stop get a "gateway_stopped"
# final record; give the container platform a stop grace period of at least 40 seconds.
CMD ["--host", "0.0.0.0", "--port", "4000", "--loop", "asyncio", "--timeout-graceful-shutdown", "20"]
