# Handoff: continue the orchestration (written 2026-12-24, main at ee8d646)

Development was wound down on the owner's instruction so that another account can continue. No agent is running and no check-in is scheduled.

## Prompt to start the next session with

> You are the lead orchestrator for pernemark/the-brain (public repo). Read `docs/handoff.md` on branch `claude/sharp-carson-v7ka0o`, then CLAUDE.md, AGENTS.md and docs/status.md, and run `/orchestrate`. Do not stop to ask me; you solve problems and direct the agents. If I write in chat, answer briefly and carry on. Keep about five Developers running when there is work for them.

## Open pull requests: do these first

| PR | Item | Head | State | Needs |
|---|---|---|---|---|
| #502 | M12-24 purge metrics | 783c5b5 | `ci` green, merges cleanly | Agent (sonnet), Architect |
| #497 | M08-18 OpenSearch roles (security-critical) | 3708c6e | `ci` green, conflicts in `docs/status.md` | Developer merges main, then Agent, Security, Architect. They check the fix for the Security FAIL at 024fc8c and the decision 6 amendment |
| #501 | M04-27 evidence digest (security-critical) | 14ba69c | `ci` green, conflicts in `docs/status.md` | Developer merges main, then Agent, Security, Architect |
| #499 | M12-30 CI shards | 66fd1fa | **Not ready** | Criterion 3 is not shown: three timed CI runs of the final map, median per shard at most 12 min (`github` was 12.4 once). Check criterion 2 against a main run and fill in the PR body. Then Agent (sonnet), Architect |

Every push after a PASS needs new reviews. Merge only through the gate, from a checkout of the pull request's head:

```bash
python3 -I scripts/agents/merge_gate.py <pr> --execute --trusted-authors "$(gh api user --jq .login)"
```

## After those

The scheduler offers what comes next. Items added on 2026-12-24 and not started: M04-26 (after M04-27), M08-20 (after M08-18), M12-31 (same lane as M04-27). Review wording notes for M04-26 and M08-20: comment 8022364735 on #496.

## Waiting for the owner

See "Waiting for the owner" in `docs/status.md`. The scheduler waits on M06-4 (Confluence Data Center licence), M06-8 (Jira Data Center licence), M07-6 (Docling PDF and OCR model weights and licences) and M11-2 (benchmark corpus sources and licences). The retention and purge windows are still to be confirmed. All real-system, integration and production gates stay with the owner.

## For the next Architect work-files PR

- M07-11: amend criterion 2 (a text box never reaches Docling's table step, nothing is lost) and remove the matching note in `docs/status.md`.
- M04-25: a dated note on the deviations accepted in the #500 Architect review.
- M04-25 follow-up item: cap the bytes of descriptors one SMB group holds (about 1 GiB by calculation, not reproduced).
- M12-6 follow-up: the bucket check needs a work item. The M12 milestone row in `docs/status.md` is stale about M12-6 and M12-29.
- Test gaps, none blocking:
  - `src/brain/search/code_purge.py` (about line 73): a pending archive that is still whole is untested.
  - `src/brain/core/catalog/purge.py` (about line 140): removing the collection row lock turns no test red.
  - `src/brain/extraction/docling_word.py`: the `MemoryError` re-raise is untested; a partly read oversized table might get two loss records.
- Flaky tests with no item:
  - `tests/operations/test_purge_races.py::test_beside_every_other_writer[reconcile]` ("another purge is running"; an explicit unlock at the end of `execute` may fix it).
  - `tests/connectors/files` (`test_engine_keys.py` owner-only, `test_scan.py` `ListingFailed`); none seen since #486.
- The `compose-smoke` job failed on main at 38849dc with a "git mirror failed" log line; the cause was not looked into. CI of main at ee8d646 was not checked.

## Working practice that avoided trouble

- `gh api` (REST) only; `gh pr` and `gh repo clone` are refused in a cloud session.
- Tell every agent: never `git stash`, never force-push or rebase, never run git in the orchestrator's clone and check every `cd` before git, use its own uniquely named scratch directory and its own containers on free ports, remove them afterwards, leave no background work.
- The disk gets close to full with many OpenSearch containers. Remove containers that finished agents left; an agent may switch off the disk threshold in its own OpenSearch container only.
- A word starting with "fail" in a PASS comment reads as a FAIL to the gate.
- When one FAIL means the head will change, stop the other reviewers.
- `docs/status.md` is the usual merge conflict.
- The remote branch `m12-6-retention-purge` belongs to the closed #475 and is not needed; deleting it was refused from the session.
