# Handoff: the state of the orchestration (26 December 2026, main at d41fb49)

A snapshot, kept on this branch only and not for merging. The user paused the work until Monday 28 December, 20:05 (taken as Swedish time). Nothing runs until then; nothing new was started.

## Prompt to start the next session with

> You are the lead orchestrator for pernemark/the-brain (public repo). Read `docs/handoff.md` on branch `claude/hopeful-einstein-rd8jl5` and the files in `docs/handoff/`, then CLAUDE.md, AGENTS.md and docs/status.md, and run `/orchestrate`. Do not stop to ask me; you solve problems and direct the agents. If I write in chat, answer briefly and carry on. Keep about five Developers running when there is work for them.

## Open

#809 (3eeedfa) and #810 (d41fb49) merged on 26 December. One pull request is open:

| Work | State |
|---|---|
| #813, M12-96 (issue #765), rights when a retired collection comes back, branch `m12-96-retired-rights` | f4251ec, main taken in, CI started, not looked at. No review yet: it needs fresh Agent, Security and Architect reviews (not by the Architect who planned it), then the merge gate. For the Architect: writing the collection also updates its copy in `coverage_items`, which was not in the ruling |

## After the pause

First #813. Then:

- Lane core, in this order: M12-96, M12-99, M05-24, M12-100, M12-104, M12-106, M12-107, M12-108, M05-26. M12-105 after M12-104. M05-25 can start at once beside them.
- Lane operations: M13-18 (can start at once), M13-39, M13-25, M13-33, M12-85, M13-24 last. Then the verifications of M12 and M13.
- One work-files pull request from `parked-plan.md` (seven items), reviewed by an Architect who did not write it. Then M10-19, M07-15 and M11-6 can start.
- One work-files pull request for M12-109 (`leaving-clients.md`).
- `notes.md`: findings of reviews for the next work files and Developers. Entries that were taken in elsewhere may still be there: check against main first.

## Files in `docs/handoff/`

- `rules.md`: the rules every agent of the session was given. Paths under `/home/user/wt` are of the old machine.
- `parked-plan.md`, `leaving-clients.md`, `notes.md`: see above. `release-notes.md`: what an operator should know, by pull request.
- `m12-98-wording.patch`: corrected wording, not applied yet.
- `probes/`: models and test programs for the core items on permissions, synthetic data only, not part of the product.

## Advice given to the user

- Updating is possible: `migrate upgrade` first and a full reconcile afterwards if the version is from before #795; `python -m brain.operations.database_roles apply` once; reload open console pages.
- Ports on a trusted network, rate limits of the read API on, no real company content before M12-96, M12-100 and M12-104 (GitHub also M05-25, M05-26, M12-106, M12-107, M12-108).

## What stays with the owner

The user is not asked for anything; the strict default stands. Agents still do not accept licences, create accounts, approve texts or models of others, or mark integration, production or legal gates: M06-4, M06-8, M07-6, M11-2.
