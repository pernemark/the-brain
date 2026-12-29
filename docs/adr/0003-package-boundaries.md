# ADR 0003: Package boundaries

Status: accepted.

## Decision

1. `brain.connectors.<id>` imports the core only through `brain.core.connector_api`, and never another connector.
2. Only `brain.permissions` decides who may see content. `search`, `api` and `core` ask it; they never compute access themselves.
3. `brain.core` imports nothing from `connectors`, `search`, `extraction` or `api`.
4. Pure rule modules (`*_policy.py`, `*_calc.py`) do no I/O.
5. External services (storage, embeddings, identity, source systems) are used through adapters defined in `brain.core` with an in-memory fake in `brain.testing`.

`tests/test_architecture.py` enforces 1 to 3 by scanning imports.

## Reasons

A new source type must add a package without touching the core. A single place for access decisions makes the permission suite meaningful: if any other module decides access, the suite proves nothing.

## Amendments

The text above is frozen. This section amends it in place (decision of `docs/work/M02-13.md`, "New packages"); it is kept in step with `tests/test_architecture.py`, which enforces rules 1 to 3 of the decision and everything below.

### 2026-12-21 (M09-1)

Rule 3 now also covers the packages added for M04 to M12: `brain.core` and `brain.permissions` import nothing from `brain.connectors`, `brain.search`, `brain.extraction`, `brain.api`, `brain.relationships`, `brain.references`, `brain.mcp`, `brain.evaluation`, `brain.operations`, `brain.worker` or `brain.testing` (rules `core` and `permissions`). Rule 5 has the exception of paragraph 5 below.

**Package table.** Every package lists the packages it may import besides itself. A package missing from the table fails the rule, so a new package starts with a row here and a core-lane change to `ALLOWED_PACKAGES`. `brain` is `brain/__init__.py` and `config` is `brain/config.py`. `brain.__version__` may be imported by every package but `connectors`.

| Package | May import |
|---|---|
| `brain` | (nothing) |
| `config` | `core`, only the modules of paragraph 8 |
| `core` | `config`, `permissions` |
| `permissions` | `config`, `core` |
| `testing` | `config`, `core`, `permissions` |
| `connectors` | `core`, only `brain.core.connector_api`, and never another connector |
| `extraction` | `config`, `core` |
| `references` | `core`, `extraction`, narrowed by paragraph 4 |
| `search` | `config`, `core`, `permissions`, `extraction` |
| `relationships` | `config`, `core`, `permissions`, `extraction`, `references` |
| `api` | `config`, `core`, `permissions`, `extraction`, `search`, `relationships` |
| `mcp` | `config`, `core`, `api` |
| `operations` | `config`, `core`, `permissions`, `extraction`, `search`, `relationships` |
| `worker` | `config`, `connectors`, `core`, `permissions`, `extraction`, `references`, `search`, `relationships`, `api`, `mcp`, `operations` |
| `evaluation` | every package: `config`, `connectors`, `core`, `permissions`, `testing`, `extraction`, `references`, `search`, `relationships`, `api`, `mcp`, `operations`, `worker` |

The rule `packages` refuses an import of a package outside the row, `import brain` and `from brain import *` unless the row is every package, a relative import above `brain`, a name under `brain` that is no package of the table, a dynamic import without a literal name, and a module in a package without a row. The table keeps these decisions: `brain.worker` is the composition root and holds the entry points that need registered connectors or job handlers; only `worker` and `evaluation` import `connectors`, and only `evaluation` imports `worker`; `brain.mcp` is a facade over `brain.api` and never imports `permissions`, `search` or `relationships` itself, so the read API's leak suite covers every path MCP takes; `operations` and `api` import each other never, so operator data (raw counts, lag, source names) stays off the caller-facing app by construction; `brain.evaluation` is the top and nothing imports it; `brain.core` may keep importing `brain.permissions` (rule 2: core asks permissions).

1. **Fakes** (rule `fakes`). No production package imports a fake: `brain.testing` and `brain.extraction.fake_extractor` are imported only by `brain.testing` and `brain.evaluation`.
2. **Higher layers** (rules `core` and `permissions`). The list of rule 3 grows as above; `brain.testing` is on it too.
3. **Exact types** (rule `exact-type`). The modules that check values by exact type (`core/connector_*.py`, `utc_times.py`, `identity.py`, `guard_exceptions.py`, `exact_types.py`, and every module of `brain.extraction`) use `type(x) is C` or `is_exactly`. The rule refuses `type(...)` compared or read through `__name__`; `isinstance` and `issubclass` (also through `builtins` or a name assigned to them) against an abstract base class of `collections.abc`, `typing`, `numbers` or `abc`, also through an alias; a `match` class pattern against one; any read of `__class__`; `getattr` or a dynamic import of those modules; an `operator` comparison of `type(...)`; and `runtime_checkable`.
4. **References are pure** (rule `references`). Every module of `brain.references` imports no I/O module and calls none of `open`, `print`, `input`, `eval`, `exec` or `compile`; from `brain` it imports only `brain.references`, `brain.core.exact_types`, `brain.core.media_types`, `brain.core.text_policy`, and `brain.extraction` (the package root, or a model module of paragraph 5 other than `extractor_guard` and `fake_extractor`). `brain.references` is not in the scope of paragraph 3.
5. **Extraction exception to rule 5** (rule `extraction-model`). The extractor adapter and its fake live in `brain.extraction`, not in `brain.core` and `brain.testing`: rule 3 keeps `brain.core` from importing `brain.extraction`, and the model the adapter returns belongs to the package. The model modules `__init__.py`, `anchor_calc.py`, `anchors.py`, `document.py`, `document_codec.py`, `document_policy.py`, `errors.py`, `extractor.py`, `extractor_guard.py`, `fake_extractor.py` and `result.py` import from `brain` only `brain.extraction`, `brain.core.exact_types`, `brain.core.media_types` and `hash_bytes` and `validate_hash` of `brain.core.content_store`; do no I/O (`asyncio` only in `extractor_guard.py` and `fake_extractor.py`); and call none of `open`, `print`, `input`, `eval`, `exec` or `compile`. Modules the extraction lane adds later are bound by the package table only.
6. **XML only through `defusedxml`** (rule `xml`). No module under `src/brain` imports `xml`, `lxml`, `pyexpat`, `_elementtree`, `xmltodict`, `xmlrpc`, `plistlib`, `defusedxml.lxml` or `defusedxml.cElementTree`, turns off `forbid_dtd`, `forbid_entities` or `forbid_external`, or gives `BeautifulSoup` an XML parser. Parsed text is untrusted input (spec D11). A library that parses XML inside itself is outside this rule; the item that adds it says how its input is parsed, and the Security review checks it.
7. **Connectors never reach the registry** (rule `connector-registry`). A connector module uses none of `get`, `Registry`, `CheckedConnector`, `register` or `registered_types` of `brain.core.connector_api`: registration belongs to the composition root, and a connector that could look up another type's guarded connector could act as that type. `brain.core.connector_api` never imports `brain.core.connector_refusals`.
8. **What `brain.config` imports** (rule `config`). `brain.config` imports from `brain` only `brain.__version__` and the modules `brain.core.embeddings_endpoint`, `brain.core.embeddings_errors`, `brain.core.embeddings_space`, `brain.core.fetch_config`, `brain.core.fetch_header_policy`, `brain.core.secret_names_policy` and `brain.core.trusted_proxy_policy`. No module those reach through `brain` imports, transitively, may import `brain.config`, so there is no import cycle and no setting is read at import time. A new entry needs a further amendment. The entries are `CONFIG_CORE_MODULES` in `tests/test_architecture.py`.
9. **Where the rules are tested.** `tests/test_architecture.py` runs every rule on the real tree and on synthetic trees; a rule that cannot fail is caught by `test_every_rule_can_fail`.

**Rules already enforced that the decision text does not state.** `private-access`: connector code reaches no private attribute of another object. `evidence`: only `brain.permissions` and the evidence write path name the evidence table. `pure`: `*_policy.py` and `*_calc.py` import no I/O module and call no `open` (rule 4). `line-cap`: a source file under `src/brain` stays within 300 lines. `s3-client`: the S3 client library is imported by the S3 content store adapter only. `network`: connectors open no connection or process of their own, and the HTTP and TLS libraries are imported by the fetch transport only. `coverage-counts`: raw coverage counts are reached by `core`, `permissions` and `testing` only. `embeddings-wire`: the embeddings wire format is in one module, and the HTTP adapter is built by the composition root only. `secret-bindings-write`: only `brain.operations` and `brain.testing` write secret bindings. `file-secret-reader`: the core's file secret readers are named only in the modules allowed for each. `platform-secrets`: every `read_secret` call names a platform secret constant.

### 2026-12-21 (M05-7)

Two rules for the Git mirror store (`docs/work/M05-7.md` decisions 1 and 11). `git`: under `src/brain` only `core/git_process.py` imports a process module or uses a process call, so one core module builds every `git` argument list and environment; the `network` rule for connectors is unchanged. `mirror-construct`: a connector module names `MirrorStore` or `Mirror` only in an annotation or an `isinstance`/`issubclass` class, never calls them or reaches their attributes, and uses `source.mirrors` built by the core.

### 2026-12-22 (M04-15)

The known-items view (`docs/work/M04-15.md`). `known-construct`: a connector module names `KnownItems` only in an annotation or an `isinstance`/`issubclass` class, and never imports or reaches the engine binding (`brain.core.known_binding`, `brain.core.catalog.known`); it reads `source.known`, which the core builds for each connector call.

### 2026-12-22 (M04-16)

What `brain.config` imports (paragraph 8 of the M09-1 amendment). The embeddings settings moved into the mixin `brain.core.embeddings_config` (`EmbeddingsFields`), so `brain.config` imports it in place of `brain.core.embeddings_endpoint`, `brain.core.embeddings_errors`, `brain.core.embeddings_space` and `brain.core.secret_names_policy`, which it now reaches through the mixin. The rule is unchanged: no module those reach through `brain` imports, transitively, may import `brain.config`. The operator's local roots add `brain.core.local_roots_config` (`LocalRootFields`, `BRAIN_LOCAL_ROOTS`), which imports from `brain` only the pure `brain.core.local_roots_policy` and `brain.core.text_policy`.

The operator's local roots (`docs/work/M04-16.md` decision 4). `local-roots-construct`: a connector module names `LocalRoots` only in an annotation or an `isinstance`/`issubclass` class; it never calls, re-binds or reaches an attribute of it (by name, alias, attribute chain or `getattr`), never names `no_local_roots` or the constructor helpers (`allowed_local_roots`, `local_roots_for`), never takes the class of a view (`type(x.local_roots)`, `x.local_roots.__class__`), and never imports `brain.core.local_roots`, `brain.core.local_roots_config`, `brain.core.local_roots_policy` or `brain.testing.local_roots`. It reads `source.local_roots`, which the core builds for every source from `BRAIN_LOCAL_ROOTS`.

### 2026-12-22 (M08-3)

What `brain.config` imports (paragraph 8 of the M09-1 amendment). The search settings are the mixin `brain.core.search_config` (`SearchFields`), so `brain.config` also imports it. It imports from `brain` only `brain.core.fetch_config` (`no_bool_number`). The rule is unchanged.

### 2026-12-22 (M07-4)

What `brain.config` imports (paragraph 8 of the M09-1 amendment). The Git mirror store settings moved into the mixin `brain.core.git_mirror_config` (`GitMirrorFields`), so `brain.config` also imports it. It imports from `brain` only `brain.core.fetch_config` (`Seconds`, `no_bool_number`). `brain.config` also imports the pure `brain.core.embeddings_endpoint` (`endpoint_ok`, the rule of `BRAIN_TIKA_ENDPOINT`). The rule is unchanged.

### 2026-12-22 (M13-2)

The credentials the operator enters in the console (`docs/work/M13-2.md` decision 12). `source-secrets-write`: only `brain.operations`, `brain.testing` and the module itself import `brain.core.source_secrets` (store, list, delete), or reach it through `brain.core` (a `*` import, the attribute, a string naming it) or by a dynamic import without a literal name. The rule `file-secret-reader` also covers `read_source_secret_file`, the reader of such a credential, named in `brain.core.secret_refs` only, and `open_source_secrets`, which opens the directory, named in `brain.core.source_secret_dir`, `brain.core.secret_refs` and `brain.core.source_secrets` only.

### 2026-12-22 (M13-3)

The operator listener's token (`docs/work/M13-3.md` decision 9). `operator-token`: only `brain.worker`, the composition root, and the module itself import `brain.core.operator_token`, or reach it through `brain.core` (a `*` import, the attribute, a string naming it) or by a dynamic import without a literal name. `brain.operations` receives an authenticator from its caller, and `brain.api` and `brain.mcp` never get this one, so the caller-facing API does not accept the operator token. The secret's name in `PLATFORM_SECRET_NAMES` (`brain.core.secret_binding_policy`) is the one string allowed.

### 2026-12-23 (M13-4)

Removed sources and the operator's overview (`docs/work/M13-4.md` decision 9). `source-overview`: only `brain.operations` and `brain.testing` import `brain.core.catalog.source_overview` (the names and state of every source, whatever the caller may see) or `brain.core.catalog.source_removal` (removes a source), or reach either through `brain.core.catalog` (a `*` import, the attribute, a string naming it) or by a dynamic import without a literal name. The two modules do not import each other. `secret-bindings-write` has one exception: `brain.core.catalog.source_removal` may import `unbind`, and neither `bind` nor the module.

### 2026-12-23 (M10-3)

The embeddings rule gets one more path (`docs/work/M10-3.md` decision 7). `embeddings-wire`: `api/search_engines.py` may import `brain.core.http_embedder`, because the read API's process builds its own query embedder there (one attempt, a time-out within the run's hold bound). No other module of `brain.api` names the adapter, and the wire format stays where it was.

### 2026-12-23 (M12-3)

The operator's gap report (`docs/work/M12-3.md` decision 4). `source-overview` gets a third module: only `brain.operations` and `brain.testing` reach `brain.core.catalog.gap_counts` (the unfiltered counts and reason codes of a source per collection, items nobody may see included), in every form the rule knows, and the three modules do not import each other. `coverage-counts` does not change: the raw counts stay in `brain.core`, and `gap_counts` holds no name with that word. Callers get the filtered counts of `brain.permissions.views` (rule 2).

### 2026-12-23 (M07-5)

The rule `git` (M05-7) gets one narrow second path (`docs/work/M07-5.md` decision 4 and its amendment of 2026-12-23). Under `src/brain`, `core/git_process.py` stays the only module that builds a `git` call and may use any process call. `extraction/docling_extractor.py` may import `asyncio.subprocess` and use `create_subprocess_exec`, and no other process module or call: it starts the interpreter on `brain.extraction.docling_child`, with a fixed argument list and a fixed environment that holds nothing of the worker's, so untrusted Office files are parsed outside the worker process. No other module starts a process. The names are `DOCLING_PROCESS_PATH` and `DOCLING_PROCESS_NAMES` in `tests/test_architecture.py`. A third path needs a further amendment.

XML inside Docling (paragraph 6 of the M09-1 amendment). Docling, `python-docx`, `python-pptx` and `openpyxl` parse XML themselves, with `lxml` (`resolve_entities=False`; Docling's own parsers also `load_dtd=False` and `no_network=True`) or `defusedxml`. They run only in that child. Tests show that no internal or external entity is expanded, and the Security review checks it.

### 2026-12-24 (M12-18)

Architecture rules that reviews asked for (`docs/work/M12-18.md`). They read the text of the code: they catch mistakes, not a hostile author. `connector-files`: a module under `brain.connectors` opens no file itself. It uses no builtin `open`, no `io.open` or `codecs.open`, nothing of `pathlib` but its `Pure*` classes, no name of `os` but `environ`, and nothing of `posixpath`, `ntpath`, `shutil`, `tempfile`, `glob`, `mmap`, `fcntl`, `fileinput`, `linecache`, `zipfile`, `tarfile`, `sqlite3` or `ctypes`. Exempt, by exact path: `files/local_access.py`, `local_backend.py`, `local_fs.py`, `local_listing.py`, `local_proc.py`, `local_read.py` and `local_volume.py`, the contained reads of the file-share connector (`FILE_ACCESS_EXEMPT`). A further file needs its own amendment.

`test-database`: under `tests/` and `brain.testing`, `psycopg.connect`, `Connection.connect`, `AsyncConnection.connect` and the connection pools get a connection string that is handed to them: never none, a literal, an f-string, a concatenation, a `%` or `.format` result or a `make_conninfo` call (also through a name of the function or the module), and no keyword that names the server or the login. `make_conninfo` is used in `testing/postgres.py` only, and `BRAIN_TEST_DATABASE_URL` is read in `testing/services.py` only (standing rule 1 of `docs/work/README.md`).

`search-entry-points`: no module outside `brain.permissions` and `brain.testing` imports or reaches the rule, the decisions or the reference match of `brain.permissions` (`docs/work/M08-2.md` criterion 11); search code narrows with `query_filter` and keeps hits through `verify_hits`.

`collection-states`: outside `brain.operations`, `brain.testing` and `brain.permissions` no module reaches `brain.permissions.collection_states`; `collections.retired_at` is named only where `docs/work/M12-12.md` decision 6 allows and is never written under `core/`. Outside those three packages it also refuses an unaliased `import brain.permissions.<x>`, the expression `brain.permissions` and the name `brain` used other than as the base of an attribute; it recognises `import_module` and `__import__` under an alias or an assigned name; and it reads f-strings with and without their format specifications.

`local-roots-construct` (M04-16) also refuses, on an expression that ends in `.local_roots`, `__reduce__`, `__reduce_ex__` and `__init__`, directly or through a call that takes the name, and `object.__setattr__` with it as the first argument.

### 2026-12-24 (M12-36)

The rights of the database roles (`docs/work/M12-36.md`, amendment of 2026-12-24). `operations/database_grants_policy.py` lists every table of the schema with the rights of each role, so it alone may hold names that four rules keep out of `brain.operations`: `evidence`, `coverage-counts`, `secret-bindings-write` and `collection-states` (its rule (b)). It may hold each as one bare name of a table, a column or a function, never in a longer text such as a query; the imports, attributes, names and dynamic imports that those rules forbid stay forbidden for it.

`database-grants`: that file imports nothing but `__future__`, `collections.abc`, `dataclasses`, `enum` and `typing`, so it can name a table and read none. Under `src/brain`, the five modules `database_grants_policy`, `database_access_policy`, `database_acl_catalogs`, `database_role_reads` and `database_roles` of `brain.operations` are imported by each other only, in any form, so no other module takes a name from the list to build a query. The rule reads the text of the code: it catches mistakes, not a hostile author.

### 2026-12-24 (M10-7)

The MCP server (`docs/work/M10-7.md`) is a facade over `brain.api` in a process of its own. `mcp-sdk`: only `brain.mcp` imports the MCP SDK (`mcp`, `mcp_types`). `mcp-client`: `brain.mcp` opens no connection. It asks the read API inside its own process, so it imports no HTTP client and no other network module (the list of the `network` rule, `httpx2`, `httpcore2` and the test clients of Starlette and FastAPI) and uses none of the network calls of that rule; of the SDK it imports only `mcp.server` and `mcp.types`, because `mcp` itself has the client at its top level; only `mcp/__main__.py` imports `uvicorn`. The rule reads the text of the code: it does not catch a client that another library opens inside itself.

### 2026-12-24 (M12-50)

The gap report counts items whose permissions could not be read (`docs/work/M12-50.md` decision 3). `source-overview` gets one function: only `brain.core.catalog.gap_counts` and `brain.testing` reach `brain.core.catalog.evidence.count_unreadable` (the unfiltered number of items of a source by collection and evidence status), whether imported, as an attribute or as a string. `brain.operations` does not reach it: it gets the numbers through `gap_counts`. The rule `evidence` does not change.

### 2026-12-25 (M12-81)

Who writes the change log (`docs/work/M12-81.md` decision 5). A reconcile does not hold the deleted items of its source. It knows that one is as it was by the number of its last change, which holds only if whoever writes the log has the source's checkpoint lock first. `change-log-writers`: `assets.apply_change`, `failures.record_failed` and `purge.purge_items` of `brain.core.catalog` and `brain.core.item_writes.record_failure` are reached only by the modules that the rule names for each, in the forms that `source-overview` knows; and a statement that writes rows of `asset_changes` stands only in `assets`, `failures` and `purge`, one that writes `deleted_at` of `assets` only in `assets` and `purge`, with the texts folded as `collection-states` does. `brain.testing` may do all of it. A new user takes the lock first and is then added to the rule. The rule reads the text of the code: a table name put together at run time is not seen.

### 2026-12-25 (M13-16)

Who reaches the operator's requests (`docs/work/M13-16.md` decision 11). `operator-requests`: `brain.core.operator_requests`, which asks for, confirms and takes the rows of `operator_requests`, and its parts `operator_request_bounds`, `operator_request_reads` and `operator_request_row` are reached only by `brain.operations`, `brain.worker` and `brain.testing`, in every form that `source-overview` knows. `brain.api`, `brain.mcp`, the connectors and every other module of the core never do, so nothing that a caller can reach confirms a request or sees one. `brain.core.operator_request_policy` is pure and says only which actions there are, so the rule leaves it free. The rule reads the text of the code: it catches mistakes, not a hostile author. What it cannot see, the table's own trigger and the rights of the database roles hold.

### 2026-12-25 (M13-21)

Who carries the requests out (`docs/work/M13-21.md` decisions 1 and 5). `operator-requests` gets two modules. `brain.core.operator_request_loop` is the one loop that takes a request, looks at it again and writes how it ended, for the console, the worker and the request runner. `brain.core.operator_request_steps_policy` is its pure part: whether a person had to confirm the request, and what became of its steps. Both are reached as the others of the rule are, by `brain.operations`, `brain.worker` and `brain.testing` alone.

`restored-requests`: a database that was restored has the queue of its day, and whoever takes requests would carry them out before anybody has looked. So while a module under `src/brain` takes one (`take` or `start` of `brain.core.operator_requests`), that module has `abandon_queued`, which empties the queue. That the guides say when to run it is held by a test of the guides, not by this rule.

### 2026-12-25 (M13-22)

What the worker and the request runner have around the loop (`docs/work/M13-22.md`, amendment, point 1). `operator-requests` gets one module more, `brain.core.operator_request_process`: the connection for one transaction, the thread that reads secret files, and the end of the loop with its bound. It is reached as the others of the rule are, by `brain.operations`, `brain.worker` and `brain.testing` alone, so `brain.operations` need not import `brain.worker` for it.

### 2026-12-24 (M13-15)

The operator MCP server (`docs/work/M13-15.md` decision 10) is a facade over the operator app inside the console's process, in the modules `brain/operations/mcp_*.py`. `mcp-sdk`: they and `brain.mcp` import the MCP SDK, and nobody else, `brain.operations.app` included. `mcp-client` holds for them as for `brain.mcp`: they open no connection, use of the SDK only `mcp.server` and `mcp.types`, and import no `uvicorn`, since the process that serves them is `brain.worker.console`. `brain.operations` still imports nothing from `brain.mcp`: what the two servers share is in `brain.core.asgi_call` and `brain.core.asgi_edge`.

`operator-token` also covers `operator_mcp_token`, the file of the second authenticator of `brain.core.operator_token`: only `brain.worker` reaches it, and the names of both files are strings of `PLATFORM_SECRET_NAMES` and of that module alone.

`operator-door`: a request to the operator app has a door, which decides whose token it takes. It is a key of the ASGI scope that `brain.core.asgi_call` writes into a request made inside the process. Only that module and `brain.operations` name the key `OPERATOR_DOOR`: no other module imports it, reaches it as an attribute, a name or a string, writes the key itself, or gives a call the keyword `door`. The rule reads the text of the code: it catches mistakes, not a hostile author.

### 2026-12-25 (M13-20)

The operator's facts over the console and its MCP server (`docs/work/M13-20.md` decisions 1 and 7).

`database-grants`: the rows of the tables are in a file of their own, `operations/database_grants_tables_policy.py`, which imports nothing of the platform. It is the sixth module of the rule: `database_grants_policy` alone imports it. What the amendment of M12-36 allows the one file holds for the pair: both may hold the names that `evidence`, `coverage-counts`, `secret-bindings-write` and `collection-states` keep out of `brain.operations`, each as one bare name and never in a longer text. One module outside the six, `operations/role_check_read.py`, takes over the check for the console. It may import exactly four names from `database_roles`: `role_differences`, `OldServer`, `PREFIX` and `printable`. What gives rights (`apply`, `execute`), the blocking `check` and the other five modules stay out of its reach, and every other module, the routes included, reaches none of it.

`source-overview` gets two modules, as it got `gap_counts`: `brain.core.catalog.source_names` (the name of a source by its id, and whether a name exists) and `brain.core.catalog.stall_list` (the extraction stalls of every source). Both answer whatever the caller may see, so only `brain.operations` and `brain.testing` reach them, and none of the five modules imports another.

### 2026-12-25 (M13-28)

Who confirms the settings of a source (`docs/work/M13-28.md` decision 1 and its second amendment). `sources.unconfirmed` is true for a source that a client added and whose settings no person has seen; a person's act takes it away for good. The roles of the console and of the operator's commands may update `sources` as a whole, and the column's default says "a person has confirmed", so no right of the database protects it. `source-confirmed`: only `brain.operations` and `brain.testing` reach `brain.core.catalog.source_confirmation`, in every form that `source-overview` knows. A statement that writes `sources` and names `unconfirmed` stands only in that module and, for a new row, in `brain.core.catalog.sources`; one that can add a row to `sources` (`INSERT`, `MERGE`, `COPY`), whether it names the column or not, only in `brain.core.catalog.sources`: a row that another module writes without the column would count as confirmed. The texts are folded as `collection-states` does, and `brain.testing` may do all of it. The rule reads the text of the code: it catches mistakes, not a hostile author. It does not know whether a person acts; the tests of M13-28 do.

### 2026-12-25 (M12-66)

What `change-log-writers` sees more (`docs/work/M12-66.md`, amendment after M12-81, point 2). The amendment of M12-81 above holds, with these additions:

- Outside `assets`, `failures` and `purge` of the catalog no text is exactly `asset_changes`, with or without its schema and quotes, also when it is folded from pieces. `brain.operations.database_grants_tables_policy`, the table of the roles, is named in the rule and may have it. A statement that reads the table is allowed as before.
- `_apply`, `_lock` and `_log` of `brain.core.catalog.assets` are reached by nobody else: neither imported, nor as an attribute of anything but `self` or `cls` in a module that has `assets`, nor by a string there, nor by a dotted string that names them. `_lock` can insert an item that is deleted, without a change row.
- A text is matched with and without its SQL comments, and every table of a `TRUNCATE` counts.

The rule refuses a statement that writes `assets` and **names** `deleted_at` anywhere, not only one that writes that column. It still does not see a name that is put together at run time, the table `assets` from a constant or an `sql.Identifier` beside `deleted_at`, and a change of the sequence of `asset_changes`; nor a private writer of the module `assets` when the module goes by the name `self` or `cls`, or comes from `sys.modules` with the private name in a `getattr`.

### 2026-12-26 (M13-36)

What `brain.config` imports (paragraph 8 of the M09-1 amendment). The operator app's settings are the mixin `brain.core.operator_config` (`OperatorFields`), so `brain.config` also imports it, and takes the type `Count` from it. It imports from `brain` only `brain.core.fetch_config` (`no_bool_number`). The rule is unchanged.

### 2026-12-26 (M13-29)

Who reaches the requests over MCP, and who acts without a token (`docs/work/M13-29.md` decision 3 and its amendment "2026-12-25 (Architect, 3)", point 5).

`mcp-requests`: a tool of the operator MCP server reaches a request through the routes only. The rule `operator-requests` lets the whole of `brain.operations` use the functions, the tools' modules are in that package, and the process has a connection to the catalog: one import would be enough to confirm a request without a person. So the modules `mcp_*` of `brain.operations` and `operator_tools_policy`, and every module of that package that they import, directly or not, reach none of `OPERATOR_REQUESTS_MODULES` and no module `request_*` of the package but `request_body_policy`, which holds names and bounds and imports nothing of the platform. It knows the forms that `source-overview` knows; the one string it allows is the name of the command `brain.operations.request_runner` in the table of the tools. And a text that names the table `operator_requests`, folded as `collection-states` does, a docstring too, stands only in `OPERATOR_REQUESTS_MODULES`, in `brain.operations.database_grants_*` and in `brain.testing`: a statement of its own would go round the functions.

`stored-operator`: `OperatorReads.stored_operator` gives an operator for a name that a stored request holds, without a token. Only `brain.operations.request_performer` reaches it, as an attribute, a name or a string. Only `operator_read` makes an `Operator`: another module may name the class, and does not call it.

What neither can see: `app.py` builds the server and the requests' parts side by side, and could hand a function of the one to the other. That is for whoever reviews a change of it.

Both rules read the text of the code: they catch mistakes, not a hostile author.

### 2026-12-26 (M12-102)

Whoever brings h11 into a process brings its two replaced patterns too (`docs/work/M12-102.md` decision 4). h11 parses what comes before any token at the listeners, and what a web site answers, and two of its patterns need the square of a line's blanks.

`h11-patterns`: a module that imports `httpx`, `httpcore`, `httpx2`, `httpcore2`, `uvicorn` or `h11`, at any place in it, imports `brain.core.h11_patterns` as a statement of its own top level, not inside a function, a condition or a `try`. The modules of `brain.connectors` may import none of the six (`network`), so the rule asks nothing of them.

`network`: `brain.core.h11_patterns` may import `h11._readers`, by that name, and nothing else of h11, of `httpcore` or of `ssl`. The fetch transport stays the one place for the rest. No other private name of a library is replaced on the strength of this.

The rule reads the text of the code: it catches mistakes, not a hostile author, and does not see a library that brings h11 in without being named in it. `tests/core/test_h11_patterns.py` imports every command of the platform by itself for that.

### 2026-12-26 (M12-98)

No listener of the platform reads a request without the bounds of `brain.core.http_reads` (`docs/work/M12-98.md` decision 4). One without them works as well, so nobody would notice.

`listeners`: each use of `uvicorn.run` and `uvicorn.Config` is a call that takes its options from `server_options` of `brain.api.__main__` or of `brain.operations.__main__`, or names the class `ReadsOnDemand` itself; what the two functions return has the class; and uvicorn's own command and its workers are not imported. With the class named, uvicorn chooses no other parser (`httptools`, for example) when a dependency brings one; the two patterns of `h11-patterns` would do nothing for that one.

The rule reads the text of the code: it catches mistakes, not a hostile author, and does not see an option that is changed in a dictionary later. `tests/worker/test_listeners.py` looks at the running processes for that.

### 2026-12-29 (M12-109)

A listener also has a small accept queue: with uvicorn's 2048, clients that leave at once stop it (`docs/work/M12-109.md` decisions 1 and 2).

`listeners` asks of each use of `uvicorn.run` and `uvicorn.Config`, and of what the two `server_options` return, for the queue as well as the class: `LISTENER`, or `backlog` given as `brain.core.http_reads.BACKLOG` or `brain.worker.console_listeners.BACKLOG`, by name. A number, another name, no queue, or options spread behind that could take it away are red. `LISTENER` itself has both. `loop.create_server` and `listen` are not looked at: `tests/worker/test_listeners.py` sees the queue of each running process.

### 2026-12-26 (M13-38)

What ends the requests that would undo a switching off (`docs/work/M13-38.md` decisions 1 and 8).

`operator-requests` and `mcp-requests`: `brain.core.operator_request_stop` is one more of `OPERATOR_REQUESTS_MODULES`. The routes and the commands that switch off call it; a tool of the operator MCP server reaches it through the routes only.

`stored-operator` also refuses, outside `operator_read`:

- `Operator` that another module gives on (a re-export), imported or as its attribute;
- in a module that imports from `operator_read`: the class as anything but a type (an annotation, or between the brackets of a type such as `Callable[...]`, and in no call there), so no call, subclass, second name, argument, default value or entry of a list, and its name in a string; `type(...)` of an object, unless it is compared or gives its `__name__`; `.__class__` and `.__replace__`; `replace` of `dataclasses` or `copy` as a value, and called with `name`, `door` or `**`. `console_write_routes.py` replaces `stops` alone: that makes nobody another operator, and stays allowed.

What a rule over the text cannot see: `object.__setattr__`; a copy whose `__dict__` is written; `getattr` with a name that is put together; and a module that is given an operator and does not import from `operator_read`. That is for whoever reviews a change.

### 2026-12-26 (M13-41)

What the credential directory holds is listed by a module of its own (`docs/work/M13-41.md`, "Lane and shared files"), `brain.core.source_secret_listing`; `brain.core.source_secrets` stores and deletes, and opens the directory through it.

`source-secrets-write` covers both modules in the same way: only `brain.operations`, `brain.testing` and the two themselves reach either. `file-secret-reader`: `open_source_secrets` is named in `brain.core.source_secret_dir`, `brain.core.secret_refs` and `brain.core.source_secret_listing` only, no longer in `brain.core.source_secrets`.

### 2026-12-28 (M10-19)

The authenticator of the callers of the read API and of the reading MCP server (`docs/work/M10-19.md` decision 4). `caller-tokens`: only `brain.api.__main__`, `brain.mcp.__main__` and the module itself import `brain.core.caller_tokens`, or reach it in any of the ways that `operator-token` refuses; the secret's name in `PLATFORM_SECRET_NAMES` is the one string allowed. So the console's process never takes a caller's token, and `operator-token`, which is unchanged, keeps the operator's tokens from the two processes that serve callers. What the two authenticators share, the form of a token and its digest, is `brain.core.token_form`.

### 2026-12-28 (M07-16)

`brain.extraction` has a second process, the service for Office files (`brain.extraction.office_service`, `docs/work/M07-16.md`), and its client (`office_client`).

- The service takes from the core only `brain.core.http_reads.LISTENER`, `brain.core.h11_patterns` and `brain.core.log.configure`, and reads `brain.config` only for the log's defaults (`tests/test_architecture.py`). It has no database, store or secret.
- Rule `git`: unchanged in what it allows. The service starts the same child through `extraction/docling_extractor.py` (`start_child`), which stays the only module of the package that starts a process. `office_sweep` signals processes (`os.kill`) and starts none.
- Rule `network`: the client opens a connection with `httpx`, as `tika_extractor` does.

### 2026-12-28 (M13-39)

A step of a request is no person's act, although a person confirmed the request (`docs/work/M13-39.md` decision 6). The operator of a confirmed request has the door `console`, and an `Ask` with that door takes the mark `unconfirmed` away.

`request-steps`: `brain.operations.request_performer` and the modules `brain.operations.request_steps*` make an `Ask` only as a call with `door=request.channel`, or use the class as a type; they give no `person=` a value but `False`, set no `door` or `person`, call no `setattr` or `replace`, and do not reach `source_confirmation`. M13-25 adds its modules.

The rule reads the text of the code: it catches mistakes, not a hostile author. It does not see what a function outside these modules does with an `Ask` that they give it.

### 2026-12-29 (M07-17)

The worker starts no child any more (`docs/work/M07-17.md` decision 4): only `brain.extraction.office_service` does, through `extraction/docling_extractor.py`, which keeps the rule `git`'s second path as it was. Rule `docling`: under `src/brain` only `extraction/docling_child.py` and `extraction/docling_word.py` import `docling` or `docling_core`, only the child imports `docling_word`, nothing imports `docling_child`, and only the service imports `docling_extractor`. So nothing that the worker runs in its own process group parses an Office file.
