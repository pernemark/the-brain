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

## Database and migrations

The service reads PostgreSQL settings from `BRAIN_DATABASE_HOST` (default `127.0.0.1`), `BRAIN_DATABASE_PORT` (5432),
`BRAIN_DATABASE_NAME` (`brain`), `BRAIN_DATABASE_USER` (`brain`), `BRAIN_DATABASE_CONNECT_TIMEOUT`,
`BRAIN_DATABASE_POOL_MIN`/`BRAIN_DATABASE_POOL_MAX` and `BRAIN_MIGRATIONS_DIR` (default `migrations`). The password is only
the secret file `database_password` in `BRAIN_SECRETS_DIR`. Compose mounts the generated `postgres_password` file under that name.

```bash
uv run python -m brain.core.migrate upgrade              # apply pending migrations/NNNN_<slug>.sql (needs the secret and settings above)
uv run python -m brain.core.migrate upgrade --dir PATH   # another directory
```

The image carries `migrations/` (read-only, owned by root, readable by any user ID) at `/app/migrations`, which is the default
`BRAIN_MIGRATIONS_DIR` there. Against the Compose stack, run the same command from the image, with the stack's settings and
`database_password` secret (the stack must be up; `postgres` must be healthy):

```bash
BRAIN_UID=$(id -u) docker compose run --rm --no-deps brain python -m brain.core.migrate upgrade   # prints "applied 0001_base", then "up to date"
```

Migrations are forward-only, numbered from `0001` without gaps or duplicates, each applied once in its own transaction under a
PostgreSQL advisory lock, and recorded in `schema_migrations(version, name, checksum, applied_at)`. A changed, renamed or
missing applied file, a gap, a duplicate, or a pending file older than the latest applied one makes `upgrade` fail before it applies
anything. Never edit an applied file; add a new migration. A file must not contain its own `BEGIN` or `COMMIT`.
`/readyz` includes a `database` check (a fresh connection and `SELECT 1`, 3 s timeout) and is 503 while PostgreSQL is down.

Check `/readyz` against the Compose stack (the `brain` container needs the image from `docker compose build`; run migrations
first only if you want tables, `/readyz` needs none):

```bash
BRAIN_UID=$(id -u) docker compose up -d --wait && curl -fsS localhost:8000/readyz   # {"status":"ok","checks":{"database":"ok"}}
```

## Content store

Blobs (the copies of what sources hold) are stored content-addressed in an S3-compatible bucket (`brain.core.content_store`,
adapter `brain.core.s3_content_store`, in-memory `brain.testing.fake_content_store`). The object key is `sha256/<aa>/<hash>`
(lower-case hex SHA-256 of the bytes), so a blob never changes, and `content_objects` (migration `0004`) has one row per blob.
`ContentStore` has `put`, `get`, `exists` and `delete`; `get` checks the hash of what it read. Nothing calls `delete` yet:
purging is an owner retention decision (spec D13).

Settings: `BRAIN_CONTENT_STORE_ENDPOINT` (default `http://127.0.0.1:8333`; Compose sets `http://s3:8333`), `BRAIN_CONTENT_STORE_BUCKET`
(default `brain-content`) and `BRAIN_CONTENT_STORE_REGION` (default `us-east-1`). The credentials are only the secret files
`content_store_access_key` and `content_store_secret_key` in `BRAIN_SECRETS_DIR`; Compose mounts `s3_access_key` and `s3_secret_key`
under those names. The client uses path-style addressing and request and response checksums only when required. `/readyz` has a
`content_store` check (a fresh client and one `HeadBucket`, 3 s timeout).

```bash
python -m brain.core.s3_content_store ensure-bucket   # create the bucket if missing (Compose runs it once as the `s3-init` service)
```

Contract tests (`tests/core/test_content_store_contract.py`) run every criterion against the fake and the real store. The real store
needs `BRAIN_TEST_S3_ENDPOINT`, `BRAIN_TEST_S3_ACCESS_KEY` and `BRAIN_TEST_S3_SECRET_KEY` (the identity needs the admin role: each test
session creates and removes its own bucket) and the ledger needs `BRAIN_TEST_DATABASE_URL`.

## Job queue

Durable jobs live in PostgreSQL (`jobs`, migration `0005`, ADR 0001); there is no broker. `brain.core.jobs` is the queue
(`enqueue`, `lease`, `heartbeat`, `complete`, `fail`), `brain.core.retry_policy` the pure retry timing and `brain.core.worker` the loop
that leases jobs and dispatches them by kind to handlers (`async def handler(job)`).

- `enqueue(conn, kind, payload, idempotency_key)` returns the existing job's id when the key exists. `lease` takes the oldest due job
  with `FOR UPDATE SKIP LOCKED`; a lease that is not renewed expires and the job is leased again, so handlers must be idempotent (D8).
  `heartbeat`, `complete` and `fail` work only for the current holder (same worker, same attempt, lease not expired), else `LeaseLost`.
- A failed job runs again after an exponential backoff with deterministic jitter (30 s doubling to 1 h) until `max_attempts` (default 5),
  then it is `dead`. `last_error` is the exception's class name (or `no handler`), never its text, payload or traceback.
- Every time comes from an injected clock that returns exactly a `datetime` with `tzinfo` `timezone.utc`; tests never sleep.
- `worker.run(connect, handlers, stop_event, concurrency=1, ...)`: `connect` gives a connection per call (for example
  `Database.connection`); a handler holds none while it runs, but the heartbeat takes one for a statement every
  `heartbeat_seconds`, so concurrency is bounded by the pool (M02-5: `BRAIN_DATABASE_POOL_MAX // 2`). Setting `stop_event` stops leasing and lets running jobs finish;
  cancelling `run` cancels the handlers and re-raises `CancelledError`, and the job is leased again when its lease expires.

## Container image

```bash
docker build -t brain:dev .                    # multi-stage image from uv.lock (uv sync --locked --no-dev)
docker run --rm --read-only --tmpfs /tmp --user 12345:0 -p 127.0.0.1:8000:8000 brain:dev   # any user ID in group 0, read-only root
curl -fsS localhost:8000/healthz               # {"status":"ok"}
```

The runtime stage has no compiler, no `uv` and no `pip`. It holds only `/app/.venv` and `/app/migrations`. It runs as user `10001` with group 0, and the default command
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
  secret. Compose mounts these as `secrets:` files under `/run/secrets` (`brain` sees `postgres_password` as
  `database_password`). It never writes through a symlink: if `secrets/` or one of the four files is a symlink (or not a
  regular file) it exits non-zero naming the path, before writing anything, and leaves the link alone; new files are written
  to a temporary file in `secrets/` and renamed into place. Delete the link yourself if you want the script to create a file there.
- Compose does not change the owner of a mounted file, so `brain` runs as your own user ID (`BRAIN_UID`, group 0).
  Without `BRAIN_UID` it runs as `10001`, which cannot read your 0600 files.
- `BRAIN_UID=0` (what `$(id -u)` gives when you are root, or in some CI containers) runs `brain` as root. That drops the non-root
  property the image is built for. It is acceptable only for this local dev stack. The recommended way is a non-root user who owns
  `secrets/`; only that user's ID needs to read the 0600 files.
- Services (all pinned to a version tag; ports are published on `127.0.0.1` only): `s3-init` is a one-shot service that creates the
  content store bucket and exits 0; `brain` starts after it.
  `brain` 8000; `postgres` 16 on 5432 (user `brain`, database `brain`); `opensearch` 3.x single node on 9200 with the
  security plugin off (acceptable only because it is loopback-only); `s3` (SeaweedFS) on 8333. Each has a
  healthcheck and `brain` starts only when the other three are healthy. The licence (Apache-2.0) and maintenance statements about
  SeaweedFS, and the reasons against MinIO, are as understood when this was written, not re-verified; re-check them before anyone
  relies on them (for example before production, M12).
- The dev stack is for local work only. Its credentials are generated on your machine, and the CI service containers
  use different, fixed synthetic ones.
- Troubleshooting (issue #30): if `up` failed with "address already in use" for a published port, free the port, then run
  `docker compose down` (or `docker compose up -d --wait --force-recreate brain`) before `up` again. A plain second `up`
  can report `brain` healthy while publishing no port: `docker port <project>-brain-1` prints nothing and `curl localhost:8000/readyz`
  is refused. Another `up`, or `down` then `up`, recovers.

Checks that `compose-smoke` runs (all plain bash with `jq`, under `scripts/dev/`; each has a `test-*.sh` that you can run
without Docker):

```bash
scripts/dev/test-check-pinned-images.sh && scripts/dev/test-check-containers.sh && scripts/dev/test-make-dev-secrets.sh
docker compose config --images | scripts/dev/check-pinned-images.sh      # every image has a tag other than latest, or a digest
docker inspect $(docker compose ps -q) | scripts/dev/check-containers.sh  # the stack: ports on 127.0.0.1 only; no PASSWORD/SECRET/TOKEN/... variable
docker inspect <container> | scripts/dev/check-containers.sh --read-only # also: HostConfig.ReadonlyRootfs is true
scripts/dev/check-build-context.sh                                       # the build context holds no secrets/ or .env* file
```

`check-pinned-images.sh` treats a registry port as a port, not a tag: `localhost:5000/img` is unpinned, `registry.example:5000/team/img:1.2`
and `name@sha256:<digest>` are pinned. `check-containers.sh` allows a `*_FILE` variable that points under `/run/secrets` and nothing else
that matches the pattern; its message names the variable and never prints the value. `check-build-context.sh` plants sentinel files in
`secrets/` and as `.env.<random>`, builds `scripts/dev/context-probe.Dockerfile` (it copies the whole context) with the repository's
`.dockerignore`, and fails if a sentinel or any top-level entry outside the allow-list is in it.

## Backend tests against real services

```bash
BRAIN_UID=$(id -u) docker compose up -d --wait postgres opensearch s3
eval "$(scripts/dev/test-env.sh)" && uv run pytest
```

`scripts/dev/test-env.sh` prints `export` lines built from `secrets/` for the running dev stack; the output contains
secrets, so use it only with `eval`. The CI `ci` job sets the same variables for its throwaway service containers, using
fixed synthetic values (commented in `.github/workflows/ci.yml`). Backend tests skip when a variable is unset locally and
fail in CI (`brain.testing.services` reads them: a missing variable skips the test locally and fails it when `CI=true`).

Each test session gets a fresh database `brain_test_<random>` on that server with every migration applied, dropped at the end
(`brain.testing.postgres`; the URL's role needs `CREATEDB`). Tests use the `pg_conn` fixture (rolled back after each test), or
`empty_database_url` for a database of their own. The network guard (`brain.testing.netguard`) is installed from
`tests/conftest.py` for the whole run: it blocks every non-loopback `connect`, `connect_ex` and `sendto` with
`NetworkAccessBlocked`, never resolves names, and has no allowance for any host, so the `BRAIN_TEST_*` services must be
published on the loopback interface (the Compose stack and the CI service containers are). The socket guard sees Python sockets only (httpx, asyncio, `socket`); libpq (psycopg) opens its own, so it
cannot intercept PostgreSQL. Instead `services.database_url()` (used by every test connection built from
`BRAIN_TEST_DATABASE_URL`, and by `temporary_database` and `rolled_back_connection`) checks the URL first and raises
`NetworkAccessBlocked` unless every `host` and `hostaddr` is a loopback IP literal or an absolute Unix-socket directory; names and
`service` entries are blocked, `PGHOST`, `PGHOSTADDR` and `PGSERVICE` are checked too, and nothing is resolved. A PostgreSQL connection
built by hand from some other string is not checked, so take the URL from `services.database_url()`.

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
