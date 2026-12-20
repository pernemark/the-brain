# Status

Levels: **Not started** · **In progress** · **Implemented** (merged, tested on fakes and local stand-ins) · **Integration verified** and **Production ready** (the owner's only).

Agents update this file with every merge.

## Milestones

| Milestone | State | Evidence |
|---|---|---|
| M01 Foundations | In progress | M01-0 (bootstrap, PR #1) merged; M01-1 (Python tooling and CI) **Implemented**, see below; M01-2 to M01-5 not started |
| M02 Catalog and ingestion engine | Not started | |
| M03 Permissions | Not started | |
| M04 to M12 | Out of scope until the owner widens `agents/models.toml` | |

## Evidence

- **M01-1 Implemented** (Python 3.12 `uv` project, `ruff`, `mypy --strict`, `pytest`, dependency audit, `ci` job). Local, from a clean sync:
  `uv sync --locked` ok; `uv run ruff check .` and `uv run ruff format --check .` pass; `uv run mypy` (strict, from `pyproject.toml`) passes;
  `uv run pytest` 9 passed (strict markers, warnings are errors); `uv run python -m pytest scripts/agents/tests -q` 49 passed, 1 skipped;
  `uv run python scripts/dev/audit.py` reports no known vulnerabilities. A deliberate lint error, format error, type error, failing test, warning
  in a test, an incomplete allowlist entry, and an unreachable advisory service each exit non-zero (the audit fails closed). Not yet verified here:
  the `ci` job on GitHub runners (recorded on the PR).

## Waiting for the owner

- **Licence.** Which licence applies to the repository. Agents do not choose one.
- **Scope.** Widen `[scope] milestones` in `agents/models.toml` beyond M03 when ready.
- **Retention and purge windows** for copies of deleted or revoked items (D13).
- **Caller authentication.** Which caller-authentication mechanism a deployment uses (spec section 5).
- **Action pinning.** Pin GitHub Actions in workflows to commit SHAs (public repository); needs lookups outside this session's scope.
- **Branch protection.** Until it is enabled on `main`, `scripts/agents/merge_gate.py` is the only gate.

## Rulings

(none yet)
