# How agents build The Brain

The decision and its reasons are ADR 0002. This page is the working guide.

## The loop

The Orchestrator runs `/orchestrate` (`.claude/commands/orchestrate.md`):

```
schedule.py ──► prepare ───────────► Architect writes docs/work/<key>.md
     ▲      ├─► start ─────────────► Developer: branch <key>-<slug>, one PR ──┐
     │      ├─► fix ───────────────► Developer pushes a new commit ──────────┤
     │      ├─► review ────────────► Reviewer:  Agent review PASS|FAIL <sha>  │
     │      ├─► security-review ───► Security Reviewer: Security review ...   │
     │      ├─► integration-review ► Architect: Architect review PASS|FAIL    │
     │      └─► merge ─────────────► merge_gate.py --execute (squash, SHA-matched)
     └────────────────────────────── every report wakes the Orchestrator ◄────┘
```

A FAIL goes straight back to a Developer; nobody waits for the owner. A blocked item never stops unrelated items.

## Files

| File | Purpose |
|---|---|
| `.claude/agents/<role>.md` | Role instructions: architect, developer, reviewer, security-reviewer, explorer, verifier |
| `.claude/commands/orchestrate.md` | The Orchestrator's loop |
| `agents/models.toml` | Model and parallel limit per role; milestones in scope |
| `agents/work-items.toml` | One entry per pull request: key, issue, lane, dependencies, shared files, security tier, owner gate |
| `agents/lanes.toml` | Paths per lane; the shared files |
| `docs/work/<key>.md` | Scope and acceptance criteria of one item, written by the Architect before it starts |
| `scripts/agents/schedule.py` | What to do next, from GitHub state |
| `scripts/agents/ghstate.py` | Reads GitHub with `gh api` (REST) |
| `scripts/agents/reviews.py`, `verdicts.py`, `issues.py` | Pure gate rules, verdict parsing and issue-reference parsing |
| `scripts/agents/touched.py` | Which items a PR touches and whether it is security-critical (pure) |
| `scripts/agents/merge_gate.py` | Whether a PR may merge, and the merge itself |
| `scripts/agents/tests/` | Tests of the rules above, run in CI |

## Models

`agents/models.toml` sets each role's model. Security-critical items use `security_critical_model` for the Developer and Reviewer. The flag marks the item that makes or enforces an access, credential or trust-boundary decision, or supplies the permission evidence that decision is made from, or a leak suite, not every item near one (the rule is in `AGENTS.md`, "Security-critical"); it buys an extra review by the Security Reviewer (Opus), so it is used strictly. Since 2026-12-28 `security_critical_model` is Sonnet for both roles (ADR 0002, amendment). Pass the models you can actually spawn:

```bash
python3 scripts/agents/schedule.py --available opus,sonnet,haiku
```

If a role's model is missing, the item is reported as waiting and nothing else is used in its place. The Orchestrator records it under "Waiting for the owner"; only the owner approves a substitute, by changing `agents/models.toml`.

## Verdicts

Each verdict is one PR comment or review body whose first line is exactly one of:

```
Agent review (Sonnet): PASS 0123abcd…
Security review (Opus): FAIL 0123abcd…
Architect review (Opus): PASS 0123abcd…
```

The SHA is the full 40-character head commit reviewed. `<Model>` is the model class `agents/models.toml` gives the role for the PR's tier. Findings follow, blocking first, with file and line.

- A PASS counts only in exactly this format, with the full head SHA, from the model its role has for the tier. A PASS from another model is treated as no review.
- A FAIL fails closed. It is read after HTML entities are decoded and invisible or combining characters are removed, so obfuscated spellings still block. A FAIL naming the head from any login blocks. A verdict for an older head is ignored; a new head needs new reviews.
- Required checks are the GitHub Actions check runs `ci` and `pr-title`, latest attempt, at the exact head. A commit status or another app's check never satisfies them.
- The item is read from the branch name (`m02-3-content-store` is `M02-3`). Only when the branch carries no key (the bootstrap PR) is it read from a PR body line that is exactly `Work item: <KEY>` (case-insensitive, trailing spaces allowed); the branch key wins when both exist, and a line inside a sentence does not count.
- A work-file pull request, whose branch is exactly one or more item keys followed by `-work-files` (`m04-11-work-files`, `m12-1-m12-10-work-files`; the Architect's `prepare` step), merges acceptance criteria only. It is reviewed and merged like any other, but it never counts as its item merged (scheduler and gate) and a left-over branch never marks the item running; the gate's "already merged" rule does not apply to it (M02-17). A bookkeeping item's own branch, such as `m02-11-amend-work-files`, is not a work-file branch. Wider, for the merged set only (M02-18): a merged documentation pull request, whose title starts with `docs(work)`, `docs(status)`, `docs(adr)` or `docs:`, or whose branch is a key, any slug and `-work-files` (`m04-4-memory-amendment-work-files`) with no implementation title type, does not count as its item merged either, unless the item's own title in `agents/work-items.toml` is such a docs title (a bookkeeping item such as M02-11). An implementation title type (`feat`, `fix`, `test`, `refactor`, `perf`, `build`, `ci`, `chore`) always counts, whatever the branch.
- `merge_gate.py --trusted-authors a,b` ignores PASSes from other logins. By default any login counts, because agents act under the owner's identity.
- The gate cannot see an edited or deleted comment. Removing or editing a FAIL is a process violation the Orchestrator must not commit.
- The merge is a squash matched to the reviewed head (`sha` in the merge request): GitHub refuses it if the head moved. Never auto-merge, never an admin override.

## What a pull request is judged by

For every pull request, whatever its branch or title (`touched.judge`, used by the gate and the scheduler, M12-35), the keys are all of:

- the key of the branch (or of the `Work item:` line), and every key the branch name starts with (`m12-1-m12-10-work-files`);
- those of every changed `docs/work/<KEY>.md`: added, changed, removed or renamed, with both names of a renamed one;
- those of every entry of `agents/work-items.toml` that differs, as parsed values, between the merge base and the head.

The pull request is security-critical when any of these keys is. A flag on `main` is never lowered by the head; the head can raise one, and gives the flag of a key `main` does not know. The models come from `main`'s `agents/models.toml` alone. The head is data: it is read with `gh api` and parsed, never checked out or run.

In doubt the pull request is security-critical, and the gate prints why (`security-critical:` lines): the list of changed files is incomplete (GitHub gives at most 3,000) or unreadable; a file under `docs/work/` other than `README.md` is not named after a known item; a work-file or documentation pull request changes anything outside `docs/`, `agents/work-items.toml` and `scripts/agents/tests/`; or `agents/work-items.toml` is changed and cannot be read at the head and the merge base in the expected form. The gate also blocks when the head moved during these reads, and when one of the branch's keys, or a changed entry's, is an item of neither `main` nor the head. The issue rule uses the issue of the first key, from the head when `main` does not have the item yet.

An item is on `main` before its code: when the pull request's own key is not an item of `main`, the gate blocks, whatever the branch, title and reviews, unless the list of changed files is complete and every path (both names of a renamed file) is under `docs/` or `scripts/agents/tests/`, or is `agents/work-items.toml`.

## Issues

Every work item has a GitHub issue; its number is `issue` in `agents/work-items.toml`, and the Architect opens it when adding the item. The issue is the place to track an item; the TOML entry and `docs/work/<key>.md` stay the source of scope.

- **The rule.** A pull request may merge only if its body references an issue. Forms that count: `#123`, `GH-123`, `owner/repo#123` and `https://github.com/<owner>/<repo>/issues/123`. References to other repositories and the pull request's own number do not count.
- **`Closes #N` or `Part of #N`.** The final pull request of an item says `Closes #N` (GitHub closes the issue when it merges to `main`); every other pull request of the item says `Part of #N`. If an item ended with `Part of`, the Orchestrator closes the issue once the last pull request has merged.
- **Blocker.** No issue reference at all: the gate reports "pull request references no issue" and the scheduler prints `fix PR#n ... reason=no issue reference`. This needs only a body edit, not a new commit, so reviews already given stay valid.
- **Closing-keyword caveat.** A closing keyword (close, closes, closed, fix, fixes, fixed, resolve, resolves, resolved, optional colon, directly before the reference) on an issue other than the item's own would close unrelated work when it merges, so it blocks ("closes another issue"). Use `Part of` or `Refs` for other issues. A keyword before another repository's issue is ignored by the gate.
- **Warnings.** A body that references issues but not the item's own does not block. `merge_gate.py` prints `warning:` lines and the scheduler adds `warning=...` to the `merge` line; the Orchestrator checks the reference is intended before it merges.
- Any text counts, including code blocks, and the gate does not ask GitHub whether a number is an issue or a pull request.

## Parallel work

- `schedule.py` enforces the Developer cap (`parallel` in `agents/models.toml`) and the lane and shared-file rules below. The Orchestrator itself enforces the Reviewer pool (the Security Reviewer counts among them) and the Architect cap from `agents/models.toml`; the script does not.
- A Reviewer may be reused across pull requests, but never on one it wrote or fixed, and reads each diff afresh.
- Two items run together only if their lanes' paths do not overlap and they declare no common shared file.
- A lane with a FAIL or red CI starts nothing new until it is fixed.
- A branch of a pull request that was closed without merging counts as running until the branch is deleted; the Orchestrator deletes it when it sees the PR closed.
- Only milestones in `[scope] milestones` are started. The owner widens the scope.

## Lanes

`agents/lanes.toml` is the source. Each source connector has its own lane `connector/<id>`, so connectors are built in parallel. `cross` runs alone.

Shared files need a declaration and are owned by no lane. One running item holds each at a time. A running item holds every shared file it declares until its pull request is open; from then on it holds only the `held_until_merge` ones until merge or close. `concurrent` files (`docs/status.md`, `docs/developer-commands.md`) are never held; each pull request keeps every entry from both sides after merging `main`. In `docs/status.md` only the Architect's work-files pull requests change the long rows of the milestone table; every other pull request writes its own entry, after an earlier related one and not at the end of a list, and its item's row in the plan.
