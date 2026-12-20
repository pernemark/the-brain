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

Run the service (uvicorn; settings from `BRAIN_*` variables, secrets only from files in `BRAIN_SECRETS_DIR`):

```bash
BRAIN_HTTP_PORT=8000 uv run python -m brain.api    # serves /healthz and /readyz on BRAIN_HTTP_HOST:BRAIN_HTTP_PORT
curl -s localhost:8000/healthz                     # {"status":"ok"}
```

Defaults: `BRAIN_HTTP_HOST=127.0.0.1` (set `0.0.0.0` in a container), `BRAIN_HTTP_PORT=8000`, `BRAIN_LOG_LEVEL=INFO`,
`BRAIN_SECRETS_DIR=/run/secrets`. Logs are one JSON object per line on stdout.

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
