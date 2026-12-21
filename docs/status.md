# Status

Levels: **Not started** · **In progress** · **Implemented** (merged, tested on fakes and local stand-ins) · **Integration verified** and **Production ready** (the owner's only).

Agents update this file with every merge.

## Milestones

| Milestone | State | Evidence |
|---|---|---|
| M01 Foundations | **Implemented** | Verifier run on main 42702b4: `Verification: PASS`, see "M01 Implemented" below; M01-0 (bootstrap, PR #1) merged; M01-1 (Python tooling and CI) **Implemented**; M01-2 (FastAPI service skeleton) **Implemented**, see below; M01-4 (container image, dev Compose stack, CI service containers) **Implemented**, see below; M01-3 (database layer, migrations, real-PostgreSQL test harness, network guard) **Implemented**, see below; M01-5 (architecture tests) **Implemented**, see below; M01-6 (issue-linked work items) **Implemented**, see below; follow-up items from the M01-4 reviews: M01-7 (harden the M01-4 stack, issue #23) **Implemented**, see below, M01-8 (work-file amendments, issue #24) **Implemented**, see below; M01-9 (work-file amendments after M01 verification and the M02-1 reviews, issue #31) **Implemented**, see below |
| M02 Catalog and ingestion engine | In progress | M02-1 (catalog schema, issue #10) **Implemented**, see below; M02-2 (connector API and contract test kit, issue #11, PR #33, a7e821f) **Implemented**, see below; M02-3 (content store, issue #13, PR #38, f28a04d) **Implemented**, see below; M02-7 (contract-kit gaps from the M02-2 reviews, issue #34, PR #42) **Implemented**, see below; M02-8 (work-file amendments after the M02-2 reviews, issue #35) **Implemented**, see below; M02-9 (work-file amendments after the M03-1 and M02-3 reviews, issue #39) **Implemented**, see below |
| M03 Permissions | In progress | M03-1 (principal subjects, identity adapters and service identities, issue #12, PR #37, 615b4e9) **Implemented**, see below; M03-2 (effective-permission evaluation, issue #17, PR #41) **Implemented**, see below |
| M04 to M12 | Out of scope until the owner widens `agents/models.toml` | |

## Tracking

Work items live in `agents/work-items.toml`; each is mirrored by one GitHub issue (`issue = N`), and every pull request must reference an issue (`Closes #N` or `Part of #N`) to merge (`docs/agents.md`, "Issues").

## Evidence

- **M01-1 Implemented** (Python 3.12 `uv` project, `ruff`, `mypy --strict`, `pytest`, dependency audit, `ci` job). Local, from a clean sync:
  `uv sync --locked` ok; `uv run ruff check .` and `uv run ruff format --check .` pass; `uv run mypy` (strict, from `pyproject.toml`) passes;
  `uv run pytest` 9 passed (strict markers, warnings are errors); `uv run python -m pytest scripts/agents/tests -q` 49 passed, 1 skipped;
  `uv run python scripts/dev/audit.py` reports no known vulnerabilities. A deliberate lint error, format error, type error, failing test, warning
  in a test, an incomplete allowlist entry, and an unreachable advisory service each exit non-zero (the audit fails closed). The `ci` job has run
  green on GitHub runners for PR #2 (https://github.com/pernemark/the-brain/pull/2).
- **M01-2 Implemented** (`brain.config` settings and secret files, `brain.core.log` JSON logging, `brain.core.health` readiness checks, `brain.api.app`
  with `/healthz` and `/readyz`, `python -m brain.api`). Local, from `uv sync --locked`: `uv run ruff check .` and `uv run ruff format --check .` pass;
  `uv run mypy` (strict) passes on 20 files; `uv run pytest` 63 passed; `uv run python -m pytest scripts/agents/tests -q` 49 passed, 1 skipped;
  `uv run python scripts/dev/audit.py` reports no known vulnerabilities. Negative tests: a secret in the environment is ignored; a missing, empty,
  non-UTF-8 or directory secret raises `MissingSecret` naming the file only; secret names with `/`, `\`, `..` or NUL are rejected; a sentinel secret
  never appears in `repr`, `str` or logged settings; request ids that are too long or contain other characters are replaced and cannot forge a log line;
  a raising readiness check returns 503 without exception text; an unhandled error returns a generic 500. `python -m brain.api` was started as a
  subprocess on a free loopback port, answered `/healthz`, and left its working directory empty. Not verified here: a read-only root filesystem and an
  arbitrary user ID in a container (M01-4); the `ci` job for this PR (recorded on the PR).
- **M01-4 Implemented** (`Dockerfile`, `.dockerignore`, `compose.yaml`, `scripts/dev/make-dev-secrets.sh`, `scripts/dev/test-env.sh`, the `compose-smoke` job and
  the `ci` service containers with the `BRAIN_TEST_*` variables). Verified locally with Docker 29 and Compose 5: `docker build` from `uv.lock` gives a multi-stage image
  whose runtime stage has no compiler, `uv` or `pip`; `docker run --read-only --tmpfs /tmp --user 12345:0 -p 8000:8000` answers `/healthz` 200 and cannot write to `/`;
  `docker compose up -d --wait` brought `brain`, `postgres` 16.16, `opensearch` 3.10.1 (single node) and `s3` (SeaweedFS 4.58) to healthy, including with `brain` run as
  a non-root user ID that owns the 0600 secret files, which it reads from `/run/secrets`; no secret is in any container's environment; the S3 store accepts the generated
  key and rejects anonymous and wrong-key requests; `make-dev-secrets.sh` is idempotent (identical checksums on a second run), 0600/0700, and `secrets/` is git-ignored;
  `test-env.sh` prints the five `BRAIN_TEST_*` variables for the running stack. Only GitHub runners verify: the `compose-smoke` and `ci` jobs (including the service
  containers' health and the `needs` ordering), recorded on the PR. Not verified: the image under a Kubernetes or OpenShift security context (M12).
  S3 store: SeaweedFS (Apache-2.0, actively released, `wget` for a healthcheck, file-based identities). Not MinIO (AGPL, maintenance mode, no maintained images). These licence and maintenance statements are as understood when this was written, not re-verified; they are re-checked before anyone relies on them (for example before production, M12).
- **M01-6 Implemented** (issue per work item, `scripts/agents/issues.py` reference parser, the merge-gate rule and warnings, `fix` and `start` scheduler lines, template and docs). Local: `python3 -m pytest scripts/agents/tests -q`, `uv sync --locked`, `uv run ruff check .`,
  `uv run ruff format --check .`, `uv run mypy`, `uv run pytest` (results in the pull request). Tests cover every reference form and false friends, the blockers (no reference, closes another issue), the pass with
  `Part of #N`, the warning for a PR that references only another issue, the `fix` and `start` lines, and issue integrity in the TOML. Not verified here: a live `merge_gate.py` run against a real pull request body (the PR itself is the first).
- **M01-3 Implemented** (`brain.core.db` psycopg 3 async pool and `database` readiness check, `brain.core.migrate` and `migrations/0001_base.sql`, `brain.testing.{netguard,services,postgres}`,
  `brain` service wired to PostgreSQL in `compose.yaml`). Local, with Docker against the dev Compose stack (PostgreSQL 16.16, OpenSearch 3.10.1, SeaweedFS 4.58): `uv run ruff check .`, `uv run ruff format --check .` and
  `uv run mypy` (strict) pass; `uv run pytest` about 178 passed with the services, 0 skipped in CI (a sandbox without IPv6 sockets skips 2; corrected after M01-5, the first record said 149 passed, 2 skipped);
  without `BRAIN_TEST_DATABASE_URL` 36 tests skip locally (142 passed, counted at the M01-3 head) and the same run with `CI=true` fails them; `uv run python scripts/dev/audit.py` reports no known vulnerabilities. Covered by tests:
  each migration applied once in its own transaction and recorded, three concurrent `upgrade` runs apply each file once, `upgrade` twice is a no-op, a modified, renamed or missing applied file, a gap, a
  duplicate, a malformed name and an out-of-order history each fail with nothing applied, a failing migration rolls back and releases the lock; `/readyz` is 503 with an unreachable loopback DSN, a
  wrong password and a missing secret file, and 200 with the real database; the password is read only from the `database_password` file, is ignored in the environment, and never appears in `repr`,
  exceptions, logs, `/readyz` bodies or the migrate CLI output; the network guard blocks `192.0.2.1`, `2001:db8::1` (rule tested without an IPv6 socket, this sandbox has none), names, `sendto` and `sendmsg`,
  also through `asyncio.open_connection`, allows loopback, has no allowance for `BRAIN_TEST_*` hosts, never resolves a name, and a suite run without it fails. The socket guard cannot see libpq, so `services.database_url()` checks `BRAIN_TEST_DATABASE_URL` before any PostgreSQL test connects (non-loopback or named hosts, comma lists, `hostaddr`, `service`, `PGHOST` blocked, no resolver call); a PostgreSQL connection built by hand from another string is not covered. `docker compose up -d --wait` brought the stack healthy with the `brain` container reading `/run/secrets/database_password`, `curl -fsS localhost:8000/readyz` answered
  `{"status":"ok","checks":{"database":"ok"}}` and answered 503 with PostgreSQL stopped; no secret is in the container environment or logs. Only GitHub runners verify: the `ci` job with its service containers and IPv6 sockets.
  Follow-ups for M01-7: `.dockerignore` keeps `migrations/` out of the image, so the container cannot run `upgrade` yet; a `/readyz` step for `compose-smoke`; the `compose-smoke` step still reads `/run/secrets/postgres_password`,
  so `brain` mounts that secret under both names until the step changes.
- **M01-8 Implemented** (work-file amendments after the M01-4 reviews: new item M01-7 with `docs/work/M01-7.md`; additive `### Amendments (M01-8)` subsections in `docs/work/M01-3.md` and
  `docs/work/M02-3.md` for the long-form secret mounts, short-lived readiness connections, store client settings and content-addressed blobs). Local: `python3 -m pytest scripts/agents/tests -q`
  passes with the two new items (shared files declared, issues unique, no cycles); `scripts/agents/schedule.py` runs. No product code changed.
- **M01-7 Implemented** (`compose-smoke` and `compose.yaml`, `Dockerfile`, `.dockerignore`, `scripts/dev/{check-pinned-images,check-containers,check-build-context,make-dev-secrets}.sh` with `test-*.sh`, `docs/developer-commands.md`).
  Decisions: `migrations/` is in the image (option a: `.dockerignore` allows it, the runtime stage copies it to `/app/migrations`, root-owned and read-only) and the smoke step runs `python -m brain.core.migrate upgrade` from the image against the Compose PostgreSQL;
  `make-dev-secrets.sh` refuses a symlink (exit non-zero naming the path, before writing anything) and does not replace it; the duplicate short-form `postgres_password` mount of `brain` is dropped (the smoke step now reads `/run/secrets/database_password`);
  the smoke container publishes on `127.0.0.1` only. Verified locally with Docker 29 and Compose 5 (the Compose stack up, every step of `compose-smoke` run by hand): `curl -fsS localhost:8000/readyz` returns
  `{"status":"ok","checks":{"database":"ok"}}` and returns 503 (curl exit 22) with `postgres` stopped; the migration step prints `applied 0001_base`, then `up to date`. Each assertion was shown failing against a deliberately broken input and the stack restored afterwards:
  a port published on `0.0.0.0`, a `DB_PASSWORD` variable and a `*_FILE` variable pointing at `/etc/passwd`, a `docker run` without `--read-only`, an untagged `registry.example:5000/team/postgres` (the old `awk` check let it pass), a symlinked `secrets/s3_access_key`
  (target unchanged), and `!secrets/` added to `.dockerignore` (sentinel reached the probe context). The three `test-*.sh` scripts pass; `test-make-dev-secrets.sh` fails 32 checks against the previous script. No allow-list entry was needed for the stack's images' variables.
  After the reviews (second commit): `check-build-context.sh` fails if `scripts/dev/context-probe.Dockerfile.dockerignore` exists, also plants `.env.local`, `<random>.pem`, `src/d-<random>/.env`, `src/d-<random>/key.pem` and `migrations/secrets/<random>`, and `.dockerignore` re-denies `**/secrets`, `**/.env*` and `**/*.pem` after its allow lines
  (shown red once per removed deny line and once with the probe ignore file present, then restored; green with all three); the `docker run` example publishes on `127.0.0.1`; the stack example is scoped to `docker compose ps -q`; a port on `0.0.0.0` is reported once; the comment in `make-dev-secrets.sh` on the pipeline subshell (the symlinked `secrets/` case was already tested). The compose-smoke steps, the three `test-*.sh` scripts, `ruff` and `scripts/agents/tests` were run again locally.
  Follow-ups (not done here): `COPY --chmod` in place of the `RUN chmod` for `migrations/`, and a Python rewrite of the checks if they grow. Only GitHub runners verify the `compose-smoke` and `ci` jobs (recorded on the PR). Not verified: the image under a Kubernetes or OpenShift security context (M12). The store's licence and maintenance statements are marked as not re-verified (re-check before M12).

- **M01-5 Implemented** (`tests/test_architecture.py`: ADR 0003 rules 1 to 4 and AGENTS.md code rules 1, 3 and 4, by static scan of `src/brain/`, no module imported, no service needed). Local, without any `BRAIN_TEST_*`:
  `uv run ruff check .`, `uv run ruff format --check .` and `uv run mypy` pass; `uv run pytest tests/test_architecture.py` 142 passed; full `uv run pytest` 284 passed, 36 skipped (the service-backed tests);
  `uv run python scripts/dev/audit.py` reports no known vulnerabilities. Every rule is proved on synthetic trees in `tmp_path` (it fails on each violation form and passes the allowed forms): connectors (absolute,
  relative, `import x.y`, `from brain.core import db`, other connector, `brain.permissions`, bare `brain`, star, `importlib.import_module` and `__import__` with a literal name, a non-literal dynamic import, nested and
  `TYPE_CHECKING` imports; only `brain.core.connector_api` and the connector's own package pass), core and permissions (no import of `connectors`, `search`, `extraction`, `api`, including relative and
  `TYPE_CHECKING`), the `permission_evidence` string (only `brain/permissions/` and `brain/core/catalog/evidence.py`, look-alike paths fail), pure `*_policy.py` and `*_calc.py` modules (every listed I/O module, `open()`),
  and the 300-line cap (300 passes, 301 fails, no exemption, every offender printed with its count). Mutation check on the real tree: a forbidden connector import, a core import of `brain.api`, a relative
  `TYPE_CHECKING` core import of `brain.search`, a permissions import of `brain.search`, the evidence string in `api/`, `import os` in a `*_policy.py`, and a 301-line file each turned exactly the matching
  `test_real_tree_satisfies_rule[...]` red and were removed afterwards. The real tree already satisfied every rule (largest file 168 lines), so no split was needed. M01 stays **In progress**: M01-7 (issue #23) is
  an M01 item added after the M01-5 work file (now **Implemented**, see its entry), so criterion 7 (set M01 **Implemented**) waits for the Verifier's run of the M01 done-when and the Orchestrator; the evidence it asks for (the `ci` run, `docker compose up -d --wait`, `/readyz` 200) is the M01-3 entry above
  and the `ci` run on this PR.
  Not verified: runtime enforcement (out of scope); ADR 0003 rule 5 (adapters and fakes) stays a review check.
  Follow-ups: a rule that `tests/` and `brain.testing` build PostgreSQL connections only from the fixtures or `services.database_url()` (no `psycopg.connect(` outside `brain.core.db`, `brain.testing` and a documented allow-list) is outside the M01-5 scope (rules for `tests/` are out) and needs a work item; today `tests/core/` calls `psycopg.connect` with URLs from the fixtures.

- **M02-1 Implemented** (`migrations/0002_catalog.sql`, `brain.core.catalog` with `sources`, `assets`, `revisions`, `evidence` and `errors`, `tests/core/catalog/`). Local, with PostgreSQL 16.16 in a container:
  `uv run ruff check .`, `uv run ruff format --check .` and `uv run mypy` (strict) pass; `uv run pytest` a full run of 489 passed, 4 skipped (services not started here); `tests/core/catalog` 173 passed; `tests/test_architecture.py` passes
  (the evidence table is named only in `evidence.py`; every file under 300 lines). Covered on real PostgreSQL: the columns of all six tables, UUID keys and `timestamptz` times; every unique key, CHECK and foreign key
  with a violating insert that names the constraint; no orphan revision, change or evidence row, no cross-asset or cross-source pointer, `ON DELETE` (an asset's own history cascades, a source or collection with assets,
  a current revision and current evidence cannot be deleted); the migration on an empty database, after the base only, and through `python -m brain.core.migrate upgrade`; the same change applied twice and by 8 concurrent
  connections (12 rounds) leaves one asset, one revision and one change row; rename keeps the asset id and revisions and logs old and new path; deletion sets `deleted_at` and logs `deleted` in one transaction (equal
  transaction time), a later `added` clears it and logs `restored`, while a stale `changed` or `renamed` leaves it deleted and is logged `ignored`; a log row that fails rolls the asset change back; `evidence.record` stores the row and moves `current_evidence_id` in one transaction,
  refuses naive and future `read_at`, empty, whitespace and unnormalised principals and principals on `unknown` or `error`, and puts no principal or row text in any error. Mutation check (each turned the named tests red and was
  restored): `ON CONFLICT` removed from the asset insert and from the revision insert, `FOR UPDATE` removed, the transaction removed from `apply_change` and from `record`, the change-key unique constraint dropped, the
  hash CHECK relaxed, the future and naive `read_at` checks removed, the stale-evidence guard removed, the connector-type guard of `sources.upsert` removed; after the review fixes, the logging of an ignored key removed, restoring on any non-delete kind, and the tombstone `ON CONFLICT` removed.
  Decisions not fixed by the work file, for the Architect to fold into `docs/work/M02-1.md` after the merge: (a) `change_key` is supplied by the connector (one per observed event) and every change that reaches an asset row, applied or
  not, logs its key, so a key already logged for the asset is a no-op forever (a delete replayed after a restore does not delete again); (b) a change that alters nothing is logged with a sixth log kind `ignored` (criterion 1 lists five),
  added to the `asset_changes.kind` CHECK; (c) only `added` restores a deleted asset (criterion 5): a stale `changed` or `renamed` after a deletion, or a second `deleted`, is `ignored` and touches nothing, not even `deleted_at`; (d) a `deleted`
  for an asset never seen creates a tombstone (already deleted, `path` is the reported path or else the external id) and logs `deleted`, so the deletion is recorded and its key consumed; an `added` after it logs `restored`; keys are scoped
  to one asset, and nothing is stored for a change that raises; (e) `record` (criterion 6) always inserts the row, but `current_evidence_id` moves only when the new `read_at` is the same or newer than the current evidence's, so a late
  report cannot undo a revocation; (f) a path that differs on a live asset is logged `renamed` whatever kind the source reported; the current-revision pointer follows the latest revision observed whatever its crawl status; a
  fetched revision seen again with another hash raises `RevisionConflict`; deleting a source
  or collection that still has assets fails (physical purge stays an owner decision, D13); `config` keys that look like secrets are refused unless they end in `_ref`. `evidence.validated_principals` is the single hook where M02-2
  plugs in `brain.core.principals`; until then it accepts only strings with no surrounding whitespace or control characters. The existing tests that expected exactly one applied migration now accept the shipped list.
  Not verified here: the `ci` job (recorded on the PR); the OpenSearch and object-store services (not used by this item).

- **M02-2 Implemented** (PR #33, squash-merged to main as a7e821f after Agent, Security and Architect reviews PASS at fbfc1f4; security-critical; `brain.core.connector_api` and its parts `connector_values`, `connector_evidence`, `connector_errors`, `connector_protocol`, `connector_registry`, `connector_source`, `secret_refs`,
  `brain.core.principals`, the kit `brain.testing.connector_contract` (+ `connector_contract_checks`), `brain.testing.fake_connector` and `fake_scenario`; `catalog.evidence.validated_principals` now calls `parse_principal`;
  `catalog.sources` widened secret-key refusal). Local, with PostgreSQL 16.16 in a container: `uv run ruff check .`, `uv run ruff format --check .` and `uv run mypy` (strict) pass; `uv run pytest` 843 passed, 4 skipped
  (no IPv6 sockets in this sandbox; OpenSearch and the object store not started, unused here); `tests/test_architecture.py` passes unchanged (every file under 300 lines, the evidence table named only where allowed, no
  `permission_evidence` name outside them). Covered: the principal grammar and every attack of criterion 4 and amendment 2 (`PUBLIC`, ` public`, `public\n`, Cyrillic and fullwidth look-alikes, NFD, 10 000 characters,
  zero-width, C1, U+2028/2029, lone surrogates raise `InvalidPrincipal`, internal whitespace, the `public` namespace), never normalised into a match; `PermissionEvidence` refuses empty, invalid and reserved (`service`, `user`)
  principals, a bare string, naive and future `read_at`, has no defaults, and hides principals in `repr`; `FetchedItem.content_hash` is computed and cannot be supplied, `untrusted` is a read-only property; `Change` needs a key,
  and a path and revision except for `deleted`; the registry refuses a second registration, an unknown type, reserved or invalid namespaces (a fake granting `service:indexer/x`), and its checked connectors turn a spoofed
  namespace, another item's ref, a wrong result type or tampered evidence into `ContractViolation` and any raw exception into a fixed-text `ConnectorError`; `Source` carries a read-only config copy, limits and a
  `SecretReader`, and a sentinel secret appears in no `repr`, `str` or error of the source, the reader or the secret; `evidence.record` refuses every grammar attack and reserved principal as `InvalidInput` (`from None`)
  and writes no row; `sources.upsert` refuses `Authorization`, `bearer`, `passphrase`, `pwd`, `auth`, `access_key`, fullwidth and Cyrillic look-alike keys and a secret value under a `*_ref`, and accepts `author`,
  `credential_ref` with a secret name and nested allowed keys. The fake passes the kit (page sizes 1, 2 and 100; all four change kinds, denied, failing, unknown, skipped, re-creation); each broken fake of criterion 9 and
  amendment 4 fails with its rule (`namespaces`, `unknown-permission`, `evidence-valid`/`evidence-read-at`, `changes-complete`, `fetch-ref`, `deleted-not-present`, `replay-keys`, `key-unique`, `recreate-added`), as do
  the kit's other rules. Mutation check: 61 mutations of the grammar rules, evidence and namespace checks, value types, registry checks, the catalog hook, the secret-key refusal, the secret reader and every kit rule each
  turned a test red and were restored. Catalog files stay under the cap (`sources.py` 188 lines, `evidence.py` 119), so no split was needed (amendment 8). Not verified here: the `ci` job (recorded on the PR).
  After the reviews of f16da70 (Architect FAIL, Agent review FAIL, Security review PASS with hardening), second round: `Change.collection_id` (optional, non-blank, the one carrier of an item's collection
  in a sync; `FetchedItem` does not repeat it) with kit rule `change-collection`; `DiscoveredItem` needs `ref.path` for every status (revision optional), checked by the kit (`discover`); the kit accepts `ItemGone`
  only for an item last reported deleted (`live-not-gone`), refuses a run that reported changes but fetched nothing or checked no evidence (`vacuous`), refuses `public` for an item the source denies
  (`denied-not-public`), and replays every step's starting checkpoint after all later events (`replay-earlier`); `read_at`/`fetched_at` must be exactly `datetime` (a subclass with overridden comparison is
  refused in the value types, the kit and `evidence.record`); `register` refuses a namespace another type already claims; `CheckedConnector.fetch` refuses a forged `content_hash` and an item over
  `max_item_bytes` and returns an item rebuilt from its fields; the reader on a `Source` is scoped to the secret names under that source's `*_ref` keys, and the core's file reader
  (`secret_refs.read_secret_file`, `brain.config.read_secret` unchanged) reads only a regular file of at most 64 KiB that resolves inside the secrets directory: a symlink leaving the directory is refused,
  one inside it is read, because Kubernetes mounts secrets through `..data` symlinks; it is never opened if it is not a regular file. `canonical_url` must be an absolute `http`/`https` URL with a host, no credentials,
  space or control character, at most 2048 characters; paths must be relative with no empty, `.` or `..` segment and no control character, at most 4096 characters (nothing is fetched here: URL fetching is the SSRF-guarded
  layer of M04); `*_ref` keys must end in lower-case `_ref` at write and in `Source` (`Token_REF` refused); the grammar also refuses invisible characters outside `C*`/`Z*` (variation selectors, U+034F,
  Hangul fillers, braille blank) and an id that starts with a combining mark. Local: `ruff`, format check and `mypy --strict` pass; `uv run pytest` 934 passed, 4 skipped (701 passed, 237 skipped without
  the database); `tests/test_architecture.py` unchanged and green. Mutation check repeated with 110 mutations (the first 61 plus every new rule and every kit branch the security review listed), each red, restored.
  Follow-up: compatibility forms in principal ids (fullwidth letters, ligatures) are accepted; they never equal another principal, so they only mislead displays (M03 mapping and display).
  The reviews' non-blocking findings are carried by M02-7 (contract and kit gaps: `collection-agree`, `discover-live`, `evidence-current` under `PermissionUnknown`, rebuilt `changes` and `discover` results,
  `ItemTooLarge`, URL ports, backslash, look-alike slash and drive-letter paths, no private attribute access from connectors) and by the M02-8 amendments below.

- **M02-8 Implemented** (work-file amendments, no product code): M02-7 added to `agents/work-items.toml` (issue #34, lane `core`, security-critical) with `docs/work/M02-7.md`; M02-5 now depends on M02-7;
  `### Amendments (M02-8)` in `docs/work/M02-5.md` (connectors only through `connector_api.get`; `ContractViolation` per item from `fetch`/`permissions`, per run from `changes`/`discover`; collections through
  `upsert_collection`; null canonical URL in a failure record for an item never fetched; `permissions()` called after every per-item fetch failure; per-object store errors only if M02-3 defines one; the 8e evidence
  write on every attempt; `sync_runs` rows in their own transactions; reconcile within the D5 window for silent permission changes; skipped discovered items without a revision; `Source` built with
  `file_secret_reader()` and `BRAIN_MAX_ITEM_BYTES`), `M02-6.md` (null collection counted, failed cases in their collection, a fetched asset whose change conflicts), `M03-1.md` (one connector type per
  namespace, principal ids unique across instances, no normalising), `M03-2.md` (criterion 8 restated with a connector namespace); "Connector items" rules for M04 to M06 in `docs/work/README.md`; the follow-ups
  below. Local: `python3 -m pytest scripts/agents/tests -q` passes (every work file keeps the five standard headings); `scripts/agents/schedule.py` runs.

- **M01 Implemented** (milestone; the M01 "done when" of the spec, run by the Verifier on main 42702b4, Docker 29.9.3, Compose 5.7.1): `Verification: PASS`. The real Compose stack came up healthy with `docker compose up -d --wait`;
  `/healthz` and `/readyz` answered 200; `/readyz` answered 503 with PostgreSQL stopped and 200 again after it was restarted; `python -m brain.core.migrate upgrade` ran twice from the image (applied, then up to date);
  `uv run pytest` 318 passed, 2 skipped locally (no IPv6 sockets in that sandbox); the `ci` job 320 passed, 0 skipped; the build-context and container assertions (`check-build-context.sh`, `check-containers.sh`) passed.
  This completes M01-5 criterion 7. Filed: issue #30 (low, infra): after a "port already in use" failure, the next plain `docker compose up -d --wait` reports `brain` healthy but publishes no port;
  another `up`, or `down` then `up`, recovers (troubleshooting note in `docs/developer-commands.md`). Not verified: the owner's integration and production gates.
- **M01-9 Implemented** (work-file amendments, no product code): `### Amendments (M01-9)` in `docs/work/M02-1.md` (as built: kind `ignored`, tombstones, change keys consumed per asset, only `added` restores,
  `current_revision_id`, `RevisionConflict`, the same-or-newer `read_at` rule, restricted deletes, the heuristic secret-key refusal, the `validated_principals` hook, `applied` False for replay and `ignored`),
  `M02-2.md`, `M02-4.md`, `M02-5.md` (decisions: `asset_revisions.reason` added by the M02-5 migration; integrity errors from `apply_change` wrapped; a failing item is recorded `failed` (change kind and revision) with `error` evidence current before the checkpoint moves, its coverage `failed` added by M02-6, while a failing deletion, a failing failure record or an unavailable store rolls back the whole batch; `read_at` for `unknown` and `error`
  evidence is `max(now, current read_at)`, computed inside `evidence.py` under the row lock), `M02-6.md` (stale evidence that never becomes current is not a coverage state), `M03-2.md`, `M03-4.md`; standing rules in `docs/work/README.md`; the troubleshooting note for issue #30 in `docs/developer-commands.md`;
  the follow-ups below. Local: `python3 -m pytest scripts/agents/tests -q` passes (every work file keeps the five standard headings); `scripts/agents/schedule.py` runs.

- **M03-1 Implemented** (issue #12, PR #37, squash-merged to main as 615b4e9 after Agent, Security and Architect reviews PASS at 7548df8; security-critical; `brain.core.principals.Subject`, `brain.core.identity` (`MappingProvider`, `CallerAuthenticator`, the fail-closed guards `map_principals` and `authenticate`),
  `brain.testing.fake_identity`, `brain.core.service_identities` and `migrations/0003_service_identities.sql`). Local, with PostgreSQL 16 in a container: `uv run ruff check .`, `uv run ruff format --check .` and `uv run mypy` (strict) pass;
  `uv run pytest` 1134 passed, 4 skipped (no IPv6 sockets in this sandbox; OpenSearch and the object store unused here); `tests/test_architecture.py` passes unchanged. Covered: a subject always holds its own `service:name/<name>` or
  `user:id/<id>` principal and never `public`, and refuses other platform principals; the M02-2 refusal of `service`/`user` in connectors still holds; any mapping failure, time-out or malformed answer raises `MappingUnavailable`
  (never a partial or default set); the fake maps one directory group to principals in two namespaces and never normalises (case, fullwidth, Cyrillic, ligature variants do not match); the fake authenticator refuses expired,
  unknown, empty, one-character-changed, claimed-identity and whitespace-altered tokens with one message and compares SHA-256 digests with `hmac.compare_digest` against every entry; on real PostgreSQL, unknown and disabled
  service identities raise the same `UnknownServiceIdentity`, an empty source set loads as no sources, principals are validated before any write, and the column checks refuse whitespace, invisible characters, `public` and
  platform principals. Mutation checks: 29 mutants of the security rules, 28 caught by a failing test, one equivalent (see the PR). Not verified here: the `ci` job (recorded on the PR); the end-to-end look-alike `no_grant`
  decision (M03-2); real directory and token adapters (deployment, after the owner's caller-authentication decision).

- **M02-3 Implemented** (issue #13, PR #38, squash-merged to main as f28a04d after Agent and Architect reviews PASS at ca11e9c; `brain.core.content_store`, `content_ledger`, `s3_content_store`, `brain.testing.fake_content_store`, `migrations/0004_content_objects.sql`, `BRAIN_CONTENT_STORE_*` settings, the `content_store` readiness check, the `s3-init` Compose service, `tests/core/test_content_store_contract.py`, `test_s3_content_store.py`, `test_s3_content_store_offline.py`).
  Local, with PostgreSQL 16.16 and SeaweedFS 4.58 in containers of this session: `uv run ruff check .`, `uv run ruff format --check .` and `uv run mypy` (strict) pass; a full `uv run pytest` passes except the OpenSearch test, which had no OpenSearch here;
  `tests/core/test_content_store_contract.py` runs 27 tests each against the fake and the S3 adapter, also against `weed mini` with `AWS_*` variables (the CI store service) and `server -s3` with a config file (the dev stack); `pip-audit` (`scripts/dev/audit.py`) finds nothing.
  Criteria: 1 and 2 (`BlobRef`, `object_key`, bad hashes `../x`, upper case, 63, 65 characters, a trailing newline, a non-ASCII digit raise `ValueError` before any request; proved with an unreachable endpoint); 3 (second put: one object, equal refs, one `content_objects` row);
  4 (an object overwritten behind the store's back raises `ContentIntegrityError`, a missing one `BlobNotFound`, in the fake and the real store); 5 (one parametrised module; the S3 variant uses `BRAIN_TEST_S3_*` and a bucket per session); 6 (settings, secret files only, sentinel credentials in no exception, `repr`, traceback or debug log, wrong credentials, unreachable store);
  7 (`default_checks` has `content_store`; `/readyz` 200 with both real services; 503 with a missing bucket; in the Compose stack of this session `/readyz` was `{"database":"ok","content_store":"ok"}`, the `s3-init` service exited 0 and ran again as a no-op, a put through the pool in the `brain` container worked); 8 (`boto3` pinned in `uv.lock`, audit clean).
  Mutation checks: 15 mutants (key from an unvalidated hash, a second object per put, `get` without the hash check in both stores, raw client errors escaping, a chained cause, no readiness check, no `ON CONFLICT`, client debug logs not silenced, credentials in the endpoint, `match` for `fullmatch`, a missing blob reported as unavailable, `delete` leaving the row, client credentials from the environment), each caught by a failing test; a 16th, `$` added to a `fullmatch` pattern, is equivalent.
  Decisions not fixed by the work file, for the Architect: see the PR body, "Decisions for the Architect". Not verified here: the `ci` and `compose-smoke` jobs (recorded on the PR), the Compose `up --wait` behaviour with a one-shot service on the CI runner's Compose version, OpenSearch.
  The reviews' non-blocking findings are carried by the M02-9 amendments below (M02-5, M02-7, standing rule 4) and the follow-ups.

- **M02-9 Implemented** (work-file amendments, no product code; issue #39): `### Amendments (M02-9)` in `docs/work/M02-5.md` (the scheduler warns when a reconcile schedule cannot meet the freshness window, whose setting M03-2 owns, so M02-5 now depends on M03-2;
  every `put` error is whole-batch, no `store_error`; media types closed contract-first by M02-7; `put` takes a second pool connection, so at most `BRAIN_DATABASE_POOL_MAX // 2` handlers at once; no foreign key to `content_objects`), `M02-7.md` (title with a
  Conventional Commits prefix; `FetchedItem.media_type` accepts exactly what `put` accepts, one shared rule; `Step.principals` and `Step.unknown` in criterion 3; `super()._x` refused; a connector may raise `ItemTooLarge` early; the identity-guard fix for late answers after the time-out and the credential bound, in lane `core`, so M03-3 now depends on M02-7), `M03-2.md`
  (a service's entitlement is its stored sources intersected with `enabled_source_ids()`, built by M03-2; principals from `Subject`; the non-NFC write-path test kept apart from `no_grant`), `M03-3.md` (adapters only through `authenticate` and
  `map_principals`, with a check; `InvalidServiceIdentity` gives 503 with the fixed body; exact service names; `__suppress_context__` respected; API-level tests of the guard fix), `M03-4.md` (fixtures as built; disabled and deleted sources in a service scope), `M03-1.md` (CHECK follow-up, GitHub hosts); standing rule 4
  (content hashes, per-revision access, cache keys) and "Connector items" rule 10 (hosts in principal ids) in `docs/work/README.md`; the follow-ups below. Local: `python3 -m pytest scripts/agents/tests -q` passes (every work file keeps the
  five standard headings); `scripts/agents/schedule.py` runs.

- **M03-2 Implemented** (issue #17, PR #41; security-critical; `brain.permissions`: `permission_policy`, `scope_policy`, `evaluator`, `decision_cache`; `BRAIN_PERMISSION_FRESHNESS_SECONDS`, `BRAIN_PERMISSION_FRESHNESS__<type>` and
  `BRAIN_PERMISSION_CACHE_SECONDS` in `brain.config`; `tests/permissions/`). Local, with PostgreSQL 16.16 in a container: `uv run ruff check .`, `uv run ruff format --check .` and `uv run mypy` (strict) pass; `uv run pytest` 1363 passed,
  40 skipped (OpenSearch and the object store not started here); `tests/test_architecture.py` passes unchanged. Covered: every reason of the rule (deleted and tombstones, no evidence, `unknown`/`error`/malformed evidence,
  future `read_at`, stale at exactly one window, out of scope and disabled sources, no grant), freshness boundaries at window minus one second, exactly and plus one second, per-type overrides and 0; settings that fail at start-up;
  the scope table (never widens; a disabled source, a deleted one and an id that never existed answer identically; empty request or entitlement gives an empty scope); service entitlements intersected with the enabled sources;
  grants to a caller's own platform principal; the evaluator equal to the pure rule for 15 catalog cases, one query per call; revocation and deletion seen by the next decision with and without the cache; cache keys that never
  collide across subjects; `facts_unavailable` for a raising or malformed connection; look-alike principals `no_grant`, refused forms never stored. Mutation checks: 41 mutants of the security rules, 40 caught by a failing test,
  one equivalent (see the PR). Decisions for the Architect: see the PR body. Not verified here: the `ci` job (recorded on the PR); callers (M03-3, M03-4) and the `permission_unverified` warning (M10).

- **M02-7 Implemented** (issue #34, PR #42; security-critical contract change; `brain.core.connector_rebuild`, `brain.core.media_types`, `ItemTooLarge` in `brain.core.connector_api`, stricter `connector_fields`, the identity guards in `brain.core.identity`, kit rules in `brain.testing.connector_contract*`, the `private-access` rule in `tests/test_architecture.py`).
  Local, with PostgreSQL 16.16 and SeaweedFS 4.58 in containers of this session: `uv run ruff check .`, `uv run ruff format --check .` and `uv run mypy` (strict) pass; `uv run pytest` 1800 passed, 3 skipped (two IPv6, OpenSearch; after merging main with M03-2); `scripts/agents/tests` pass.
  Criteria: 1 (`collection-agree`: four broken fakes, each `[collection-agree]`); 2 (`discover-live`: a deleted item listed `available` or `skipped` fails, a re-created one passes; docstrings corrected); 3 (`PermissionUnknown` for an id in `Step.principals` and not in `Step.unknown` is `[evidence-current]`; in `Step.unknown` it is still required);
  4 (`changes`, `discover` and `fetch` return new instances, nested refs rebuilt; 33 post-construction mutations become fixed-text `ContractViolation`); 5 (ports outside 1 to 65535, empty or non-ASCII refused, `urlsplit().port` errors never leak); 6 (backslash, six look-alike slashes, drive letters, leading `//`, trailing `/`);
  7 (`private-access`: private attributes of anything but `self`/`cls`, `super()._x`, `getattr`-family literals, `vars`, `__dict__`, `__slots__`); 8 (`ItemTooLarge` with fixed text, also replacing a connector's own); amendment 1 (one media-type rule for `FetchedItem` and `validate_media_type`, both agree on the table); amendment 5 (late answers refused via `expired()` even when the adapter swallows the cancellation; credentials bounded before the adapter is called).
  After the Security review FAIL at 20866eb: every rebuild and the guard turn any `Exception` into fixed text with no cause or context (B1); kinds, statuses and every compared text field are exactly `str` in the value types and the rebuild, and the kit checks exact types before comparing (rule `value-type`, B2; the reviewer's hostile fake now fails);
  ports in normal form (N1); more slash and dot look-alikes, blank segments, separators, invisible characters and non-NFC text refused in paths (N2); `ItemTooLarge` outside `fetch` is a fixed-text `ContractViolation` (N4); no adapter error on the identity guards' context (N5).
  After the Security review FAIL at 77ccecd (B3): every time a connector or identity adapter supplies (`read_at`, `fetched_at`, `Caller.expires_at`) must be exactly a `datetime` with a stdlib `tzinfo` and is kept as a new `timezone.utc` datetime; nothing is called on a foreign `tzinfo`, in the core or the kit (`brain.core.utc_times`);
  the structural path rules also run on the NFKC-folded form (fullwidth colon or letter, U+2100 family, dot segments with spaces or combining marks, U+3002).
  Mutation checks: 81 mutants (listed in the PR body), each turned a test red and was restored. The M02-2 fake passes the kit unchanged at page sizes 1, 2 and 100. Decisions not fixed by the work file, for the Architect: see the PR body, "Decisions for the Architect".
  Not verified here: the `ci` job (recorded on the PR), OpenSearch.

## Follow-ups

Findings with no work item yet. The Architect turns each into an item, or folds it into one, when its milestone is in scope.

- Infra (`scripts/dev/`): `check-containers.sh` exits 0 on a completely empty stdin (`</dev/null` or a blank line) although its header says it fails closed; only `[]` and invalid JSON are refused. A `[ -s ]` guard or `jq -e`, and a test in `test-check-containers.sh`. CI is not affected (`docker inspect` with no id fails under `pipefail`). From the M01-7 review (PR #28).
- Infra: the CI "Container assertions" step uses `docker inspect $(docker ps -q)`, the docs `docker compose ps -q`; use the Compose form in CI too. From the M01-7 review.
- Infra: issue #30 (port not published after a port-in-use failure), documented in `docs/developer-commands.md`; a fix only if the note proves insufficient.
- Tests: an architecture rule that `tests/` and `brain.testing` build PostgreSQL connections only from the fixtures or `services.database_url()` (standing rule 1 in `docs/work/README.md` until then). From the M01-3 and M01-5 reviews.
- M12: the role that runs migrations (a one-shot job or init container running `python -m brain.core.migrate upgrade` from the image) gets its own database credentials, separate from the serving process's, which need no DDL rights. From the M01-7 review.
- M12: `.dockerignore` re-denies `**/secrets`, `**/.env*` and `**/*.pem` silently; an item that adds such a path under `src/` or `migrations/` (for example a CA bundle) must add an explicit allow line and a test. From the M01-7 review.
- M07: streaming of large content (today a connector returns a `FetchedItem` with all its bytes, bounded by `max_item_bytes`); a follow-up when extraction needs items larger than the limit. From the M02-2 Architect review (PR #33).
- M12: record the secret-reader symlink decision in the deployment docs: `read_secret_file` follows a symlink that stays inside the secrets directory (Kubernetes mounts secrets through `..data` symlinks) and refuses one that leaves it; the containment check resolves the whole path, but the open after it refuses a symlink only at the last path step (`O_NOFOLLOW`), which is low risk because secret names hold no `/`. Test it against the real secret volume layout of a Kubernetes or OpenShift pod. From the M02-2 reviews (PR #33).
- Admin or configuration API (the item that adds it), else M12: today the author of a source's configuration chooses which secrets it may read (the `Source` reader is scoped to the names under its `*_ref` keys). Before configuration can come from a less-trusted party than the operator, bind the readable secrets per source (an allow-list the operator sets, outside the configuration). From the M02-2 Security review (PR #33).
- M12, purge (with the owner's retention decision, D13): blobs are content-addressed and shared between revisions and sources. A purge deletes a blob only when no `asset_revisions` row references its hash (checked in the purge's own transaction), removes the `content_objects` row before the object (a crash then leaves an unreferenced object, never a row without its object), and a periodic sweep compares the bucket with the table and removes objects with no row (which also collects the objects of batches that rolled back after `put`, M02-5 amendment M02-9 4). From the M02-3 Architect review (PR #38).
- Operations (M12): `ContentStoreUnavailable` carries no reason; log the client's error code (never its message, which may hold a URL or credentials) at the adapter, so operators can tell a missing bucket from a refused credential. The S3 adapter sets the client library's loggers to WARNING for the whole process when a client is built; the deployment's logging configuration must keep them at WARNING or above (at DEBUG they log request headers and bodies). From the M02-3 Architect review (PR #38).
- Migrations (next core item that holds `migrations/` and touches principals): widen the CHECK `service_identity_principals_no_whitespace` of `migrations/0003_service_identities.sql` to the invisible characters `parse_principal` refuses (for example U+00AD, U+034F, U+061C, U+2800, U+3164, U+FFA0, U+FFF9, U+E0001); defence in depth only, since writes validate with `parse_principal` first. From the M03-1 reviews (PR #37); `docs/work/M03-1.md`, amendment M02-9 1.

## Waiting for the owner

- **Licence.** Which licence applies to the repository. Agents do not choose one.
- **Scope.** Widen `[scope] milestones` in `agents/models.toml` beyond M03 when ready.
- **Retention and purge windows** for copies of deleted or revoked items (D13).
- **Caller authentication.** Which caller-authentication mechanism a deployment uses (spec section 5).
- **Action pinning.** Pin GitHub Actions in workflows to commit SHAs (public repository); needs lookups outside this session's scope.
- **Branch protection.** Until it is enabled on `main`, `scripts/agents/merge_gate.py` is the only gate.

## Rulings

(none yet)
