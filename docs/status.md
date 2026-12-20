# Status

Levels: **Not started** · **In progress** · **Implemented** (merged, tested on fakes and local stand-ins) · **Integration verified** and **Production ready** (the owner's only).

Agents update this file with every merge.

## Milestones

| Milestone | State | Evidence |
|---|---|---|
| M01 Foundations | In progress | M01-0 (bootstrap, PR #1) merged; M01-1 to M01-5 not started |
| M02 Catalog and ingestion engine | Not started | |
| M03 Permissions | Not started | |
| M04 to M12 | Out of scope until the owner widens `agents/models.toml` | |

## Waiting for the owner

- **Licence.** Which licence applies to the repository. Agents do not choose one.
- **Scope.** Widen `[scope] milestones` in `agents/models.toml` beyond M03 when ready.
- **Retention and purge windows** for copies of deleted or revoked items (D13).
- **Caller authentication.** Which caller-authentication mechanism a deployment uses (spec section 5).
- **Action pinning.** Pin GitHub Actions in workflows to commit SHAs (public repository); needs lookups outside this session's scope.
- **Branch protection.** Until it is enabled on `main`, `scripts/agents/merge_gate.py` is the only gate.

## Rulings

(none yet)
