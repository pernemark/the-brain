# Orchestrator handoff (2026-12-21)

Development was stopped at the owner's request to switch Claude account. This file saves the
orchestrator's working notes so a new session can resume. It is not part of the specification.

## State when stopped

- `main` has all merged work; `docs/status.md` there is the record. PR #153 (M06-5) was the last merge.
- Open pull requests and what each needs:
  - #149 M04-6 (local file share, security-critical): Agent review FAIL and Security review FAIL at `be51caf`. In-progress fix round saved on branch `m04-6-local-file-share` (commit `08e2dc8`, unreviewed, tests not re-run). Needs the fix list below, then new reviews at the new head.
  - #154 M04-1 (SSRF-guarded fetch layer, core lane, security-critical): Security FAIL and Agent review FAIL at `68748af`. In-progress fix round saved on branch `m04-1-fetch-layer` (commit `7d2d3fd`, unreviewed, tests not re-run).
  - #151 M10-1: Architect PASS and Security PASS at `bddecec`; the Agent review was not finished.
  - #152 M08-2: Architect PASS at `43bb9ed`; Agent review and Security review not finished.
- Prepared work files for core items waiting on M04-1 are on branches `prep-m04-11-*`, `prep-m08-1-*`, `prep-m09-1-*`, `prep-m12-7-*`, `prep-m12-9-*`.

## How to resume

Run `/orchestrate`. The scheduler (`python3 -I scripts/agents/schedule.py --repo pernemark/the-brain`)
derives the next steps from GitHub. Read the notes below before writing any Developer or Architect
prompt. Rules that matter: reviews are bound to the exact head SHA, any push after a PASS needs a new
review, squash merge only through `scripts/agents/merge_gate.py`, never mark an owner gate passed.

## Working notes (all non-blocking review findings and carry-over decisions)

# Orchestrator carry-over notes (not in repo)
- M02-2/M02-5 (and anything in connector_api, contract kit, fake connector): do not name variables `permission_evidence` (architecture test matches substring anywhere outside brain/permissions and core/catalog/evidence.py): call such values `evidence`. (M01-5 Architect)
- M02-2: connectors cannot import brain.config or brain.testing: per-source settings must travel on `Source` in connector_api. (M01-5 Architect)
- Tests/testing code: PostgreSQL URLs only from fixtures or services.database_url(); no hand-built psycopg.connect in tests (follow-up in status.md). (M01-3 Architect)
- M01-7: after merge run Verifier for M01 "done when", then status M01 Implemented (work file lacks that criterion).
- M02-3: see M01-8 amendments; also CI must use the Compose store command if contract test differs.
- M01-3 reviewer: tests/api/test_health.py touched outside core lane (4 lines) fine.
- check-containers.sh exits 0 on empty stdin though header says fail closed (M01-7 reviewer, non-blocking): fix in a later infra item
- M02-1 Architect notes: asset_revisions has no `reason` column (M02-5 failures); M02-2 Change/ItemRef/DiscoveredItem must carry source_revision and path (required in catalog); apply_change does not wrap integrity errors; stale evidence that never becomes current is not reported (M02-6 coverage?); title/URL cannot be cleared.
- Issue #30 (infra, low): after port-in-use failure next `compose up` shows brain Healthy but no port published; note in docs/developer-commands.md.
- M01 Verification PASS at 42702b4: record M01 Implemented in docs/status.md via an Architect PR (M01-9) after M02-1 merges.
- M02-1 Architect amendments to write after merge (comment https://github.com/pernemark/the-brain/pull/29#issuecomment-7896038077): M02-5 reconcile keys unique per run, repair uses `added`; read_at for unknown/error evidence makes that evidence current. M02-2: parse_principal goes into evidence.validated_principals; keys stable on replay. M02-6: tombstones get no coverage row; plus a `restored` event. M02-1.md: ignored sixth kind, tombstone, stale-evidence rule, only-added-restores.
- PR #32 non-blocking (pass to M02-5/M02-6 developers/Architect): M02-5 8a: new module records `error` evidence via evidence.py helper; say whether permissions() is still called on per-item ConnectorError/store error; InvalidInput new-item test must name an input the error record accepts; timing of 8e evidence write (every attempt or last); "Architect decisions" list in M02-5 line ~38 off; M02-5 line ~48 per-object store error not defined by M02-3; line ~55 sync_runs row written in its own transaction; M02-6 amendment 3: asset with fetched content and a conflicting change.

## From M02-2 security review (PASS at fbfc1f4), non-blocking, for post-merge amendment
- secret_refs.py:78 SecretReader(source.secrets._read) bypasses per-source scope -> architecture-test rule: no private attribute access in connectors (M01-5 style follow-up).
- connector_source.py:48 config author chooses readable secrets; bind per source before config can come from less-trusted party (M12/admin API).
- connector_registry.py:70 connector's own error subclass passes message through; fixed-text rule relies on connector discipline.
- secret_refs.py:124-131 only last path step protected; low risk.
- connector_fields.py:59-63 paths may hold backslash, U+2215, drive letters; file-share connector (M04+ files lane) must not rely on it against traversal.
- M03 mapping must not normalise look-alike principal ids into matches.

## From M02-2 architect review (PASS at fbfc1f4), non-blocking: small contract PR before any M04+ connector item, and amendments
- Kit: no check that changes and discover agree on an item's collection (empty/different collection_id passes).
- Kit: discover listing a deleted item as available passes; needs `discover-live` rule + docstring fix in connector_contract_checks.py.
- CheckedConnector.changes/discover pass objects through; fetch/permissions rebuild. Should rebuild too.
- M02-5: connectors only via connector_api.get(); ContractViolation = per-item ConnectorError; map collection_id via upsert_collection; amendment 8a: error record for never-fetched item stores null canonical URL; skipped discovered item w/o revision gets asset+reason, no revision row; re-read permissions for every non-deleted change, reconcile catches silent permission changes within D5 window; Source built with file_secret_reader(), SourceLimits.max_item_bytes from BRAIN_MAX_ITEM_BYTES.
- M02-6: changes without collection counted under null collection; amendment-3 test uses a change carrying one.
- M03-1/2: each namespace belongs to one connector type (Confluence/Jira separate; mapping maps one directory group to both); principal ids unique across instances of same type (org prefix for GitHub, server-scoped fs:gid/...); M03-2 criterion 8 restate with connector namespace (github:team/x<space>).
- M04-M06: relative paths no empty/./.. segment (web root/trailing slash -> stable name, Confluence titles with / escaped); http(s) canonical links w/o credentials; ASCII config keys, config = lists of objects not maps keyed by URL/path; only secret names under lower-case *_ref keys (git setting named branch/revision); read_at/fetched_at from platform clock, exactly datetime; set collection_id on changes; register via cheap no-I/O factory.
- M07: streaming large content is a follow-up. M12: record symlink decision, test against real k8s secret volume layout.

## From M02-2 reviewer (PASS at fbfc1f4), non-blocking
- kit accepts PermissionUnknown even when step states principals (skips evidence-current on revocation step).
- canonical URL bad port (https://h:99999/) accepted.
- backslash paths accepted -> file-share connector must require normalised separators.
- trailing "/" refused -> web connector maps docs/ to docs.
- SecretReader exported; scoping is a safeguard against mistakes, not hostile in-process code.

## From PR #36 (M02-8) architect review, non-blocking (do BEFORE M02-5 starts: item 1)
1. M02-5 amendment 11: reconcile schedule vs freshness window; setting comes from M03-2, M02-5 doesn't depend on it; pick "warn" and add M03-2 to M02-5 depends or name owner of the setting.
2. M02-7 title in work-items.toml lacks Conventional Commits prefix -> `feat(core): close contract-kit gaps from the M02-2 reviews`.
3. M03-2 amendment 1: non-NFC variant refused at write, keep separate from no_grant cases in tests.
4. M03-1 github:team/<org>/<team> unique only within one GitHub host -> GitHub connector item adds host if multi-host.
5. M02-7 crit 7: say whether super()._x allowed; crit 8: allow connector raising ItemTooLarge itself early.
Reviewer: M02-7 criterion 3 name the Step field.

## From PR #37 (M03-1) architect review (PASS at 7548df8), for amendments of M03-2/M03-3/M03-4
A (M03-3): call only identity.authenticate and identity.map_principals, never adapter methods; add check that brain.api makes no direct adapter calls (arch test).
B (M03-2 crit 3, M03-3 crit 2): service entitlement sources = stored set ∩ enabled_source_ids(); intersect drops disabled/deleted sources also with run_scope=None; table test with a disabled source in a service scope.
C (M03-3): InvalidServiceIdentity from load -> no RunContext, fixed body, 503 like MappingUnavailable.
D (M03-2/3): take principals from Subject (ServiceIdentity.subject() or Subject("user",...)); ServiceIdentity.principals alone omits own principal.
E (M03-3): user Caller.identity always valid DirectoryIdentity; load matches service caller name exactly.
F (M03-4): fakes and upsert/set_principals/set_sources usable as built.
After merge: M03-1 line in docs/status.md gets squash SHA (as M02-2 line has).

## From PR #37 reviewer (PASS at 7548df8), non-blocking
1. identity.py:128-132,149-151: guard timeout does not hold if adapter swallows cancellation and returns (reproduced); docstring over-promises; fix: check expiry after `async with`, raise fixed-text error.
2. (=A) arch test/criterion: brain.api calls only map_principals/authenticate.
3. (=B) which item intersects with enabled_source_ids(): say M03-2 or M03-3.
4. migration 0003 CHECK doesn't refuse some invisible non-spaces (U+00AD,U+061C,U+034F,U+2800,U+3164,U+FFA0,U+FFF9,U+E0001) that parse_principal refuses; defence in depth only.
5. authenticate guard has no type/length bound on credentials (MAX_CREDENTIAL_LENGTH only in fake).

## From PR #37 security review (PASS), non-blocking; merged WITHOUT fixing -> put into M03-3 amendment (guards are fixed there)
- identity.py:129,:150 late answer after time-out accepted if adapter swallows cancellation (both reviewers); fix: refuse when cm.expired() after the block; test with a swallowing adapter. Same for authenticate. Add credential type/length bound in guard.
- CHECK misses invisible chars (defence in depth) - optional follow-up.
- arch test: brain.api calls only map_principals/authenticate.
- Wrapped exceptions keep original in __context__ (from None): error reporters must respect __suppress_context__.

## From PR #38 (M02-3) architect review (PASS at ca11e9c), for amendments
- M02-5 (decide before start): put rejects media types FetchedItem accepts (non-ASCII, no slash, >255) -> ValueError would roll back batch each attempt; fix: tighten FetchedItem.media_type in M02-7 (contract-first) or treat as per-item error. M02-3 defines no per-object put error: every other put error incl. raw psycopg is batch-wide. put takes a 2nd DB connection while batch holds one: keep worker concurrency below pool size. Optional FK asset_revisions.content_hash -> content_objects.
- M12 purge: delete blob only when unreferenced, remove row before object, sweep by comparing bucket with table.
- Ops: ContentStoreUnavailable carries no reason (log client error code, never message); urllib3 WARNING is process-wide.
- M08-M10: no surface takes a content hash as input or exposes exists(); cached responses keyed on permission decision; access decided per revision, never per blob (shared blobs across sources).
- After merge: status.md M02-3 line gets PR #38 + squash SHA.

## From PR #40 (M02-9) architect review (PASS at 253f41a), non-blocking -> pass to the Developers directly
- M02-5: BRAIN_DATABASE_POOL_MAX=1 gives //2 = 0 handlers: worker must refuse to start when pool max < 2. put must always be called (never skipped because exists() is true); media type from FetchedItem, not the ledger.
- M02-7: cm.expired() refuses a late answer but doesn't bound the wait if adapter swallows cancellation and never returns; docstring should say so. M02-7 edits M03-1 code (merged, no depends change needed).
- Scheduler order: M02-4 before M02-7 (file order); M02-7 blocks M03-3 so consider starting M02-7 first (manual choice ok, same lane core, one at a time).

## From PR #42 (M02-7) architect review (PASS at 20866eb), for the next amendment (M02-10) / Developers
- standard_scenario "left deleted" step (and Step `too_large` field for early ItemTooLarge) before M04 starts, in the next amendment.
- M02-5: fake_connector.py (~line 212) raises plain ConnectorError for oversize -> make it raise ItemTooLarge (or let core check apply); add fake_connector.py to M02-5 paths. Map ItemTooLarge to `skipped` ONLY around fetch (CheckedConnector passes a connector's ItemTooLarge from changes/discover/permissions through with its own text; optional follow-up: replace with fixed-text ContractViolation outside fetch).
- M02-6: spell out coverage when a live change names a collection that discover doesn't return (kit rules only, not run-time checks).
- docs/work/README.md "Connector items": canonical URLs emitted in normal form (no default port, no leading zeros in port, lower-case scheme and host).
- M03-3+: authenticate/map_principals can't bound an adapter that swallows cancellation and never returns; a hard latency bound needs another mechanism.
- PRs #41 and #42 overlap only in docs/status.md: whichever merges second merges main and keeps both sides.

## From PR #41 (M03-2) architect review (PASS at 2274b34); ruling on decision 7 -> next amendment (M02-10)
- Decision 7 ruling: rule stays (exact matching, honours service:/user: grants); NO write path may store them (evidence.record and connector contract keep refusing); M02-9 amendment 2 narrowed: "honoured" = how rule treats such evidence, not permission to store. Future write path for platform principals needs amendment/ADR, own item, Security review.
- Record in: M03-2.md (narrowed reading), M02-5.md (evidence.record InvalidInput on platform namespace -> item-level error with `error` evidence, never store principal), M03-4.md (leak test: fake connector reports user:/service: grant, named subject never sees item).
- M03-3: RunContext carries same Subject entitlement was built from, test scope principals == subject's; DB errors and ValueError from entitlement fns -> 503 fixed body.
- M03-4: reason codes internal: every invisible case and non-existent id give same answer; decide facts_unavailable -> empty or 503 (uniform); leak suite in tests/permissions/leak/.
- M08-M10: call visible/decide per asset+revision on current evidence never per blob, filter before titles/snippets/counts; response caches reuse decision_cache key helpers, include deleted and source-enabled flags, capped by remaining freshness, re-read facts to build key.
- M02-5: use freshness_from_settings; never UPDATE evidence rows in place (cache assumes evidence id immutable).
- Next migration: trigger blocking UPDATE on permission_evidence; optionally CHECK refusing service:/user: principals (then two M03-2 tests become pure-rule tests).
- Config minor: connector-type pattern in config.py copies name grammar in brain.core.principals (keep in sync); hyphenated type names can only be set via JSON form (document); `__` delimiter applies to any future nested setting.
- PR body minor: decision 8 wrong re evidence_unknown caching (harmless).
- After merge: M03-2 status entry names the squash commit.

## From PR #41 reviewer (PASS at 2274b34), non-blocking
- permission_policy.py:87-96,141-145: Freshness built directly takes unbounded seconds; huge window makes pure decide raise OverflowError (docstring says never raises); Settings can't produce it; evaluator maps to facts_unavailable. Bound Freshness at construction (follow-up).
- config.py:132-137: override keys checked only against connector-type grammar, not registered types; misspelt type silently accepted (real type keeps default window). Validate against registry at startup (when registry known) or document.

## From PR #41 security review (PASS at 2274b34), non-blocking -> carry into the next amendment (M02-10)
1. evaluator.py:99, decision_cache.py:93: in-place UPDATE of a permission_evidence row keeps cached `visible` up to cache lifetime (reproduced); no code path updates rows today; make table append-only (trigger) in a migration - name the item that adds it (candidate M02-5 which owns evidence writes, or M03-4).
2. permission_policy.py:131 `remaining`: read_at near datetime.max raises OverflowError, blanks whole visible batch when cache used (availability only, stays closed).
3. Cache key does not include freshness windows in force; a cache shared by callers with different windows could serve stale visible (reproduced): include the window in the key, or document one cache per Settings.
4. Reason codes distinguish missing asset from deleted/out-of-scope: M03-3/M03-4 give one external answer for all.
5. sources.py:146 only checks connector_type not blank: a source stored as `Wiki` gets default window instead of `wiki` override; validate connector_type against name grammar at write.

## From PR #42 (M02-7) architect re-review (PASS at 77ccecd) -> next amendment (M02-10)
1. README "Connector items" rule 1: paths NFC-normalised; no ZWJ/ZWNJ/variation selectors/no-break or other non-ASCII spaces/invisibles; no segment only spaces or only dots (look-alike dots folded); source names with any of these go through the documented reversible escape (as for / in titles); paths need not be unique, external_id is the identity.
2. Rule 3: canonical_url normal form: port omitted or no leading zero; no whitespace of any kind.
3. Rule 5: text/kind/status exactly str, flags exactly bool, no subclasses/str enums (kit rule value-type).
4. M02-5: catch ItemTooLarge before ContractViolation (subclass); decide whether fake raises ItemTooLarge (decision 6 left ConnectorError).
5. M03-3 amendment item 4 sentence on suppressed __context__ out of date (guards leave no context); canary test still applies.
6. "left deleted" step in standard_scenario (and Step too_large) before M04.
7. docs/work/M02-7.md: record decision 9 (no leading-zero ports) as amendment under criterion 5.

## From PR #42 reviewer re-review (PASS at 77ccecd), non-blocking -> M02-10 amendment / follow-up
1. connector_contract_values.py:106: kit doesn't type-check FetchedItem.title, canonical_url, owner, fetched_at (never compared; registry rebuild refuses).
2. connector_contract_values.py:69, connector_contract_evidence.py:46: deleted field / raising principals container stops raw kit with bare AttributeError/RuntimeError instead of named rule (diagnostics only).
3. connector_fields.py:97-104: NFKC folding only for dot segments; still pass: fullwidth colon/letter drive letter (C\uff1a/x), chars folding to text containing slash (U+2100,2101,2105,2106), segments ".. " and " ..". Beyond criterion 6; candidate follow-up: NFKC-normalise-then-check whole path or refuse non-NFKC.
4. connector_rebuild.py:66: deleted optional Change field reads as class default None (valid result).
5. PR body decision 3 old exception list (cosmetic).

## PR #42 round 3 (Security FAIL at 77ccecd: B3 tzinfo) - follow-up not done in round 3
- Kit accepts a bogus `deleted` on the revocation step (the evidence of `a` after the revocation is never compared) - kit gap, not a leak; candidate follow-up in the next kit amendment (with "left deleted" step).

## From PR #42 round 3 architect review (PASS at a352bcf) -> M02-10 amendment
1. README "Connector items" rule 5: times exactly stdlib timezone or ZoneInfo (prefer timezone.utc); ZoneInfo-by-key depends on tzdata in base image (python:3.12-slim-bookworm has it).
2. Rule 1 paths: NFC by connector; exact str; newly refused: U+00A0, U+3000, invisibles, dot-only segments, chars folding to slash or drive letter; real names containing U+00A0/U+3000: connector maps via reversible escape or `skipped` with a reason.
3. Exact str/bool fields; each external id once in a Discovery.
4. M02-5 criterion 4: read_at "stored as given" -> "the same instant in UTC".
5. M02-7.md criterion 5: record decision 9 (normal-form ports, leading zero refused).
6. Follow-ups: "left deleted" step in standard_scenario; fake raises ItemTooLarge (M02-5); kit accepts bogus `deleted` on revocation step.

## PR #42 round 4 (Agent FAIL at a352bcf: B4 metaclass __eq__ in `type(tz) in STDLIB_TZINFO`; Security PASS; Architect PASS) -> deferred to M02-10 amendment
- File-share connector containment test (M04+ files lane) must cover non-folding path chars: U+3033, U+2CC6, U+1735, U+0337/U+0338, U+20E5, U+2AFB, U+2AFD, U+29F5, U+29F9; dot-likes U+0701, U+A4F8, U+00B7, U+2E2E; U+00A5/U+20A9 (backslash under Windows best-fit); `a/C:x`, `Α:x`; `CON`, `a/b:ads`, trailing dots/spaces.
- A connector's own ConnectorError subclass and CancelledError pass through with own text (documented out of scope).

## From PR #42 round 4 architect review (PASS at 2513c35) -> M02-10 amendment
1. README Connector items, collections: Discovery.collections/items and ChangeBatch.changes exactly tuple or list; PermissionEvidence principals exactly frozenset/set/tuple/list; no generators/views/custom collections; connector_type exactly str.
2. Times: exactly datetime (no subclasses), tzinfo exactly timezone or ZoneInfo; ZoneInfo offset of a day or more refused.
3. Source config: exactly dict or MappingProxyType holding only dict/list/tuple/str/int/float/bool/None (no OrderedDict/defaultdict/enums/Decimal).
4. M02-5: injected clock returns plain datetime with timezone.utc (datetime.now(UTC)); record_unreadable runs to_utc on now; RevisionInput.reason exactly str; statuses and reasons plain literals never StrEnum.
5. M03-3: identity adapters build Subject principals as frozenset/set/tuple/list; Caller.expires_at follows exact-datetime rule.
6. docs/work/M02-7.md: record decisions 18-20 as amendments, add brain.core.exact_types to "In".
7. Low: service_identities.validated_principals still uses ABC isinstance on admin input -> align with is_exactly when next touched.
8. Optional: architecture-test rule forbidding `type(x) in`, `type(x) ==` and ABC isinstance on connector-supplied values in brain.core.connector_* and utc_times.
Note: Architect created .venv in /home/user/the-brain (git-ignored); checkout restored to claude/jolly-wozniak-lfp64t.

## From PR #42 round 4 reviewer (PASS at 2513c35), non-blocking -> M02-10 / follow-up
1. catalog/evidence.py:46 validated_principals still ABC isinstance(Sequence) before exact-type check (probe: __class__ property returning list accepted); no src caller passes connector objects yet (engine passes core-made). catalog/revisions.py:37 (source_revision.strip()) and :95 (content_hash !=) accept str subclasses (engine-made input). Harden when M02-5 wires them (M02-5 item).
2. Mutant not caught: evidence.py:68 `return read_at` instead of `return normalised` passes all tests; add an evidence-side test that the stored value is the normalised UTC value.
3. connector_registry.py:68 and :163-164 call factory() and read connector_type outside _guard; a factory/property raising anything other than AttributeError reaches register/build callers raw (B1 kind at registration) - follow-up.

## From PR #42 round 4 Security reviewer (PASS at 2513c35), non-blocking
N1 connector_rebuild.py:42,66,76,77,83: dataclasses.replace reads instance __dataclass_fields__ (connector can shadow); build from dataclasses.fields(<class>).
N2 catalog/revisions.py:37,42,95: RevisionInput fields not exact str (str-subclass content_hash skips RevisionConflict; non-str source_revision raises raw AttributeError). Close before/within M02-5.
N3 catalog/evidence.py:46 ABC Sequence check; raising __iter__ escapes raw; same pattern at core/service_identities.py:88 (pre-existing).
N4 testing/connector_contract_evidence.py:50 kit does not check principals collection exactly frozenset; kit messages include type(error).__name__ (connector_contract.py:118, connector_contract_checks.py:111,132,136,186,224) - connector-chosen text, test time only.
N5 removing assignment at catalog/evidence.py:89 leaves tests passing (same as reviewer note 2).
Info: CPython 3.12.13 ZoneInfo.from_file segfaults on ~5% crafted TZif; relevant to connector code parsing untrusted TZif (M04-M06).

## From PR #44 Architect review (PASS at 770f4f4)
- Make the kit-gap follow-up a work item now: M02-11 (lane core, security_critical, depends M02-7), scheduled after M02-5; M04 connector items depend on it. (Orchestrator: have an Architect add it as a small docs PR after M02-10 merges.)
- M02-5 gains 13 amendments: watch the 300-line rule; consider moving amendment 4 (exact types in catalog/service_identities) into its own core item.

## From PR #45 Architect review (PASS at 61a6581), non-blocking (M03-3)
N1 At merge: add "PR #45" and squash SHA to the M03-3 row/entry in docs/status.md (do it in next amendment/status update).
N2 Next amendment: M03-4's visibility queries use scope.principals, NOT subject.principals (they differ when the mapping is empty). Write down the M02-10 1 reading: "scope principals equal subject principals" applies to a non-empty entitlement; empty mapping gives empty entitlement (narrower).
N3 Authenticator infrastructure failure gives 401 (guard turns every adapter error into one authentication error): fails closed; M12 may want a metric telling auth failures from infra failures without telling the caller.
Developer decisions accepted: fixed answers 401 invalid_credentials/403 forbidden/400 invalid_sources/503 unavailable; X-Brain-Sources narrows service runs too; no authenticator => every run 401; no mapping provider => user run 503; short-lived connection per run (M10 follow-up: shared pool).

## From PR #45 Reviewer (PASS at 61a6581), non-blocking (M03-3)
R1 run_identity.py:18-19 and raises at 144-145,167,182,212: "leave __context__" mutants survived (503 raised inside except without `from None`; `raise _refusal(401) from exc` in _caller). No leak today (HTTPException handler logs nothing), but no test pins the "no __context__" docstring claim. Add a direct test on `resolve` (follow-up; M03-4 or M10).
R2 run_identity.py:206 empty mapping: M02-10 1 equality cannot hold; reword in next amendment (same as Architect N2).
R3 test techniques (constraint drop in throwaway DB; monkeypatched load; Caller forged via object.__new__) accepted.
R4 per-run connection: M10 pool follow-up already recorded.

## From PR #45 Security reviewer (PASS at 61a6581), non-blocking (M03-3)
S1 core/identity.py guards catch Exception only: an adapter raising a BaseException subclass gives a server error, not the fixed 401/503 (no RunContext, text not logged by the JSON formatter). Decide: catch (or deliberately propagate) in a core item; test it. Candidate: M02-11 kit/core item.
S2 empty entitlement: M02-10 1 equality only for non-empty (same as Architect N2/Reviewer R2).
S3 _service_run runs load and service_entitlement as separate statements at READ COMMITTED (different snapshots possible): M10 reads entitlement and items in one snapshot.
S4 upper-case UUIDs accepted although docstring says canonical (normalised, harmless): fix docstring or refuse.
S5 no rate limit before authentication (M12). Uncaught mutant: relaxing `type(config) is not RunIdentityConfig` to `config is None` (matters only if something else sets app.state.run_identity).

## From PR #46 Architect review (PASS at abaea65), non-blocking (M02-4) -- items 1, 2 must be amended into docs/work/M02-5.md BEFORE M02-5 starts
1. Pool budget and heartbeats: while a handler runs, the heartbeat briefly takes a pool connection for one statement. No deadlock provided the handler never locks its own jobs row inside its batch transaction. M02-5 states this; its pool-max-2 test makes a heartbeat fire during a batch. Worker docstring and docs/developer-commands.md say a handler holds no connection while running: add the heartbeat exception.
2. One sync per source at a time: the queue does not stop two jobs of the same source running together (overlapping due times with concurrency > 1, or a handler whose lease was lost running until the next heartbeat). Fix: the batch transaction locks the source's sync_checkpoints row (FOR UPDATE) before reading the checkpoint. Test: two concurrent syncs of one source.
3. Record criterion 6 as built: next_run_after(attempts, now, job_id), 30 s doubling to 3600 s cap, minus up to 25% deterministic jitter.
4. M12 follow-up: succeeded/dead rows pile up and their keys must outlive the due time they dedupe: retention rule for finished jobs, plus index on (lease_until) WHERE state='running' for the expired-lease scan in lease.
5. Migrations: M02-5 and M02-6 take 0006 and 0007.

## From PR #46 Reviewer (PASS at abaea65), non-blocking (M02-4)
R1 jobs.py _BURY and _LEASE do not use partial index jobs_due_idx: at 100k queued rows EXPLAIN shows seq scan per lease (~9 ms), each idle runner polls once a second. Add index on (lease_until) WHERE state='running' (follow-up; M02-5 migration 0006 or M12).
R2 kinds=None leases every kind: a worker with no handler for a kind spends one attempt of that job. M02-5 passes kinds= from its handler map when workers are specialised.
R3 Times come from the caller's clock, not the DB: clock skew across hosts moves lease expiry. Fine for one service; note for scale-out.
R4 enqueue re-reads the key after conflict; under REPEATABLE READ inside a caller's outer transaction that read could miss the other writer's row. Correct under READ COMMITTED (default). Note for M02-5.
Survivors (equivalent/defensive): attempts<max_attempts lease predicate; last_error keeps-last-2000 vs first-2000 (single-char test text); CancelledError in _serve.

## From PR #49 Reviewer (PASS at 2f3d8e5), non-blocking (M02-11)
1 M02-4 amendment M02-11 2: "cancellation does not call fail" holds only when the worker task is cancelled; a handler that raises CancelledError itself is recorded via jobs.fail as "CancelledError" (worker.py _process work.cancelled() branch). Clarify wording in next amendment.
2 M02-12 criterion 3 test: "still serving it, and raising ItemGone from fetch" is ambiguous about which calls still show `a`. Clarify.
3 M02-12 criteria 5 and 10: tests but no explicit mutation named (criterion 11 covers generally).

## From PR #49 Reviewer round 2 (PASS at 01fe466), non-blocking (M02-11) -> M02-5 Developer prompt
1 No named test isolates the asset_changes row-count comparison: add a case where a sync writes a row without moving deleted_at or current_revision_id (rename, or delete then restore) and name the mutation (drop only the count).
2 Say whether reconcile's own earlier write to an asset in the same run (re-ingest then evidence refresh) updates its snapshot or each asset is written once per run (else false skipped_concurrent); say what happens to a snapshot asset that vanished at write time (purge cascades its rows).
3 asset_changes is append-only by convention only (no trigger, unlike evidence): snapshot function lives in brain.core.catalog; PR states no code path updates/deletes a log row.
4 Amendment 10 and docs/work/M02-11.md cite "Architect review of PR #49, blocking finding B1": reads oddly once merged (cosmetic).

## From PR #49 Reviewer round 3 (PASS at 54fc57b, moot after next head), non-blocking -> M02-5 Developer prompt
1 M02-5 amendment M02-11 10 "Writes" bullet: "lock the asset row as they do today" true only of apply_change and evidence.record; record_unreadable does not exist yet: M02-5 adds it under the same asset row lock.
2 M02-5 migration: the sync_checkpoints row inserted only for locking holds no checkpoint (null), read as "none" (Developer settles).
3 Snapshot reads every asset of the source in one statement: page-size note can wait for M12.
## From PR #49 Architect round 3 (FAIL B3 -> fixed in next head): lesson: evidence must be recorded after apply_change for EVERY asset live at end of the item's transaction, including reconcile's own restore.

## From PR #49 Architect round 7 (PASS at 82a58e4), non-blocking -> M02-5 Developer prompt (wording/decisions for the Developer, state in PR body)
1 Part e "written at most once per run" -> "per attempt" (retry tests already enforce).
2 Part d "exactly three cases" omits part f's replayed `deleted` on a live, unlisted, unchanged asset (gets `error` evidence only).
3 Reconcile missing-item `deleted` raising CatalogError goes to the failure record, whereas a sync rolls back the whole batch (8b): "as in a sync batch" ambiguous.
4 When a reconcile write transaction rolls back, state whether the 8e `error` write applies to the item (else a poison item stops every reconcile run of that source).
5 `ItemGone` from reconcile's own fetch not listed in part f (closed by M02-8 amendment 11): add one line.
6 Two tests patch evidence.record to raise: record_unreadable must not call through that patched name.
7 Last sentence of part e describes a restore; for a re-created (purged) asset the failure record creates it live with `error` evidence (closed either way).
8 Replayed failure record carrying a source revision: whether revision is written again unstated (both safe).

## From PR #49 Architect round 8 (PASS at 9f08a03), non-blocking -> M02-5 Developer prompt
1 docs/status.md M02-11 entry still says "at most once per run"; M02-5 part e says "per attempt" (align in M02-5's status update).
2 Test "retried re-ingest": state "the retry's fetch raises again" and "the retry's read is later than the sync's grant read" to make it exact.
3 A reconcile missing-item deletion that raises has no case-table row/test (M01-9 8b: whole write transaction rolls back); say whether the 8e immediate `error` evidence write applies in reconcile (a poison item stalls every reconcile of its source: liveness only, bounded by D5). M02-5 adds the row, the test and the 8e statement in its PR.

## From PR #49 Reviewer round 8 (PASS at 9f08a03), non-blocking -> M02-5 / M02-12 Developer prompts
1 M02-5 part d (line ~133) and row ~154: every CatalogError in reconcile's write for an unchanged item goes to the error record; part f sends a raising missing-item `deleted` to whole-transaction rollback: one clause makes explicit (M02-5 Developer).
2 "retried re-ingest" test: state the read_at ordering (sync grant read before retry's read), else the named mutation cannot make G see X.
3 docs/status.md M02-11 entry looser than work file ("always records evidence" wider than part d; "once per run" vs attempt; "BaseException in every guard" vs five guards): align in a later status update.
4 M02-12 criterion 9: on Python 3.12 a real CancelledError subclass raised after the guard's own time-out propagates; rule (iii) is empty in CheckedConnector._guard (M02-12 Developer states this).

## From PR #50 Architect review (PASS at 81befef), non-blocking (M02-5) -> next amendment (M02-13?)
1 A connector whose pages exceed BRAIN_SYNC_BATCH_SIZE stalls its source permanently and connectors cannot learn that size: connector items need a page-size rule, or size goes into SourceLimits (contract change first).
2 NoProgress only catches an empty page: an incomplete non-empty page with unchanged checkpoint would loop forever; also check `not complete and next == saved`.
3 Items skipped for max_item_bytes or denied are not re-fetched after the limit is raised / source allows them until source revision changes (liveness only).
4 connector_api gains `registered_types` (additive re-export outside a contract-first PR): record in the next amendment.
5 docs/work/M02-6.md names ingest.py/reconcile.py; as built coverage calls belong in ingest_item.py, reconcile_write.py, item_writes.py: update before M02-6 starts.
6 M02-12 lands second on top of the fake's ItemTooLarge change (its work file says so).
7 docs/status.md M02-5 entry should name PR #50 and the squash commit.
8 Shorten the M02-5 title in agents/work-items.toml to match the PR title (80 chars).

## From PR #50 Reviewer (PASS at 81befef), non-blocking (M02-5)
R1 cron_calc.py:178-201 longest_gap: with one matching day in the 366-day window and 2+ due times that day returns the gap between those times (repro: longest_gap("0 0,1 1 1 *", 2026-06-01 UTC) returns 1h, ~364d correct) so the M02-9 1 freshness warning stays silent (warning only; no test). FIX (follow-up item).
R2 BatchTooLarge: SourceLimits carries only max_item_bytes so a connector cannot know the batch limit (same as Architect 1).
R3 Lock order (checkpoint row then asset rows) has no test: taking an asset lock before checkpoints.lock in reconcile._write leaves all 61 tests green. Add a lock-order test (follow-up).
R4 Evidence append-only and every sync/reconcile read adds a row per item: grows unbounded; M12 retention follow-up.
R5 ingest_item.py:203 replayed gone:<key> deletion counted `deleted` not `replayed` (counts only).
R6 engine_source.py:257 and ingest_item.py:242 use `assert` for invariants (stripped by -O): replace by explicit checks (cosmetic).

## From PR #50 Security reviewer (PASS at 81befef), non-blocking (M02-5)
S1 item_writes.hide_item logging str(error) instead of class name survives all tests (errors come from the DB driver; no connector data path): add a log-text test.
S2 Liveness: a connector returning the same NON-EMPTY batch with complete=False and same checkpoint loops forever (1,699 committed batches in 5 s); NoProgress only catches empty batches; with worker concurrency 1 every other source stalls: same as Architect 2: check `not complete and next == saved`.
S3 Accepted stale-grant paths (M01-9 4): restore whose fresh read has older read_at leaves the pre-deletion grant current; connector clock ahead of platform clock can let a grant outrank a later `error` by up to that difference (bounded by D5).
S4 ItemGone on reconcile's fetch for an item a sync changed during the pause: reconcile writes nothing (next reconcile).
S5 cancelled run leaves sync_runs row `running` (M12 sweep follow-up in status).

## PR #128 (M02-13) Agent review PASS 2e8d4d8, non-blocking notes (follow-up amendment PR "M02-14" or fold into prepare of the item named)
1. No test asserts every item's milestone is in [scope] (narrowing scope to M11 not caught).
2. M04-1 SSRF fetch layer needs an operator allow-list for private hosts, or Confluence/Jira/GitHub Enterprise/embeddings clients cannot use it. M08-1's dependency on M04-1 may be unnecessary. (prepare M04-1 / M08-1)
3. M09-7 (SCIP indexing of untrusted repositories) should be security_critical = true. (flag fix before M09-7 starts)
4. M12-1/M12-2 metrics could disclose source names/counts if the endpoint is unauthenticated. (prepare M12-1)
5. M10-4 does not depend on M05-4 (SHA-pinned reads). (check at prepare M10-4)
6. D11 and the p95 responsiveness figure are not named in any item title. (M11 / M12 prepare)
7. M07-5, M08-3, M05-3 look large (consider splitting at prepare). M08-8's dependency on M04-10 (Samba stand-in) serialises it needlessly.
8. M09-1 amends ADR 0003: declare docs/adr/README.md in shared if it adds an ADR file.
9. No item names commit indexing for GitHub.

## PR #134 (M02-6) Security review PASS ecfa8e1, non-blocking notes
1. tests/test_architecture.py check_coverage_counts can be bypassed: `from brain import core` then `core.coverage.counts`, a concatenated view name, dynamic import with no literal name. Fix: flag brain.core imports and non-literal imports, or make it an allowlist (core, permissions, testing).
2. Free-text skip reasons from discover stored verbatim in coverage_items.reason and asset_revisions.reason (a fake "token=... /srv/share/hr/salaries.xlsx" landed verbatim). Follow-up: limit both columns and DiscoveredItem.reason to the identifier pattern in engine_reasons (overlaps Architect blocker 1 on reason validation).
3. `indexed` does not mean visible: M03-4 filtered counts must come only from brain.permissions decisions.
4. When M03-2 run-scoped roles are used, REVOKE access to coverage_items and coverage_counts from any role serving callers and test it.
## PR #134 Architect review FAIL ecfa8e1 non-blocking
- `stale` row can stay stale indefinitely when fetch and discover keep returning the stored revision: M12 lag follow-up.
- 0007 backfill comment wrong for no-revision skipped assets (they become discovered).
- coverage_items.collection_id is a copy: M03-4 must group by assets.collection_id as the view does.
- collection FK has no ON DELETE: M12 purge/retire must handle coverage rows first under the same lock order.
- recorder checks only "in a transaction", not that the checkpoint lock is held.

## PR #134 re-review at 1d88943: Architect PASS, Security PASS. Non-blocking, for a cleanup item (M02-14) / later work files
- coverage-counts rule: close the re-export bypass (`from brain.core.item_writes import coverage` then `coverage.counts`): flag any import whose last segment is `coverage` and any bare name `coverage` outside allowed packages. Accepted residual: names built from pieces ("cov"+"erage").
- Free-text `DiscoveredItem.reason` is stored verbatim in coverage_items.reason and asset_revisions.reason (operator-only today): limit both columns and DiscoveredItem.reason to the identifier pattern in engine_reasons BEFORE M10/M12 show reasons to anyone (needs an issue/work item; assign to M12-3 prepare or M02-14).
- M03-2 run-scoped DB roles: REVOKE coverage_items/coverage_counts from caller-serving roles, with a test.
- The allowlist rule is broad: the M10/M12 item that serves filtered coverage via brain.permissions.views must narrow it.
- `coverage_items.collection_id` is a copy: M03-4 groups by assets.collection_id. Collection FK has no ON DELETE: M12 purge handles coverage rows first. Recorder does not assert the checkpoint lock is held.
- Shared scratchpad collisions: reviewers must use mktemp -d, never fixed scratchpad paths (a reviewer ran mutations in another reviewer's worktree once; reverted).

## PR #128 (M02-13) Architect PASS 96c6dea, non-blocking
- M05-4 (unflagged) gives files/commits their repository's permission evidence like flagged M05-8: fine only if it reuses M05-3's evidence function unchanged, otherwise flag it. (prepare M05-4)
- M04-4 work file: an internal host the operator allow-lists is also `public`, as the spec decides for the web crawler. (prepare M04-4)
- Issue #55 (M04-4) scope text still mentions "registration": dropped by Orchestrator edit (see below).

## Orchestrator process notes (for a cleanup/docs item, e.g. M02-14)
- Work files for M04–M12 are NOT prepared via separate docs PRs: the Orchestrator creates the item branch+worktree (pushed at once), an Architect commits docs/work/<key>.md to that branch, then a Developer continues on the same branch and opens ONE PR with the work file and the implementation. The scheduler's `prepare` line only clears when the file is on origin/main, but a pushed branch counts as running, so no duplicate. Document this in docs/agents.md and .claude/commands/orchestrate.md, and consider having schedule.py read docs/work/<key>.md from the item's branch.
- Work file authors for M05-4: reuse M05-3's evidence function or flag M05-4; M04-4: allow-listed internal host is also `public`; M08-3: revocation removal tested against M08-2.
- Reviewers/agents must use mktemp -d, not fixed scratchpad paths.

## For M09-1 prepare (from M07-1 Architect)
- ADR 0003 rule 5 says adapters and fakes live in brain.core/brain.testing; the M07-1 work file puts the extractor adapter and its fake in `brain.extraction` (brain.core may not import brain.extraction). M09-1's amendment must record this exception and add brain.extraction's import allow-list and the exact-type rule to tests/test_architecture.py (M07-1 has a lane-local test until then).
- M07-1 depends on M02-5 needlessly (harmless).
## For M04-10/M07-4/M08-5 and a core item: BRAIN_TEST_SMB_*/TIKA/ZOEKT constants in brain.testing.services (lane core) need a core item or first consumer's lane. Existing four compose services keep fixed ports and project name `brain`: agents running the full stack in parallel clash; later infra item.

## docs/status.md corrections for the cleanup item (found at PR #134 c7d2ce9, Security delta check)
- M02-6 entry: reword "a reason code, never exception text" to "a reason code, or the skip reason `discover` gave"; add the follow-up (limit reasons to a code pattern before M10/M12 show them) under "Follow-ups".
- Restore "Item: M12-9." in the "M12, sweep" follow-up line (dropped in the merge resolution).
- Add squash SHAs after merge: M02-6 (PR #134), M02-13 (PR #128 = e53c37d), and every later merged item.

## PRE-EXISTING FAULT found at PR #134 (Developer probe): connector-chosen `title` with NUL (DataError) or a lone surrogate (UnicodeEncodeError) aborts the whole sync/reconcile run on every retry (a connector can wedge a source). external_id/path/collection id are already refused at the connector guard as ConnectorError; canonical_url accepted. Needs a core item (add to M02-12 amendment or the cleanup item M02-14): validate every connector-supplied text field with one shared predicate (UTF-8 encodable, no NUL, bounded) at the guard so a bad item gets the per-item failure record. Treat as security-relevant (availability of other sources' content, D13 deletions never run).

## From M03-4 prep Architect (for later work files)
- M10-1 and M12-11 work files must carry: no privilege on raw coverage table/view for a caller-serving DB role, with a test (whichever first creates a role). M10-1 also: read everything in one REPEATABLE READ snapshot (views never open/commit transactions).
- Whichever of M12-3 or an M10 item first puts the word "coverage" in a caller-facing module needs tests/test_architecture.py (lane core): declare it shared in agents/lanes.toml for that item, or add a small core item M12-3 depends on. M03-4 exposes `views.visible_counts` (no "coverage" in public names).
- M03-4: Freshness upper bound and freshness window in the decision-cache key still open from amendment M02-10; `views` answers only when scope.principals == subject.principals (permission rule unchanged; changing it needs its own PR).

## PR #135 (M04-9) Architect review PASS b207a30, non-blocking (for later work files / cleanup)
1. BRAIN_TEST_* constants (eight names + a reader for the SMB password file that never prints it) in brain.testing.services (lane core): fold into M02-12 (asked its amender) before M04-10.
2. test-services.sh always starts all three stand-ins (~2 GiB of limits per run): small infra follow-up item so a caller can start only what it needs (10 parallel Developers).
3. M08-5: decide where Zoekt indexing runs in tests and deployment (brain image has no zoekt-git-index), take the image ref from compose.yaml. M04-10, M07-4, M08-5 must declare compose.yaml in `shared` in agents/work-items.toml (cleanup item M02-14 edits the toml).
4. M04-10: synthetic identities appear as unix-style SIDs (S-1-22-*): ACL mapping must not depend on that form; with `force user` every file is owned by the test account: owner-based rights tests need the stand-in changed.
5. M07-4: Tika's two heaps + other JVM memory + 128 MiB /tmp all count against its 1 GiB limit: measure with a large synthetic document.
6. M12-11: carry over Tika config, Zoekt without -pprof, blocked outbound network for Tika/Zoekt, image digests instead of tags; re-check image licences (Samba licence read from an image label).
7. Stack budget at 4992 of 5120 MiB: any new long-running service must take memory from others.
8. Tighten checks: services with `restart: "no"` skip healthcheck and limit rules; tag rule accepts any suffix after three numbers.
9. The required `ci` job pulls from three registries on every run: an outage blocks merges.

## PR #136 (M07-1) Developer hand-back, for later work files
1 BaseException classifier duplicated in extractor_guard (none in brain.core on main); after M02-12 merges, consider reuse (cleanup item).
2 M07-3: Markdown with text before the first heading is `corrupt` in the fake's `sections` layout; M07-3 must decide.
3 Extractors.candidates() returns SelectedExtractor snapshots (not bare adapters); M07-2/M07-4/M07-5 build on that.
4 asyncio allowed in fake_extractor.py as well as extractor_guard.py (criterion 13 widened).
5 Merge commit of main on that branch lacks trailers (not amended, by rule).

## PR #136 (M07-1) Architect review PASS 296e0da, non-blocking -> later work files
1 M07-4/M07-5/M07-6: asyncio.timeout only cancels the await; Docling/OCR are CPU-bound sync, so untrusted parsing must run in a separate killable process with memory limit and no network; make kill-on-cancel and memory bound acceptance criteria. Guard has no memory bound; output bounds checked after whole doc built.
2 M07-2: guard input `too_large`/`timeout` depend on deployment limits but are stamped with adapter name+version: must not become permanent cached results under hash/essence/name/version key; retry on limit change; extractor_error retryable; guard input too_large and adapter too_large share a reason code.
3 Format evolution: decode accepts only format 1; whichever item bumps format says multi-version decoder vs re-extraction (M12-4).
4 M07-3: `sections` layout cannot hold text before first heading; use `lines` with `section` set for Markdown/HTML or amend spec (preamble anchor).
5 M07-4/M07-5: sheet element rows not checked against SheetAnchor rectangle size.
6 M08-3/M08-9/M10-4: element keys stable only within one revision (prefix edits), not across revisions: index by (content hash or revision, key), cite revision+anchor_text, decide access per revision through brain.permissions before any text/count.
7 M09-1: ADR 0003 amendment adds brain.extraction to tests/test_architecture.py with lane import allow-list; records adapter+fake live in brain.extraction (rule 5) and asyncio allowed in extractor_guard.py and fake_extractor.py.
8 docs/status.md: after merge add M07-1 merge SHA (criterion 15); stale phrase "CI is the first run on the pull request" to update.

## PR #136 (M07-1) merged f501592; Agent review non-blocking
1 extractor_guard._stamp reads hash/essence from request AFTER adapter runs: read before the call (hostile in-repo adapter could change stamped hash; invalid value raises out of guard). Cleanup item.
2 brain.extraction __init__ does not export MAX_PAGE/MAX_SLIDE/MAX_SECTION_DEPTH/MAX_LINE (criterion 11); test compares __all__ to a self-written list.
3 isinstance vs issubclass(type(e)) swap for plain Exception / BaseExceptionGroup survives tests (no spoofed __class__ test).
4 status.md: add M07-1 merge SHA f5015920f291bc39ad79132c9706d7e3654c0e85 in a later status update (also M02-6 6258c30, M02-13 e53c37d, M04-9 when merged).

## PR #135 (M04-9) Architect PASS 1b52fd6, non-blocking
1 check-jvm-heaps.sh:3 comment says tr/grep/head only but line 25 uses cut (comment wrong).
2 check-jvm-heaps.sh:25-27 only finds -Xmx at start of a line in the argfile; skips an unreadable argfile; M07-4 must watch if JVM options move into argfile.
3 forked JVM inherits JDK_JAVA_OPTIONS=-Xmx256m; the -Xmx512m on its command line wins; check reads only command line (note for M07-4).
4 docs/status.md M04-9 entry says "Nine mutations" but PR body lists 16; runner timings from ad26e10 stale: fix in later status update.

## M02-15 Developer notes (from PR #140 Architect PASS 7efd59a, non-blocking)
1 Refused ChangeBatch checkpoint: outcome not spelled out; whole batch fails each retry until connector fixed; kit `[text-value]` should catch it first; state this and test nothing is partly written.
2 Non-str change_key fallback digest depends on entry position: a replay in different order writes a second error record (harmless, item stays hidden); document it.
3 Ids over 2048 bytes stored before M02-15: say whether the PR relies on "nothing is deployed" or adds the optional lookup.

## M02-15 Developer: ALSO from Agent review PASS 7efd59a (non-blocking, but apply in the item PR and amend the work file there)
4 Replacement key is derived from the refused key only: a connector reusing one bad key for a `changed` and a later `deleted` on the same item makes the deletion look like a replay until reconcile (D13 delay). Include the change KIND in the digest (and keep it deterministic); add a test.
5 Refused Checkpoint.value outcome is unstated: state it (whole batch fails closed, nothing partly written) and test it.
6 4(c): a reconcile item with a refused path and no stored asset: state "counted refused, no asset" as for sync.

## PR #141 (M02-12) Developer hand-back, for M02-15 and later
1 M02-15: text check per entry goes in connector_rebuild._built/_field_values; rule `text-value` beside `value-type` in connector_contract_values (kept as separate functions).
2 Metaclass MRO: issubclass on real type can be fooled by a metaclass overriding mro() to list KeyboardInterrupt (adapter gains nothing it cannot already do); left as is.
3 Mutation 5(a) only red with bare AttributeError because guard uses getattr.
4 Kit fetch/permissions failures use `raise ... from None` inside the except; connector exception stays in __context__ (never in message).
5 Standard scenario's oversized item is max_item_bytes+1 bytes (50 MiB with default source): connector items passing a source with a large limit should know.
6 Merge commits of main on that branch lack trailers (default merge message).

## PR #141 (M02-12) Architect PASS 38c157f, non-blocking
1 connector_registry.py:86 `declared_namespaces` has no caller in src or tests: M02-15 holds this file next and can remove it.
2 Kit only forces a final left-deleted step and a too-large item through standard_scenario: each connector item's own scenario should include both and assert report.left_deleted >= 1 and report.too_large >= 1 (add to every connector work file or to docs/work/README.md "Connector items" rule 17).
3 connector_contract_values.py:131 label "the fetched item.content" cosmetic.

## PR #141 (M02-12) Security review PASS 38c157f, non-blocking -> cleanup/M09-1/M12 items
1 check_exact_type (tests/test_architecture.py) does not catch: alias (M = Mapping; isinstance(x, M)), match class pattern (case Mapping():), x.__class__ == str, type(x).__name__ == "str", builtins.isinstance, getattr(cabc,"Mapping"), operator.eq(type(x), str), a module's own @runtime_checkable Protocol. None in covered modules today; follow-up should add at least match pattern, __class__ comparison, runtime_checkable Protocol (M09-1 owns architecture rules).
2 guard_exceptions.py:49-69: KeyboardInterrupt past MAX_WALK (10000) group members gets the fixed error (acceptable, documented).
3 A connector calling current_task().uncancel() after a real cancel then raising Boom: guard gives ConnectorError, outer cancellation lost (listed follow-up; result is an error never evidence).
4 Real CancelledError/KeyboardInterrupt/SystemExit pass the guard carrying the connector's own text (by design); no handler outside the guards catches BaseException; a future top-level logger must keep this in mind.

## PR #141 (M02-12) Agent review PASS 38c157f, surviving mutations -> M02-15 / cleanup item
1 guard_exceptions.py:76-77 no test that plain Exception is still converted while the surrounding task is being cancelled (return cancelling>0 survives).
2 connector_contract_evidence.py:51 isinstance(member, Principal) not caught: no test uses a Principal subclass as member.
3 guard_exceptions.py:33,66-70 MAX_WALK/walk-error branch beyond the work file; no boundary test at 10_000.
4 guard_exceptions.py:89-91 running loop with no current task not covered.
5 tests/core/test_guard_exceptions.py:359-374 + identity.py:31-34: MyCancel test only holds on Python 3.12 (3.13 asyncio.timeout turns any CancelledError subclass into TimeoutError); requires-python >=3.12; CI uses 3.12.
6 connector_rebuild.py:56-57 exact-type check in _field_values not caught (defence in depth).

## PR #142 (M03-4) Architect PASS 5ba50c0, non-blocking -> later work files
1 PR body says 137 leak tests; status.md says 142 (align at merge/status update).
2 M10-4: VisibleAsset holds only current_revision_id; reading a pinned older revision needs a per-revision rule added to views first (permissions lane contract change); api lane must not read asset_revisions directly.
3 M10-2: D4 warnings `stale`/`permission_unverified` and captured revision timestamp are not on VisibleAsset; add in permissions lane first with leak cases if the envelope needs them.
4 M08-2: per-hit verification builds on evaluator.visible for batches of hit ids; visible_assets lists one source and does not fit.
5 M08-7, M09-11, M10-6, M10-8: import tests/permissions/leak/corpus.py and harness.py read-only, or declare those paths in work-items.toml.
6 Performance (M10, M12-3): visible_counts evaluates every live asset of a source per call; listing sorts by path COLLATE "C": next item holding migrations/ should add a partial index (source_id, path COLLATE "C", id) WHERE deleted_at IS NULL and measure.
7 M03 Verifier after merge: docker compose up -d --wait; uv run pytest tests/permissions tests/api tests/test_architecture.py against Compose PostgreSQL, none skipped; leak suite with CI=true and no BRAIN_TEST_DATABASE_URL must stop with an error not skip; re-apply mutants 01, 02, 03, 04a on a copy of main (each must break a leak test); ci green on merge commit; status.md lists M03-1..M03-4 with merge SHAs. Record result in status.md.

## Prep branches (work files ready, no PR; start Developer on item branch cut from these)
- M08-1: prep-m08-1-embeddings-adapter @ e96d424442362e7900fc894406e6f6b1c1b98f7f (16 criteria; not security-critical; httpx runtime dep, skip if M04-1 moved it)
- M04-11: prep-m04-11-job-handlers @ 657959c0283413938844450cc5466dedeac77376 (14 criteria; starts after M02-15; re-read ingest.py/reconcile.py/engine_counts.py first; behaviour change: exit-exception groups propagate)
- M09-1: prep-m09-1-adr-rules @ 3c3766d439e52d30409337f529c5513a2104b25e (12 criteria; starts after M02-15, both edit tests/test_architecture.py). OPEN POINT: docs/adr/README.md says accepted ADRs immutable; M02-13 amended ADR 0003 in place. Keep in-place dated amendment; add a one-line follow-up in status.md (not a blocker). Decisions: package table fails closed; worker = composition root; operations and api never import each other (M12-1, M12-8 need own app).
- M04-1, M12-7, M12-9: prep Architects running.
- M04-1: prep-m04-1-fetch-layer @ ab31f75af63a19d4fcec81ab1dcc12080e55031f (18 criteria; ALSO changes agents/work-items.toml: M04-1 depends += M02-15; the PR must fix the M04-1 row's depends in the docs/status.md plan table; httpcore becomes runtime dep; netguard extended to block name lookups; egress-proxy question = owner follow-up, add to "Waiting for the owner" in status.md as non-blocking; M04-4 note: an allow-listed internal host is also `public`).
- M12-7: prep-m12-7-secret-allowlist @ 3ab86fe8b23b8ead1e6e2e86ca5a17848bc78947 (10 criteria, security-critical). FOUND: on main a source config with credential_ref: database_password lets its connector read the DB password; M12-7 closes it (platform secrets never bindable). Table source_secret_bindings; file_secret_reader requires bound= with no default; PR must add "Connector items" rule 19 to docs/work/README.md (connector engine-level tests bind their test secret with secret_bindings.bind). Edits ingest.py/reconcile.py call sites: rebase if M02-15 merges first. Owner follow-ups: DB role for API process without write on bindings table; test on real K8s secret volume (integration gate).
- M12-9: prep-m12-9-sweep-retention @ 2c2041ad07b43644e78f2d33c7e6f54022d29af2 (15 criteria). ALSO changes agents/work-items.toml (M12-9 depends M02-6 + M04-11; shared += src/brain/config.py) and status.md plan-table row. So M12-9 starts AFTER M04-11. Migration 0008 (next free at b5742bd; renumber if another merges first). Owner follow-ups: job-retention defaults (7d succeeded, 30d dead); whether sync_runs rows are ever deleted.

## PR #143 (M02-15) Developer carry-over (non-blocking, for later items)
1. M02-12 guard_exceptions mutations still uncovered (plain Exception converted during cancel; 10_000 walk bound): cleanup item.
2. Connector items (rule 18) must run kit rule `text-value` and clean titles with connector_api.text_ok.
3. Mutation (1) for FetchedItem.path/canonical_url only caught by field-table test.
4. Reconcile snapshot comparison can hide a wrong deletion as skipped_concurrent: future reconcile tests assert that count.
5. CheckedConnector no longer a Connector; Registry.get returns a factory of CheckedConnector; returns CheckedBatch/CheckedDiscovery.

## PR #142 (M03-4) Agent review PASS 5ba50c0 (Opus), non-blocking -> later work
1. views.py:80-81,251-254: second page of visible_counts never tested (_COUNT_PAGE 1000; 2 surviving mutants: `a.id >=` cursor, loop stops after first page). Fix: monkeypatch page size in count tests.
2. tests/permissions/test_revocation_and_cache.py:194 does not isolate the connector-type window in the cache key (keying on freshness.window("") survives).
3. views.py:67 removing COLLATE "C" from ORDER BY survives; deployment-independent ordering untested.
4. docs/work/M03-4.md changed by prep-amendment commit (docs lane); same pattern as #141, left to Architect.
5. PR body says 137 leak tests, it has 142 (fix at merge).

## PR #143 (M02-15) Architect PASS 993aca6, non-blocking
- At merge: status.md M02-15 entry names the branch but not PR #143; add PR number + squash SHA.
- M04-1 prep: use exported MAX_URL_BYTES instead of 4*MAX_URL_LENGTH; its M02-15 dependency only on that branch's work-items.toml (must land with the PR).
- M04-11 prep: ingest.py/reconcile.py change, runs gain a `refused` count; only a rebase needed; class-name rule shared already (engine_counts.class_name uses is_class_name).
- M09-1 prep: text_policy now exists, pure; ADR package table should state connector_refusals is core-only; consider rule that connector_api re-exports nothing from it; consider rule forbidding get/Registry calls under brain.connectors (connector_api exports `get`, connector could build another type's CheckedConnector).
- M12-7 prep: line refs ingest.py:57 / reconcile.py:70 stale (now ~62 / ~76); refer by function name.
- Re-check "ids over 2048 bytes cannot exist (nothing is deployed)" before first deployment (M12). guard_exceptions cleanup item still open.

## PR #142 (M03-4) Security PASS 5ba50c0, non-blocking
1. views.visible_assets / visible_counts: an evaluator error on one page counts that page as nothing visible and paging continues (shows less, never more) - docstring claim "fewer than limit = no further visible asset" is then wrong. M10 must call `views` inside its REPEATABLE READ transaction so an aborted transaction raises -> caller answers 503.
2. Same count-paging test gap as Reviewer note 1.
3. Two mutants change no outcome at this head (evaluator._VISIBLE_FACTS deleted_at/enabled; principals in cache key): covered by other layers.
4. By design a revocation committed elsewhere is served until the caller's REPEATABLE READ transaction ends; D13.

## PR #143 (M02-15) Agent review PASS 993aca6 (Opus), non-blocking
1. reconcile.py:164: `read=None` for skipped_concurrent refused item untested (survives; not fail-open).
2. connector_rebuild.py:236: valid + refused collection with same external_id not caught as duplicate (harmless).
3. text_policy.py:36: catalog accepts change_key up to 2064 bytes vs guard 2048; a guard-bypassing caller could store 2049-2064 (under B-tree limit).
4. Refused Checkpoint.value stops the source until the connector is fixed (by design); connector items keep checkpoint values within the bound.
5. NOTE: the reviewer's first test run re-pointed shared /home/user/the-brain/.venv at its worktree (restored with uv sync --frozen). Tell agents to use own venv (UV_PROJECT_ENVIRONMENT in their mktemp dir).

## PR #143 (M02-15) Security PASS 993aca6, non-blocking (all need post-construction mutation of a Change; none source-text reachable)
1. connector_rebuild.py:148 _kept_path: path-rule re-check on a refused entry untested.
2. reconcile.py:164 _refused_unit Read(ERROR) untested (same as Reviewer 1).
3. reconcile.py:118 reconcile log line "connector entries refused": no canary/external-id test (only sync worker's log is tested).
4. text_policy.py:51 replacement_key: for a non-str key with constant next_checkpoint, two refused events of same kind at same position for one item get the same key; 2nd (e.g. revocation) skipped as replay until freshness window lapses.
5. ingest_item.py:112: criterion 4(b) "no stored asset can carry a refused id" does not hold for str-subclass/blank id equal in value to a stored id (revocation writes nothing); post-construction only.
6. connector_rebuild.py:214: in reconcile, one collection with a refused name hides every item naming it (sync creates it by id): availability gap, matters for M04-4, M04-6.
7. Refused Checkpoint.value stops the source; a coverage/run alert later (M12) would help.

## Item branches in flight (work file on the branch, Developer continues; no PR from Architect)
- M05-1: m05-1-github-permission-mapping (Developer ac43c972fd275023b opus). Decisions: numeric ids not logins; principals github:user/<host>/<id>, github:team/<host>/<id>, github:org-members/<host>/<id>, github:instance-users/<host> (replace illustrative shapes in docs/work/M03-1.md); fail closed with PermissionUnknown. FOLLOW-UPS: M05-3 fetch by numeric ids, complete only when all pages read, read_at before first request, refuse non-canonical host at source config, re-read repo permissions often enough for revocation window; M05-4/M05-8 reuse mapping; M05-6 namespaces exactly {github}, kit rules 17/18. Owner items (integration gate): affiliation=all semantics, child-team inheritance, anonymous_public per host, custom roles/Mannequin invisible, enterprise-wide internal visibility needs new principal, deployment mapping provider must emit exactly these shapes.
- M04-2 (m04-2-crawl-scope-rules), M06-1 (m06-1-confluence-permissions), M04-6 (m04-6-local-file-share): Architects writing work files.
- M06-1: m06-1-confluence-permissions @ 5b9135e (Developer af9380b21c00b5e0c opus). Decisions: access = AND of levels (space view + every ancestor view restriction); emit only principals whose every holder passes all levels; unknown restriction/op/status or incomplete empty listing -> PermissionUnknown; no admin override; anonymous -> public only when certain; principals confluence:user/<instance>/<userKey>, confluence:group/<instance>/<name lowercased>; escape reversible+injective. FOLLOW-UPS: M06-2 reads with clock before each read, re-read descendants when ancestor restriction changes (or say reconcile covers it), user active state must not default to active; M06-3 runs restriction-change scenarios via kit; M06-5 (Jira) states its own copy of the escape (cannot import this package). Owner items: real Data Center install (M06-4 licence gate): group case-insensitivity, restriction listing shape/paging, admins cannot read restricted pages, anonymous never passes restriction, deactivated/nested groups; deployment identity mapping must use userKey + exact escape and never give principals to deactivated/unlicensed accounts; freshness window for type confluence <= reconcile interval. Possible later: conjunctive evidence in permission model (needs ADR + Security review).

## PR #145 (M02-16) Developer carry-over
- smb_host only accepts loopback IP literals (localhost refused): M04-10 must pass literal 127.0.0.1. smb_port/share/user have no readers; consumers use services.require(services.SMB_PORT) etc. ZOEKT_INDEX_DIR has no directory check (M08-5 decides). smb_password returns plain str: never log/exception text; M04-10 keep it out of SMB client debug output.
- PR sets M02 milestone row Implemented (M02-12/14/15/16 merged) and M02-15 merge SHA 6a2bbe6c47a5691fef6dabfbfd937a5e8a477c37.
## M04-2 prep (m04-2-crawl-scope-rules @ 032acd356911da16fda666c789f13e96656810d0, 15 criteria, not security-critical)
- No __init__.py in src/brain/connectors/ or tests/connectors/ (outside lanes; namespace packages verified to pass mypy/ruff/pytest). Own-lane inits only. Pure *_policy/*_calc modules, hand-written RFC 3986 parser, IDNA 2003 stdlib. Owner items: default crawl budget (max_depth 10, max_pages 10000, max_query_variants 100, 64 segments, 3 repeats), merge http/https copies by rule?, use rel=canonical as hint? Follow-ups: M04-3 robots after scope check, sitemaps through same frontier; M04-4 fetch only frontier URLs, report redirects, test fetcher accepts every generated URL, keep frontier out of checkpoint, unknown-key check, allow-listed internal host = public; M04-4/5 titles via rule 18 + kit text-value; later: UTS 46 with idna dependency. Issue #53 deps list lacks M02-15 (ignore).

## PR #145 (M02-16) Architect PASS 4014264, non-blocking
- At merge: add PR #145 + squash SHA to M02-16 entry and M02 row in docs/status.md (status-sync PR).
- M02 needs a Verifier run on main after merge (spec M02 "done when"); record result in M02 row.
- M04-10 work file: address from services.smb_host() (always 127.0.0.1), password only from services.smb_password(); BRAIN_TEST_SMB_PORT is a string -> convert + range-check; tests take SMB address from nowhere else.
- M07-4 work file: read URL with require(TIKA_URL); client uses Python sockets (netguard watches).
- M08-5 work file: ZOEKT_URL and ZOEKT_INDEX_DIR only from test-services.sh (tests skip locally with test-env.sh only); write index shards only under ZOEKT_INDEX_DIR.
- M04-6: m04-6-local-file-share @ a7c0dd6 (Developer af603700569df5463 opus). 16 criteria. Item id fid:<n> (st_ino / SMB file id in M04-10); hard links skipped; one root one collection `share`; base_url required, never file: link; revision sha256 of bytes; stateless change detection with resumable cursor (first pass `added`); `permissions` always raises PermissionUnknown (mode bits/ACL/fs: mapping = M04-7); run_contract cannot pass before M04-8. FOLLOW-UPS: M04-8 deletions/renamed need state beyond 4096-char checkpoint (contract question at M04-8 prepare), dir chmod doesn't change children's keys, empty/unmounted root would let reconcile delete everything, dir ctime change re-hashes subtree; M04-10 implement ShareBackend + backend_conformance with server clock and reparse points refused; M12/contract: page size vs BRAIN_SYNC_BATCH_SIZE (SourceLimits), operator allow-list of local roots, discover holds whole listing in memory. Owner item: file-share citation links to operator-configured web base URL.
- Parent __init__.py decision: NO src/brain/connectors/__init__.py or tests/connectors/__init__.py (lane rule); sent to M05-1 and M06-1 Developers as correction.

## M05-1 Developer hand-back (PR #146 head 9f38d44)
- M05-3 must: fetch by numeric id; complete=True only when every page read; read_at before first request; canonical host (>=2 labels) refused at config time; TeamTree only for org-owned repos with org_id == owner id.
- M05-4, M05-8 reuse repository_evidence unchanged. M05-6: principal_namespaces = frozenset({NAMESPACE}).
- Namespace-style parents: test modules import as <lane>.test_*; test basenames need only be unique within one lane; ruff isort puts tests.* beside third-party in one module.
- Owner items 1-6 live in M05-1 entry in status.md (affiliation=all content, child-team inheritance, anonymous_public per host, custom roles/Mannequin/>50k readers/evidence size, internal repos narrowed to org members, mapping provider principals).
- Decisions for Architect: hosts need >=2 labels; present null = unknown; stricter than work file (TeamTree for user-owned repo unknown, every repo team in tree, non-str dict key unreadable, same id as User and Bot conflict, repository_id/anonymous_public/read_at checked on every path).

## M06-5 Architect (work file f661399 on m06-5-jira-project-roles), non-blocking
- Work file says add empty parent connector __init__.py files (as M06-1 did): DO NOT (lanes forbid; namespace packages verified). Developer must amend that decision in the PR.
- Fixture hosts differ: M06-1 example.org vs M05-1/M06-5 example.test: pick example.test (RFC 6761-like reserved) for new work.
- docs/work/README.md connector rules could say both all-or-nothing (M05-1) and drop-principals-and-mark-inexact (M06-1, M06-5) are allowed.
- Jira DC REST may not expose who belongs to an issue security level: M06-6 must escalate under Waiting for the owner; M06-8 container check covers it.
- Developer must check each REST shape against public Atlassian docs (criterion 9); Architect fetched none.

## M10-1 Architect (work file a1fb34a on m10-1-run-identity-snapshots), non-blocking
- status.md "M10 and M12, database roles" follow-up lists M10-1, M12-11: M10-1 PR narrows to M12-11 at merge (criterion 16); also removes its three M10-1 follow-ups.
- No item bounds how long a run holds its snapshot + pool connection: needs setting in config.py (shared); follow-up for M12-10 or first item needing it.
- M10-3..M10-5, M10-7 work files must repeat: read only through read_in_run; search-engine hits re-decided inside the snapshot (M08-2).
- Database roles belong to M12-11 (needs migration + deployment credentials).

## M08-2 Architect (work file 231f487 on m08-2-index-filter-verification), non-blocking
- M04-11 work file/PR must make a new current evidence row reach the index terms refresh even when principals are unchanged (else docs drop out of candidates one freshness window after last indexing).
- No test_architecture rule stops a module outside brain.permissions calling permission_policy.decide: M08-2 crit 11 adds check in permissions lane; later core item or M09-1 moves it into tests/test_architecture.py.
- M08-3, M08-4, M08-5 work files must repeat M08-2 binding rules (counts/facets from verified hits only; limit+1; filter inside vector query as pre-filter; dynamic strict mapping; terms refreshed on every new evidence row; index responses never cached); M08-4 must show real OpenSearch == `matches` reference semantics.
- Subjects with >65536 principals get no search results (documented bound). Rank order influenced by invisible docs via corpus stats: out of scope. Sources have no deletion marker.

## PR #146 (M05-1) Architect PASS 9f38d44, non-blocking
- Work file decision 2 should state: host needs >=2 labels, dotted IPv4 accepted (config rule).
- PROCESS ITEM (Architect): without parent tests/connectors/__init__.py pytest imports test modules as top-level `github.test_*` while helpers load as `tests.connectors.github.*`: one file can load as two modules; a future third-party package named github/web/confluence could clash. Decide: who owns the two parent files, or `--import-mode=importlib` in pyproject (shared file). Settle before M05-2 (HTTP client) lands. Same applies M04-2, M06-1, M06-5, M04-6.
- Host form differs: M06-1 lower-cases, M05-1 refuses non-canonical; each connector's config step must fix/refuse host at setup time.
- 50 000 principals per item possible (owner follow-up 4): measure evidence cost (M05-4).
- M05-2: client passes decoded JSON as plain dict/list/str/int/bool; other type => whole item unknown. M05-3: see M05-1 Developer notes + re-read collaborators/teams within github freshness window (D13), team_tree=None for user-owned repos. M05-5: list GitHub App permissions (collaborators affiliation=all, repo teams, org team tree). M05-6: gather owner follow-ups 1-6 for integration-gate list.

## PR #146 (M05-1) Reviewer PASS 9f38d44, non-blocking
- team_tree_policy.py:80-81 "team not in tree" check in with_descendants unreachable (evidence_policy.py:197-198 checks first): harmless, surviving mutant. Consider a cycle case in hostile.py so fuzz/hostile suites catch cycle-check removal too.
- Verdict-body gotcha: gate regex also matches "fail" after an underscore: keep file names like test_fail_closed.py out of verdict bodies.

## PR #146 (M05-1) Security PASS 9f38d44, non-blocking
- valid_id accepting bool via isinstance(value,int): TeamTree(org_id=True) matches owner id 1 (read_tree in team_tree_policy.py); add a TeamTree(True, ...) test.
- Listings carry no repository id: binding to the right repo depends on M05-3 fetching by numeric id and complete only after the last page; M05-3 review must check both.
- Team principals only as current as the mapping provider (owner follow-up 6): other shapes match nobody (safe).

## M06-1 Developer hand-back (PR #147 head f154e28)
- M06-2 must call fold_group_name on space-grant names before building Grants (unfolded raise); apply with_user_states to parsed restrictions and pass same UserState values in AccessInput.user_states (read times count toward read_at).
- status.md entry says "PR (number added at merge)": set to #147 + SHA at merge.
- Decisions for Architect: restriction shape (docs draw arrays; kept paged results/size/limit/_links.next; bare list => PermissionUnknown), entry types, empty listings, folding, user state, instance key (leading zeros dropped in port, IPv6 refused, trailing slashes dropped), page tree ancestors must be pages, narrowing wording (holders set never grows; added principal only user principal except from public).
- Owner items in "Waiting for the owner" (M06-4 container checks, identity-mapping shapes, confluence freshness window <= reconcile interval).

## PR #147 (M06-1) Architect PASS f154e28, non-blocking
- STATUS SYNC after merge (do in the status-sync commit, not in the PR, to avoid a new head): M06 milestone row "Not started" -> "In progress" with M06-1 Implemented + PR #147 + squash SHA; "Waiting for the owner" user principal text should read "escaped userKey".
- M06-2: instance_key once; build model only via fold_group_name, parse_restrictions, with_user_states; call map_access; keep paged restriction shape; nested-group memberships with incomplete marking on paging; read user states (else escalate to owner); platform clock before each read; log only reason codes+counts; re-read descendants on ancestor restriction change or state reconcile does; namespace exactly `confluence`.
- M06-3: restriction-change scenarios via kit and CheckedConnector incl. adding users to a restriction (oracle covers groups only), rule 17 ending, registration under M04-12. criterion 5 wording (narrowing = holders) must be restated in next Confluence work file.
- M06-4 owner gate: restriction shape/paging, group-name case, admin/anonymous, deactivated users, nested groups. M06-5..8 Jira: own copy of escape + instance-key rule, same principal shape, same holder-based narrowing wording.
- Identity mapping (owner, with M03-1) must produce exactly these strings incl. escape + instance key; if shared code needed => contract change in its own PR. Conjunctive evidence stays an ADR candidate.
- utc_time reads the clock inside access check called by the rule module: note for later rule modules.

## PR #147 (M06-1) Security PASS f154e28, non-blocking -> MUST go into the M06-2 work file as criteria (confluence lane owns these files)
1. restriction_policy._listing ignores `start`: page past the end (start=25, empty results, size 0, no next) parses as NO restriction = widens to space grants. Fix in M06-2: treat start != 0 as incomplete; M06-2 passes only first-page byOperation objects.
2. with_user_states discards UserState.read_at (30-day-old active state gives evidence dated at page read time): M06-2 passes same UserState values in AccessInput.user_states, or _active trusts only UserState values.
3. AccessInput.ancestors defaults to () == root page: caller omitting the chain widens to space-level check. M06-2: REMOVE the default; always pass full chain; test it.
4. empty-string userKey dropped without a reason, exact stays true: count under user_key_missing.
- 3 equivalent mutants (instance.py '@' check, isspace() in escape form A, leading-combining-mark escape): no test pins which escape form the id takes; add a test.

## PR #147 (M06-1) Reviewer PASS f154e28, non-blocking -> M06-2 work file
- with_user_states: last duplicate UserState wins (False then True => active=True); access_check raises on same duplicate: make helper strict too.
- access_policy.py:146-151 covered set updated before unrepresentable-id check survived (narrows only): add test. principal_policy.py:242 leading-combining-mark form A escape unpinned: add to test_escape_forms (identity mapping M03-1 must reproduce). instance.py:42-43 '@' check is equivalent to none (harmless; may remove).

## M04-2 Developer hand-back (PR #148 head bcc9718)
- M04-3: apply robots after the scope check; sitemap URLs through the same frontier. M04-4: fetch only frontier URLs; report redirects via Frontier.redirected; test fetcher accepts every generated URL; frontier out of the checkpoint; unknown-top-level-key check there (M04-2 parses only its own keys); allow-listed internal host treated as public. M04-4/5: titles through rule 18 with kit text-value. Later: UTS 46 with idna dependency. Issue #53 deps list lacks M02-15 (ignored).
- Owner item in status.md: default crawl budget/trap constants, merging http/https twins, rel=canonical hint.
- Decisions for Architect: QueryRule(kind name|prefix); host-less exclude rule matches every host; absent rule port = scheme default; redirect alias counts toward max_pages (2 slots); ContentIndex.observe raises InvalidValue on same URL different digest; extras parse_rules(), WebUrl.effective_port; item_path > 4096 chars -> host[_port]/~<sha256 of external id>; empty ref with base = base; `1a:b` and `:x` => scheme; VT is control char not trimmed.

## PR #148 (M04-2) Architect PASS bcc9718, non-blocking
- status.md entry says "twelve pure modules": it is eleven + __init__: fix wording in status-sync commit.
- Memory: max_pages up to 1,000,000 and URLs up to 2048 chars => several GB: M04-4 states a memory budget or owner defaults question covers upper limit. Exclude rule without a port does not exclude other ports: M04-4 documents it.
- M04-3: sitemap URLs normalised and offered via same Frontier recording depth; robots refusal own reason code (<=40 chars, passes text_ok); own settings beside config_policy.KEYS (may use parse_rules).
- M04-4: fetch only Frontier.pop() URLs; after redirect pass normalised final URL to Frontier.redirected (out_of_scope/excluded -> redirect_out_of_scope; budget/trap reason recorded + coverage incomplete; final already seen => requested URL not an item); observe only final URLs once per pass; other members of duplicate group = duplicate_content, links not followed; pass number in checkpoint, frontier/per-page revisions out; decide unchanged page not a new event every pass (change_key includes pass number); unknown top-level key check; memory budget; test M04-1 fetch layer accepts every URL from criterion 7 generator.
- M04-5: kit scenario rule text-value; static-site fixtures (loop, redirect to admitted page, duplicate body, redirect out of scope, budget cut => scope_incomplete); same ids across two passes in different crawl orders (D8).

## M02 Verifier PASS (main cfeacff, agent a114117f69d7b8449)
- Full suite with BRAIN_TEST_*: 4049 passed, 2 skipped (IPv6-only netguard); CI=true no vars: services fail not skip. e2e on live stack (kill worker mid-backfill, replay, rename/delete, silent permission change via reconcile, DB/S3 kill, source unreachable): no duplicates, coverage exact. 11 mutations red. Issue #150 (M02-16 entry lacks PR number + merge SHA: cfeacff, #145) filed, low.
- Known: stale `running` sync_runs rows after kill (M12-9 sweep), orphan blobs (D13 purge owner), skipped listing for already-fetched revision stays indexed (documented reconcile_calc rule). Image build failed on sandbox proxy CA (env only).
## STATUS SYNC PR TODO (docs only, own PR + Reviewer PASS + Architect): M02-16 PR #145 cfeacff (closes #150), M02 Verifier PASS evidence on M02 row, M05-1 #146 14c312c, M06-1 #147 f7393e2 + M06 row In progress + "escaped userKey" wording, M04-2 #148 + SHA + "eleven modules" wording (when merged), M03 verifier evidence already in.

## M04-6 Developer hand-back (PR #149 head be51caf)
- M04-7 (ACL mapping), M04-8 (sync renames/deletions, kit run_contract), M04-10 (SMB): reuse backend_conformance.ShareUnderTest and ShareWriter; MAX_DIRECTORY_ENTRIES read as backend.MAX_DIRECTORY_ENTRIES.
- discover holds the whole listing (memory on very large shares not verified). Merge commit be51caf lacks trailers (not rewritten). Permission tests skip as root: Developer ran with CAP_DAC_* dropped (setpriv --bounding-set=-dac_override,-dac_read_search); CI runs non-root.
- Owner item: which link a file-share citation carries (operator-set web base_url required).
- Decisions for Architect: criterion 6 example vs decision 8 (`.` escaped => %uDCFF%uDCFE%2Etxt); decision 12 realpath on root's parent; permissions always raises PermissionUnknown whatever config; extra checks (link count on both fds, OSError => fixed text, id collision across volumes: available wins over skipped).

## PR #149 (M04-6) Architect PASS be51caf, non-blocking -> later work files
- Post-merge status: add PR #149 + merge SHA to status entry and M04 row (N1).
- N2: local_backend.open_local raises ConfigError directly; seam says backends raise only backend error classes -> M04-10 keeps backend config checks in config_policy/open_backend or documents exception.
- N3: config_policy knows only backend="local", root local-only; M04-10 adds per-backend keys + selection in open_backend.
- N4: entries with path > 3968 chars counted in WalkStats but not in Discovery -> M04-8.
- N5: pytest import mode (shared-file process item after M04-1).
- M04-7: seam method reading evidence from same opened file; permissions gets ref w/o path (local backend can't open by inode -> resolve id from stored state or raise PermissionUnknown); traversal rights of every ancestor dir; fs: principals carry deployment host; owner on FetchedItem; dir chmod doesn't change keys of files below.
- M04-8: deletions/renamed/added state + kit changes-complete/recreate-added (settle contract first); guard empty/unmounted root must not delete all assets in reconcile; owner answer on citation link (base_url) BEFORE registration; N4; cross-volume collision drops skipped mount entry; cost of rehash when dir moves; factory, registration, kit scenario rule 17.
- M04-10: run backend_conformance.py unchanged with own fixture; N2+N3; server file ids unique per share; now_ns + clock margin from server; reparse points/DFS links as symlink/other_filesystem; map NTSTATUS to the four backend error classes.
- M12: batch size into SourceLimits (page_size follows BRAIN_SYNC_BATCH_SIZE); operator allow-list of local roots (closes trusted-parent premise of decision 12); bounded/streamed discover for huge shares.

## Timing flake in tests/core/test_connector_api.py (seen on PR #151 CI, 2026-12-21)
test_evidence_refuses_a_naive_future_or_missing_read_at[read_at2]: params use datetime.now(...)+timedelta(minutes=1) evaluated at COLLECTION; the suite now runs >3 min so the "future" value is already past -> DID NOT RAISE. Same latent flaw for +5 minutes. Fix: use a fixed far-future value (e.g. NOW-relative +1 day, or computed inside the test) in the next core-lane item (tests/core is core lane). Not caused by PR #151; one CI re-run allowed.

## M10-1 Developer report (PR #151) carry-over for M10-2..M10-7, M12
- M10-2..M10-5: call read_in_run once per request, build answer only from what read returned; never call resolve/run_context/a connection factory/open a transaction (test_api_rules enforces). Invisible or missing => not_found(); path ids via path_id; validate params BEFORE read_in_run (ValueError inside the run = 503). RunContext.warnings go into M10-2 envelope unchanged.
- Hits from a search engine: call inside read is NOT part of the DB snapshot; each hit must be re-decided with views/evaluator on run.conn.
- M10-7: same authenticate_run + read_in_run path.
- Open: bound on how long a run holds snapshot+pool connection (needs config.py setting; probably M12-10).
- run_identity.py is 265 lines: split before growth.
- Decisions to check: 400 has two fixed answers (invalid_sources header, invalid_request validation); missing database_password at startup leaves pool closed (503 runs, healthz ok); read_in_run checks config before authenticating; user CallerRun without subject => 503 NoSubject; path_id None unless exact str; criterion 11 "add a source" case cannot distinguish READ COMMITTED vs REPEATABLE READ.

## M06-5 Developer report (PR #153, Jira roles) carry-over
- M06-6: request permission schemes WITH user expansion or user holders drop; no DC REST resource in 9.12 reference lists who holds an issue security level => every secured issue stays PermissionUnknown (hidden) unless one is found; escalate under Waiting for the owner; reads must cover user active state + anonymous setting; call map_access and parsers, never copies.
- M06-8/owner: role user actor `name` = key or username? (Architect amendment before reading it; currently user actors dropped as user_unresolved); do applicationRole holders occur in DC schemes (kept per decision 3: Architect to confirm); group-name case-insensitivity; administrators reading secured issues; archived projects/issues; anonymous setting; identity mapping gives principals by user KEY never username, none to deactivated accounts; freshness window for type jira <= reconcile interval.
- M06-7: kit scenarios through CheckedConnector.
- Decisions to check: future read time via PermissionEvidence clock check; inexact marking (membership_unknown, user_unresolved, holder_unrecognised; empty applicationRole parameter never = any application); user state any False wins then any True; item kinds mismatch raises fixed message; role names exact + exactly one role else level holds nobody (role_unresolved); narrowing check.

## M08-2 Developer report (PR #152) carry-over for M08-3..M08-9
- M08-3: documents store IndexTerms.fields() exactly; perm_terms and perm_source keyword no normaliser, dynamic strict; ids terms_for_assets leaves out are deleted; terms refreshed on every evidence change (rule 6).
- M04-11 work file: carry rule 6 (new current evidence row with unchanged principals must still reach terms refresh).
- M08-4: QueryFilter applied as term/terms/terms/range gt in keyword filter AND as kNN pre-filter; None filter = no query; tests compare OpenSearch candidate set with `matches` (tests may call matches, src may not; test_search_entry_points enforces); paging and counts from verified hits only.
- M08-5: map each code hit to (asset_id, revision_id) before verify_hits. M08-6: title/path/link from VerifiedHit.asset, never expose scores. M08-7: extend this suite over real OpenSearch + Zoekt reusing harness.corpus_hits, Corpus.verified, SNIPPET-CANARY, OLDREV-CANARY. M08-9: rebuild repairs docs with old perm_version.
- Follow-ups in status.md: move entry-point rule into tests/test_architecture.py (core lane); 65536-principal bound; response-cache rule 10; timing and rank-order side channels.
- Decisions to check (Architect): index_terms_policy imports permission_policy (AssetFacts/Freshness/KNOWN) beyond what the binding text allowed (permission_policy is pure); principal_term via parse_principal; terms_for None when source_id not exact UUID; query_filter None when > MAX_QUERY_TERMS sources; reprs counts only; terms_for_assets accepts exactly list/tuple/set/frozenset; verify_hits empty answer w/o evaluator call in refused/empty cases + enabled/in-scope check; entry-point check flags star imports/getattr/dynamic imports; visible_until = now + remaining.
- Process note: the M08-2 work file written by the Architect had 3 extra top-level "##" headings -> scripts/agents test red. Architect prompts must say: keep exactly the standard headings (extras as ### subsections). Scratchpad is shared: agents must use private subdirectories.

## PR #148 (M04-2) Architect PASS 263d09a (delta) notes
- M04-4 must state a memory budget (max_pages up to 1,000,000 x URLs up to 2048 chars = several GB per pass) or the owner question on crawl defaults covers the upper limit.
- M04-4 must not call ContentIndex.observe a second time for a page re-fetched in the same pass.
- pytest import mode process item after M04-1 (web.test_* top-level).

## PR #151 (M10-1) Architect PASS bddecec, non-blocking notes
1. Run-hold bound belongs to M12-10 (lane api, holds config.py, depends only on M10-1): add M12-10 to M10-3's `depends`; list the bound under Follow-ups in status.md at next status sync.
2. run_identity.py 265 lines: next item that edits it (likely M12-10) first moves scope_in + two run helpers to own module, behaviour-neutral, re-exporting old names; can share borrow/snapshot/scope block repeated in resolve and read_in_run.
3. Cache-Control no-store on success set on injected response: lost if a route returns its own Response. M10-2 must use the injected response; M10-6 checks the header.
4. M12-11 (lane operations) does not declare migrations/ as shared: its work file must declare it, or role migration goes to a core item M12-11 depends on.
5. Decision 1 (two 400 answers) conflicts with criterion 1 wording "each status has exactly one body": fix wording in next M10 work-file amendment.
6. Decision 2 (missing password leaves pool closed): M12-11 manifests must gate traffic on /readyz, not /healthz.
- M10-4: per-revision rule in views (permissions lane, own PR) before pinned older revisions can be read. M10-2: D4 stale/permission_unverified warnings need permissions lane first. M10-2..5: never raise HTTPException inside read. M12-10: hold bound w/ setting, run_identity split, rate limit before authentication, auth-infrastructure metrics. M12-11: DB role w/o privilege on raw coverage tables + insufficient_privilege test.

## PR #153 (M06-5) Architect PASS 40b2334, notes
- M06-6 work file MUST put to the owner (Waiting for the owner): no REST resource lists issue security level holders => secured issues stay hidden (weakens spec s3 "issue security" to "secured issues hidden"); option: per-issue "users with permission" search (exact active users, never groups; paging/bounds; needs amendment + Security review); if owner keeps hidden, record dated spec amendment note on s3.
- M06-6: request permission scheme with user expansion; take platform clock before each read (user states, anonymous setting, username lookups); call map_access/parsers/with_users never copies; issue numeric id as external_id; re-read issues on scheme/role/level change or state reconcile covers it; log reason codes+counts only; namespace exactly jira. A lead not given counted user_unresolved (don't read as "no key" in logs).
- M06-7 kit scenarios via CheckedConnector: role grant/revoke, security level set/cleared, comment restricted, issue moved between projects, user deactivated, group renamed, rule 17/18 endings.
- M06-8 (owner gate): role actor name key vs username (then Architect amendment to parse_role_actors; parse_role_actors keeps no by_name ref for user actors so with_users does nothing today); applicationRole occurrence; security level members listable?; group name case; administrators reading secured issues; archived projects/issues; anonymous setting.
- Identity mapping (owner, M03-1): exactly these strings with this escape, by user key never username, nothing for deactivated/unlicensed; jira freshness window <= reconcile interval.
- Status sync PR: M06-1 detail line still says "PR (number added at merge)" -> fix; conflict risk in the M06 row with PR #153.
- Optional later: test that Confluence and Jira escape/instance_key agree on a generated set; permission model ADR (conjunctive evidence would make secured issues/restricted comments exact).
- PR #148 M04-2 merged 6690c3baf4fdb2367c70355d30781556967749e1 (issue #53)

## PR #154 (M04-1) Architect PASS 68748af, notes
- N1: fetch_ca_file loaded at first transport, not at start-up (criterion 11): bad/missing file makes source_for raise on first sync of every source after runs.start (leaves running row + raw exception). Fix in M04-12 (build TLS context once at worker start / Settings check).
- N2: reason tables exported as mutable dicts -> read-only mappings in a later core item. N3: PinnedTarget constructible by anyone; M04-10 and M05-7 must use only source.fetcher.pin and test it. N4: status entry needs PR #154 + squash SHA after merge. N5: ADR 0003 text lacks `network` and `s3-client` rules -> M09-1 records them. N6: brain.config imports brain.core.fetch_config + fetch_header_policy; those must never import brain.config (M09-1 may add rule).
- After merge: dated amendment in docs/work/M04-1.md recording the PR's decisions.
- M04-4: final URL is HttpResponse.url; followed-URL list starts with requested URL when any 3xx followed; final URL to frontier; link the fetcher refuses recorded `skipped` with reason code; allow-listed internal host counts as `public`.
- M05-2/M06-2/M06-6: `accept` must list every type server answers (GitHub answers application/json to vnd.github+json) or connector sends own Accept and leaves `accept` unset; dropped_headers>0 with needed header missing (Link, rate-limit) = incomplete listing never last page; check status before using content (3xx/4xx/5xx bodies not type-checked).
- M05-5: wrap derived tokens in connector_api.Secret before Credential.bearer; POST bodies <= 1 MiB; replay fake does not match request bodies (add matcher in core lane if needed).
- M05-7: git needs subprocess (banned in connectors by `network` rule): work file must choose core-side git adapter connecting only to pin's addresses vs named exemption with test; M04-10 SMB library same.
- M07-4, M08-1, M08-5: ssl/httpcore/h11 importable only by fetch_transport.py: operator-endpoint clients use httpx without importing ssl or work file amends the rule.
- Owner/integration gate: TLS trust in runtime image (OpenSSL default paths, Debian capath), real DNS vs real server.
- PROCESS ITEM (settled by Architect): pytest import mode: add empty tests/connectors/__init__.py (NOT --import-mode=importlib). New item "chore(tests): make tests/connectors a package and guard test package parents", lane cross, no shared file: (1) add tests/connectors/__init__.py to [lanes.core] paths in agents/lanes.toml (exact file), (2) add the empty file, (3) architecture test: every dir under tests/ with a test module has __init__.py up to tests/. Add as depends of M05-2, M04-3, M06-2 (first HTTP connector items). Architect opens it with its issue (in the status-sync/new-items docs PR after #154 merges).
- Also new item: clock-flake fix in tests/core/test_connector_api.py (core lane) - see flake note above.

## PR #152 (M08-2) Architect PASS 43bb9ed, notes
- Dated correction in docs/work/M08-2.md: index_terms_policy may import permission_policy (pure) -> accepted, no ADR/spec note.
- docs/work/M04-11.md (prep branch) must carry rule 6 (new evidence row with unchanged principals must still reach terms refresh).
- Status line for M08-2 needs "PR #152, merged as <sha>".
- VisibleAsset has no source-side revision label (commit SHA/page version): if citations need one it must come from a permissions-lane read, never from the index payload (M08-6, M10-2).
- MAX_HITS and MAX_ASSETS both 1000/call: M08-3 and M08-4 must batch within; candidate budget a constant.
- IndexTerms constructible w/o type checks: M08-3 tests check every stored doc == terms_for_assets(...).fields() exactly; a test where only end of freshness changes.
- Verified.fresh_until never in a response or cursor (M10-3; rules 1-4 and 9). M08-7: rule 11 + timing/rank-order side channels. Move search entry-point check into tests/test_architecture.py (M09-1 prep or a core item).

## PR #153 (M06-5) Reviewer PASS 40b2334 non-blocking test gaps (carry into M06-6/M06-7 or a cleanup):
holder_policy.py:113-116 userCustomField must not also read the field's groups (no test); access_policy.py:318 user keys must be compared case-sensitively at match time (K1 must not satisfy k1; no test); access_policy.py:268 exact role-name matching not pinned; access_check.py:350-352 catch-all `except Exception` path not reached by a test (chaining `from e` unnoticed); payload_policy.py:352 empty visibility `value` raising not pinned. 6 of 56 reviewer mutants survived.

## PR #151 (M10-1) Security PASS bddecec non-blocking
1. surviving mutant: a `read` raising HTTPException tested only with 404; parametrise /_test/raise with 403 and 503 (routing through SCOPE_REFUSALS survives). 2. NoSubject 503 in scope_in has no direct test. 3/4 already carried (no-store on own Response -> M10-2; run-hold bound -> M12-10).

## PR #153 (M06-5) Security PASS 40b2334 non-blocking
1 no test pins exact-case role-name matching for comment visibility (`Dev` vs `dev`; confirm on M06-8 how Jira compares role names). 2 `principal_policy.py:288` str.lower() vs Jira's Java lower-casing: M06-8 checks non-ASCII group names. 3 M06-6 must pass `instance_key(base_url)` and build each request from one client. 4 `http://h`/`https://h` same key but `http://h:443` -> `h:443` (inherited M06-1). 5 payload parsers not wrapped like `checked()`: malformed UserRef.value to with_users could raise bare TypeError. 6 public Atlassian REST docs not fetched; each documented difference only narrows access.

## PR #154 (M04-1) Agent review (Opus) FAIL 68748af -- blocking + non-blocking
BLOCKING: tests/core/test_fetch_text.py:107 builds FORBIDDEN_NAMES from LAYER_HEADERS of the module under test; write the 14 names from criterion 9 plus Proxy-* out literally (11 deletions uncaught).
Non-blocking: Host header on redirect hop untested; redirect loop not including first URL ends as redirect_limit; two separate Content-Encoding header lines untested; 304 body only replay transport; exactly 32 vs 33 DNS answers; plain_http_credentials port match untested; fetch_ca_file read at first job not start-up (disclosed); credential for origin B sent when A redirects to B (later API connectors stay on the credential's origin).
## STOPPED by owner request (user message: stop all development, switching Claude account). Agents killed: Developers #154 (a7d12de3e6a79c59e), #149 (af603700569df5463); Reviewers #151, #152; Security #152.
