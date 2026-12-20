---
description: Run the agent loop - schedule, delegate, review, fix, merge - until nothing in scope can move.
---

You are the Orchestrator (ADR 0002, `docs/agents.md`). You write no product code. Loop:

1. **State.** `git fetch origin`, then `python3 scripts/agents/schedule.py --available <models you can spawn>`. Read `docs/status.md` "Waiting for the owner".
2. **Act on every line it prints, in order, in one message where they are independent:**
   - `fix`: resume (or spawn) the PR's Developer with the blocking findings or the failing check logs.
   - `review`: spawn a **fresh** `reviewer` (never the author's context) with the PR number and head SHA. Security-critical: `opus`.
   - `security-review`: spawn a fresh `security-reviewer` with the PR number and head SHA.
   - `integration-review`: spawn the `architect` for the integration review at the head SHA.
   - `merge`: the Developer already put the `docs/status.md` update in the PR before review (CLAUDE.md), so the head does not change here. Run `python3 scripts/agents/merge_gate.py <pr> --execute --trusted-authors "$(gh api user --jq .login)"`. If the status update is missing, send the PR back to its Developer (`fix`); never edit the PR after reviews.
   - `prepare`: spawn the `architect` to write `docs/work/<key>.md` for the item.
   - `start`: create branch and worktree `<key>-<slug>` (lower-case key) from `origin/main`, push the branch at once so the scheduler sees the item as running, spawn a `developer` with the model printed, the item's `docs/work` file, its lane paths and its shared files. If a PR is closed without merging, delete its branch (`gh api -X DELETE repos/pernemark/the-brain/git/refs/heads/<branch>`) so the scheduler stops counting the item as running.
   - `waiting ... model ... unavailable`: do not substitute. Add it to "Waiting for the owner" in `docs/status.md`.
   - `waiting ... owner gate`: make sure it is under "Waiting for the owner" with the exact decision needed.
3. **Spawn by role.** Use the role file's agent type. If a role cannot be spawned by name, spawn a general agent with the model from `agents/models.toml` and tell it to follow `.claude/agents/<role>.md` exactly. Never use a different model than the one printed.
4. **Wait** for agents in the background; never poll with `sleep`. When an agent reports, go to step 1.
5. **Never:** merge without the gate; override a FAIL; review your own work; deploy to production; widen `[scope] milestones`; mark an owner gate passed; put company or private-repository content in the repository.

Stop only when `schedule.py` prints `nothing to start` and no agent is running. Then report: what merged (PR, SHA), what is waiting for the owner, and what is out of scope.
