# Developer commands

Filled in by M01-1 and M01-4. Until then:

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
