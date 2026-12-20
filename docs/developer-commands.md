# Developer commands

Python 3.12 and [`uv`](https://docs.astral.sh/uv/) are required. Docker with Compose v2 is required for the image,
the dev stack and the backend tests.

```bash
uv sync --locked                               # install the locked dependencies (creates .venv)
uv run ruff check .                            # lint (src/, tests/, scripts/dev/; not scripts/agents/)
uv run ruff format --check .                   # format check; `uv run ruff format .` fixes it
uv run mypy                                    # mypy --strict on src/, tests/ and scripts/dev/ (set in pyproject.toml)
uv run pytest                                  # tests (strict markers, warnings are errors)
uv run python scripts/dev/audit.py             # dependency audit against audit-allowlist.toml; needs network
```

Run the service (uvicorn; settings from `BRAIN_*` variables, secrets only from files in `BRAIN_SECRETS_DIR`):

```bash
BRAIN_HTTP_PORT=8000 uv run python -m brain.api    # serves /healthz and /readyz on BRAIN_HTTP_HOST:BRAIN_HTTP_PORT
curl -s localhost:8000/healthz                     # {"status":"ok"}
```

Defaults: `BRAIN_HTTP_HOST=127.0.0.1` (set `0.0.0.0` in a container), `BRAIN_HTTP_PORT=8000`, `BRAIN_LOG_LEVEL=INFO`,
`BRAIN_SECRETS_DIR=/run/secrets`. Logs are one JSON object per line on stdout.

## Container image

```bash
docker build -t brain:dev .                    # multi-stage image from uv.lock (uv sync --locked --no-dev)
docker run --rm --read-only --tmpfs /tmp --user 12345:0 -p 8000:8000 brain:dev   # any user ID in group 0, read-only root
curl -fsS localhost:8000/healthz               # {"status":"ok"}
```

The runtime stage has no compiler, no `uv` and no `pip`. It runs as user `10001` with group 0, and the default command
is `python -m brain.api`. The image sets `BRAIN_HTTP_HOST=0.0.0.0` (the code default is `127.0.0.1`, which a published
port cannot reach); `BRAIN_HTTP_PORT` stays `8000`. The service writes nothing to disk. Secrets are read only from
files under `BRAIN_SECRETS_DIR` (default `/run/secrets`), never from environment variables.

## Dev stack (Docker Compose)

```bash
scripts/dev/make-dev-secrets.sh                  # random dev secrets in secrets/ (git-ignored); safe to run again
BRAIN_UID=$(id -u) docker compose up -d --wait   # brain, postgres, opensearch, s3; returns when all are healthy
docker compose down -v                           # stop and delete the stack's data
```

- `make-dev-secrets.sh` creates `secrets/postgres_password`, `s3_access_key`, `s3_secret_key` and `s3_config.json`
  (mode 0600, directory 0700) and keeps any file that already exists. Delete a file to rotate it. It prints nothing
  secret. Compose mounts these as `secrets:` files under `/run/secrets`.
- Compose does not change the owner of a mounted file, so `brain` runs as your own user ID (`BRAIN_UID`, group 0).
  Without `BRAIN_UID` it runs as `10001`, which cannot read your 0600 files.
- Services (all pinned to a version tag; ports are published on `127.0.0.1` only):
  `brain` 8000; `postgres` 16 on 5432 (user `brain`, database `brain`); `opensearch` 3.x single node on 9200 with the
  security plugin off (acceptable only because it is loopback-only); `s3` (SeaweedFS, Apache-2.0) on 8333. Each has a
  healthcheck and `brain` starts only when the other three are healthy.
- The dev stack is for local work only. Its credentials are generated on your machine, and the CI service containers
  use different, fixed synthetic ones.

## Backend tests against real services

```bash
BRAIN_UID=$(id -u) docker compose up -d --wait postgres opensearch s3
eval "$(scripts/dev/test-env.sh)" && uv run pytest
```

`scripts/dev/test-env.sh` prints `export` lines built from `secrets/` for the running dev stack; the output contains
secrets, so use it only with `eval`. The CI `ci` job sets the same variables for its throwaway service containers, using
fixed synthetic values (commented in `.github/workflows/ci.yml`). Backend tests skip when a variable is unset locally and
fail in CI (M01-3 adds the code that reads them).

| Variable | Meaning |
|---|---|
| `BRAIN_TEST_DATABASE_URL` | PostgreSQL connection URL for a database the tests may create and drop tables in |
| `BRAIN_TEST_OPENSEARCH_URL` | Base URL of an OpenSearch node the tests may create and delete indexes on |
| `BRAIN_TEST_S3_ENDPOINT` | Endpoint URL of the S3-compatible store (path-style requests) |
| `BRAIN_TEST_S3_ACCESS_KEY` | Access key for that store |
| `BRAIN_TEST_S3_SECRET_KEY` | Secret key for that store |

Agent framework:

```bash
python3 -m pytest scripts/agents/tests -q      # tests of the agent framework
python3 scripts/agents/schedule.py             # what the Orchestrator would do next
python3 scripts/agents/merge_gate.py <pr>      # whether a PR may merge
```

Optional guard: set `BRAIN_FORBIDDEN_TERMS` to a comma-separated list (case-insensitive) of terms that must never
appear in any tracked file or file name. `test_no_forbidden_references_anywhere` then fails if one does, and is
skipped when the variable is unset. Keep the list in your own environment, never in the repository.

```bash
BRAIN_FORBIDDEN_TERMS="term1,term2" python3 -m pytest scripts/agents/tests -q
```
