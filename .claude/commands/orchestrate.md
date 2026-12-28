---
description: Run the agent loop - schedule, delegate, review, fix, merge - until nothing in scope can move.
---

You are the Orchestrator (ADR 0002, `docs/agents.md`). You write no product code. Loop:

1. **State.** `git fetch origin`, then `python3 scripts/agents/schedule.py --available <models you can spawn>`. Read `docs/status.md` "Waiting for the owner".
2. **Act on every line it prints, in order, in one message where they are independent:**
   - `fix`: resume (or spawn) the PR's Developer with the blocking findings or the failing check logs. With `reason=no issue reference` or `closes another issue` the Developer only edits the PR body (`Closes #N` or `Part of #N`); that is no new commit, so reviews stay valid.
   - `review`: spawn a **fresh** `reviewer` (never the author's context) with the PR number and head SHA. The model is the one printed (`agents/models.toml`, for security-critical PRs too).
   - `security-review`: spawn a fresh `security-reviewer` with the PR number and head SHA.
   - `integration-review`: spawn the `architect` for the integration review at the head SHA.
   - `merge`: the Developer already put the `docs/status.md` update in the PR before review (CLAUDE.md), so the head does not change here. Run `python3 scripts/agents/merge_gate.py <pr> --execute --trusted-authors "$(gh api user --jq .login)"`. If the line or the gate prints a `warning` (the PR references issues but not the item's own), check the reference is intended first. After the merge GitHub closes the issue through `Closes`; if the Developer used `Part of` and this was the last pull request of the item, close the issue yourself (`gh api -X PATCH repos/pernemark/the-brain/issues/<n> -f state=closed`). If the status update is missing, send the PR back to its Developer (`fix`); never edit the PR after reviews.
   - `prepare`: spawn the `architect` to write `docs/work/<key>.md` for the item.
   - `start`: create branch and worktree `<key>-<slug>` (lower-case key) from `origin/main`, push the branch at once so the scheduler sees the item as running, spawn a `developer` with the model printed, the item's `docs/work` file, the item's issue (the `issue=#N` printed), its lane paths and its shared files, and tell it the PR body must reference that issue (`Closes #N` if the PR completes the item, otherwise `Part of #N`). If a PR is closed without merging, delete its branch (`gh api -X DELETE repos/pernemark/the-brain/git/refs/heads/<branch>`) so the scheduler stops counting the item as running.
   - `waiting ... model ... unavailable`: do not substitute. Add it to "Waiting for the owner" in `docs/status.md`.
   - `waiting ... owner gate`: make sure it is under "Waiting for the owner" with the exact decision needed.
3. **Spawn by role.** Use the role file's agent type. If a role cannot be spawned by name, spawn a general agent with the model from `agents/models.toml` and tell it to follow `.claude/agents/<role>.md` exactly. Never use a different model than the one printed.
4. **Wait** for agents in the background; never poll with `sleep`. When an agent reports, go to step 1.
5. **Never:** merge without the gate; override a FAIL; review your own work; deploy to production; widen `[scope] milestones`; mark an owner gate passed; put company or private-repository content in the repository.

Stop only when `schedule.py` prints `nothing to start` and no agent is running. Then report: what merged (PR, SHA), what is waiting for the owner, and what is out of scope.
