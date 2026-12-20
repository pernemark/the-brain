# Developer commands

Python 3.12 and [`uv`](https://docs.astral.sh/uv/) are required. Service containers and `BRAIN_TEST_*` variables
are added by M01-4.

```bash
uv sync --locked                               # install the locked dependencies (creates .venv)
uv run ruff check .                            # lint (src/, tests/, scripts/dev/; not scripts/agents/)
uv run ruff format --check .                   # format check; `uv run ruff format .` fixes it
uv run mypy                                    # mypy --strict on src/, tests/ and scripts/dev/ (set in pyproject.toml)
uv run pytest                                  # tests (strict markers, warnings are errors)
uv run python scripts/dev/audit.py             # dependency audit against audit-allowlist.toml; needs network
```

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
