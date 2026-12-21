# AGENTS.md: how agents build The Brain

The Brain is a generic knowledge platform. You add sources (GitHub repositories, web sites, wikis, file shares, issue trackers). It syncs them on a schedule, extracts and indexes their content, keeps each source's permissions, and answers `search`, `related` and `read` with verifiable citations. Agents build it. The owner makes product decisions, gives external approvals and holds the integration, production and legal gates. Agents do the rest.

**[docs/spec.md](docs/spec.md) is the frozen specification.** If this file and the spec differ, the spec wins. Section and decision numbers (D3, M02) refer to it. A change to the spec is a dated amendment at its end, never an edit of the frozen sections.

Read before starting work: `docs/spec.md`, `docs/status.md`, `docs/adr/README.md`, then your work item.

The agent framework (roles, scheduling, merge gate) is ADR 0002 and [docs/agents.md](docs/agents.md); role files are in `.claude/agents/`.

## Unit of work: one work item, one pull request

- Every milestone (M01 to M12) is split into work items in `agents/work-items.toml`, one per pull request. An item has a key (`M02-3`), a lane, `depends`, a title and the decisions it implements.
- The Architect keeps `agents/work-items.toml` in step with the spec. Acceptance criteria are in `docs/work/<key>.md`, written by the Architect before the item starts.
- Every item has one GitHub issue, opened by the Architect when the item is added and recorded as `issue = N` in `agents/work-items.toml`. The scheduler prints it on the `start` line.
- A pull request implements one item. Its branch is `<key>-<slug>` in lower case (`m02-3-content-store`). Its body says how each acceptance criterion was tested. Use `.github/pull_request_template.md`.
- A pull request may merge only if its body references an issue: `Closes #N` in the final pull request of an item (GitHub then closes the issue on merge), `Part of #N` in any other. The rule is deliberately light: any issue reference counts, one to the item's own issue is only a warning when missing, but closing an issue other than the item's own blocks.
- Files many items need are changed by one open pull request at a time (`shared` in `agents/lanes.toml`): `pyproject.toml`, `uv.lock`, `compose.yaml`, `Dockerfile`, `.github/workflows/ci.yml`, `src/brain/config.py`, `migrations/`, `docs/adr/README.md`, `src/brain/worker/registry.py` and `src/brain/worker/connectors.py` (where every job handler and connector type is registered), this file.
- Migrations take the next free number when the pull request opens, and renumber if another merges first.
- A milestone is done when all its items are merged and its "done when" in the spec holds, with the evidence in `docs/status.md`.

**Security-critical** items (`security_critical = true`) get the most careful review: permissions, identity, credential handling, anything that decides who may see content, fetching of external URLs (SSRF), and the leak tests. An item is flagged if it makes or enforces the decision, or supplies the permission evidence that decision is made from, not because it sits near one. Precisely: (a) it decides or computes who may see content, or gathers the permission evidence a decision uses (a connector's `permissions()` and its permission-change detection, an authenticated endpoint that decides who sees source names or counts); (b) it handles credentials or secrets; (c) it is the trust-boundary code for untrusted external input (the guarded fetch layer, the Git mirror store, path containment, the run identity at the API or MCP edge); or (d) it is a leak suite. Code that only calls an already-guarded layer, parsers and pure transforms (XML only through `defusedxml`), contract-kit, fixture and container tests, ranking, result envelopes, index builds, job wiring, architecture-test items, reports over filtered queries, manifests, metrics without their own access control, rate limits that decide no access, and purge are not flagged; every pull request gets the Architect review anyway.

## Branches, commits and pull requests

- Branch per item: `<key>-<slug>`, created from `origin/main` in its own worktree.
- Commits, pull request titles and squash subjects follow Conventional Commits 1.0.0, under about 90 characters.
- Merge by squash only, and only when `ci` and `pr-title` are green on the reviewed head commit.

## Review

- Every pull request gets a review from a context that did not write it, recorded as a comment starting `Agent review (<model>): PASS <head SHA>` or `FAIL <head SHA>`, blocking findings first.
- Security-critical pull requests also get `Security review (<model>): PASS|FAIL <head SHA>`. Before merge, the Architect records `Architect review (<model>): PASS|FAIL <head SHA>`. `scripts/agents/merge_gate.py` checks all of them.
- A new head commit needs a new review.
- The author's own check, green CI or "looks fine" in chat is not a review.
- A `FAIL` is never overridden by an agent. Agents never submit an approving GitHub review.
- A human may merge on GitHub regardless; that is the owner's decision.

## Definition of done

Spec section 9 applies. In short:

- PostgreSQL, the object store, OpenSearch and the filesystem are tested for real, in containers.
- External services (GitHub, Atlassian, web sites) use recorded fakes, local stand-ins or a public sandbox. No test reaches the network.
- Agents set the status **Implemented** only. **Integration verified** and **Production ready** are the owner's.

## Code rules

Applies to `src/brain/`. Tests, migrations and docs are exempt from the line cap.

1. A source file has one responsibility and stays under about 300 lines.
2. A change to a file over 300 lines first moves one cohesive part out, in its own behaviour-neutral commit.
3. Pure rule modules (`*_policy.py`, `*_calc.py`) do no I/O.
4. Package boundaries follow ADR 0003: `connectors` talk to the core only through `brain.core.connector_api`, and no module outside `brain.permissions` decides who may see content. `tests/test_architecture.py` enforces both.
5. Every result that leaves the system carries its source link, revision, anchor and warnings (spec D4). Nothing returns content without a permission decision.
6. Unknown permission evidence means no access (spec D5). Fail closed.
7. Every external service is behind an adapter with a fake: storage (S3 API), embeddings (one HTTP interface), identity providers, source systems.
8. Python 3.12+, type-annotated, `ruff` and `mypy --strict` clean.

## Tests

- Backend tests run against real services given by `BRAIN_TEST_*` environment variables (`docs/developer-commands.md`). Without them they skip locally and fail in CI.
- Tests never reach the network. `src/brain/testing/netguard.py` blocks non-loopback connections.
- Fakes and synthetic or public fixtures only. No real company data, no real credentials.

## Secrets and data

- Secrets are files under `secrets/` locally and `/run/secrets` in containers. Never commit them; never put them in environment variables.
- `.env`, `.env.*` (except `.env.example`) and `secrets/` are ignored by git.
- Dependency advisories: upgrade first. An exception needs a dated entry with a reason in the audit allowlist.

## What agents must not do

- Connect to any real company system, add real credentials, or put real company content, names or hostnames in the repository.
- Create or change accounts or apps on external services (a GitHub App registration, for example), or enter live credentials.
- Add a new external service, a new runtime dependency on a hosted service, or infrastructure beyond spec section 4, without a spec amendment.
- Choose or change the repository licence.
- Mark an integration, production or legal gate as passed.
- Change `CLAUDE.md` or permission settings.
- Deploy to any production environment.

## Escalation

A genuine blocker (an owner decision, missing access, a legal question) goes under "Waiting for the owner" in `docs/status.md`. Independent work carries on meanwhile.
