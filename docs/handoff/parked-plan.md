# Parked plan: the questions under "Waiting for the owner"

State on 26 December 2026 (UTC), written by the Architect `arch-533`. The user paused the project until
Monday 28 December, 20:05. **Nothing new starts before then**, and the coordinator's "go" for this plan is
taken back until then. The decisions and conditions below still stand.

Nothing of this plan exists on GitHub: no issue, no pushed branch, no pull request. No file is written.
`docs/` was read at main 976afcf, without running anything. What says "by the code" was not tried.

## To carry on

1. Wait for the coordinator's word: the pause is over, and #809 (`m05-25-git-history-work-files`) has merged.
   It changes the same files and brings M05-25, M05-26 and M12-106 to M12-108.
2. The item that removes one earlier revision is **M12-111** (given by `arch-643`, who keeps M12-109 and M12-110). They found no use of the other
   six keys in `agents/` or `docs/` on any branch on origin on 26 December; look again before the pull request.
3. One work-files pull request, branch `m10-19-parked-questions-work-files`. A local branch of that name
   exists at 976afcf with no commit of its own; merge origin/main into it first.
4. In it: seven work files, `agents/work-items.toml`, seven issues (`issue = N`), rows and milestone counts in
   `docs/status.md`, "Defaults taken", the shorter "Waiting for the owner", the spec amendment, the notes
   listed below, and `scripts/agents/tests/test_config.py` if the counts need it.
5. Run `scripts/agents/tests` and the merge-tree check before the push. The writer is the author, so another
   Architect reviews it. Report the number and SHA to the coordinator.

## The coordinator's seven conditions (shortened, except where quoted)

The list stands, all seven items, in one pull request. M07-16 and M07-17 go in: "The dated amendment says
'Taken by the Architect', that the owner was not asked about this point and can revisit it, what it costs (up
to 768 MiB) and what remains (code that survives in the service can read later files, unless the item closes
that). Never write that the owner approved it. Leave the role file as it is."

1. "Decided by me" entries do not vanish from `docs/status.md`. They go to "Defaults taken", one line each:
   the decision, the reason, where it can be changed. The owner can overrule any of them later.
2. Section 3 stays under "Waiting for the owner", one sentence each on what the platform does without it.
   No gate is touched.
3. M10-19 is strict by default. No token file: everybody is refused. An unreadable, empty, duplicate or
   malformed entry fails closed. No token in environment variables, logs, errors or metrics. Comparison in
   constant time. It says how a token is rotated and withdrawn, and how fast that takes effect. It uses
   M12-103's token lookup outside the request path, not a second one, and holds against M12-98's floods.
4. M07-15 may change what stored extractions mean. The work file says what happens to documents already
   extracted (a new extractor version and re-extraction, or not), and what that costs.
5. M01-12 takes the SHAs from our own CI log. The item checks each against the tag as far as it can be
   reached, and says so if it cannot. No change of version.
6. M12-111 deletes for good, so it follows the M13 plan's rules for permanent deletion: a count first, a
   confirmation in the console, off over MCP until switched on.
7. The plan says which items can run beside the core queue. `api`, `extraction` and `evaluation` looked free,
   so M10-19, M07-15 and M11-6 come first in the file, complete, startable once this merges.

## 1. Items

| Key | Lane | Item | Security-critical | When |
|---|---|---|---|---|
| M10-19 | `api` | callers of the read API and the reading MCP server sign in with a token file, one for each named service identity | yes (b, c) | first |
| M07-15 | `extraction` | a page without text is recorded as such and shown by coverage and `read` | no | now |
| M11-6 | `evaluation` | the scorecard runs end to end on a synthetic corpus | no | now |
| M01-12 | `infra` | GitHub Actions pinned to commit SHAs | no | when `ci.yml` is free |
| M07-16 | `extraction` | Office extraction as a service of its own, and its client in the worker | yes (c) | before the first real source and before M07-6 |
| M07-17 | `infra` | Compose and manifests for it: no secret, no volume, no way out; Tika moves into the same closed network | yes (c) | after M07-16 |
| M12-111 | `operations` | an operator removes the stored copy of one earlier revision | yes (a) | last |

### M10-19

- No spec amendment: section 5 already has "an adapter (token or OIDC, with a fake in tests)" and "an explicit
  service identity plus source scope". OIDC and signed-in users get no item until a deployment names a provider.
- Today `brain.api.__main__` and `brain.mcp.__main__` pass no authenticator, so every caller gets 401
  (`unconfigured`). The seam is `create_app(..., authenticator=)`.
- A module of its own (for example `brain.core.caller_tokens`) over `brain.core.shared_read.SharedRead` and
  `SingleThread`. The architecture rule `operator-token` lets only `brain.worker` import
  `brain.core.operator_token`. An operator token must never be accepted here.
- Pattern to follow in `operator_token.py`: 32 to 4096 characters, SHA-256 digests with
  `hmac.compare_digest`, nothing cached, so a new or removed token counts at the next request. A read still
  running can be shared; the work file states the resulting bound.
- To settle: `run_identity._caller` turns every authentication error into 401, and `AuthenticationUndecided`
  is recorded as `rejected`. Undecided should be 503 with an outcome of its own, and should not spend the
  client's allowance of failed attempts.
- Identities come from `brain.core.service_identities`; an unknown or disabled one gives 403. M12-85 (#698)
  already plans the command and MCP tools for them: no second item.
- Places: an optional secret in `deploy/base/api.yaml`, `mcp.yaml` and Compose; `PLATFORM_SECRET_NAMES`.
  Texts that say every caller is refused: `docs/status.md`, M10-1, M10-7, M12-37 (decision 6), M13-plan, the
  deployment README, ADR 0005.

### M07-15

- By the code, a page without text gives no element and no failure (`tika_xhtml.py`, `tika_blocks_calc.py`),
  so a scanned page is missing without a word.
- `PART_FAILURE_REASONS` (`document_policy.py`) is stored by index (`parts_place_calc.py`): a new reason goes
  at the end, never in between.
- The work file begins with a real scanned PDF through Tika, made by us and labelled synthetic. It settles how
  a truly blank page is told apart, and condition 4.

### M11-6

- The harness exists (M11-1). Missing: a retriever over the read API, the command, a CI job, and synthetic
  content of all five source types. Every hit resolves through `read`.
- The output says "synthetic" and never "pass" for spec section 7. A synthetic corpus shows nothing about real
  text. M11-4 later only swaps the corpus. A run with `scope_incomplete` counts as failed.

### M01-12

From "Download action repository" in our own CI log. Other GitHub repositories are refused to this session,
so none is checked against its tag.

- `actions/checkout@v4` (5 uses): `11d5960a326750d5838078e36cf38b85af677262`
- `actions/setup-python@v5` (4): `a26af69be951a213d495a4c3e4e4022e16d87065`
- `actions/upload-artifact@v4` (2): `ea165f8d65b6e75b540449e92b4886f43607fa02`

### M07-16 and M07-17

- Today Docling is a child process of the worker (`docling_*.py`), so code that breaks out has the worker's
  rights and secrets: decision 9 of the 2026-12-23 amendment in `docs/work/M07-5.md`.
- Cost: one container, up to 768 MiB while it works; one internal network in Compose; one deployment and one
  network rule on Kubernetes. The worker's limit of 1536 MiB stays about as it is.
- What remains: code that survives in the service can read later files, and the same holds for Tika. The item
  closes this or records it. A fresh container for each file probably does not work on Kubernetes, which delays
  restarts (its documentation, not tried).
- In Compose, Tika can reach the database, the store, Zoekt and the internet today.
- Extend `scripts/dev/check-compose-services.sh` and its test. Date the amendment on the day it is written.

### M12-111

- Earlier revisions of a live item are kept without end, and nothing can remove a single one. If a source
  rewrites its history to remove a secret, the old text stays here. Since M10-17 only those who could read it
  still can.
- Never the current revision. A command and an MCP tool (`tests/operations/test_operator_parity.py`).
- Read first: M13-plan on permanent deletion, M12-6, M12-29, #706, `src/brain/operations/purge*.py`.

### Beside the core queue

The lanes `api`, `extraction` and `evaluation` looked free on 26 December: check `agents/lanes.toml` and the
open pull requests again. M01-12 and M07-17 need shared files (`ci.yml`, `compose.yaml`). M12-111 waits its turn
in `operations`.

## 2. For "Defaults taken" (decided by the Architect, not by the owner)

- Callers sign in with token files. This also lifts the "later" in M12-85 and its row in `docs/status.md`.
- Office extraction gets a container of its own (amendment).
- The code search target stays without a size. A limit of 10,000 files would only make our own test easier.
  The next item that owns the guide adds the measured figures, repositories/files: 500/10,500 0.8 and 1.4 s;
  1,500/31,500 1.7 and 3.0 s; 3,000/63,000 3.6 and 7.2 s.
- New readers do not get older versions (M10-17).
- Earlier revisions of a live item: no automatic window; one at a time through M12-111.
- Denied content, or content without evidence, is never purged automatically.
- Confluence view rights and user state, Jira security-level holders and the anonymous setting: hidden until a
  documented interface exists.
- Share files left out of the full read: no.
- SCIP: the platform never runs a foreign build. `parse_scip` exists; nothing calls it.
- Each entry already marked "non-blocking, default taken": crawler defaults, politeness and web connector;
  file-share permission policy, SMB visibility, local roots, empty root and citation link; Confluence freshness
  window; egress proxy; operations defaults; renamed retired collection; retiring and syncs; console defaults;
  clicks for operating over MCP; job retention of 7 and 30 days, with `sync_runs` kept.
- To the follow-ups: the Git version of the raw-mode outcome, and the h11 report.
- The checks on a real Confluence or Jira (M06-1, M06-5) belong with M06-4 and M06-8.

## 3. Stays under "Waiting for the owner"

- **M06-4 (#71), M06-8 (#75):** Confluence and Jira are tested on hand-written fixtures only, so how a real
  server behaves is unknown. A stand-in of ours would repeat our own assumptions. The gate also covers
  accepting the vendor's terms.
- **M07-6 (#81):** a scanned page has no text; M07-15 makes that visible. Tesseract's language data are model
  weights too, so they fall under the same gate.
- **M11-2 (#113), and #111, #114, #115 behind it (M11-3, M11-4, M10-9):** search and scorecard work, but
  nothing is shown about quality on real text. The recorded public organisation of M05 is here too.
- **Purge window:** nothing is purged until it is set; removed content is invisible meanwhile.
- **Embedding model:** only the fake has been judged.
- **Repository licence:** none is chosen.
- **Branch protection:** `scripts/agents/merge_gate.py` is the only gate.

## Notes that then need a dated `###` under an existing `##`

M07-5, M10-7, M12-37, M12-85 and M13-plan, where they say that the owner must choose first.
