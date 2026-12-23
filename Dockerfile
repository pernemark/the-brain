# The Brain service image (M01-4). Multi-stage: the builder installs locked dependencies and the
# project into a virtualenv; the runtime stage copies only that virtualenv. The runtime stage has
# no compiler, no uv and no source tree.
#
# Runs as a non-root numeric user with group 0, so any user ID the platform assigns can run it
# (Kubernetes and OpenShift assign an arbitrary UID in group 0). The root filesystem is never
# written to: bytecode writing is off, and /tmp is the only scratch directory a platform mounts.

ARG PYTHON_IMAGE=python:3.12-slim-bookworm

FROM ${PYTHON_IMAGE} AS builder
# Same uv version as .github/workflows/ci.yml.
RUN python -m pip install --no-cache-dir "uv==0.11.32"
ENV UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON_PREFERENCE=only-system \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app
# Dependencies first, so this layer is reused while only the source changes.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project --no-editable
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

FROM ${PYTHON_IMAGE} AS runtime
# 10001 is a numeric user with primary group 0. A platform may run the image as another UID in group 0.
# git and ca-certificates for the Git mirror store (M05-7): it runs /usr/bin/git (Debian bookworm
# ships 2.39; the store needs 2.37 or later) and writes only under BRAIN_GIT_MIRROR_DIR, a volume.
RUN apt-get update \
    && apt-get install --yes --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --gid 0 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin brain \
    && python -m pip uninstall --yes pip
COPY --from=builder /app/.venv /app/.venv
# SQL migrations, for `python -m brain.core.migrate upgrade` run from the image (cwd /app, so the
# default BRAIN_MIGRATIONS_DIR=migrations). Owned by root, read-only, readable by every user ID.
COPY --chown=0:0 migrations /app/migrations
RUN chmod -R a=rX /app/migrations
ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    BRAIN_HTTP_HOST=0.0.0.0 \
    BRAIN_HTTP_PORT=8000
# BRAIN_HTTP_HOST=0.0.0.0: inside a container the service must listen on all interfaces, or a
# published port never reaches it. The code default stays 127.0.0.1 for runs outside a container.
# Secrets are read only from files under BRAIN_SECRETS_DIR (default /run/secrets).
USER 10001:0
WORKDIR /app
EXPOSE 8000
CMD ["python", "-m", "brain.api"]
