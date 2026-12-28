# ADR 0002: Agent framework

Status: accepted.

## Decision

Agents build the product. The owner decides the product, gives external approvals and holds the integration, production and legal gates.

- **Roles.** Orchestrator (the main session, no product code), Architect, Developer, Reviewer, Security Reviewer, Explorer, Verifier. Role files in `.claude/agents/`; model per role in `agents/models.toml`.
- **Unit of work.** One work item, one pull request, one branch `<key>-<slug>`, one worktree. Items are in `agents/work-items.toml` with acceptance criteria in `docs/work/<key>.md`.
- **Lanes.** Each item runs in a lane that owns paths. Overlapping lanes never run together. Shared files are held by one running item at a time.
- **Independent review.** Every PR is reviewed by a context that did not write it; security-critical PRs by a second, stronger reviewer; every PR by the Architect for integration. Verdicts are PR comments bound to the head SHA.
- **Merge gate.** `scripts/agents/merge_gate.py` opens only with green required checks, the required PASS verdicts from the right models at the current head and no FAIL. The merge is a squash matched to that head.
- **Limits.** Agents set **Implemented** only. Anything touching real company systems, accounts, credentials, production or the licence is the owner's.

## Reasons

Independent review at a pinned SHA catches what the author cannot see. Mechanical gates mean no agent can talk its way past a review. Lanes and shared-file holds let several Developers work without merge conflicts.

## Consequences

The owner can read `docs/status.md` for the state of every milestone and what waits for them. Widening the scope of what agents may start is a one-line change the owner makes in `agents/models.toml`.

## Amendments

**Amendment 2026-12-28 (M02-19): one review.** The owner: "do we need three reviews on everything. Normally one need a review and that is it. If it is security, then opus does the review. One review should be enough", and "I want you to tone down the usage of opus 5.6". This replaces the rules above on a second reviewer and on the Architect's review of every PR.

- Every pull request gets one review, `Agent review (<model>): PASS|FAIL <SHA>`: Sonnet, or Opus when security-critical. The merge gate asks for no other verdict. The Security Reviewer role is removed; its threat checklist and the Architect's integration checks are the Reviewer's.
- The Developer uses Sonnet on both tiers. The Architect (Opus) keeps work files, contracts, ADRs and amendments.
- Unchanged: a FAIL at the head blocks, under any of the three titles; a PASS counts at the exact head only; a new head needs a new review; green CI and no self-review.
- Given up: a second, independent pair of eyes on security-critical changes, and a separate, stronger integration review on every pull request.
