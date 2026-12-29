# The Brain service image (M01-4). Multi-stage: the builder installs locked dependencies and the
# project into a virtualenv; the runtime stage copies only that virtualenv. The runtime stage has
# no compiler, no uv and no source tree.
#
# Runs as a non-root numeric user with group 0, so any user ID the platform assigns can run it
# (Kubernetes and OpenShift assign an arbitrary UID in group 0). The root filesystem is never
# written to: bytecode writing is off, and /tmp is the only scratch directory a platform mounts.

ARG PYTHON_IMAGE=python:3.12-slim-bookworm
# Apache Tika's image by digest (the index), for the stage `tika` below.
ARG TIKA_IMAGE=apache/tika:4.3.0@sha256:12c38d08541b5cfc5b2da7c1da8f561444fefed96a34ced42d3241c98f073864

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

# Tika with OCR (M07-6): `docker build --target tika`, which is what Compose builds. It is never the
# last stage, so that a build without a target stays the platform's. Tesseract and the language data
# of eng, swe, nor, dan and fin (osd comes with tesseract) at exact versions, the list of
# scripts/dev/tika-image/ and a test holds them equal. A version that the distribution has taken away
# fails the build; no other is taken. Tika, Tesseract and the language data are Apache-2.0.
FROM ${TIKA_IMAGE} AS tika
USER 0:0
RUN apt-get update \
    && apt-get install --yes --no-install-recommends \
        tesseract-ocr=5.5.0-1build1 \
        tesseract-ocr-dan=1:4.1.0-2build1 \
        tesseract-ocr-eng=1:4.1.0-2build1 \
        tesseract-ocr-fin=1:4.1.0-2build1 \
        tesseract-ocr-nor=1:4.1.0-2build1 \
        tesseract-ocr-osd=1:4.1.0-2build1 \
        tesseract-ocr-swe=1:4.1.0-2build1 \
    && rm -rf /var/lib/apt/lists/*
# One thread for Tesseract: the container has two CPUs and Tika waits for one page at a time.
ENV OMP_THREAD_LIMIT=1
# The upstream image's user.
USER 35002:35002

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
