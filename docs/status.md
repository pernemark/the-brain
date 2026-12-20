# Status

Levels: **Not started** · **In progress** · **Implemented** (merged, tested on fakes and local stand-ins) · **Integration verified** and **Production ready** (the owner's only).

Agents update this file with every merge.

## Milestones

| Milestone | State | Evidence |
|---|---|---|
| M01 Foundations | In progress | M01-0 (bootstrap, PR #1) merged; M01-1 (Python tooling and CI) **Implemented**; M01-2 (FastAPI service skeleton) **Implemented**, see below; M01-4 (container image, dev Compose stack, CI service containers) **Implemented**, see below; M01-3 and M01-5 not started; M01-6 (issue-linked work items) **Implemented**, see below; follow-up items from the M01-4 reviews: M01-7 (harden the M01-4 stack, issue #23) not started, M01-8 (work-file amendments, issue #24) **Implemented**, see below |
| M02 Catalog and ingestion engine | Not started | |
| M03 Permissions | Not started | |
| M04 to M12 | Out of scope until the owner widens `agents/models.toml` | |

## Tracking

Work items live in `agents/work-items.toml`; each is mirrored by one GitHub issue (`issue = N`), and every pull request must reference an issue (`Closes #N` or `Part of #N`) to merge (`docs/agents.md`, "Issues").

## Evidence

- **M01-1 Implemented** (Python 3.12 `uv` project, `ruff`, `mypy --strict`, `pytest`, dependency audit, `ci` job). Local, from a clean sync:
  `uv sync --locked` ok; `uv run ruff check .` and `uv run ruff format --check .` pass; `uv run mypy` (strict, from `pyproject.toml`) passes;
  `uv run pytest` 9 passed (strict markers, warnings are errors); `uv run python -m pytest scripts/agents/tests -q` 49 passed, 1 skipped;
  `uv run python scripts/dev/audit.py` reports no known vulnerabilities. A deliberate lint error, format error, type error, failing test, warning
  in a test, an incomplete allowlist entry, and an unreachable advisory service each exit non-zero (the audit fails closed). The `ci` job has run
  green on GitHub runners for PR #2 (https://github.com/pernemark/the-brain/pull/2).
- **M01-2 Implemented** (`brain.config` settings and secret files, `brain.core.log` JSON logging, `brain.core.health` readiness checks, `brain.api.app`
  with `/healthz` and `/readyz`, `python -m brain.api`). Local, from `uv sync --locked`: `uv run ruff check .` and `uv run ruff format --check .` pass;
  `uv run mypy` (strict) passes on 20 files; `uv run pytest` 63 passed; `uv run python -m pytest scripts/agents/tests -q` 49 passed, 1 skipped;
  `uv run python scripts/dev/audit.py` reports no known vulnerabilities. Negative tests: a secret in the environment is ignored; a missing, empty,
  non-UTF-8 or directory secret raises `MissingSecret` naming the file only; secret names with `/`, `\`, `..` or NUL are rejected; a sentinel secret
  never appears in `repr`, `str` or logged settings; request ids that are too long or contain other characters are replaced and cannot forge a log line;
  a raising readiness check returns 503 without exception text; an unhandled error returns a generic 500. `python -m brain.api` was started as a
  subprocess on a free loopback port, answered `/healthz`, and left its working directory empty. Not verified here: a read-only root filesystem and an
  arbitrary user ID in a container (M01-4); the `ci` job for this PR (recorded on the PR).
- **M01-4 Implemented** (`Dockerfile`, `.dockerignore`, `compose.yaml`, `scripts/dev/make-dev-secrets.sh`, `scripts/dev/test-env.sh`, the `compose-smoke` job and
  the `ci` service containers with the `BRAIN_TEST_*` variables). Verified locally with Docker 29 and Compose 5: `docker build` from `uv.lock` gives a multi-stage image
  whose runtime stage has no compiler, `uv` or `pip`; `docker run --read-only --tmpfs /tmp --user 12345:0 -p 8000:8000` answers `/healthz` 200 and cannot write to `/`;
  `docker compose up -d --wait` brought `brain`, `postgres` 16.16, `opensearch` 3.10.1 (single node) and `s3` (SeaweedFS 4.58) to healthy, including with `brain` run as
  a non-root user ID that owns the 0600 secret files, which it reads from `/run/secrets`; no secret is in any container's environment; the S3 store accepts the generated
  key and rejects anonymous and wrong-key requests; `make-dev-secrets.sh` is idempotent (identical checksums on a second run), 0600/0700, and `secrets/` is git-ignored;
  `test-env.sh` prints the five `BRAIN_TEST_*` variables for the running stack. Only GitHub runners verify: the `compose-smoke` and `ci` jobs (including the service
  containers' health and the `needs` ordering), recorded on the PR. Not verified: the image under a Kubernetes or OpenShift security context (M12).
  S3 store: SeaweedFS (Apache-2.0, actively released, `wget` for a healthcheck, file-based identities). Not MinIO (AGPL, maintenance mode, no maintained images).
- **M01-6 Implemented** (issue per work item, `scripts/agents/issues.py` reference parser, the merge-gate rule and warnings, `fix` and `start` scheduler lines, template and docs). Local: `python3 -m pytest scripts/agents/tests -q`, `uv sync --locked`, `uv run ruff check .`,
  `uv run ruff format --check .`, `uv run mypy`, `uv run pytest` (results in the pull request). Tests cover every reference form and false friends, the blockers (no reference, closes another issue), the pass with
  `Part of #N`, the warning for a PR that references only another issue, the `fix` and `start` lines, and issue integrity in the TOML. Not verified here: a live `merge_gate.py` run against a real pull request body (the PR itself is the first).
- **M01-8 Implemented** (work-file amendments after the M01-4 reviews: new item M01-7 with `docs/work/M01-7.md`; additive `### Amendments (M01-8)` subsections in `docs/work/M01-3.md` and
  `docs/work/M02-3.md` for the long-form secret mounts, short-lived readiness connections, store client settings and content-addressed blobs). Local: `python3 -m pytest scripts/agents/tests -q`
  passes with the two new items (shared files declared, issues unique, no cycles); `scripts/agents/schedule.py` runs. No product code changed.

## Waiting for the owner

- **Licence.** Which licence applies to the repository. Agents do not choose one.
- **Scope.** Widen `[scope] milestones` in `agents/models.toml` beyond M03 when ready.
- **Retention and purge windows** for copies of deleted or revoked items (D13).
- **Caller authentication.** Which caller-authentication mechanism a deployment uses (spec section 5).
- **Action pinning.** Pin GitHub Actions in workflows to commit SHAs (public repository); needs lookups outside this session's scope.
- **Branch protection.** Until it is enabled on `main`, `scripts/agents/merge_gate.py` is the only gate.

## Rulings

(none yet)
