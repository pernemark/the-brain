# Developer commands

Python 3.12 and [`uv`](https://docs.astral.sh/uv/) are required. Docker with Compose v2 is required for the image,
the dev stack and the backend tests.

```bash
uv sync --locked                               # install the locked dependencies (creates .venv)
uv run ruff check .                            # lint (src/, tests/, scripts/dev/; not scripts/agents/)
uv run ruff format --check .                   # format check; `uv run ruff format .` fixes it
uv run mypy                                    # mypy --strict on src/, tests/ and scripts/dev/ (set in pyproject.toml)
uv run pytest                                  # tests (strict markers, warnings are errors)
uv run python scripts/dev/audit.py             # dependency audit against audit-allowlist.toml; needs network
```

Run the service (uvicorn; settings from `BRAIN_*` variables, secrets only from files in `BRAIN_SECRETS_DIR`):

```bash
BRAIN_HTTP_PORT=8000 uv run python -m brain.api    # serves /healthz and /readyz on BRAIN_HTTP_HOST:BRAIN_HTTP_PORT
curl -s localhost:8000/healthz                     # {"status":"ok"}
```

Defaults: `BRAIN_HTTP_HOST=127.0.0.1` (set `0.0.0.0` in a container), `BRAIN_HTTP_PORT=8000`, `BRAIN_LOG_LEVEL=INFO`,
`BRAIN_SECRETS_DIR=/run/secrets`. Logs are one JSON object per line on stdout.

## Entered source credentials (M13-2)

A credential the operator enters in the console is one file, `ui.<source id>.<field>`, in the directory
`BRAIN_SOURCE_SECRETS_DIR` (`brain.core.source_secrets` writes it, mode 0640). Unset by default: nothing can be stored or read
there, and the secrets in `BRAIN_SECRETS_DIR` still work.

- The path must be absolute, and must not be `BRAIN_SECRETS_DIR`, inside it or around it: checked at start-up as configured,
  and at each use with symlinks resolved. The platform never creates the directory.
- The console and the worker share it. The worker mounts it read-only and reads the files through their group; the read API
  and the MCP server never mount it. The directory must be neither world-readable nor world-writable (for example mode 2770,
  owned by the console's user, with a group both are in).
- Every name that starts with `ui.` is reserved: it is never read from `BRAIN_SECRETS_DIR`, and no other name is read from
  `BRAIN_SOURCE_SECRETS_DIR`. A source reads only names that hold its own id, and only while the operator's binding of the
  current configuration holds them. No symlink in the directory is followed.
- The files are not encrypted by the platform; the volume's encryption is the deployment's. Deleting one does not erase the
  medium: revoke a credential by rotating it at its source.
- **Backup and restore.** Back up the database and this directory together, and restore them together. If you cannot, restore the
  database, and enter every credential again before you switch a source on. An older database beside a newer directory pairs an old
  approved address with a newer credential of the same field, and the next sync sends that credential to the old address.

## Operator token (M13-3)

The operator listener accepts one bearer token, the content of the file `operator_token` in `BRAIN_SECRETS_DIR`
(`brain.core.operator_token`; the console process, "Operator console" below, accepts it, and nothing else does). The operator MCP
server has a token of its own, `operator_mcp_token` ("Operator MCP server" below).

```bash
(umask 077 && openssl rand -hex 32 > "$BRAIN_SECRETS_DIR/operator_token")            # create
(umask 077 && openssl rand -hex 32 > "$BRAIN_SECRETS_DIR/operator_token.new") &&
  mv "$BRAIN_SECRETS_DIR/operator_token.new" "$BRAIN_SECRETS_DIR/operator_token"     # rotate
```

- 32 to 4096 characters of `A-Z a-z 0-9 . _ ~ + / -`, then optional `=`; one trailing newline is removed. Always use a random
  value: the length check does not prove that a token is hard to guess. The process's user must be able to read the file.
- The file is read on every request, so a new token works, and the old one stops, at the next request, without a restart.
  Deleting the file locks everyone out. **Where the file is mounted alone** (not its directory, as in the Compose stack), a rename
  or a deletion outside is not seen: the process keeps the old token, and it works, until the mount is renewed by a restart of the
  container. Emptying the file in place is seen at once.
- A missing, empty, unreadable, short, long or malformed file refuses every request. The log then has one warning, `operator token
  not usable`, with `reason` `unavailable` (missing, unreadable, not UTF-8 or empty) or `malformed` (length or characters), and the
  answer is `401`.
- **`503`: nobody could compare the token, so try again.** It says nothing about the token: a right and a wrong one get the same. The
  console keeps the session and says to try again. The log has one warning, the same text, each time it begins, with `reason`
  - `slow`: the file could not be read within 4 seconds, its turn included. One thread reads at a time, and one read serves everybody
    who was waiting before it began, so many requests, with any token, do not keep the operator out. When the volume answers again
    the next request works, without a restart. While it hangs, a stop of the process takes 2 seconds longer;
  - `error`: the read raised, or its thread could not be started; `error` has the class name of the exception, and nothing else of it.
  - No such warning, only `operator refused` with `status` 503: the check's own limit of 5 seconds ended the wait first. Then the process
    itself stood still for a time, and not the volume. Every `503` of the check has that record, at the level `INFO`.
- The token alone gives no access. `BRAIN_OPERATOR_IDENTITIES` must list `operator`, and the service identity `operator` must exist,
  enabled and empty: no principals and no sources (`python -m brain.operations.operator_identity add operator`, below).
- The name is a platform secret: no source can bind or read it.

## Caller tokens (M10-19)

The read API and the reading MCP server know their callers by the file `caller_tokens` in `BRAIN_SECRETS_DIR`
(`brain.core.caller_tokens`). A caller is a **service identity** with a token of its own, sent as `Authorization: Bearer <token>`.
The file holds digests, not tokens, so whoever reads it, a backup of it or a rendered manifest can sign in as nobody. Neither
process accepts an operator token, and the console accepts no caller's token. Do not use one token for two things.

**Before a token opens a source with real content,** read the note at the beginning of "Source onboarding".

A token and its line, without the token in the shell's history or in an argument (here for the identity `reader`; never choose a
token yourself, the digest has no salt):

```bash
(umask 077 && openssl rand -hex 32 > secrets/reader.token)                          # hand this file to the client
printf '%s %s\n' "$(tr -d '\n' < secrets/reader.token | sha256sum | cut -c1-64)" reader >> secrets/caller_tokens
```

- One line for each identity: 64 lower-case hexadecimal digits, one space, the exact name of the service identity to the end of
  the line. Empty lines and lines that begin with `#` are allowed. A token is 32 to 4096 characters of `A-Z a-z 0-9 . _ ~ + / -`,
  then optional `=`.
- **All or nothing.** A file that is missing, unreadable or empty, over 64 KiB or 256 entries, not UTF-8, or with one line that is
  malformed, a name twice or a digest twice refuses everybody with `401`. The log then has one warning, `caller tokens not usable`,
  with `reason` `unavailable` (missing or unreadable), `empty` (no entry), `too_large`, `malformed` (also not UTF-8) or `duplicate`.
- **`503`: nobody could judge the token, so try again.** A right and a wrong token of the right form get the same. The warning has
  `reason` `slow` (not read within 4 seconds, its turn included) or `error` (the read raised). The request does not count against
  the client's limit of failed authentications.
- The file is read for every request. A token grants nothing by itself: the identity must be stored and enabled, else `403`, and it
  reads only what its sources and principals allow.

**The identity** is made with its own command ("Service identities that read content" below). It is added switched off and empty,
given what it reads, looked at, and only then switched on. In the Compose stack (`team-wiki` is the source that it may read, and
the principals are as the source names them; without any, the identity reads what is public):

```bash
in_stack() { BRAIN_UID=$(id -u) docker compose run --rm --no-deps operator-identity python -m brain.operations.service_identity "$@"; }
in_stack add reader
in_stack set-sources reader --source team-wiki
in_stack show reader                              # what it would read, and its digest
in_stack enable reader --expected DIGEST          # the digest that `show` has printed
```

**Try it** (`401` without a listed token, `403` while the identity is missing or off, `200` otherwise, with no result while the
identity has no source). The token goes to `curl` from a file descriptor, not as an argument:

```bash
curl -s -o /dev/null -w '%{http_code}\n' -H @<(printf 'Authorization: Bearer %s' "$(cat secrets/reader.token)") \
  'http://127.0.0.1:8000/search?query=test'
```

**Replacing and withdrawing a token.** To take access away **at once**, switch the identity off in the database first:

```bash
BRAIN_UID=$(id -u) docker compose run --rm --no-deps operator-identity python -m brain.operations.service_identity disable reader
```

| What | How | From when |
|---|---|---|
| Replace | put the new digest in the place of the old | the next request after the process sees the file; the old one fails from the same moment |
| Without a gap | a second identity with the same scope, move the client, then remove the first | as above |
| Withdraw the token | remove the line; **in Compose restart `brain` and `mcp` afterwards** | as above on Kubernetes; in Compose from the restart |
| Withdraw at once | switch the identity off in the database (`service_identity disable NAME`) | the next request; a run that is under way ends within its own bound, 10 seconds |

- **When the process sees the file.** On Kubernetes the kubelet renews a mounted secret with a delay, up to a minute or more (its
  documentation; not tried here). In Compose a secret is the mount of one file: a file written in place counts at the next
  request, one that was replaced only after a restart of the service.
- **In Compose a withdrawal can silently do nothing.** A file that was replaced (`mv`, and many editors save that way) keeps its
  old content in the running container, and one that was deleted can still be read there. So switch off in the database, then edit,
  then restart, and then check that a request with the old token gets `401`:

  ```bash
  (umask 077 && sed '/ reader$/d' secrets/caller_tokens > secrets/caller_tokens.new) && mv secrets/caller_tokens.new secrets/caller_tokens
  docker compose restart brain
  docker compose --profile mcp restart mcp      # when you run it
  ```

  A switched-off identity is switched on again with `service_identity show` and `enable`, as above.

## Kubernetes and OpenShift manifests (M12-11)

Installation and upgrade: [deploy/README.md](../deploy/README.md). Their tests need no service:
`uv run pytest tests/operations/test_manifests*.py`.

## Database and migrations

The service reads PostgreSQL settings from `BRAIN_DATABASE_HOST` (default `127.0.0.1`), `BRAIN_DATABASE_PORT` (5432),
`BRAIN_DATABASE_NAME` (`brain`), `BRAIN_DATABASE_USER` (`brain`), `BRAIN_DATABASE_CONNECT_TIMEOUT`,
`BRAIN_DATABASE_POOL_MIN`/`BRAIN_DATABASE_POOL_MAX` and `BRAIN_MIGRATIONS_DIR` (default `migrations`). The password is only
the secret file `database_password` in `BRAIN_SECRETS_DIR`. Compose mounts the generated `postgres_password` file under that name.

```bash
uv run python -m brain.core.migrate upgrade              # apply pending migrations/NNNN_<slug>.sql (needs the secret and settings above)
uv run python -m brain.core.migrate upgrade --dir PATH   # another directory
```

The image carries `migrations/` (read-only, owned by root, readable by any user ID) at `/app/migrations`, which is the default
`BRAIN_MIGRATIONS_DIR` there. Against the Compose stack, run the same command from the image, with the stack's settings and
`database_password` secret (the stack must be up; `postgres` must be healthy):

```bash
BRAIN_UID=$(id -u) docker compose run --rm --no-deps brain python -m brain.core.migrate upgrade   # prints "applied 0001_base", then "up to date"
```

Migrations are forward-only, numbered from `0001` without gaps or duplicates, each applied once in its own transaction under a
PostgreSQL advisory lock, and recorded in `schema_migrations(version, name, checksum, applied_at)`. A changed, renamed or
missing applied file, a gap, a duplicate, or a pending file older than the latest applied one makes `upgrade` fail before it applies
anything. Never edit an applied file; add a new migration. A file must not contain its own `BEGIN` or `COMMIT`.
**Large deployments:** migrations 0024 and 0026 build indexes with a plain `CREATE INDEX`, which blocks writes to the
table while it runs: `asset_revisions` and the extraction tables (0024), `content_objects` (0026: 1.5 s for 1,000,000 rows, in a
test with the data in memory; not tried on a larger installation). Upgrade with the worker stopped.
`/readyz` includes a `database` check (a fresh connection and `SELECT 1`, 3 s timeout) and is 503 while PostgreSQL is down.
**After a restart of PostgreSQL** requests are answered again within about two seconds after the server is healthy, without a
restart of anything else (M12-86; this is for a server that refused connections meanwhile, with the default time-out of 3
seconds. When it did not answer at all, a machine that restarts or a cut path, an attempt itself takes up to
`BRAIN_DATABASE_CONNECT_TIMEOUT`, so it can be up to about five seconds): a pooled connection is looked at when it is taken,
and one that has ended is replaced before it is used; and the pool gives up an attempt to connect after 5 seconds, so that
the next request begins at once. The API, the MCP server, the operator listener, the console and the worker take their
connections this way. While the server is away the log has `error connecting in 'pool-1'`, about once a second while somebody
asks. What can still fail, as a 503 for a request and one attempt for a job: a statement or transaction that is under way
when its session ends; a connection that ends between the look and the statement, so also a request made in the moment in
which the sessions are being ended; and every request while the server is down, which fails after
`BRAIN_DATABASE_CONNECT_TIMEOUT`, the first ones after a stop too, and so can one that was begun shortly before the server
was healthy. With `BRAIN_DATABASE_CONNECT_TIMEOUT` below the pause of 2 seconds a request can end before the next attempt. A
request that waits at the moment in which an attempt is given up starts none of its own: if no other comes, it fails, and the
next one is answered. A server that vanished without a goodbye (a cut network, a lost machine) is not seen by
this look: such a connection ends within about a minute (next paragraph), and the statement that waits on it fails then. The
look sees one that has ended like this while nobody used it. No statement and no read is repeated. The queue tries a job
again after an attempt that failed, as after every failed attempt, as long as it has attempts left.

**When the other end is gone without a goodbye** (M12-57): a cut network, a lost machine, a firewall that forgets a
connection. The operating systems ask after two hours. The platform sets shorter times for every connection that it opens to
PostgreSQL, the readiness check and the commands included, in `brain.core.db`; they are constants, not settings.

| End | Set | Gives up |
|---|---|---|
| The platform's | `keepalives_idle=30`, `keepalives_interval=10`, `keepalives_count=3`, `tcp_user_timeout=60000` | after about a minute |
| PostgreSQL's, asked for by each session through `options` | `tcp_keepalives_idle=30`, `tcp_keepalives_interval=10`, `tcp_keepalives_count=15`, `tcp_user_timeout=180000` | after three to about five minutes; then its transaction is rolled back and its locks are free |

- The server gives up clearly later than the platform, so that in a cut which both see a lock is free only after the client of
  its holder has given up. The holder learns of it when it uses the connection again ("Locks that guard a write outside
  PostgreSQL"). When the path is back before the server has given up, its next probe ends a session without a statement under
  way, up to ten seconds later; another ends with its statement.
- **Three to about five minutes,** measured from the end of the last statement: 184 to 211 seconds when both ways are cut, 235
  to 260 when only the way from the server is, and 221 to 320 when the client's machine is gone as well.
- **What follows** is an outage like any other: the statement fails, the pool replaces the connection, the job is tried again
  or its lease ends. What waits for a lock of the lost session goes on when the server has given that session up: the next sync
  of the same source, for example, which holds one of the worker's places for syncs until then.
- **The price:** an end that takes no data for that time is given up too, although it still answers.
- **Not covered:** a PostgreSQL that stands still while the kernel of its machine answers (a paused container, a frozen
  process); and a session that is still at work on a statement when its client goes: the server looks at the connection when
  that has ended. A connection over a Unix socket has none of this.
- **A heartbeat** whose answer was lost keeps the row of its job until the server has given that session up. The worker's
  runner that wants to record the end of this job waits for it, up to about five minutes.
- **`PGOPTIONS`** of a deployment stays in force, and where it names one of the four values, its own wins. One that sets the
  server's values below the platform's minute turns the order round: a lock is then free while its holder still believes in it.
  It is no place for a secret: a value that PostgreSQL refuses is in the log, with the server's host. One that is not UTF-8 is
  refused before anything connects, with `PGOPTIONS is not valid UTF-8`.
- **A pooler** between the platform and PostgreSQL is not supported: session locks need one session for each connection, and a
  pooler can refuse `options`.

A lock can be held by a session that nobody needs any more all the same, for a deployment's own values or in these minutes.
This shows the sessions that others wait for, and what waits:

```sql
SELECT DISTINCT holder.pid, holder.usename, holder.client_addr, holder.state,
       date_trunc('second', now() - holder.state_change) AS since, left(waiter.query, 60) AS waits
FROM pg_stat_activity AS waiter
CROSS JOIN unnest(pg_blocking_pids(waiter.pid)) AS blocking (pid)
JOIN pg_stat_activity AS holder ON holder.pid = blocking.pid
WHERE holder.wait_event_type IS DISTINCT FROM 'Lock' ORDER BY since DESC;
```

`idle in transaction` alone is no sign of it: a sync is in that state while it asks its source. The session is one that nobody
needs when no process of the platform runs at `client_addr` any more, or the one that runs there has been started since. Then
`SELECT pg_terminate_backend(<pid>);` ends it, its transaction is rolled back and its locks are free at once. It takes the
role of that session, a superuser or a member of `pg_signal_backend`; but the session of a superuser takes a superuser, and in
the Compose stack the platform's own role is one. The query above takes a superuser or a role with `pg_read_all_stats`: another
sees the pid of a session of another role, but not its address, its state or what waits. For a process that still lives this is
an outage.

Check `/readyz` against the Compose stack (the `brain` container needs the image from `docker compose build`; run migrations
first only if you want tables, `/readyz` needs none):

```bash
BRAIN_UID=$(id -u) docker compose up -d --wait && curl -fsS localhost:8000/readyz   # {"status":"ok","checks":{"database":"ok"}}
```

### Database roles (M12-36)

Each kind of process has a database role with the rights it needs and no other. `src/brain/operations/database_grants_policy.py` is the
one list of these rights, with the rows of the tables and their columns in `database_grants_tables_policy.py` beside it; nothing else gives any. The owner of the tables, who runs the migrations, is none of the six.

| Role | For |
|---|---|
| `brain_api` | the read API and the MCP server: reads only |
| `brain_worker` | the worker |
| `brain_console` | the console, and what its process answers over MCP. Since M13-20 it also reads what the gap report, the collections and the extraction stalls need: names of collections, states and reasons of items, no title, path or hash. Since M13-29 it adds and carries out requests (`operator_requests`), and cannot write who confirmed one. Run `apply` with the upgrade: without these rights those routes are 503, and the tool `check_database_roles` says which are missing |
| `brain_metrics` | the metrics listener (`python -m brain.operations`): reads only |
| `brain_operator` | the commands a person runs: `brain.worker.onboard`, `reindex` and `rebuild_index`, `brain.operations.retire`, `gaps`, `operator_identity` and `revisions count` |
| `brain_purge` | the purge and the bucket check, by their commands and by the request runner. Since M13-22 it reads the requests of an operator and the service identities' names and states, and writes how a request goes on: run `apply` with the upgrade. Since M12-111 it also removes earlier revisions, and since M12-130 reads which jobs run: their kind, state and payload. Whoever holds its login (the two scheduled jobs and the runner) can write a false result of `count_purge`, take queued requests out and withdraw a waiting one; he cannot confirm one, nor bring a waiting one to `queued` |

Once, as a user who may create roles (PostgreSQL 16 or later). The prefix `brain` can be another one, `[a-z][a-z0-9_]{0,30}`, for
several deployments on one server:

```sql
CREATE ROLE brain_api NOLOGIN;
CREATE ROLE brain_worker NOLOGIN;
CREATE ROLE brain_console NOLOGIN;
CREATE ROLE brain_metrics NOLOGIN;
CREATE ROLE brain_operator NOLOGIN;
CREATE ROLE brain_purge NOLOGIN;
-- One login user for each process, a member of one role. psql's \password sets its password without showing it.
CREATE ROLE brain_api_user LOGIN;
GRANT brain_api TO brain_api_user;
\password brain_api_user
```

**A login user is a member of one role alone, without the admin option, and has no attribute, object or grant of its own but
`CONNECT`.** Its name is the process's `BRAIN_DATABASE_USER`, its password the process's own secret file `database_password`.

Then, with the settings and the password of the **owner of the tables**, after **each** `migrate upgrade` and before the processes
of the new release start:

```bash
uv run python -m brain.operations.database_roles apply   # [--prefix brain]; prints "applied"
uv run python -m brain.operations.database_roles check   # changes nothing; prints "no difference", or each difference
```

`apply` takes every right on the platform's schema from the six roles and from `PUBLIC`, gives those of the list and checks the
result, in one transaction. A process at work is not disturbed, as long as a
release takes away only what the release before it no longer used: the old processes work with the new rights until they stop. The
release with migration `0030` takes more (M08-31): a purge of the release before that is still at work can then fail in its step `code`, and the
next purge does it. The release with migration `0031` needs a right more (M10-17): without `apply`, a `/read` that names a revision is
a `503`, and every other answer is as before.
The release with M12-130 needs one too: without `apply`, `revisions remove` and the request `remove_revisions` stop after their
first step (`InsufficientPrivilege`, exit 1) until `apply` has run and the same command is given again.
Then let a reconcile of each source finish: the text of an item that changes before its first one is lost for older citations. What `apply` cannot repair it refuses and names, with nothing changed: a role
that is missing or has an attribute, a second membership, an object that a role owns, a right that somebody else gave, a table or a
function that the list does not name. Exit codes: 0 applied or no difference, 1 the database failed, 2 usage, settings or a server
older than 16, 3 a role is missing or a difference was found.

Going back to an older release: its `apply` and `check` exit 3 when the newer one added a table or a function, and change nothing.
The rights of the newer release stay in force; run `apply` only from the release that matches the schema.

The check reads every way in which PostgreSQL gives a right: memberships, attributes, ownership and all access lists of the
database and the server. Whatever is not expected is a finding, for the six roles, their users and `PUBLIC`. Three things follow:

- **The database is the platform's alone.** An extension or another application's schema with a right for `PUBLIC` is a finding.
- In a database that was made on PostgreSQL 14 or older, `PUBLIC` may create in the schema `public`. `apply` takes that back when the
  platform is there; when it is in another schema, run `REVOKE CREATE ON SCHEMA public FROM PUBLIC` as its owner.
- A user may make a large object or, in a running session, a temporary table on a standard server. `apply` then refuses with
  `... owns large object ...` or `... owns table ...`. Find out who made it, end the session or drop the object, and run it again.

**The roles bound only processes that connect as their users.** `BRAIN_DATABASE_USER` is `brain` by default, and the owner of the
tables may do everything. For a process that still connects as the owner `apply` changes nothing, no process warns of it, and
`check` says "no difference" all the same. This shows who is connected; the owner may only be there for a migration or this command:

```sql
SELECT usename, count(*) FROM pg_stat_activity WHERE datname = current_database() GROUP BY 1;
```

**Not covered by `check`:** superusers, the owner of the tables, and a role that may give the six away without being a member, such as
the one that created them; any other role that is none of the six and no user of one, but has an old grant on the platform's tables; settings of the server, of a database or of a role, and `pg_hba.conf`; other databases of the server, except who may
create in them and connect; what an installed server lets everybody do; and a function made after the last `apply`, which `PUBLIC` may
execute until the next one. Compose keeps its one user, who owns the tables.

A change that makes a process need a new right adds it to the list for that role (`docs/work/README.md`, standing rule 8). These two
show that the lists are enough and that nothing in them is superfluous; the second takes each right away alone and runs the role's work.
CI does it for `api`, `metrics` and `console`; run it by hand for `worker`, `operator` and `purge` (with the `BRAIN_TEST_*` services):

```bash
uv run pytest -q tests/operations/test_role_runs.py tests/operations/test_database_roles_refused.py
uv run python -m tests.operations.role_minimum purge   # a line for each right; ends with "0 superfluous"
```

## Locks that guard a write outside PostgreSQL

A session lock or a row lock ends with its database session. The process that held it learns that at its next statement on that
connection, and what it writes until then to a file, an object, a mirror or an index lands beside the work of the next holder
(M12-63, `docs/work/M12-63.md`). Whoever adds such a lock, or a write under one, adds a row here, with one of three endings: a
test, a risk that the Architect accepted, or an issue. `tests/core/lost_lock_support.py` ends the session of a holder between two
of its steps and lets the second work at that moment.

| Lock and holder | What is still written, beside the next holder | Ending |
| --- | --- | --- |
| Row of the source, `console_credentials` | The temporary file of a credential, which no reader reads; the store removes it when its session no longer answers, and nothing is put in place | `test_a_store_that_lost_its_session_before_the_sync_puts_nothing_in_place`, `test_a_store_on_a_frozen_path_puts_nothing_in_place`, `test_an_answer_that_was_held_up_on_its_way_is_an_old_one` |
| The same, when the session ends during the rename, or within the last second before it | The credential file. The console refuses an edit and an approval until then; the command and another console process do not, and the next job can then send it to the new address | `test_edit_and_approval_wait_for_a_store_that_hangs_in_its_rename`; the rest accepted, `docs/work/M13-6.md`, amendment of M12-62 |
| Run lock of the purge, `purge._alone`: the schedule, the command and the request runner | The rest of the run: its steps have connections and locks of their own. It leaves no record of itself (exit 1; in the runner the step `record` that stopped) | `test_two_purges_at_once_purge_what_one_does` |
| Lease of a request of an operator, the request runner that can no longer extend it | What is under way in the store, the index and the files, until the loop's next look has cancelled it, within a minute or two. Nobody takes that request again; another purge finds the run lock taken and is `busy`, and another repair looks at each object once more before it writes | `test_a_purge_whose_person_may_not_act_any_more`, `test_ended_inside_a_purge` |
| Lock of a Git mirror, a file: a purge that was stopped while the mirror goes | Nothing beside the next holder: the deletion ends in its thread first, however often it is cancelled, and only the end of the process ends both. The mirror is there in part then, until the next purge | `test_no_cancellation_gives_the_lock_back_while_files_go`, `test_a_stop_waits_for_the_deletion_of_a_mirror`, `test_ended_while_a_mirror_goes` |
| Row of a blob, `content_purge` | One delete; a `put` of the same bytes at that moment can lose its object | Accepted, `docs/work/M12-29.md` decision 4 |
| Index lock and lock of the source: index job, `reindex`, the purge's documents, the sweep | The requests of one bulk call. The index refuses them over newer documents, by their version | `test_a_late_index_job`, `test_a_late_reindex_or_one_that_is_second`, `test_a_late_purge_of_an_item_that_is_back`, `test_the_documents_that_a_purge_took_stay_away`, `test_a_late_sweep` |
| The same | Documents that nobody wrote since: a chunk past the present count, of the present revision, can be found and shown until the source's next index job | Accepted, `docs/work/M12-75.md` decision 5; `test_the_next_index_job_takes_what_a_late_call_left` |
| The same, the update of the permission fields | Older permission fields, until the item's next evidence. It can hide the item, and gives nobody access | Accepted, `docs/work/M12-75.md` decision 3; `test_a_late_refresh_changes_permission_fields_only` |
| Index lock (exclusive), rebuild lock, create lock: rebuild until its switch, the purge of replaced indexes, a first index job | The switch, the first alias and the deletion of an index. OpenSearch refuses each once the alias has moved on, and an alias a second index to write to; what is deleted was listed under the lock | `test_a_late_clean_up_deletes_no_live_index`, `test_an_index_that_goes_live_during_a_late_clean_up_stands`, `test_a_late_first_job_makes_no_second_alias`, `test_a_late_switch_leaves_the_alias_to_the_second`, and while the next holder cleans up `test_a_late_switch_during_a_clean_up_keeps_its_index` |
| The same, a switch that nobody refuses because no other came before it; also with the session alive, when neither the switch nor the deletion after it got an answer | Documents that an index job on the old index has removed or made fewer meanwhile are in the new one, and can be found and shown until each source's next index job, which the rebuild runs at its end when its process is there | Accepted, `docs/work/M12-76.md` decision 6 and its third amendment; `test_what_a_late_switch_leaves_goes_with_an_index_job`, `test_a_switch_and_a_deletion_without_an_answer` |
| The same, a bulk call to an index that was deleted meanwhile | An index that OpenSearch makes for it. No alias names it and no search reads it; the next rebuild or purge deletes it | Accepted, `docs/work/M12-76.md` decision 5 |
| The same, the first switch of all, while another rebuild cleans up | That rebuild can delete the index that it made live. There was none before, and the rebuild builds one | Accepted, `docs/work/M12-76.md`, second amendment of 2026-12-25 |
| Rebuild lock, a rebuild in its grace | The deletes of the indexes it replaced, whose names never come back | `test_a_rebuild_in_its_grace_deletes_only_what_it_replaced` |
| Code lock, and in its transaction the source's row (`code_manifest.hold_source`): `code_index_job`, `code_purge` | The next holder's request in the spool can go, until the next job or purge | Accepted (1), `test_a_late_removal_takes_a_request_until_the_next_job` |
| The same | An older archive, put in place before the next holder had deleted the drafts. The next code index job of the source puts a new archive in its place, the next purge a request to delete. One that the indexer turns into a shard before their first look, and that Zoekt does not list yet, stays until the next of them; no search gives it | Issue #641, `test_the_next_job_replaces_an_older_request`, `test_the_purge_replaces_an_older_archive`, `test_the_purge_asks_to_delete_what_it_saw`, `test_an_older_request_the_indexer_takes_during_the_run`; the seconds are accepted, `docs/work/M12-78.md` decision 6. The drafts: `test_the_draft_of_an_older_archive_is_deleted`, `test_the_draft_with_purged_files_is_deleted`, `test_an_archive_put_in_place_while_the_next_holder_looks` |
| Checkpoint row, a sync's batch | Blobs that nothing names; the purge takes them after 24 hours | `test_the_late_blob_of_a_batch_changes_nothing_and_goes_with_the_purge` |
| The same | A mirror that a purge removed is back, until the next purge | Accepted (2), `test_a_late_sync_brings_a_mirror_back_until_the_next_purge` |
| The same | A mirror's head is moved. The next sync does not report what changed up to it: until the next reconcile a deleted file stays visible, and an edited one is found with its older text | Accepted (5), `docs/work/M05-4.md` |
| Checkpoint row: the purge's mirrors, and a sync's batch that then fails | The mirror of a repository that is there is gone, until the next sync. Until the code index job after it the repository can be missing from the code search, and a file deleted at the source before that sync stays visible until the next reconcile | Accepted (3), `test_a_late_removal_takes_a_mirror_until_the_next_sync` |
| Checkpoint row, a failed sync or reconcile | `error` evidence, on a new connection: the item is hidden until its next permission read | Accepted (4) |

"Accepted (n)" is point n of the amendment in `docs/work/M12-63.md`. The tests are the three files `test_lost_locks.py` in `tests/core/`, `tests/operations/` and `tests/search/`, and `tests/search/test_code_spool_older.py`, for the console
`tests/operations/test_console_store_under_way.py`, and for the document index `test_late_writes.py`, `test_late_leftovers.py` and
`test_late_refresh.py`, and for the index as a whole `test_late_lifecycle.py`, in `tests/search/`.

## Content store

Blobs (the copies of what sources hold) are stored content-addressed in an S3-compatible bucket (`brain.core.content_store`,
adapter `brain.core.s3_content_store`, in-memory `brain.testing.fake_content_store`). The object key is `sha256/<aa>/<hash>`
(lower-case hex SHA-256 of the bytes), so a blob never changes, and `content_objects` (migration `0004`) has one row per blob.
`ContentStore` has `put`, `get`, `exists` and `delete`; `get` checks the hash of what it read. Only the purge of
unused blobs calls `delete` (`brain.core.content_purge`, M12-29), and only the purge command runs it ("Purging deleted content"):
purging is an owner retention decision (spec D13). `python -m brain.core.content_check` compares the bucket with the ledger
("Checking the bucket"; `ContentStore.stored` lists the blobs in hash order).

`content_objects.stored_at` is the time of the last `put` (since migration `0024`). A `put` sets it on an existing row and commits,
writes the object, then inserts the row or sets it again. The purge deletes a blob only when no revision and no extraction record
refers to it and its `stored_at` is at least 24 hours old, holding the ledger row's lock from the check to the commit, so a `put` of
the same bytes either makes the blob too young or waits and writes it again. A `delete` is one request and is not sent again.

Settings: `BRAIN_CONTENT_STORE_ENDPOINT` (default `http://127.0.0.1:8333`; Compose sets `http://s3:8333`), `BRAIN_CONTENT_STORE_BUCKET`
(default `brain-content`) and `BRAIN_CONTENT_STORE_REGION` (default `us-east-1`). The credentials are only the secret files
`content_store_access_key` and `content_store_secret_key` in `BRAIN_SECRETS_DIR`; Compose mounts `s3_access_key` and `s3_secret_key`
under those names. The client uses path-style addressing and request and response checksums only when required. `/readyz` has a
`content_store` check (a fresh client and one `HeadBucket`, 3 s timeout).

```bash
python -m brain.core.s3_content_store ensure-bucket   # create the bucket if missing (Compose runs it once as the `s3-init` service)
```

Contract tests (`tests/core/test_content_store_contract.py`) run every criterion against the fake and the real store. The real store
needs `BRAIN_TEST_S3_ENDPOINT`, `BRAIN_TEST_S3_ACCESS_KEY` and `BRAIN_TEST_S3_SECRET_KEY` (the identity needs the admin role: each test
session creates and removes its own bucket) and the ledger needs `BRAIN_TEST_DATABASE_URL`.

## Job queue

Durable jobs live in PostgreSQL (`jobs`, migration `0005`, ADR 0001); there is no broker. `brain.core.jobs` is the queue
(`enqueue`, `lease`, `heartbeat`, `complete`, `fail`), `brain.core.retry_policy` the pure retry timing and `brain.core.worker` the loop
that leases jobs and dispatches them by kind to handlers (`async def handler(job)`).

- `enqueue(conn, kind, payload, idempotency_key)` returns the existing job's id when the key exists. `lease` takes the oldest due job
  with `FOR UPDATE SKIP LOCKED`; a lease that is not renewed expires and the job is leased again, so handlers must be idempotent (D8).
  `heartbeat`, `complete` and `fail` work only for the current holder (same worker, same attempt, lease not expired), else `LeaseLost`.
- A failed job runs again after an exponential backoff with deterministic jitter (30 s doubling to 1 h) until `max_attempts` (default 5),
  then it is `dead`. A job that ended with the connector contract's `RateLimited` waits at least the `retry_after` it carries, plus up to
  60 s (M12-20), and until it has run the scheduler adds no job of that kind for the source. `last_error` is the exception's class name (or `no handler`), never its text, payload or traceback.
- Every time comes from an injected clock that returns exactly a `datetime` with `tzinfo` `timezone.utc`; tests never sleep.
- `worker.run(connect, handlers, stop_event, concurrency=1, ...)`: `connect` gives a connection per call (for example
  `Database.connection`); a handler holds none while it runs, but the heartbeat takes one for a statement every
  `heartbeat_seconds`, so concurrency is bounded by the pool (see "Runners and the pool" below). Setting `stop_event` stops leasing and lets running jobs finish;
  cancelling `run` cancels the handlers and re-raises `CancelledError`, and the job is leased again when its lease expires.

### Registering a job handler (M04-11)

A pipeline package (extraction, indexing, relationships, reindex) adds one `brain.core.job_registry.JobHandler(kind, handler, after)` to
the registrations the composition root (M04-12, `src/brain/worker/registry.py`) passes to `engine.serve(env, stop_event, extra=...)` or
`engine.run_worker(...)`; the core never imports a pipeline package. `kind` matches `[a-z][a-z0-9_]{0,62}` and is not `sync`,
`reconcile` or `run`. `after` is `"run"` (enqueued when a sync or reconcile run succeeds, in the transaction that marks it
`succeeded`; and by the last attempt of a job that leaves an item without its new content, with the run that it marks `failed`: "A
content store that refuses writes" below; or a question open at a rate limit: "An open question fails a reconcile"), the kind of another registered handler (enqueued in the transaction that completes that kind's job, for the same run), or
`None` (enqueued by its owner). `job_registry.build` refuses a duplicate kind, a core kind, an unknown `after` and a cycle with
`InvalidRegistration`, before anything is leased. The worker leases exactly the registered kinds.

Every pipeline job carries `{"source_id", "run_id"}` (two canonical UUIDs) under the key `pipeline:<kind>:<run id>`; the handler parses
it with `pipeline_trigger.trigger_payload(job)`. Rules every registered handler follows (stated in full in `brain.core.job_registry`):

- idempotent and level-triggered: it derives its work for the source from the catalog and content store, never from the run's change
  list; a handler whose output depends on permission evidence (the index terms) also derives work from `assets.current_evidence_id`, so
  a new evidence row with unchanged principals is still taken up (M08-2 rule 6);
- at most two pool connections at once; it never reads, locks or updates its own `jobs` row;
- failures recorded by class name only, its own errors with fixed text; a source that is gone or disabled is nothing to do;
- it does not enqueue its own followers: the worker does, in the transaction of `jobs.complete`.

The worker records a failure by class name only if it is an ASCII identifier of at most 100 characters (the rule of the guards), else
`Exception`. A `BaseExceptionGroup` holding `KeyboardInterrupt` or `SystemExit` records nothing and leaves `worker.run` as the same object.

## Worker (M04-12)

`python -m brain.worker` is the second process of the image (the first is `python -m brain.api`). It runs `brain.core.engine.serve`
(the scheduler, the worker and the queue maintenance) with every connector type of `src/brain/worker/connectors.py` and every
pipeline job handler of `src/brain/worker/registry.py`. It takes no arguments; settings come from `BRAIN_*` variables and secrets
from files in `BRAIN_SECRETS_DIR`, as for the API. In the dev stack it is the Compose `worker` service (M08-10, below); run it by
hand against the dev stack or your own test services, with the migrations applied:

```bash
# DIR holds database_password, content_store_access_key and content_store_secret_key (copies of the dev stack's
# secrets/postgres_password, s3_access_key and s3_secret_key; mode 0600, outside the repository)
BRAIN_SECRETS_DIR=DIR BRAIN_DATABASE_PORT=5432 BRAIN_CONTENT_STORE_ENDPOINT=http://127.0.0.1:8333 \
  uv run python -m brain.worker                  # logs worker_started; Ctrl-C (SIGINT) or SIGTERM stops it
```

The worker's tests (`tests/worker/`) need `BRAIN_TEST_DATABASE_URL` (with a password) and the `BRAIN_TEST_S3_*` variables; they
run `python -m brain.worker` in subprocesses against a database of their own.

Start-up (`brain.worker.composition.run`) takes these steps in order: configure logging; `engine.check_pool`; build and cache the
fetch layer's TLS context from `BRAIN_FETCH_CA_FILE` (`fetch_transport.tls_context`); register the connectors; open the database;
build the content store and the `Env`; build the job handlers (`registry.job_handlers`) and check them with the core's registry; run
`engine.serve`. One `AsyncExitStack` owns the database and every resource a registration puts on it, and closes them in reverse
order on any return or error. A failure in the pool, CA bundle, connector or job handler step stops the start before any job is
leased, as `StartupRefused` with a fixed message and no chained exception (the original's type name only, at `DEBUG`).

| Exit | When | Log (`msg`, with its fields) |
|---|---|---|
| 0 | a clean stop: the first SIGTERM or SIGINT stops leasing and lets running jobs finish | `worker_stopping` (`signal`), then `worker_stopped` |
| 1 | a second signal cancels the running jobs (they stay `running` until their lease expires, then run again) | `worker_cancelled` |
| 1 | any other error | `worker_crashed` (`error_type`: the exception's type name only) |
| 2 | a start-up refusal | `worker_startup_refused` (`code`: `pool_too_small`, `fetch_ca_file`, `connector_registration` or `job_registration`) |
| 2 | invalid settings (stderr names the keys and fixed messages, never a value) or any argument (a usage line on stderr) | none |

**A stop while PostgreSQL does not answer,** though its host still confirms what is sent (a paused container, a disk that hangs). The worker
asks for work once a second, and no statement of its queue has a time limit. So a stop that comes later than about a second after the freeze
ends only when PostgreSQL goes on, and then within a second. Compose kills the worker 10 seconds after the first signal, Kubernetes after 10
minutes (`deploy/base/worker.yaml`); a second signal ends it after about 14 seconds, with exit code 1. A kill needs no repair by hand:

- A job that was at work stays `running` until its lease ends, a minute after the last heartbeat, and is then run again. It has used one of its
  attempts.
- The locks and the open transaction of the killed worker go as soon as PostgreSQL goes on.
- What an operator asked for is not carried out a second time; it has to be asked for again.

**What an operator asked for** (M13-21; over MCP since M13-33, "Operator MCP server"). Beside its jobs the worker looks every 30 seconds for a queued
request to reindex a source, or to check or rebuild the index. Its records:

- `operator request`, with `event` `started`, `ended` or `lost`, the number, the actions, the source id and the code; never a source's name.
- `operator request loop`, a warning with the `step` (`take`, `look`, `extend`, `work` or `end`) and the `error_type`. With `take` it comes every
  30 seconds while the database is away, or after an upgrade until `database_roles apply` has run. Nothing is carried out meanwhile, and the
  jobs go on. `extend` is the look at who acts and the lease, each minute; after 5 minutes without an answer the work ends with `unavailable`.
- `worker_requests_crashed`: the loop ended by a mistake in it. The worker goes on with its jobs, and carries out no request until it is started
  again.

**To stop one that is at work,** disable the identity that confirmed it, or that asked for it if nobody had to confirm it
(`python -m brain.operations.operator_identity disable NAME`). You can enable it again at once. Whatever is carried out in
that name ends within about two minutes, with `not_allowed`, or `stopped` when it was enabled again; what is in the queue is ended at once. When the worker cannot look whether NAME may still act, after 5 minutes at the
latest, with `unavailable`. Disabling only the client that asked does not stop what a person has confirmed.
A `reindex` is done once its job is queued; the job goes on. Until that job has ended, another request to reindex the same source is `busy`.

**Runners and the pool (M12-51).** The worker runs `BRAIN_WORKER_CONCURRENCY` handlers (1 by default) that take every kind, and
always one more that takes `sync` jobs only, so that a long reconcile or extraction does not hold up the syncs of the other
sources. Each needs two pool connections: `BRAIN_WORKER_CONCURRENCY + 1` must be at most `BRAIN_DATABASE_POOL_MAX // 2`, else
the worker does not start (the message names `BRAIN_DATABASE_POOL_MAX` when the pool is under 4, otherwise
`BRAIN_WORKER_CONCURRENCY`). **Upgrading:** a deployment with a pool of 2 or 3, or with a concurrency of exactly half its pool,
started before and does not any more. Set `BRAIN_DATABASE_POOL_MAX` to at least `2 * (BRAIN_WORKER_CONCURRENCY + 1)` (so at
least 4) or lower the concurrency; the defaults (10 and 1) fit.

- In one worker process a source has one running `sync` or `reconcile` at a time; its extraction and other jobs are not held. Two
  worker processes can run two of them at once. That is safe (their writes wait for each other), but a web source then gets two
  requests at a time. Where that matters, run one worker and raise `BRAIN_WORKER_CONCURRENCY`.
- A `reconcile` that has been due for an hour goes before further syncs of its source: they wait until it has run. Before that
  the syncs go on.
- Two long syncs still hold up the sync of a third source (with the default of 1). Raising `BRAIN_WORKER_CONCURRENCY` is what
  helps then; its price is memory, since each further handler can be an extraction (`docs/work/M07-5.md`).
- A reconcile holds what the catalog says of its source in memory while it runs. Only the live items count, however many the source ever
  deleted (`docs/work/M12-81.md`): the state of 10,000 items took about 90 MiB with addresses of 2,048 characters, that of 20,000 with
  short ones about 28.
- Web sources on one host take turns, request by request, so their passes take longer than one alone. This too holds in one
  worker process.

The `pool_too_small` message names `BRAIN_DATABASE_POOL_MAX` or `BRAIN_WORKER_CONCURRENCY`; the `fetch_ca_file` message names
`BRAIN_FETCH_CA_FILE` only, never the path, the file's content or the TLS library's text.

Registering (two shared files, one line per item; each item declares the file it changes as `shared`):

- **A connector** (M04-5, M04-8, M05-6, M06-3, M06-7): the package's module `brain.connectors.<name>.connector` defines
  `CONNECTOR_TYPE: str` and a module-level `def factory()` (a `connector_api.ConnectorFactory`); the item imports that module in
  `src/brain/worker/connectors.py` and adds `(<module>.CONNECTOR_TYPE, <module>.factory)` to `CONNECTORS`, in alphabetical order of
  the type. A module with `CONNECTOR_TYPE` and no `factory` is not ready and is not registered.
- **A pipeline job handler** (M07-2, M08-3, M08-5, M09-8, M09-9, M12-4): the module defines `JOB_KIND: str` and `JOB_AFTER`; the
  item imports it in `src/brain/worker/registry.py` and adds one block to `job_handlers(env, resources)` that builds the handler's
  dependencies from `env.settings`, puts every closable resource on `resources`, opens no connection while building, and returns
  `JobHandler(kind=module.JOB_KIND, handler=..., after=module.JOB_AFTER)`.

`tests/worker/test_connector_registrations.py` and `tests/worker/test_job_registrations.py` scan the tree with `ast` and fail when a
module with a factory or a `JOB_KIND` is not registered, or a registration names a module without one.

A reconcile can wait for its turn: for an hour and more while syncs of its source go on (M12-51, "Runners and the pool"), and
behind older jobs. A freshness window can be set under an hour for a connector type; a source of that type whose permissions only
reconcile observes can then be hidden while its reconcile waits (fail closed), until the reconcile has run.

`BRAIN_PERMISSION_FRESHNESS__confluence` (seconds, `permission_freshness` of the type) must not exceed the reconcile interval of
any `confluence` source: restriction, space-permission and move changes make no new version, so only reconcile observes them.

**Who sees a self-hosted Confluence** (`confluence`, M06-19). From Confluence 9.1 on, the members of the groups that may view a
space see its content, narrowed by page view restrictions. Before 9.1 everything stays hidden. Users named by a space, and users
named by a restriction, get nothing (the state of users has no documented source); anonymous access makes nothing public.
The token's account must be allowed to see the permissions of each configured space, or the space stays hidden.
**Check the identity mapping before you upgrade:** `confluence:group/<instance>/<escaped lower-cased name>` counts from the
first reconcile after the upgrade on. A group principal covers every holder: check that the mapping gives no `confluence`
group principal to an account that Confluence has deactivated or that lacks the global "can use" permission. At most 200 groups of a space are read, in the order of their names.

`BRAIN_PERMISSION_FRESHNESS__github` must not exceed the reconcile interval of any `github` source: a permission-only change
is observed by the `permissions()` reads of reconcile, not by `changes`.

`BRAIN_PERMISSION_FRESHNESS__jira` must not exceed the reconcile interval of any `jira` source: deletions, moves out and
permission-only changes are observed by reconcile only.

`BRAIN_PERMISSION_FRESHNESS__jiracloud` must be no longer than the reconcile interval of any `jiracloud` source: deletions,
moves out and permission-only changes are observed by reconcile only ("Jira Cloud" under "Source onboarding").

`BRAIN_PERMISSION_FRESHNESS__confluencecloud` must be no longer than the reconcile interval of any `confluencecloud` source:
deletions, moves and permission-only changes are observed by reconcile only ("Confluence Cloud" under "Source onboarding").

`BRAIN_PERMISSION_FRESHNESS__files` may be longer than the reconcile interval, and for a large share over SMB it has to be:

- **How large an SMB source may be.** With the default window of a day: about 20,000 files when a request takes about 5 ms, and at
  most 100,000 on the same network segment (well under 1 ms) and no more than five directories deep. These are starting points and
  no bounds: they are less than half of what a day covered on a stand-in ("What a reconcile costs"). They err in both
  directions. The machine was under load, which made them too low. The files had 9 bytes, which makes them too high: every
  reconcile reads the whole content of the share, up to `max_item_bytes` for each file, so add the time that takes. No real server
  was measured. Look at how long the first reconcile took (the source's runs) before you rely on them, and plan reconciles more
  often than once a day.
- **What a first sync takes** (M12-105, 200 files of 9 bytes on the stand-in, requests counted with those of the connections):
  about 196 requests a file at five directories and 251 at seven (`D` in "What a reconcile costs"); before M12-105 about 410 and
  530. For 100,000 files at 5 ms a request that is about 27 and 35 hours; where a request takes 7.5 ms (what one took with 5 ms
  added) 41 and 52. Add the time to move each file's content over the network three times. A later sync pays about 77 and 102 a
  file for 20 changed files of 200 (mostly the listing of the whole share). A sync goes on where it stopped, but a file is not
  there before its turn, and the source's other jobs wait.
- **Why it must fit.** A sync reads the rights of every file but records only what changed. For a file whose rights are the same,
  only a reconcile renews the time at which they were read, and when that is longer ago than the window the file is hidden from
  everybody. So this must fit in the window: the reconcile interval, plus the time one reconcile takes, plus how long it can wait
  for its turn (an hour and more, see above; with several large sources, the reconciles of the others too). The scheduler's warning
  (`reconcile schedule cannot meet the permission freshness window`) compares only the gap between two reconciles with the
  window: no warning does not mean that it fits.
- **For a larger share** set the window to more than that sum, so to more than twice the time that one reconcile takes. The runs of
  the source show it. The setting holds for every source of the type `files`: one large share lengthens the window of all the
  others too.
- **How long a right that was taken away can stay in force.** With everything healthy: up to a whole reconcile plus the whole sync
  after it. A sync reports a narrowed right whatever the window is, but in one worker no sync of a source runs beside its
  reconcile, nor while its reconcile has been due for an hour and waits for its turn. So with several large sources add the
  reconciles of the others. For a share near the sizes above the reconcile alone is hours, for a larger one longer; the sync
  goes over the whole share as well (at least 25 minutes, computed, for the walk of 20,000 files at 5 ms; under load a request
  took 8). The window counts when neither comes through: the server cannot be reached, a run fails, the worker stands still.
  Until then somebody who has lost the right still finds the file. So do not set it longer than you accept that.
- Several sources for one share do not make it faster: a worker runs one reconcile at a time by default
  (`BRAIN_WORKER_CONCURRENCY`, "Runners and the pool").

## Fetch layer (outbound HTTP)

Connectors reach the network only through `Source.fetcher` (M04-1, `brain.core.connector_api.Fetcher`): every hop's URL, port and
every DNS answer are checked before a socket opens, the connection goes to the checked address, and TLS verifies the host name.
Settings (JSON for lists, as for every `BRAIN_*` list):

| Variable | Default | Meaning |
|---|---|---|
| `BRAIN_FETCH_ALLOW` | `[]` | Operator allow-list for internal addresses: a list of `{"sources": [<source id>, ...], "host": "<name or literal>", "ports": [...], "networks": ["10.1.2.0/24", ...], "plain_http_credentials": false}`. An entry never permits a `forbidden` address (link-local, metadata, multicast, unspecified) |
| `BRAIN_FETCH_PORTS` | `[80,443]` | Ports any public host may use; others only through an entry |
| `BRAIN_FETCH_CONNECT_TIMEOUT_SECONDS` | `10` | Per connection (at most 60) |
| `BRAIN_FETCH_READ_TIMEOUT_SECONDS` | `30` | Per read (at most 300) |
| `BRAIN_FETCH_TOTAL_TIMEOUT_SECONDS` | `120` | Whole request, redirects included (at most 900) |
| `BRAIN_FETCH_DNS_TIMEOUT_SECONDS` | `5` | Per resolution (at most 30) |
| `BRAIN_FETCH_MAX_REDIRECTS` | `5` | 0 to 10 |
| `BRAIN_FETCH_CA_FILE` | none | Extra PEM CA file, added to the system's compiled-in trust store (the `SSL_CERT_*` variables are ignored) |
| `BRAIN_FETCH_USER_AGENT` | `brain/<version>` | Visible ASCII, at most 200 characters |

6to4 (`2002::/16`) and Teredo (`2001::/32`) addresses are classed internal, and the IPv4 address they carry is not
unwrapped: an entry whose networks hold, for example, `2002:a9fe:a9fe::/48` would reach a host that relays to a
link-local IPv4 address. List exact, narrow networks only.

The layer ignores every proxy variable (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `NO_PROXY`) and `.netrc`. Tests use
`brain.testing.fake_fetch` (`replay_fetcher`, `ReplayTransport`, `FakeResolver`): recorded exchanges, synthetic names, no network.

**Two patterns of h11 are replaced** (M12-102). h11 parses each answer that the platform fetches and each request at the
listeners. In its version 0.16.0 one line with many blanks, in a header, a trailer or before a chunk, held the whole process for
seconds. `brain.core.h11_patterns` puts two linear patterns that accept the same in their place, by being imported: every module
that imports `httpx`, `httpcore`, `httpx2`, `httpcore2`, `uvicorn` or `h11` has the line
`import brain.core.h11_patterns  # noqa: F401`, and `tests/test_architecture.py` is red without it. **If you upgrade h11,** and
its `header_field_re` or `chunk_header_re` (`h11/_readers.py`) is another, nothing that imports the module starts, and the tests
are red: the `RuntimeError` names the pattern. Look at both. If the new ones need no more than time in proportion to the line,
remove the module, its imports and its rules, and keep criteria 3, 4, 6 and 7 of `docs/work/M12-102.md`; if not, write h11's new
texts and linear ones into the module. `uv run pytest tests/core/test_h11_patterns.py -q` needs no service; it also says when h11
has a pattern that nobody has looked at.

## Local roots

`BRAIN_LOCAL_ROOTS` (M04-16) is the operator's list of local directories a connector may open: a JSON list of at most 64
absolute paths, for example `["/srv/share","/data/files"]`. Unset or `[]` (the default) allows no local root, so a
file-share source with a local root cannot run until the operator sets the list (the file-share connector checks it, M04-10). Every
`Source` carries the list (`source.local_roots`), whatever its type; a connector that opens a local path from its
configuration calls `source.local_roots.check(path)` first. A path is allowed only if it equals an entry or lies under it,
segment by segment (`/srv/share` allows `/srv/share/a`, not `/srv/shared`). The comparison is byte-exact and case-sensitive,
with no Unicode normalisation and no symbolic link resolved, so write each entry exactly as the configured roots spell it.

Each entry must be the real path of a directory: no symbolic link anywhere along it (the connector refuses to open a root
reached through one), no trailing `/`, no empty, `.` or `..` segment, not `/`. An invalid entry stops the service at
start-up, and the error names the entry's position, never its value. The list is one list for every source: it does not
keep one source out of another source's directory, so only the operator writes source configurations.

The file-share connector checks its `root` with exactly the configured string before any I/O on it, on every call: a
root outside the list fails `discover`, `changes` and `fetch` with `LocalRootRefused` (the run records the class) and
gives no permission evidence. It also refuses a mount point below the allowed root (M04-10 decision 3): the *covering*
allowed root of a configured root is its shortest prefix the list allows, and every directory from it down to the root
must be on the covering root's device and mount (a bind mount of the same filesystem counts as another mount); otherwise
the root is "root unavailable". **Nested roots:** when the list holds both `/srv` and `/srv/share` and `/srv/share` is a
separate mount, a root under `/srv/share` is refused, because its covering root is `/srv`. List only the inner root
(`/srv/share`) for a share on its own mount; a root that is itself a mount point works when it is listed itself.
**Below the root** (M04-21) a directory or file on another device or mount is listed `other_filesystem` and never read, a bind
mount of the same filesystem and of a single file included. A mount id the platform cannot read counts as another mount.

### Permissions are confirmed for the content (M12-100)

A read of an item's permissions counts for a content only if the source still gave that content after the read: the content, the
permissions, then the question. It is asked where somebody could get what they have not got (content that was fetched, or a read
that names somebody new), of up to 50 items at once by a connector that can answer, else by one more `fetch` of each item, whose
content is not stored. Its bytes cross the network all the same and count as fetched.

- **Fewer at once after a failed attempt (M12-116).** The attempts of a `sync` or `reconcile` job ask for 50, 12, 3, 1 and 1 items
  at once, whatever the earlier attempt failed for, and double the number after each group that was asked for and written. So a
  source with a small request limit still gets gains written. A source whose window does not hold one item with its reads and its
  question stays at `RateLimited`: it needs a larger budget.
- **An open question fails a reconcile (M12-127).** An item whose question the limit left open counts `left_out` and `left_open`,
  also when this job had read it before, so the next attempt asks for a smaller group, and a job that gets nowhere ends with the
  limit as its error. Not remembered: a limit that comes before such an item is read again counts it `kept`, the run can succeed,
  and the gain waits for the next job.
- **What that delays.** A failed run queues no `extract` and what follows, except in the last attempt of a job that ends with an
  open question (or with content not stored, M12-95): then it does. So the texts that the run stored wait for the job's attempts
  (the ordinary waits, about eight minutes in all, and the source's `Retry-After` where it is longer). If the last attempt fails
  otherwise (a limit that leaves no question open, or a killed worker), they wait until the next `sync` or `reconcile` of the
  source that succeeds, or whose last attempt queues them.

- **Read twice (M12-104).** Directly before the question the permissions are read a second time, and only those whom both reads
  name are recorded, unless the connector says that a read was true at one moment (the web connector, and GitHub where its items
  made it so). So a first sync costs one more read of the permissions for each item: by the figures of `docs/work/M12-104.md`
  (computed) about half as many requests again on Confluence and Jira as with M12-100, and about a quarter for a file over SMB.
  A reconcile that writes nothing and lets nobody in costs nothing more. An item without content is read twice too: where
  it is written, and at rest where its read names somebody new.
- **The content moved** (a no for content that was just fetched): the item is read once more. Without a yes then either, the new
  content is not written; the item keeps its old revision, path and title for those whom the old and the new read both name, and is
  `stale` (`newer_revision`) until the next event or reconcile.
- **Counts:** `sync_runs.counts` has `held_back`, the items whose read was not recorded as it was.
- **An item that is opened and edited at the same time** keeps its readers, and the new ones see it with the next sync, which has the
  event of the edit; if the question failed for another reason, with the next reconcile that gets an answer.
- **A file that is written all the time** (a log), faster than it can be fetched and asked for, keeps its old text, with its
  warning, until it is quiet for long enough. A new one is not there until then.
- **One failed answer** of GitHub's question holds up to 50 changed files of a repository, new ones too; they wait for their next
  event or the next reconcile.
- **A moved file on a file share whose `fetch` fails** is hidden from its former readers too, until one works: the sync sees no
  content at the new path, and its sweep, which finds nothing at the former one, reports the file `deleted`. After a large folder was moved that can be many files for one pass.
  A reconcile alone does not hide it, but the next sync that still gets no content reports it `deleted`.

## SMB file shares

A file-share source reads an SMB share with `backend` `smb` (M04-20; the package docstring of `brain.connectors.files` has the
rules). A synthetic example:

```json
{
  "backend": "smb",
  "base_url": "https://files.example.test/share/",
  "host": "smb.share.test",
  "port": 445,
  "share": "projects",
  "share_path": "team/documents",
  "username_ref": "smb_user",
  "password_ref": "smb_password",
  "domain": "EXAMPLE",
  "principal_host": "share.test",
  "share_access": ["S-1-5-21-1111111111-2222222222-3333333333-5001"]
}
```

`port`, `share_path` and `domain` are optional. The two `_ref` values name secret files, bound to the source like every
other source secret. The host needs an entry in `BRAIN_FETCH_ALLOW`, because port 445 and internal networks are refused without one:

```json
[{"sources": ["<source id>"], "host": "smb.share.test", "ports": [445], "networks": ["192.0.2.0/28"]}]
```

Before anything in the share is visible the operator declares two things. `principal_host` names the one identity domain
whose SIDs the descriptors use. `share_access` lists the SIDs the share itself admits, because a client cannot read that:

- It is at most as wide as everything the server enforces that the backend does not read: the share-level permission;
  central access policies and mandatory labels (they are in the SACL, which the backend never asks for); on
  Samba also `valid users`, `invalid users`, `read list`, `hosts allow` and `hosts deny`; and, with `acl_xattr` without
  `ignore system acls`, the POSIX mode and ACL of every file and directory. A host-side `chmod` that narrows them is the
  operator's to avoid or to reflect in `share_access`.
- `S-1-1-0` (Everyone) means every account of the domain.
- The share uses no `force user` or `force group`, and a Samba share has `follow symlinks = no` and `wide links = no`.
- Privileges on the server (backup, take ownership, Samba `admin users`) are not reflected in the evidence.

**When the rights of a file are unknown,** nobody sees it, and the dry run of an onboarding counts it as `unknown`. Look at the
file and at every directory above it, up to the share's root; `smbcacls --numeric` shows the entries of a
node's list (its `REVISION` line is the descriptor's, not the list's). One of these is enough:

- an access list that is missing (a NULL DACL, which lets everybody in), or a descriptor without an owner or a group;
- a list with an entry other than a plain allow or deny (conditional, object, callback, compound or audit entries), even one
  that is inherit-only;
- a deny entry that applies to the node and takes away what is needed to get there: reading data on the file, traversing on a directory;
- an entry that applies to the node (an inherit-only one, as Windows directories often have, does not) and has a generic right
  (`GENERIC_READ` and the like) instead of the file rights it stands for, or is for a SID that depends on the owner or the kind of
  logon (Creator Owner, Owner Rights, Interactive);
- a list of another revision than 2, 3 or 4. `smbcacls` makes lists of revision 3; they are read (M12-49);
- a descriptor that the server refuses to give to the platform's account, or one over 64 KiB;
- no `principal_host` or no `share_access` in the source's configuration: then every file is unknown.

**Windows servers are not verified.** A server may itself follow a junction in the middle of a path. The backend refuses
that by comparing the name each handle reports with the path it asked for, which is tested with a simulated junction, not
against a Windows server. Until a recorded test against one shows that it holds, a share on a Windows server must hold no
junction and no mount point that a share user can create. Creating a junction needs no privilege, so check who may create
directories in the share. Otherwise a file could be shown to people whom the directories really above it keep out.

**Identity mapping.** Whatever maps people to `fs:sid/<principal_host>/<SID>` principals gives a subject its own SID and each
group SID its token holds on that server (well-known and `BUILTIN` groups included), as the server builds the token for a
network logon over SMB, never for an interactive, service or batch logon. It gives the three universal SIDs (`S-1-1-0`
Everyone, `S-1-5-2` Network, `S-1-5-11` Authenticated Users) only to an account of that identity domain: a subject that
holds them can read every file Everyone may read.

The server must offer SMB 3.1.1 with encryption and accept NTLMv2. The worker's environment must not set `LM_COMPAT_LEVEL`
to anything but `3`, `4` or `5`, `NTLM_ALLOW_WEAK_KEYS` to anything but `0`, nor `PYSPNEGO_LOG_CFG` at all: the SMB backend refuses to connect and
the error names the variable.

`uv run pytest -s tests/connectors/files/test_cost.py` prints the requests (SMB) or system calls (local) per file and the wall
time of a pass over 200 files, on both backends.

**What a reconcile costs** (M12-52, M12-71, M12-73; measured on the Samba stand-in on one shared, loaded machine; not measured
on a real server). A reconcile reads every file in `discover`, then asks for the rights of up to 250 known files that need no
content in one call, `permissions_of`, on one connection. With `D` directories from the share root to the file's own (both
counted), that is about 39 requests a file (30 to read it, 9 for its rights), 28 for each different directory of a group (12 and
16), 10 for each connection and the listings of the directories. So the cost follows how many files share a directory more than
`D`. A file that is new, changed, moved or refused is asked for alone, as before: `13 D + 9` requests and 10 for its connection.
Since M12-100 such a file is fetched once more, to confirm the read of its permissions (`10 D + 34` requests and 10 for the
connection, its bytes a second time), and so is each known file that somebody new may read: a reconcile after a whole share was
opened costs about two and a half times one in which nothing changed, once.
Before M12-73 that was every file (`13 D + 49` in all), before M12-71 it was `23 D + 49`. Elapsed time follows the round trip to
the server.

| `D` | files | requests a file | before M12-73 | before M12-71 | of them for the rights | before M12-73 |
|---|---|---|---|---|---|---|
| 2 | 200 | 46 | 82 | 101 | 9 | 45 |
| 5 | 200 | 50 | 123 | 171 | 11 | 84 |
| 7 | 200 | 71 | 166 | 232 | 14 | 110 |
| 7 | 1,000 | 46 | | | 10 | |

The requests are counted, none is computed; the formula rounds them. Files a day's window (24 h, the default) covers, one
reconcile after another, **computed** from the elapsed time of 200 files of 9 bytes (1,000 in the last row) **as measured under
load**. Against the load the file counts are too low (a quiet machine covers more). Against real files they are too high: the
content has to be read as well.

| added to each answer | `D` | runs | median run | fastest run | before M12-73, median | load after and before, 4 cores |
|---|---|---|---|---|---|---|
| nothing (same host) | 2 | 3 | (1,411,000) | (1,635,000) | 486,000 | 16 to 17, 12 to 15 |
| nothing | 5 | 3 | (1,321,000) | (1,992,000) | 309,000 | 11, 17 to 18 |
| nothing | 7 | 3 | 1,081,000 | 1,224,000 | 426,000 | 11 to 12, 8 to 9 |
| 5 ms | 2 | 1 | 230,000 (the one run) | | 125,000 | 16 to 17, 12 to 13 |
| 5 ms | 5 | 1 | 233,000 (the one run) | | 89,000 | 8 to 11, 10 to 17 |
| 5 ms | 7 | 1 | 167,000 (the one run) | | 64,000 | 7 to 12, 9 |
| 5 ms, 1,000 files | 7 | 1 | 242,000 (the one run) | | | 9 to 18 |

In brackets: the slowest and fastest run of that series differ by more than a factor of 1.5, so its elapsed time does not
decide. Evidence older than the window hides an item, so each reconcile, and the pause before the next, must fit in the window.
Computed from the runs with 5 ms, a share of 100,000 files takes 10.4 hours at `D` = 2 (19.3 before M12-73), 10.3 at 5 (26.9) and
14.3 at 7 (37.3), or 9.9 at 7 by the run of 1,000 files, which has more files in each directory. So **it fits in half the window
at 5 ms a request, except where the directories are deep and hold few files**.

The content (before M12-73; one run each, 200 files of 1 MiB, `D` = 5): 124 requests a file, since the 64 MiB of a group's
files end it earlier. Without delay the requests on the files took 42 ms a file instead of 26, with 5 ms 269 instead of 273: on the same
host reading costs little beside the requests. This does not cover larger files: one read asks for at most 1 MiB, so each
further MiB is one more request, and more where the server allows only smaller reads. A real network adds
the time to carry the bytes, which was not measured.

```bash
# the SMB and PostgreSQL stand-ins (BRAIN_TEST_SMB_*, BRAIN_TEST_DATABASE_URL); hours for the whole matrix
MEASURE_SIZES=200 MEASURE_DEPTHS=3 MEASURE_DELAYS_MS=0,5 MEASURE_RUNS=5 \
  uv run pytest -s tests/connectors/files/measure_reconcile.py   # not collected by CI; MEASURE_FILE_BYTES=1048576 for content
# a first sync, a sync of changed files and a reconcile after the share was opened: requests and bytes (M12-105)
uv run pytest -s tests/connectors/files/measure_first_sync.py
```

## Git mirror store

Git-backed connectors keep one bare mirror per repository through `Source.mirrors` (M05-7, `brain.core.connector_api.MirrorStore`).
Only `brain/core/git_process.py` starts `git`: an explicit argument list and environment, no shell, no hooks, no system or
global configuration, credentials only in the child's environment, and connections only to the addresses `Fetcher.pin`
checked (`http.curloptResolve`). Settings:

| Variable | Default | Meaning |
|---|---|---|
| `BRAIN_GIT_MIRROR_DIR` | none | Absolute mirror root (a volume). Unset: no store, and a sync is refused |
| `BRAIN_GIT_BINARY` | `/usr/bin/git` | Absolute path of `git` 2.37 or later (never looked up in `PATH`) |
| `BRAIN_GIT_TIMEOUT_SECONDS` | `900` | Wall-clock bound of one Git process (at most 7200); its process group is killed after it |
| `BRAIN_GIT_LOCK_TIMEOUT_SECONDS` | `60` | Wait for a mirror's lock (at most 600) |
| `BRAIN_GIT_MAX_MIRROR_BYTES` | `4294967296` | Size bound of one mirror, received pack included (1 MiB to 1 TiB) |
| `BRAIN_GIT_MAX_PROCESSES` | `2` | Git processes at once in one worker process (1 to 16) |

Remote HTTP(S) hosts follow `BRAIN_FETCH_ALLOW`, `BRAIN_FETCH_PORTS` and `BRAIN_FETCH_CA_FILE`. The Git tests
(`tests/core/test_git_*.py`) need `git` 2.37 or later at `/usr/bin/git`: without it they skip locally and fail with `CI=true`.
They serve repositories from `127.0.0.1` (`git http-backend` behind TLS from `trustme`) and never reach the network;
`brain.testing.fake_git` builds synthetic repositories and a local transport.

## Embeddings

Vectors come from one operator-configured HTTP service (`brain.core.embeddings` is the port and its guard `embed`,
`brain.core.http_embedder` the only adapter, `brain.testing.fake_embedder` the deterministic fake). Nothing is configured by
default: without `BRAIN_EMBEDDINGS_ENDPOINT` there is no embeddings check and no adapter. The wire format is the common
`POST <endpoint>/v1/embeddings` JSON shape (`brain.core.embeddings_wire`); the model is deployment configuration.

Settings: `BRAIN_EMBEDDINGS_ENDPOINT` (an `http` or `https` base URL, optional path prefix, no credentials, query or fragment),
`BRAIN_EMBEDDINGS_MODEL`, `BRAIN_EMBEDDINGS_MODEL_VERSION` and `BRAIN_EMBEDDINGS_DIMENSION` (all three required with an
endpoint; with the optional `BRAIN_EMBEDDINGS_QUERY_PREFIX` and `BRAIN_EMBEDDINGS_DOCUMENT_PREFIX` they form the model space whose
`key` is stored with every vector), `BRAIN_EMBEDDINGS_BATCH_SIZE` (32), `BRAIN_EMBEDDINGS_MAX_TEXT_CHARS` (8192),
`BRAIN_EMBEDDINGS_TIMEOUT_SECONDS` (30, one attempt), `BRAIN_EMBEDDINGS_MAX_ATTEMPTS` (3) and `BRAIN_EMBEDDINGS_CREDENTIAL_REF`
(the name of a secret file in `BRAIN_SECRETS_DIR`, sent as a bearer token; never the credential itself). `/readyz` has an
`embeddings` check (one probe text, one attempt, 5 s) when an endpoint is set.

Tests need no service: `brain.testing.embeddings_stand_in.EmbeddingsStandIn` serves the same interface on `127.0.0.1` with
scripted faults, and `tests/core/test_embedder_contract.py` runs one contract against the fake and the adapter over it.

## Search index (M08-3, M08-11, M12-19, M08-18)

The `index` job writes each source's documents to OpenSearch (`brain.search`). The index holds the content and the permission
fields of every source, so an OpenSearch that anything else can reach needs its security plugin on, `https` and a user here.

The password is the file `search_password` in `BRAIN_SECRETS_DIR` (fixed name, never a variable or a setting). It is read when
the client is built: with a user name set, a missing or empty file stops the worker's start (`job_registration`; the type,
`MissingSecret`, at `DEBUG`) and `rebuild_index`. It is a platform secret: no source can bind or read a file of that name.

| Variable | Default | Meaning |
|---|---|---|
| `BRAIN_SEARCH_URL` | `http://127.0.0.1:9200` | Base URL; no user, path, query or fragment. `https`, unless the host is `localhost`, in `127.0.0.0/8` or `::1` (so a Compose service name such as `http://opensearch:9200` is refused) |
| `BRAIN_SEARCH_USERNAME` | unset | User for Basic authentication (1 to 128 printable ASCII characters, no `:`). Needs an `https` URL, on loopback too. Unset: no `Authorization` header. Set: the password is the secret file `search_password` (above) |
| `BRAIN_SEARCH_CA_FILE` | unset | Absolute path of a PEM file with the CA of the OpenSearch certificate, trusted beside the system store. Needs an `https` URL. The certificate and its host name are always verified; no setting turns that off |
| `BRAIN_SEARCH_INDEX` | `brain-documents` | Alias of the document index (`[a-z][a-z0-9-]{0,62}`); each physical index is `<alias>-m2-<space key or kw>-g<UTC time><6 hex>`, never reused |
| `BRAIN_SEARCH_TIMEOUT_SECONDS` | `30` | Each request (more than 0, at most 300) |
| `BRAIN_SEARCH_INDEX_REPLICAS` | `1` | Replicas of an index the service creates (0 to 5; 0 on a single node) |

**Readiness (M12-19).** `/readyz` has a `search` check when the deployment sets `BRAIN_SEARCH_URL`, whatever its value. Without
the variable, readiness does not cover search. The check asks for the alias `BRAIN_SEARCH_INDEX` with a client of its own (each
request 3 s, or `BRAIN_SEARCH_TIMEOUT_SECONDS` if that is lower; 5 s in all) and reads `search_password` each time, so a corrected file needs no restart.
It fails for a node that cannot be reached, a certificate that is not trusted, a missing or refused password, and a missing permission. An alias that does not
exist yet is ready, if the node then lists the indexes `<alias>-m*` (`200`): a server that answers `404` to everything is not ready. It
does not check the index itself: use `rebuild_index check`. The log has the class of the error only.

`/readyz` needs no authentication, and each check logs in to OpenSearch. Requests that arrive while a check runs share it, so one process
has at most one login on its way, but there is no cache: with a wrong password, calls one after the other are each a refused login, and an
OpenSearch set to block after failed logins can then block this user or address, for the worker too. Keep `/readyz` for the orchestrator (do not
publish it at the entry proxy).

### The two OpenSearch roles (M08-18)

[opensearch-roles.json](opensearch-roles.json) has the smallest roles that work, for the default alias `brain-documents`. Never
give the platform `admin`. `brain_index` is for the worker, `rebuild_index` and the purge
(`python -m brain.operations.purge`, which deletes documents and unused indexes). `brain_search` is for the API and its `/readyz`: it cannot
change the index, because whoever can write the index decides the text shown under a verified item.

| Permission | `brain_index` | `brain_search` |
|---|---|---|
| cluster: `indices:data/read/mget` | - | yes |
| cluster: `indices:data/write/bulk` | yes | - |
| `indices:admin/aliases/get`, `indices:admin/mappings/get`, `indices:data/read/search` | yes | yes |
| `indices:data/read/mget*` | - | yes |
| `indices:admin/create`, `indices:admin/delete`, `indices:admin/aliases`, `indices:admin/refresh*` | yes | - |
| `indices:data/write/bulk*`, `indices:data/write/index`, `indices:data/write/update`, `indices:data/write/delete` | yes | - |

Index patterns of both: `<alias>` and `<alias>-m*`. A missing permission ends a job or a search with `IndexRejected` (a refused item of a
multi-get: `IndexUnavailable`); only OpenSearch's own log or answer names the permission. Writes that a full disk blocks end a job with
`IndexBlocked`, a kind of `IndexRejected` ("A disk that is nearly full" below).

To set them up, run this in a directory outside the repository that has a copy of `opensearch-roles.json`, the CA certificate, and in
`admin_password` the password (without `"` or `\`) of a user that may change the node's security settings. The names and the address are
examples. No password is in an argument:

```bash
set -euo pipefail; umask 077
node=https://opensearch.example.test:9200; ca=ca.pem; admin=admin; alias=brain-documents   # alias: BRAIN_SEARCH_INDEX
mkdir -p worker api                                                  # the secrets directory of each process
for process in worker api; do openssl rand -base64 33 | tr -d '\n' > "$process/search_password"; done
security() { # security <path>: PUT standard input to the security API
  curl --fail-with-body -sS -K <(printf 'user = "%s:%s"\n' "$admin" "$(cat admin_password)") --cacert "$ca" \
    -X PUT -H 'Content-Type: application/json' --data-binary @- "$node/_plugins/_security/api/$1"; echo
}
setup() { # setup <role> <user> <password file>
  jq --arg role "$1" '.[$role]' opensearch-roles.json | sed "s/\"brain-documents/\"$alias/" | security "roles/$1"
  jq -n --rawfile password "$3" '{password: $password}' | security "internalusers/$2"
  jq -n --arg user "$2" '{users: [$user]}' | security "rolesmapping/$1"      # replaces the role's mapping
}
setup brain_index brain-worker worker/search_password
setup brain_search brain-api api/search_password
```

Then set `BRAIN_SEARCH_USERNAME` of the worker, and of the commands that use `brain_index`, to `brain-worker` and of the API to
`brain-api`, and give each process its own `search_password`. Check that each user has its one role: `GET /_plugins/_security/authinfo` as that user. A cluster that maps a role
to every user (`"users": ["*"]`) adds that role's permissions to these.

What the roles still allow:

- `brain_index` can put its own indexes behind **any** alias name of the cluster, one that another application uses included, and as
  the index that takes the alias's writes: OpenSearch checks the index of such a request, never the name of the alias. Whoever has this
  credential can so add documents to that application's searches and receive (and read) what it writes next through its alias, and can
  stop the index jobs and searches of another Brain deployment by joining its alias. No permission can be removed to prevent it.
  **Give the platform an OpenSearch cluster of its own**, one per deployment. On a shared cluster, every other application would
  have to use no alias at all, and to trust this worker.
- The same holds for a name that OpenSearch itself would use later, such as `security-auditlog-<date>` or `.kibana`: `brain_index` can
  take a name that does not exist yet as an alias of its own index. So send the audit log somewhere other than this cluster.
- `brain_index` cannot read, change or delete another index by its own name, nor change its aliases.
- A pattern covers every name that begins with `<alias>-m`. Two deployments on one cluster, where that is accepted in spite of the
  first point (a test system), need aliases of which neither begins with the other's `<alias>-m`.
- A role on `<alias>` covers whatever the alias points to. So only the platform may move that alias: an administrator who points it at
  another index gives both users that index.
- `brain_search` can read all content of the platform's index, whoever may see it. The platform decides permission, never
  OpenSearch, so this credential belongs in the API's process only.
- Either user can open scroll contexts (`_search?scroll=`), which `indices:data/read/search` includes, but not close them. Enough of
  them reach the node's limit (`search.max_open_scroll_context`, 500 by default), and then no user of the node can open a scroll until they
  expire. A lower `search.max_keep_alive` makes them expire sooner. The platform itself uses no scroll.

As any internal user, each can also change its own password through the security API.

`tests/search/test_opensearch_roles.py` loads this file and shows that the roles are enough, that every permission is needed, and what
they are refused, on the pinned version (3.10.1) only. Permission names can change with a version: run it again when the pin
changes, and before you use the roles on another version.

### A disk that is nearly full (M12-87)

As the disk that holds OpenSearch's data fills, OpenSearch blocks work. The two marks are its own settings
(`cluster.routing.allocation.disk.watermark.*`), here with their defaults:

| Disk used | What OpenSearch refuses | What goes on |
|---|---|---|
| over 90 % (high watermark) | a new index: the first `index` job of an installation, `rebuild_index rebuild` | everything on the indexes that are there |
| over 95 % (flood stage) | also writing, changing and removing documents, and changing an alias | searches, other reading, and deleting a whole unused index by its name |

A job or command that meets such a block ends with `IndexBlocked` (`the search index takes no writes now, usually because its disk is
nearly full`); the job's log line has `error_class=IndexBlocked`, and its row `last_error = 'IndexBlocked'`. "Usually": an administrator can
set the same blocks by hand. Searches go on. A purge that has to remove documents ends in the same error and is run again when there is
space; a document that is left in the index meanwhile is not shown, since the catalog decides that.

**Free space, and nothing else.** The one exception: an index that the platform no longer uses may be deleted by hand, when it is what
fills the disk. A purge or a rebuild cannot delete it over the flood stage; how to find it and delete it is in "An unused index on a full
disk" below.

OpenSearch takes both blocks off by itself once there is space again (by default it looks at the disk every 30 seconds): the disk has
to be under the high watermark (90 % by default), and not only under the one that set the block (95 % for the flood stage). A job that failed
is tried again after up to 30, 60, 120 and 240 seconds. After the fifth attempt it is `dead`, and the next successful sync of its source
leads to a new index job that writes what is left, also when the sync brought nothing new. So nothing has to be queued by hand. Whoever
does not want to wait runs `python -m brain.worker.reindex --source NAME` ("Reindexing one source" below).

### Rebuilding the document index (M08-9)

```bash
python -m brain.worker.rebuild_index check
python -m brain.worker.rebuild_index rebuild [--lock-wait-seconds N] [--grace-seconds N]
```

Both read the worker's settings (`BRAIN_*`, the database password, the OpenSearch endpoint) and serve no port. `rebuild`
builds a new index from the catalog, the extraction records and the content store, switches the alias to it in one request
when it holds as many documents as the ledger describes, runs every source's index job once (the catch-up) and deletes the
replaced index after the grace period. No source needs a resync.

Run it:

- after an `index` job fails with `IndexStale`, or a search does (another mapping, embeddings space or terms version, or an
  index named by an older version without a generation);
- after a `search_index_created` warning (an index job made an empty index because there was none: it fills only as each
  source's next job runs);
- after changing the embeddings model;
- after upgrading to mapping version 2 (M08-21): until then a search gets `IndexStale` and `index` jobs fail with it, so an
  index of version 1 is never served;
- when `check` reports `no_index`, `stale` or `count`;
- **always after the database was restored from a backup, or the index from a snapshot** ("After a restore" below).

`check` changes nothing and reads no content. It prints `ok <index> <documents> documents`, or `not ok` with the first
problem: `no_index` (nothing behind the alias; run `rebuild`), `stale` (run `rebuild`), `pending <n>` (the next index job of
each source clears it; it follows the source's next sync that succeeds) or `count` (the index and the ledger differ; a job writing at that moment can cause it, so run
`check` again, then `rebuild`). It does not report documents of a disabled source (no search returns them; `rebuild` removes
them).

Cost: every chunk is embedded again, and index jobs do nothing while the rebuild holds the index (they succeed and log
`index_deferred`; the catch-up does their work). A rebuild that fails before the alias switch leaves the alias and its index
as they were. If the switch happened and the command then failed (its answer was lost, or a later step did), the alias names
the new index, the command exits 1 and the old index stays; run `check`. A stopped or failed rebuild can leave an unused index
that the next `rebuild` deletes. **After a rebuild that was stopped** (the process ended, or a request of it that ended with `stopped`, `not_allowed` or `unavailable`)
search goes on with one index. Before the switch that is the old one, and `check` says `pending` for the items that the rebuild had come to:
a change of theirs is not found until the next index job of their source, which writes their documents again. After the switch it is the new one, and
`check` says `pending` only when something changed during the rebuild, which the next index job of that source brings in. So run
`check`, and unless it says `ok`, start the rebuild again or reindex each source. When the switch was just being made, it can still arrive
after that `check`: "The switch can also arrive" below holds for it, and another rebuild puts everything right. `--lock-wait-seconds` (1 to 86400, default 600) bounds the wait for
running index jobs; `--grace-seconds` (0 to 3600, default four times `BRAIN_SEARCH_TIMEOUT_SECONDS`) keeps the replaced
index for the searches in flight.

Exit codes: `0` success (`check`: ok); `1` a failure (the error's class name on stderr), including a failed catch-up after
the switch; `2` usage or settings; `3` another rebuild or check runs, or index jobs kept the index too long; `4` `check`
found the index not ok.

**A rebuild or purge that loses its database session (M12-76)** fails, with `AdminShutdown` or another error of the database, or with
`IndexRejected` when another rebuild has moved the alias meanwhile; so can one that kept its session, when such a late switch arrives
while it cleans up. It deletes no live index, and the alias stays on one. Run it again.

The switch can also arrive after the rebuild that sent it has failed: when its session ended right before it, or when the rebuild got an
answer neither to the switch nor to the deletion of its new index (`IndexUnavailable`). Until each source's next index job the new index
then lacks what changed since the rebuild began, and text that was withdrawn meanwhile can be found in it. So after a rebuild that ended
with an error of the database or with `IndexUnavailable`, run `rebuild` again.

**An unused index on a full disk.** A purge or a rebuild deletes an unused index in a request that names the live one too. While
OpenSearch blocks changes to the live index because its disk is nearly full (`cluster_block_exception`; from 95 % by default), it refuses
that request: the command ends with `IndexBlocked` and deletes nothing. If you can free space in another way, do that and run the command
again. If not, delete the unused index by hand, when no `rebuild` or purge runs (suspend their schedule), no request `rebuild_index` or
`purge` is queued or running (a suspended schedule holds back neither), and none ended in
the last minutes with `IndexUnavailable` or an error of the database, or was killed: its switch can still arrive.
As the user with the role `brain_index`, with the names of the example above:

```bash
worker() { curl --fail-with-body -sS -K <(printf 'user = "%s:%s"\n' brain-worker "$(cat worker/search_password)") --cacert "$ca" "$@"; }
worker "$node/$alias-m*/_alias?pretty"      # every index with its aliases, in one answer
worker -X DELETE "$node/<full name>"        # never a pattern
```

**The worker must have no rebuild to carry out either** (M13-21). Confirm no `rebuild_index` until the index is deleted. Then ask, as the
owner of the tables, until this gives no row:

```sql
SELECT number, state, finished_at, lease_until FROM operator_requests WHERE steps @> '[{"action": "rebuild_index"}]' AND (
  state = 'queued' AND coalesce(decided_at, asked_at) > now() - interval '24 hours'
  OR coalesce(finished_at, lease_until) > now() - interval '10 minutes');
```

One that has just ended or was lost is on the list for ten minutes more: the switch that it sent can still arrive. One that was queued for
24 hours is not on it, since nobody carries it out any more.

Only an index that stands there with `"aliases" : { }` is unused; one with the alias is live. When none has the alias, stop, and run
`rebuild` once there is space. Ask once more directly before you delete. OpenSearch lifts the block by itself once there is space; then
run the purge or the rebuild again, and `check`.

**Writes that come too late (M12-75).** Every write of whole documents carries a version from the sequence `search_index_writes_seq`
in PostgreSQL, taken by the holder of the source's index lock. OpenSearch refuses a lower one, so the late request of a job that has
lost its database session changes nothing the next job wrote. Such a job fails with `IndexOvertaken` (`a document was written by
another call since; ...`) and is repeated; nothing is to be done, unless it comes back at every attempt, which means a sequence behind
the index ("After a restore" below). Each index job ends with a count of the source's documents and deletes those that no entry
describes, when the number is not what the entries say.

**Upgrading to M12-75.** Stop the worker of the old version before the new one starts: an old one writes without a version. Run no
`rebuild_index`, `reindex` or purge of the old version either. Then `check` says `pending <n>`, with every item of the enabled sources,
until each source has had its next index job, which follows its next sync. That job compares the source's documents with the entries
once and logs `index_compared` with `source_id`, `compared` (items) and `rewritten` (those that were wrong). Only the text of the wrong
ones is embedded again. Search works all the time; what an earlier late write has left wrong, withdrawn text included, can be found
until that job. So run `check` again after the next syncs, and `python -m brain.worker.reindex --source NAME` for a source that stays
pending, for example because its syncs fail. A source whose syncs succeed needs neither a `reindex` nor a `rebuild`, which embed
everything again. A disabled source is compared after it is enabled again. If you go back to the
older release and then forward again, run `rebuild_index rebuild`: the older worker writes without a version and leaves the mark of an
entry that was compared, so what it left wrong is not compared again.

**After a restore of the database** the index is always built again ("After a restore", step 6). The sequence and the entries of the
older database are behind the index. A write over a newer document fails with `IndexOvertaken`; but where the entry
equals the older catalog nothing is written, no error comes, and the newer document stays, with text that the restored catalog does not
have. `check` can say `ok` then. Do not restore the index from a snapshot of its own: withdrawn text would be back in it while the
entries say that all is right. Build it again with `rebuild`; a new index has no versions to be behind of. The code index needs no
command: what Zoekt serves counts only for the snapshot that the database names, and the next `code_index` job of each source, which
follows its sync, replaces what differs.

### Reindexing one source (M12-4)

```bash
python -m brain.worker.reindex --source NAME [--json]
```

It queues a `reindex` job for the worker and prints `source`, `source_id` and `job_id`; it does not wait. It reads the
worker's settings and opens the database only. The job writes every document of the source again from the catalog and
content store (permission fields and vectors included), deletes the documents that no ledger entry describes, and archives
every code repository of the source again for Zoekt, but for one that waits to be removed ("Code search"). No source system is
called and no resync is needed.

Use it when one source's search results are wrong or incomplete: documents written without vectors because the embeddings
service failed, an index or ledger that was changed or partly lost, or a code search that misses a repository although the
`code_index` jobs succeed. Use `rebuild_index rebuild` instead for all sources, and after a change of the embeddings model or
the mapping: `reindex` fails there with `IndexStale` and writes nothing.

Cost: every chunk of the source is embedded again and every file of its repositories is read. Documents stay searchable
meanwhile. The job holds the source's index lock, so the source's own `index` jobs may wait, fail with `IndexBusy` and be
retried; with attempts used up, the next run's job does the work. When a stopped or failed job is retried, its documents go
on where they were; its code is not resumed, and every repository is archived again. A second request queues a second job.
While a rebuild runs, a queued job leaves the documents to the rebuild (it logs `index_deferred`) and still archives the
code. A reindex does not clear `brain_ingestion_waiting_age_seconds` left by a dead index job; the index job of the source's
next successful run does.

Exit codes: `0` queued; `1` another error (the class name on stderr); `2` usage or settings; `3` refused: `refused: unknown
source`, `refused: the source is disabled` (a removed one too) or `refused: the index is being rebuilt`.

A keyword query has at most 255 terms (words plus what the analyzer makes of them: 127 words, 254 ideographs), because the node
refuses more than 1 024 clauses. A longer text is searched by its longest start within that; the vector request still embeds all of
it, and the caller is not told (M08-6).

## Code search (M08-5)

The `code_index` job gives each repository's current files (the catalog's live, fetched revisions, read from the Git mirror by
blob id) to the Zoekt indexer as a tar archive in the spool, and `brain.search.code_search.search_code` searches them;
`brain.search.combined_search.search` merges its results with the document search (M08-6). Zoekt has
no authentication and returns every file to any caller: keep it on the internal network, and give the spool and index to the
worker and the indexer only.

The job also asks Zoekt how many files each repository's shards hold, and archives a repository again when a shard is missing or
left over (M08-14). Until the source's next `code_index` job, such a repository can miss files in search. No request to Zoekt
names more than 500 repositories, except the job's one request for repositories it does not know.

**A request to remove a repository is never replaced (M08-31).** While a `.delete` of it waits in the spool, no `code_index` job and
no `reindex` archives the repository: the archive could be one that the indexer cannot use, and the older shard, with the text of a
purged file, would stay. The first job after the indexer has taken the request archives it.

**A repository that the indexer took and Zoekt does not serve (M08-31).** Each `code_index` job looks whether Zoekt serves the newest
archive of each repository. When the archive is gone from the spool and Zoekt does not serve it, the job counts one for the
repository, and the worker logs the warning `code index: an archive was taken and is not served` with `source_id`, `repo_key` (`r` and
the number of the repository) and `unserved`, how many jobs in a row have seen it. The number and the line go on until the
repository is served or its files change; then the count is 0. An older shard stays meanwhile: its hits are right, and files that changed or came are found
through the document index alone. One line with `unserved` 1 can be a job that looked in the seconds before Zoekt had read its directory.
From 2 on, **the same files are archived again once a day only**, not at every run; changed files at once. What to do:

1. Find `index_failed` with the repository's name (`brain-<source id>-<repo_key>`) in the indexer's log (the table below), and look at
   the free space of the volume of the index.
2. When the cause is gone, run `python -m brain.worker.reindex --source NAME`: it does not wait for the day.
3. The next `code_index` job after the indexer has taken the archive sets the count to 0, and the line `not_served` of the gap report
   goes.

The gap report ("Finding gaps", `code_not_indexed`) shows how many files that concerns, and the files that an archive leaves out.
An indexer that is down logs nothing in the worker: the gap report shows its repositories as `waiting`. A search answer has no mark.

A caller's search covers only repositories of which they may read **every** indexed file. One file that is hidden from them, deleted
since the last index run or of unknown permission evidence keeps its whole repository out of their results. A shard whose branch is
not its snapshot (made before the indexer set it) is not searched until the next `code_index` job of its source has replaced it. A
search that Zoekt could not finish in 10 s is an error of `search_code`, never a partial answer; the combined search then gives the
documents alone and says that something may be missing (M08-23, "Search over HTTP").

**The indexer's memory, disk and time (M08-30).** It builds one shard at a time, of 50 MB of text at most. For ordinary text the
tool needs up to about 740 MiB, also for an archive of 1 GB; the container's limit is 1024 MiB. Text with very many different
trigrams (large amounts in Chinese characters, for instance) can need more: that archive is not taken, and an operator can raise the
memory limit of the indexer (`mem_limit` of `zoekt-indexer` in Compose, the limit of the container `indexer` of the deployment
`zoekt` on Kubernetes) and reindex the source. The index takes about three times the text of the files, and
once more for the repository at work. The tool has 1800 s for one archive. Waiting archives are done one after another, so a large
one holds up those behind it. **A `.delete` waits for one archive at most (M08-31):** the indexer does every one that waits at the
beginning of a pass and again before each archive, so it waits for the archive that is at work, up to 1800 s and the minute that a
tool over its time has to end. While the tool works, the indexer shows that it is alive (`/tmp/indexer-alive`) every second. A tool
that has not ended at its 1800 s gets SIGTERM, and SIGKILL a minute later.

**A tool that cannot be killed** (it waits for a volume that hangs) is waited for, and from a minute after the 1800 s the signs
stop: the indexer is then unhealthy, and no request behind that one is done. On Kubernetes the liveness probe ends the container.
Compose restarts nothing by itself: `docker compose ps` shows `zoekt-indexer` as `unhealthy`. Look at the volumes of the index and
the spool; once they answer, run `docker compose restart zoekt-indexer` if the indexer has not gone on by itself. In both cases
`docker compose logs zoekt-indexer` (the log of the container `indexer`) then tells what became of the archive: `status=killed`
means it was dropped because the indexer was killed at it without a stop. A restart and the probe send SIGTERM first, at which the
indexer removes its mark, and the archive is then begun again. When the volume of the index itself hangs, the indexer cannot remove
the mark, which lies on it: it is killed with the mark in place, the next start drops the archive as `killed`, and the source's next
`code_index` job gives it again.

| `index_failed <request> status=` | What happened |
|---|---|
| `137` | The tool was killed, mostly for memory; also a tool that did not end within a minute after its 1800 s |
| `143` | The tool passed its 1800 s (with the image's `timeout`) |
| `killed` | The indexer itself was killed while it worked on this archive; on Kubernetes look for restarts with `OOMKilled` |
| `mark` | The indexer could not write `<index>/.at-work`, so the tool was not started |
| another number | The tool's own exit code |
| `staging`, `publish` | The script could not make the staging directory, or put the new shards in place (no shard at all included) |
| `remove` | The script could not delete the shards for a `.delete` |

The request is gone in each case; the source's next `code_index` job or purge writes it again if it is still needed, an archive of the
same files after two such jobs only once a day (M08-31, above).

Without `BRAIN_ZOEKT_URL` the combined search still covers every item, because every file is also in the document index, and it
does not mark its answer as incomplete. What is lost is a way to match: literal matching inside code, matching lines and their line
anchors.

| Variable | Default | Meaning |
|---|---|---|
| `BRAIN_ZOEKT_URL` | unset | Base URL of the Zoekt web server (`http` or `https`, no credentials, query or fragment). Unset: no code is indexed and a code search is empty. Compose sets `http://zoekt:6070` on `brain` and `worker` |
| `BRAIN_ZOEKT_SPOOL_DIR` | unset | Absolute path of the indexer's spool, on the worker only. Unset: no code is indexed. Compose sets `/data/spool` on `worker` |

Left out of the index: a file over 1 MiB or `BRAIN_MAX_ITEM_BYTES`, a path that is not UTF-8, a file whose blob the mirror lacks, and
what would take an archive over 1 GiB. Zoekt itself indexes only the path of a file with a NUL byte, of fewer than 3 bytes or of more
than 20 000 distinct trigrams. The tests need `BRAIN_TEST_ZOEKT_URL` and `BRAIN_TEST_ZOEKT_SPOOL_DIR` (see the stand-ins below).

## Tika extraction (M07-4)

| Variable | Default | Meaning |
|---|---|---|
| `BRAIN_TIKA_ENDPOINT` | unset | Base URL of the Apache Tika server (`http` or `https`, no credentials, query or fragment). Unset: there is no `tika` adapter. Compose sets `http://tika:9998` on the worker; Tika publishes no port (M07-17, `deploy/README.md`, "The extraction services") |

The adapter is the last candidate for PDF, Word, PowerPoint, OpenDocument text and presentations, RTF, EPUB and e-mail, and the
one for PNG and JPEG images. It reads `GET /version` (it must answer the pinned version) and sends `PUT /tika/xml`; the OCR
preset is `PUT /tika/preset/ocr/xml` ("OCR" below). A Tika that is down, busy or of another version sets the
revision aside (see "Extraction stalls" below): no extraction record is written, the job goes on, and it is retried while the outage is
young. The settings of `scripts/dev/tika/tika-config.json` and of the `tika` service are
part of the adapter's record key: after changing one, follow the rule at `TIKA_SETTINGS_DIGEST` in `src/brain/extraction/tika_policy.py`.

**OCR (M07-6).** Tika runs Tesseract 5 with the languages English, Swedish, Norwegian, Danish and Finnish. Its image is the
stage `tika` of the `Dockerfile` (Compose builds it; `deploy/README.md`, "The image of Tika", for a cluster). The upstream
image does not start with `tika-config.json`. Only two requests use OCR, through the preset `ocr`; every other request, a
picture in a Word file, a mail or a web page among them, is answered as before and starts no engine.

- **A PDF** is read the ordinary way first. If a page then has fewer than ten characters that are not white space, the whole
  file is sent to the preset too, and its answer is taken for those pages only; every other page keeps its text. So a PDF with
  text on every page is read once. The text of bookmarks is not counted as text of a page.
- **A PNG or JPEG image** goes to the preset alone and is one page, `page=1`. One smaller than 200 by 100 pixels is not given to
  the engine. One of more than 40 million pixels, or more than 20,000 along a side, is not either: the worker reads the size from
  the first bytes of the file and never decodes a picture.
- **Bounds.** At most 50 pages of a document are read by OCR. The preset has a task limit of 200 s and is asked only if the
  ordinary request took under 60 s, so that the job's 300 s hold. No setting.
- **A failed OCR costs no text** that the ordinary request gave. A service that does not answer or is busy sets the revision
  aside as before, and it is tried again.
- **What OCR reads can be wrong.** A letter or a digit of a scan can be misread, so **check a number against the original**
  before you rely on it. A text that a person put beside a scan and that is shorter than ten characters is replaced by what OCR
  read of the whole page.
- **Time and memory,** measured in the container as Compose runs it (2 CPUs, 1536 MiB), on 4 shared cores under a load of 1.7 to
  6: 50 densely written pages take about 170 s, about 3.4 s a page, with a peak of 933 MiB; one image or page close to 40
  million pixels takes about 30 s with a peak of 800 MiB (image) or 1050 MiB (PDF page). Twenty single scans one after another
  took 65 s. A picture inside a page of a PDF that is far larger than the page is drawn can still run the parsing heap of
  512 MiB out: that document's scanned pages are then `ocr_unreadable`.

**Pages without text (M07-15, M07-6, M07-19).** A page of a PDF, or an image, from which no text was read is a part failure: `no_text`
("the page gave no text") if it was read and there was none, as on a blank page or a drawing, and `ocr_unreadable` if it was not
read (after the 50th page that needed OCR, or the preset did not answer in time or failed on the document). `read` lists them
under `missing`, pages in a row of one reason as one entry (`page=2-5`), and the record counts the pages of both reasons
(`extractions.pages_without_text`; NULL: not counted). A PDF without any text is `extracted` and is found by its title and path.

**Slides.** A slide of a `.pptx` or `.ppt` from which no text was read is `no_text` too, at `slide=n`, one entry for each slide,
and is counted in the same column and gap. A slide with a scan and a blank slide look the same, so a blank one is named as well.
The speaker notes are not the slide: a slide with a picture and notes is `no_text`, and its notes are read at `slide=n/notes`.
Slides are not looked at from the place where reading stopped (`too_large`). An `.odp` has no marked slides and no such entry.
In a `.ppt`, the text of the slide master and the slide's header and footer stand at every slide that shows them and are
found by `search`, but they are not the slide's own (M07-20): a slide with nothing else is listed under `missing` beside them.
Comments on a slide count as its text, and so does the footer of a `.pptx` that Tika reads: such a slide is not listed.
Text that stands after the last slide, as a chart's does, is `unsupported` at the slide before it, and a slide without text of
its own is `no_text` beside that.
**Known limit:** a picture beside text, a title over a scan for one, is not noticed.

**Charts on a slide of a `.pptx`.** The categories, series and values that the file holds for a chart are a table at the slide,
where the chart stands, and its title is text; they are found by `search`. Nothing is drawn. A chart whose data cannot be read
is `unsupported` at the slide; one of which only a part was read, past 100 000 cells or 16 levels of categories, gives that part
and `too_large`. A broken chart can leave nothing at all, and then a slide with nothing else is `no_text`. Charts and pictures
in Word files and workbooks are as before.

**Upgrading to the version with slides (M07-19).** The versions of both the Tika and the Office adapter went up by one, so
every current revision that either reads, PDFs with their OCR among them, is extracted and indexed once more with its source's
next run, as described below. Run the Office service and the worker from the same image: a deck
that an old service answers is recorded under the new version without its slides, and is not read again.

**Upgrading to the version that reads the slide master apart (M07-20).** The Tika adapter's version went up by one, so each
current revision that Tika reads (every type) is extracted and indexed once more with its source's next run, as described below.

**Upgrading to this version.** The Tika adapter's version went to `3`, so each current revision that Tika reads (**every type,
not only PDF**) is extracted once more with its source's next run, one at a time in the background, and then indexed again as
after the last upgrade; a text that is the same keeps its anchors. A scanned document takes its OCR time then (above), and images that were unsupported before are read
for the first time. Nothing is asked of the source, and until the new record is there the old one is served. A large
installation can expect a busy job queue. Build the new image of Tika with the platform's, and raise the memory limit of Tika to
1536 MiB where you keep your own manifests.
The tests against the server need `BRAIN_TEST_TIKA_URL` (see the stand-ins below).

## The service for Office files (M07-16)

| Variable | Default | Meaning |
|---|---|---|
| `BRAIN_OFFICE_EXTRACTOR_ENDPOINT` | unset | Base URL of the service for Office files (`http` or `https`, no credentials, query or fragment). Set: the worker posts `.docx`, `.pptx` and `.xlsx` there. Unset: there is no adapter for them in the worker (they go to Tika where it takes them, or are not read), and the worker warns once at start. Compose and the manifests set `http://office-extractor:8000` |

`python -m brain.extraction.office_service` is the service. It listens at `BRAIN_HTTP_HOST` (default `127.0.0.1`) and
`BRAIN_HTTP_PORT` (default `8000`), reads no other setting and no secret, and answers `POST /extract` (the file as the body, its media
type as `Content-Type`) and `GET /healthz`. Compose (`office-extractor`) and
`deploy/base/office-extractor.yaml` start it in a network with no way out (M07-17, `deploy/README.md`, "The extraction services").

**It must be the first process of its container** (so no `init: true`), or it does not start: after each file it kills every
other process it may signal, checks `/proc` that none of its user is left, and empties `/tmp` and `/dev/shm`. If something stays,
it exits with status 1, so it needs a restart policy. Anything else run in its container under its user (an exec health check)
is killed with the rest; probe it over HTTP.

The service reads one file at a time; a second one waits 10 s and then gets `503`. The worker's client does not queue, so run
**one extract job beside one service** (`BRAIN_WORKER_CONCURRENCY` of 1, as Compose and the manifests have it). A service that is away, busy or answers no
health check sets the revision aside (see "Extraction stalls" below). A child that ends without an answer or goes over its time is
the extraction failure of that file.

## Extraction stalls (M07-10)

A revision the `extract` job cannot extract now is set aside: a row in `extraction_stalls`, a warning `extraction_stalled`
(`revision_id`, `reason`, `attempts`) and no extraction record. The job goes on. Every later run tries it again, after the revisions
with no stall, oldest attempt first; the row is deleted once the problem has ended. An adapter that could not be used for three
revisions in a row is not asked again in that run. The job fails, to be retried, only while a service stall is young (fewer than 5
attempts) and it has attempts left; then it completes, so that indexing runs.

List the stalls of current revisions of live assets (read-only; the output is for operators, not for users). An operator's MCP client has
the same rows in pages, in the order of the revision ids, with the tool `list_stalls` ("Operator MCP server"):

```sql
SELECT s.id AS source_id, s.name AS source, t.revision_id, t.reason, t.extractor, t.attempts, t.first_at, t.last_at
FROM extraction_stalls t
JOIN assets a ON a.id = t.asset_id AND a.current_revision_id = t.revision_id
JOIN asset_revisions r ON r.id = t.revision_id
JOIN sources s ON s.id = a.source_id
WHERE a.deleted_at IS NULL AND r.crawl_status = 'fetched'
ORDER BY s.name, s.id, t.first_at, t.revision_id;
```

| `reason` | Meaning and what to do |
|---|---|
| `service_unavailable` | The service behind the adapter in `extractor` could not be used for this revision. Check that it is up and of the pinned version. A document that stalls while others pass is one the service fails on every time |
| `blob_missing` | The stored source blob is gone. The source's next reconcile fetches the item again, and the `extract` job behind it ends the stall: "Lost source content" below, also for what is left to you |
| `blob_damaged` | The stored source blob does not match its hash. As `blob_missing` |
| `result_not_reproduced` | The stored result was lost, and running the same adapter version did not give the recorded result. Possible causes: `BRAIN_MAX_ITEM_BYTES` was lowered below the blob's size (restore it), or the adapter's output changed without a new version. Otherwise restore the result blob and its `content_objects` row (database and bucket from a backup, or the object alone and then `python -m brain.core.content_check`, "Checking the bucket"): the loss is read from that row, so an object put back in the bucket alone leaves the revision stalled. A result whose object is gone while its row stays is found by the check too, which deletes the row so that it is made again. A lost or damaged result is also found by the index job ("A lost extraction result" below), which has it made again by the same rules |

### A lost extraction result

An `index` or `reindex` job that cannot read the stored result of an item (gone, or not matching its hash) logs the warning
`extraction_result_lost` (`revision_id`, `extraction_id`), writes the item with its title only and leaves its entry pending, so
`python -m brain.worker.rebuild_index check` counts it. It reads only the items that it has to write: a result that is lost after
its item was indexed is met at the next change that makes the index job write the item, not at any change, or by `reindex`. It also marks the revision, and the `extract` job after the source's next
sync or reconcile reads the result once and makes it again unless it is whole; the index job behind it writes the text. There is
nothing to do by hand. A rebuild meets such a result without marking it; the source's next index job marks. A result that cannot
be made again gives a stall above (`blob_missing` when the source blob is gone too, `result_not_reproduced`). Each index job logs
the warning again until the item is whole. A result that is there and does not decode is not lost: the item is indexed by its
title and is done.

### Lost source content

The next reconcile of a source fetches an item again whose stored source blob is lost (M12-93), and stores it under the same
revision. An item counts as lost when its current revision has the stall `blob_missing` or `blob_damaged` and the content was not
stored again since, or when its blob has no row in `content_objects`. The reconcile does not ask the bucket, so somebody has to have
met the loss before:

| The blob | The item still has to be extracted | The item was extracted before |
|---|---|---|
| gone | healed by the next reconcile | healed by the first reconcile after the bucket check has deleted the row ("Checking the bucket"), which leaves the row of a blob that was last put less than 24 hours ago |
| damaged | healed by the next reconcile | not healed by itself: see `blob_damaged` in "Link parsing set aside" |

- The counts of the run (`sync_runs.counts`) have `content_lost`: how many items it fetched only for this. While the source does not
  give an item, it keeps its revision and its evidence is read as always, it is counted `unconfirmed` too, and every reconcile asks again.
  Two answers of the source take the item away, though its old text was still served, as in every other fetch: with other bytes under
  the same revision the item is hidden and its coverage says `failed` until its revision changes; and when the source says that the
  item is gone, it is deleted.
- **Many lost items that the source does not give, and a limit on its requests:** each reconcile asks for all of them again, as for
  `denied` items, and may then never succeed (`error_class` `RateLimited`). What it has read is written all the same.
- **While the store takes no writes** (a full disk, say) nothing heals, but permissions and deletions still go through: "A content store
  that refuses writes" below. When the store takes writes again, the next reconcile heals the items; one that was tried may take one
  more, with an `extract` job between.
- **A result and its source blob both gone:** when the index job meets the lost result, the extraction leaves the stall `blob_missing`,
  and the next reconcile heals the item without the bucket check.
- **A wrong bucket in the settings** gives stalls too, and the reconcile fetches those items into that bucket. A `reindex` meanwhile marks
  every item of the source, so the next reconcile then fetches all of them. The platform deletes nothing for it, and it ends when the setting is right.
- **What is left to you:** a backup is the only way for an item that its source no longer gives and for an older revision, which no source
  gives again (a read of it says `not_ready`). A source without a `reconcile_schedule` needs one, since nothing else starts a reconcile.
  To put a blob back, store the object from the backup under its key, `sha256/<first two characters>/<content_hash>`; if its row is
  gone, the bucket check gives it one.

### A content store that refuses writes

When the store refuses the new content of an item (a full disk, a wrong key, no answer), the item keeps its old revision and path, and
a new item is not made. An item that moved is in its new collection all the same, so retiring that one hides it at once (M12-96). Everything else of the run is written: the other items, withdrawn rights and deletions (M12-95).

- **Who sees such an item:** nobody new, since the old text still stands there. A right that the source has withdrawn goes at once,
  and whoever the source named before and names now keeps the item, with the time of each read (M12-100; `public` names everybody).
  If nobody is named by both and somebody has lost it, the item is hidden from everybody until its content is stored; the same when a
  sync has applied an earlier entry of the same item in the same batch.
- **What you see:** the run is `failed` with `error_class` `ContentStoreUnavailable` (`ContentIntegrityError` when what was stored did not
  match), and its counts (`sync_runs.counts`) have `not_stored`: how many items wait for their content. The log has one warning for each
  attempt, `the content store refused a write: items were left without their new content`, with `source_id`, `count` and the error's
  class. An attempt whose batch an error of the database rolled back has neither the warning nor the count of that batch. A reconcile
  whose refused items were only checked again (lost, `stale`, `denied` or with `failed` coverage) succeeds, and they count
  `unconfirmed`. Neither the coverage nor the figures of "Ingestion lag" say anything of an item that waits.
- **An attempt fetches nothing more after three refusals in a row or ten in all.** One object that is refused for good keeps no other item
  from its content. Three of them, or ten in one attempt, can stop the new content of all items of the source, redactions too, while
  withdrawn rights and deletions go on: repair the store. Only a source of the type `web` can leave them out (`exclude`).
- **How long it takes.** A store that does not answer costs an attempt up to three times 45 seconds, and one that answers now and then
  up to ten times. What a sync has read of its batch by then is written after that, and `retire` waits for the open batch as well: up to
  135 seconds, seven and a half minutes at worst.
- **What to do:** make the store take writes again. The job is tried five times, for about eight minutes, and then the next `sync` or
  `reconcile` of the schedule brings what is missing; nothing has to be started by hand. The last attempt queues the `extract` job and
  what follows it, so the items that were stored are found also while one is still refused.
- **One object that is refused for good** holds up the syncs of its source: they do not go past the batch it is in, and the reconcile
  brings what comes behind it. A source without a `reconcile_schedule` has nothing that does, and withdrawals and deletions behind that
  batch then wait for the freshness window: give the source a `reconcile_schedule`, or, if its type is `web`, exclude the page (`exclude`).

## Parts of large extraction results (M07-13)

A stored extraction result over 1 MiB gets a second stored form: **parts**, from which the text at a page, slide, sheet range or
section, or a piece of the whole, is read without loading and decoding the result (table `extraction_parts`, migration `0028`;
`brain.extraction.parts_excerpt.parts_excerpt_for`). `GET /read` and the MCP server's `read` answer from
them ("Large items" below), as the role `brain_api`, which may read the columns of the table: run `database_roles apply` with the
upgrade. The result itself is unchanged and the other jobs read it as before.

- **The store holds large texts a second time:** the parts are about as large as the result they are made from, or smaller.
- **The `extract` job makes them**, after its extraction, for every result over 1 MiB and up to 24 MiB that a fetched revision of a
  live asset of the source uses, older revisions too, and that has no complete set. No adapter runs and nothing is extracted
  again. **The first runs of each source after the upgrade make the sets of everything it already holds.** A run begins no further
  result after 10 minutes, so it can hold up the source's new text (the jobs that follow it) by about that long each time until
  all sets are made.
- **A result over 24 MiB** gets no parts and stays unreadable by `GET /read`; each run logs
  `extraction_results_too_large_for_parts` (`source_id`, `results`).
- **`extraction_parts_not_made`** (`extraction_id`, `reason`): no set could be made of that record; the job goes on with the others.
  `result_missing`, `result_damaged` and `result_not_decodable` mean what the parts of `result_unreadable` in "Link parsing set
  aside" below say for a result that is gone, does not match its hash or does not decode. Every run tries again.
- **To have a set made again**, delete the rows of the record; the next `extract` job of the source writes them:
  `DELETE FROM extraction_parts WHERE extraction_id = '<extraction_id>';`
- **Purge.** The rows go with their record. The parts of a purged item whose sets were made less than a day earlier stay in the
  bucket until the first purge a day after they were made (no read gives their text: the rows are gone).
- **Memory.** Making the parts decodes the whole result, up to 33 times its stored size: up to about 800 MiB for one near 24 MiB
  (measured with 200,000 elements in 24 MiB: the process's peak went from 83 MiB to 264 MiB; costlier shapes exist). Two job
  handlers that each decode such a result need up to 1,584 MiB, more than the worker's 1536 MiB: a worker with such documents runs
  one handler (`BRAIN_WORKER_CONCURRENCY` 1, the default) or gets more memory.

## Link parsing set aside (M09-14)

A revision that the `link_relationships` job cannot parse now is set aside: a warning `link_parse_set_aside` (`source_id`,
`revision_id`, `reason`) once per revision and run, and nothing written for it. The job parses the others and completes. The
revision stays pending, so every later run tries it again, and the first run after the problem has ended records its links: there
is no repair step, table or counter. Until then a new revision shows no links of its own. A content store that cannot be reached
and a database error still fail the job.

| `reason` | Meaning and what to do |
|---|---|
| `blob_missing` | The stored source blob is gone, or has no `content_objects` row: this job reads the recorded size first and reads no blob without one, unlike `extract`. Such an item is often extracted already, and then nothing records the loss until the bucket check: run `python -m brain.core.content_check` ("Checking the bucket"), at once if you like, and the source's first reconcile after it heals the item. The check leaves the row of a blob that was last put less than 24 hours ago. For an item that its source no longer gives, a backup: "Lost source content" above |
| `blob_damaged` | The stored source blob does not match its hash. With a stall `blob_damaged` for the revision the next reconcile heals it. **Without one it is yours:** neither the bucket check nor a reconcile reads the bytes. Put the object back from a backup. Without a backup, delete the damaged object (its key: query below), run the bucket check, which deletes its row once the blob was last put more than 24 hours ago, and wait for the source's next reconcile, which fetches the item. A new revision of the item ends it too |
| `result_unreadable` | The revision's extraction result cannot be used. See "Extraction stalls" first. With no stall for the revision, check the object `sha256/<first two characters>/<result_hash>` (query below). **Gone, or not matching its hash**: restore nothing. If the item is not yet in the index with its text, the index job notices the loss and it is made again by itself ("A lost extraction result" above). If it is, no index job reads the result again: `reindex` the source once, which does, and the next sync or reconcile makes it again (for a gone one `python -m brain.core.content_check` does it too, without embedding everything again). **There and matching its hash**: it does not decode (written in a format this release does not read), and restoring it does not help. It stays set aside until a release that reads it is deployed, or the revision gets another extraction (a new adapter version, or new content at the source) |

```sql
SELECT e.result_hash FROM revision_extractions l JOIN extractions e ON e.id = l.extraction_id
WHERE l.revision_id = '<revision_id of the warning>';
-- The source blob: its key, and when it was last put (nothing without a row in content_objects).
SELECT 'sha256/' || left(r.content_hash, 2) || '/' || r.content_hash AS key, c.stored_at
FROM asset_revisions r LEFT JOIN content_objects c ON c.content_hash = r.content_hash
WHERE r.id = '<revision_id of the warning>';
```

## Inference set aside (M09-15)

A revision that the `infer_relationships` job cannot infer now, because its extraction result cannot be read, is set aside: a
warning `inference_set_aside` (`source_id`, `revision_id`, `reason`) once per revision and run, and nothing written or removed for
it. Its candidates and their reviews stay as they were, of both methods, and can be out of date until the repair. The job infers
the others and completes. The revision stays pending: the first run after the problem has ended infers it, with no repair step. The
one `reason` is `result_unreadable`, with the meaning, the check and the remedy of that reason in "Link parsing set aside" above.
Without an embedder no result is read, so nothing is set aside. A content store, an embedder or a database that cannot be used
still fails the job.

## What a listener reads before the token

The read API, the readers' MCP server, `/metrics`, the console and the port of the operator MCP server read a request in small pieces, because the
process answers nobody else while a piece is parsed, and that is before any token is looked at (`brain.core.http_reads`,
`docs/work/M12-98.md`). For a client this means:

- **A head has at most 32 KiB and 100 lines** (16 KiB at the port of the operator MCP server), and so have trailers. More is `400`. The connection is closed
  with bytes unread, so some clients report a reset connection in place of the `400`: curl shows both, `httpx` a `ReadError`.
- **A body that is sent in chunks ends its connection:** the answer has `Connection: close`, and what comes behind the request is not
  answered. Only a small body that comes together with its head keeps the connection. Send a length if you can. A client that sends a large
  body in chunks, or one of very many lines, with a wrong token can see a reset connection in place of the `401`,
  and behind a proxy that passes a request on before it has all of it, a `502`.
- **At most 2 KiB are read at once,** and some 10 KiB of a body before the server asks for it; of a body in many small chunks 2 to 4 KiB.
- **The queue** of the connections that wait to be taken in (`backlog`) is 64 at every listener and 16 at the port of the operator MCP server
  (`docs/work/M12-109.md`). Of more callers that arrive at the same moment some wait a second or more, until their systems try again.
- **What that leaves.** A few clients that open connections and leave at once no longer stop a listener: in trials with 16 to 2,000 that
  wait when the queue is full, a caller and the health routes were answered. **Clients that open connections faster than the listener takes
  them in, without waiting for one, still keep others out:** with 256 of them calls waited many seconds and some were lost. No listener
  refuses connections over a rate itself: before anything is read it knows an address alone, which an honest caller or a probe
  can share with the flood (`docs/work/M12-112.md`). Each connection
  that is taken in costs processor time whatever the queue, so bound the rate of new connections and requests of each client in front, and
  the connections of all. A rate for each client does not stop many addresses, and a proxy protects only what passes through it: `/metrics`
  and the health routes are not published there, so for callers inside the cluster the queue and the network policy are the protection.
  The log is not bounded either: a client without a token causes a record for each request, hundreds to some thousands a second, at every
  listener. Let what keeps the logs rotate them (Kubernetes does; Docker's default `json-file` does not unless it is told). A process that
  has no file descriptor left writes thousands of records in a few seconds, until files are free again.

`tests/test_architecture.py` is red for a listener without these bounds (the rule `listeners`). Tests: `uv run pytest
tests/core/test_http_reads.py tests/core/test_http_reads_again.py -q` needs no service, and `tests/worker/test_listeners.py` a database. That file also counts the queue at each process.

## API limits and the run hold bound

The caller-facing API (`brain.api`) limits each client before the authenticator is called, and bounds how long a run may hold
its pooled connection (M12-10). Settings:

| Setting | Default | Meaning |
|---|---|---|
| `BRAIN_API_RATE_LIMIT_PER_SECOND` | 20 | Requests a second per client key (refill of the request bucket) |
| `BRAIN_API_RATE_LIMIT_BURST` | 40 | Size of the request bucket |
| `BRAIN_API_AUTH_FAILURE_PER_SECOND` | 0.2 | Failed authentications a second per client key (12 a minute) |
| `BRAIN_API_AUTH_FAILURE_BURST` | 10 | Size of the failure bucket |
| `BRAIN_API_RATE_LIMIT_CLIENTS` | 10000 | Client keys kept in memory (least recently used, only idle keys are evicted) |
| `BRAIN_API_TRUSTED_PROXIES` | empty | Networks (JSON list, at most 64) whose `X-Forwarded-For` is read |
| `BRAIN_API_RUN_TIMEOUT_SECONDS` | 10 | Hold bound of one run: borrow, snapshot, scope and read (503 past it) |
| `BRAIN_API_SEARCHES_MAX` | half of `BRAIN_DATABASE_POOL_MAX`, at least 1 | Searches that hold a pooled connection at once; 1 to `BRAIN_DATABASE_POOL_MAX` - 1. Each further search at once takes about 25 MiB at 100,000 files, and more with more files: whoever raises it raises the memory limit too |

- **Per process.** Limits are kept in each process, so N replicas allow N times the rate. An ingress may add its own limit, and
  an attack spread over many IPv6 /64 prefixes is the ingress's job.
- **Client key.** The peer address, an IPv6 address cut to its /64. Set `BRAIN_API_TRUSTED_PROXIES` only to the ingress's own
  addresses: then the rightmost `X-Forwarded-For` entry that is not a trusted proxy is the client. A joined header longer than
  2048 characters or with more than 32 entries, or with any entry that is not an address, falls back to the peer.
- **Full table.** When the table is full of busy keys (an attacker holding many /64 prefixes can do this), new clients share one
  overflow pair of buckets, and a few failed authentications there give a 429 to valid credentials too.
- **One trusted-proxy setting.** `BRAIN_API_TRUSTED_PROXIES` is the only one. `python -m brain.api` turns uvicorn's own
  proxy-header handling off (`proxy_headers=False`, no `forwarded_allow_ips`), so `FORWARDED_ALLOW_IPS` and uvicorn's
  `--proxy-headers` have no effect; a server started another way must do the same, or a header picks the rate-limit key.
- **Transition addresses.** IPv6 transition addresses (NAT64 `64:ff9b::/96`, 6to4 `2002::/16`, Teredo `2001::/32`) are cut
  to their /64 like any IPv6 address: all clients behind one NAT64 gateway or one Teredo server share a key, and a 6to4
  key is the /64 under the embedded IPv4 address, not that address.
- **`unknown` entries.** A proxy that writes `unknown` into `X-Forwarded-For` makes the header unparsable, so its clients
  share the proxy's own key (fails closed: they are limited together, never by a header).
- **No peer.** Clients on a Unix socket, or with no peer address, all share the `unknown` key, so one of them can exhaust it
  for all: serve over TCP behind a trusted proxy instead.
- **In flight.** A failure token is taken before the authenticator is called and given back once the outcome is `ok`, `error`,
  `timeout`, `undecided` or `unconfigured`, so a client has at most the failure burst of authentications in flight at once.
- **Answers.** An empty bucket is a fixed `429` with `Retry-After` (whole seconds, at most a day), before any connection is
  borrowed. The `authentication` log record (outcome and `client_bucket`) and the per-process `RequestMetrics`
  (`brain.api.request_metrics`) are for operators; no route of the caller-facing app serves the metrics.
- **Do not lift these limits.** They are part of what keeps the read API answering, not only a fairness measure: with them
  raised out of the way, a client sending trailers over the bounds with a good token holds the pool, so another reader waits
  about three seconds and gets a `503`. Keep the defaults, or lower them, and bound the rate of new connections at the ingress as well ("What a listener reads before the token").
- **Hold bound.** The client side is `asyncio.timeout`; inside the snapshot `SET LOCAL statement_timeout` bounds each statement on
  the server and ends with the transaction. The authenticator and the mapping provider have their own timeouts.
  A run can take **two seconds more** than the bound (M12-56, `brain.core.run_bound`): a time-out cancels once, and on a
  path to PostgreSQL that has frozen the `ROLLBACK` at the end then had no bound. So the run is cancelled again one and two
  seconds after the bound, which closes a connection that does not answer. The same holds for
  `BRAIN_OPERATOR_TIMEOUT_SECONDS` on the operator listener and the console. Not covered: the server's sessions, which end
  only when the path is back (issue #575), and the console's connection test and the kept task that stores a credential,
  which psycopg's own 10 seconds or the path's return end.
- **Search bound (M10-13).** A search waits for its engines while its run holds a connection. At most
  `BRAIN_API_SEARCHES_MAX` searches per process (N replicas: N times as many) hold one, so slow engines leave the rest of the
  pool to other reads. With a pool of 1 nothing can be kept free. A search over the bound, after authentication and the rate
  limit, waits for a slot, first come first served, without a connection, for at most a quarter of
  `BRAIN_API_RUN_TIMEOUT_SECONDS` (the hold bound starts once it has the slot). Then it is answered with the fixed
  `503 unavailable` of any failed run, and the log has the class name `SlotsBusy`. One client can hold every slot while the
  engines are slow, so other clients' searches get 503. `/related` keeps working while a connection is free: `/read` holds up to
  two more (below), so with the default pool of 10 three are left, but with a pool of 4 or fewer, or with `BRAIN_API_SEARCHES_MAX`
  within two of the pool, searches and reads together can hold every connection.
- **The time of `related` (M10-21).** An answer of `GET /related` (and of the tool `related`) leaves at the next whole quarter of
  a second (250 ms), counted from when the request had its turn, so that the time of an answer does not say that something is
  hidden. The requests of one service identity take turns, in the order in which they came, whomever it acts for. This holds for
  every answer after authentication and the rate limit: 200, 404, 403 and 503.
  - **One identity gets at most one `related` answer in a quarter of a second, four in a second.** Everybody behind one identity
    shares them (the people who use one MCP gateway, for example): the burst of one makes the others wait, and a request whose
    turn has not come after `BRAIN_API_RUN_TIMEOUT_SECONDS` is the fixed 503. Such a gateway can be given more than one identity.
  - A waiting request holds no database connection. The turns are kept in each process: with N replicas of the API, one identity
    has up to N walks at once on the one database.
  - **Open, not closed: a caller who loads the service.** Two identities that work together, or one that sends searches beside
    its walks, make walks slower until some end near a step, and a walk with hidden relationships then ends at a later step more
    often than one without. A caller who may see the item and repeats this can learn that something hidden is linked to it, and
    roughly whether it is much; never what, how many exactly or by whom. A machine that others load does the same for a caller
    who only waits. **A machine with room to spare makes it harder.** The figures are in `docs/status.md` (M10-21).
  - An item with very many hidden relationships is answered a step later than one without, when its walk takes longer than a
    step (`docs/status.md` says from how many).
  - **Open, not closed: long access lists.** The database reads the list of each hidden item, so a walk grows with the length
    of the lists. Measured on a CI runner, called directly, for callers with 1, 256 and 500 mapped principals: 500 hidden
    items took about 8 ms longer than none with one shared list or 5 principals on each, about 14 ms with 100 on each and
    about 68 ms with 1,000 on each, and none of those walks passed the first step. Over HTTP and MCP only one shared list and
    a caller with one mapped principal were measured. Longer lists and more hidden items take longer: they make the loaded
    case above easier, and lower the number of hidden items at which an answer leaves a step later.

## Search over HTTP (M10-3)

`GET /search?query=<text>&limit=<n>` answers as the caller: the documents and code files that match and that the caller may see,
best first, each with its citation and the first matching passage or lines. `query` is required (1 to 512 characters, no control
characters, searched as sent); `limit` is 1 to 50, default 10. Any other parameter is a `400`. The sources to search are those of
`X-Brain-Sources`; there is no filter parameter. A failure of the document index is a `503`, never a partial answer.

**Without the code index (M08-23).** When Zoekt cannot be reached, answers 5xx, takes too long or cuts its answer short, the
documents that were found come as a `200` with the warning `scope_incomplete`; without any it is the `503`, so that a failure never
looks like "nothing found". So a count of `503` does not show a stopped Zoekt. Look for `search without the code index`
(logger `brain.search.combined_search`, `error` is `CodeIndexUnavailable`): one line for each such `200`, and `run read unavailable`
with the same class name for each such `503`. A search that asks Zoekt nothing, because the caller may read no indexed repository
in full, leaves neither. An answer of Zoekt that is wrong (`CodeIndexRejected`) stays a `503`. The requests to Zoekt must be over at
three quarters of `BRAIN_API_RUN_TIMEOUT_SECONDS`, counted from the start of the run: over a very large scope, where choosing the
repositories takes that long, the line comes although Zoekt runs.

**The query string can hold what the caller is working on.** The service logs the path without it; a proxy in front of the
service may log the whole address, and should not.

The process opens its own clients at start-up from the settings of the search index (`BRAIN_SEARCH_*`, the `search_password`
secret), `BRAIN_ZOEKT_URL` and, when `BRAIN_EMBEDDINGS_ENDPOINT` is set, `BRAIN_EMBEDDINGS_*`. If one cannot be built (a missing
password file, a bad CA file), the log has `search engines unavailable` with the class name, `/search` is `503` until a restart
and everything else works. The query embedder tries once, within at most a quarter of `BRAIN_API_RUN_TIMEOUT_SECONDS` and never
longer than `BRAIN_EMBEDDINGS_TIMEOUT_SECONDS`; without an answer the search goes on with keywords.

## Read over HTTP (M10-4)

`GET /read/{asset_id}` answers as the caller: the text of one item, with its citation. `asset_id`, `revision` and `range` are the
`asset`, `citation.revision` and `citation.anchor` of a result of `/search` or `/related`, so what was cited can be read back.

| Parameter | Meaning |
|---|---|
| `revision` | The revision to read, as the citation names it. Default: the current one |
| `range` | A place: `lines=10-20`, `page=2-3`, `slide=4`, `slide=4/notes`, `section=2.1`, `sheet=Data!A1:C9`. Default: the whole item |
| `start` | Offset in characters at which to go on, default 0. Above 0 it needs `revision` |
| `limit` | At most this many characters, 1 to 100000, default 20000 |
| `form` | Only `extracted`: the text of the stored extraction, never the source (M10-20, below). Default: as below |

Any other or repeated parameter, or a value that is not exactly of its form, is a `400`. **`range` must be percent-encoded** (as
`revision` must): a sheet name can hold `&`, `#`, `+` and `%`, and `%` in an anchor is itself written `%25` in the address.

```sh
curl -G -H "Authorization: Bearer <token>" --data-urlencode "revision=<revision>" --data-urlencode "range=<anchor>" \
  http://127.0.0.1:8000/read/<asset>
```

An item that does not exist, that the caller may not see, or that cannot be cited is one `404`. For any other, `status` is:

| `status` | Meaning |
|---|---|
| `ok` | `results[0].content` is the text; `citation.anchor` is the place it covers, `null` for the whole item |
| `revision_unavailable` | The revision named cannot be read. `results` is empty; it never falls back to another revision and never says why. Without `revision` the current text is given, if the caller may see it |
| `not_ready` | The text is not extracted yet, or its stored copy is lost |
| `unreadable` | No text could be extracted from this file |
| `too_large` | More than this route loads: the stored extraction is over 2 MiB and has no parts, it lies in more than 64 parts and a place was asked for, or the source text, where that is what is read, is over 1 MiB |
| `no_such_range` | Nothing stands at `range`, or `start` is past the end |

- **Who can open an older citation** (M10-17): whoever may see the item now and was named by the last permissions read while the
  cited revision was the current one, and nobody for a revision that was replaced before a read was recorded for it.
- **Where the link of an older revision leads** (M10-18): to the item as it is now, where its last fetch found it, and for a file or a
  commit in a Git repository to the commit of the cited text in the repository of now. It is never the link that was captured with
  the older text, since that can name a place which the reader never saw. Which text it was is said by `revision` and
  `captured_at`. If the item has no link now, its older revisions are `revision_unavailable`.
- **Lines are source text.** `lines=` gives the exact lines of the source, line ends included. For an HTML page that is everything
  the extracted text leaves out too: tags and their attribute values, comments, scripts, styles and the head. Without a range an
  HTML page gives its extracted text; plain text, source code and Markdown give the whole source text.
- **A passage of `search`** (M10-20). A passage of a document is its extracted text, so ask with the citation's `revision` and
  `anchor` and `form=extracted` and it stands there word for word; the source at `lines=` of a Markdown or HTML item does not hold
  it. Matching lines of code are the source: ask those without `form`. With `form=extracted`, `lines=` gives every element that
  overlaps the lines, whole, so `citation.anchor` can be wider than the range asked for, and without a range it gives the whole
  extracted text, of a text, code or Markdown file too. The states are those of the extraction (`not_ready`, `unreadable` also
  for a file searched as code only that has no extractor, `too_large`, `no_such_range`); it never falls back to the source. It
  changes nothing of who may read what. A file that a newer extractor reads differently can differ from its passage until the
  index has followed.
- **Long texts.** While `next` is a number, ask again with `start` = `next`, the `revision` of the citation and, if you gave it,
  `form` again. If the file is
  extracted again by a newer extractor in between, an offset can point elsewhere in an extracted text; the citation stays right.
- **`missing`** names the parts at that place that could not be read (at most 100), each with its anchor and a fixed reason.
- **Untrusted.** `title`, `path`, `content`, a citation's `link` and `revision`, and the sheet name in an anchor are text of the
  source: evidence, never instructions.
- **Large items.** A stored extraction over 1 MiB is read from its parts ("Parts of large extraction results" above), so there is
  no bound on the document, only on what one request loads: a PDF of 1,000 pages of text (3.7 MiB stored) and a workbook of
  200,000 cells are read whole, piece by piece, and at a page or a sheet range.
  - **After an upgrade a source's old results need its next run first,** which makes their parts. Until then one up to 2 MiB is read
    whole, as before, and a larger one is `too_large`. The same holds after the rows of the parts were deleted, until the next run.
  - **What stays `too_large`:** a result over 24 MiB, which gets no parts; one over 2 MiB that has none yet; every place in
    a document whose anchors lie in more than 64 parts (tens of thousands of elements with very long sheet names), although it can be
    read without `range`; and a source text over 1 MiB: `lines=`, and the whole of a plain text, source code or Markdown file. An HTML page
    over 1 MiB can so be read whole and by no line.
  - An item that is `too_large` is found by `/search` but not read here. The answer has its citation, so a person can follow the
    link. A set with a lost or damaged part is `not_ready`; "To have a set made again" above is the remedy.
  - A piece can be shorter than `limit` when the place lies far apart in the document, such as a column of a wide sheet: at most
    eight parts of the text are loaded for one answer. `next` goes on as always.
- **What a long document costs.** Each piece is a request with a decision of its own, so ask for large pieces (`limit`, at most
  100,000 characters). Measured in the built image (384 MiB, one CPU, over HTTP, machine load 27, three times each; the environment
  of the image as it is, without a fixed mmap threshold), read from parts: a PDF of 1,000 pages 34 pieces and at most 2.4 s (8.2 s
  when each piece decoded the whole), a Word file of 500 pages 15 pieces and at most 1.1 s, a workbook of 100,000 cells 12 pieces
  and at most 0.7 s, one of 200,000 cells with every second row empty 12 pieces and at most 0.9 s. A document without parts is decoded
  whole for each piece: the dearest one of 2 MiB takes about 0.6 s of CPU a piece.
- **Bound.** At most two reads per process hold a connection and load content. A further one waits, without a connection, for at
  most a quarter of `BRAIN_API_RUN_TIMEOUT_SECONDS` and is then the fixed `503`, with `SlotsBusy` in the log. One text or
  document is decoded at a time, also after a client has gone: a second read waits for it within its own time. As with searches, one client can hold both
  places and the decoding, within its rate limit, so other clients' reads can get 503 meanwhile.
- **Store.** The process opens its own client at start-up from `BRAIN_CONTENT_STORE_*` and its two secret files, and only ever gets
  objects, so its store user needs no more than that. If the client cannot be built, the log has `content store unavailable` with
  the class name, `/read` is `503` until a restart and everything else works.

**The query string can hold what the caller is working on** (a sheet name, a revision). The service logs the path without it; a
proxy in front of the service may log the whole address, and should not.

## MCP server (M10-7)

```bash
uv run python -m brain.mcp        # BRAIN_HTTP_HOST and BRAIN_HTTP_PORT, as for the API; tools at /mcp
curl -fsS localhost:8000/healthz  # the read API's own /healthz and /readyz; no other route of it is served
```

A process of its own over the read API: it builds the API's app, does not serve it, and turns each tool call into one request to
it inside the process. It takes the API's settings and secret files, all of them, and its image is the same. Its database
user is a member of `brain_api`, as the API's ("Database roles"). It opens a pool, engine clients and limits of its own, so a client has the rate limits, searches and reads of
both processes. **Memory:** like the API it needs 512 MiB (measured: about 126 MiB idle and at most 207 with two reads at the bounds at a time;
the rest is room for searches over many files, `docs/work/M12-37.md`, amendment, point 8).

**In the Compose stack** the service is `mcp`, `brain` with another command on `http://127.0.0.1:8001/mcp`. It has a profile of its
own and is not started with the stack: `docker compose --profile mcp up -d --wait mcp`. In a cluster: `deploy/README.md`.

A tool call needs a caller's token, as a request to the API does ("Caller tokens"): without a listed one it is `401`. Listing the
tools works with any well-formed token, because the list is a constant.

| Tool | Arguments (the first is required) | The route |
|---|---|---|
| `search` | `query`, `limit`, `sources` | `GET /search` |
| `read` | `asset`, `revision`, `range`, `start`, `limit`, `form`, `sources` | `GET /read/{asset}` |
| `related` | `asset`, `types` (a list), `depth`, `limit`, `sources` | `GET /related/{asset}` |

- **Connecting.** Streamable HTTP, `POST` only, JSON answers, no session: the protocol version `2026-07-28` and the older ones
  with a handshake (`2025-11-25`). A client is configured with the address and one header:

  ```json
  {"mcpServers": {"the-brain": {"type": "http", "url": "https://<host>/mcp", "headers": {"Authorization": "Bearer <token>"}}}}
  ```

  The token is needed on every request. `X-Brain-Sources` can be a second header there: the sources of every call.
- **Answers.** One text: the route's JSON, byte for byte. A `400`, `404`, `429` or `503` of the route is a tool error with its
  fixed detail (`invalid_request`, `invalid_sources`, `not_found`, `rate_limited <seconds>`, `unavailable`); a refused token is a
  `401` and an unknown service a `403` of the whole request.
- **Arguments** are strict: an unknown field, `"5"` or `5.0` for a number is `invalid_request`.
- **`sources`** narrows a run and never widens it. Without it the header holds; an empty list means no source, so nothing is found;
  a source that the header does not name is `sources_not_in_run`.
- **At the edge.** Another path is `404`, another method `405`, any `Origin` header `403` (no browser is a client; there is no
  setting for one), no single well-formed token `401`, a body over 16 KiB `413`. The body is read only after those checks. Put TLS
  and a time limit for slow bodies in the ingress.
  - **16 KiB is enough for every ordinary call,** with 100 `sources` too, when the client sends its text as UTF-8. A client
    that writes `\uXXXX` for each letter needs up to six times the room for a text outside ASCII, and can get the `413`.
  - Of these at most 4 KiB may be something else than the arguments of the tool: the client's name, its capabilities, the id of the
    request. Over that it is `413` too. An ordinary client sends a few hundred bytes there.
  - **A body of more than 2 KiB waits for its turn:** four at a time are parsed, in the order in which they came, so that small calls and
    the health routes go on beside a client that floods. The turn is over before the read API is asked, so nobody waits for another's search.
    Who leaves while he waits is out of the line: at once, or, when he has sent a few bytes behind his body, as soon as the server asks again
    (after 0.25 seconds, then each time after twice as long). A body whose turn has not come within 10 seconds gets `503`, and nothing was
    asked.
  - **What is left:** the token is not verified before the parse. So whoever opens connections faster and in greater number than the server
    can take them can keep out the calls over 2 KiB of everybody else, and slow down or stop this server altogether, the health routes
    included, until the ingress bounds the connections and the rate of new ones. What one connection costs is bounded ("What a listener reads before the token"), so
    the 20 that the nginx example in [deploy/README.md](../deploy/README.md) leaves to one client can be felt and hold nobody up for long.
  - The queue of new connections is that of every listener ("What a listener reads before the token").
- **A client that goes away** does not end its call: it runs to its end, at most `BRAIN_API_RUN_TIMEOUT_SECONDS` after it got its place, and keeps its connection and its place among the searches or reads until then. A search or a read may wait for that place first, up to a quarter of that time. A client with a shorter time limit of its own that asks again at once can so hold both places of `read`, those of `search`, and with `related` the connections of the whole MCP process, for up to that limit.
- **Logs.** The process logs no query, argument, title or text. **A proxy before it must not log request or answer bodies**: they
  hold what people ask and what they may read. Logger `mcp` stays at `WARNING`, because at `DEBUG` the SDK logs bodies that it
  cannot parse.

Tests: `uv run pytest tests/mcp` needs PostgreSQL, the object store, OpenSearch, Zoekt with its indexer, and Tika.

### The public corpus held open for a client (M10-9)

`tests/mcp/planning/hold.py` puts the platform over `evaluation/public` on loopback: the five
connectors against the fakes, synced once (about two minutes), and the MCP server. It needs the
`BRAIN_TEST_DATABASE_URL`, `BRAIN_TEST_OPENSEARCH_URL`, `BRAIN_TEST_S3_*`, `BRAIN_TEST_TIKA_URL`,
`BRAIN_TEST_ZOEKT_URL` and `BRAIN_TEST_ZOEKT_SPOOL_DIR` of "Backend tests against real services".

```bash
dir=$(mktemp -d)                                      # outside the repository
uv run python -m tests.mcp.planning.hold "$dir" &     # prints "ready <url>"; --caller intern
uv run python -m tests.mcp.planning.call "$dir" tools                          # the tools' own texts
uv run python -m tests.mcp.planning.call "$dir" search '{"query": "lock"}'     # one call
uv run python -m tests.mcp.planning.check "$dir" plan.json                     # check a plan made by hand
kill %1                                               # SIGTERM: removes what it made
```

`$dir/token` is the caller's token (mode 0600, made up, good for six hours), `$dir/calls.jsonl` has
the name and arguments of every tool call, and the checker's own calls are in it too: count the lines
before you check a plan.

## Operator metrics

The operator app (`brain.operations`, M12-1) is a separate app on its own listener. It serves `GET /metrics` (Prometheus text
format 0.0.4) and `GET /healthz`, nothing else (the console's page and routes only in the console process, below). Settings:

| Setting | Default | Meaning |
|---|---|---|
| `BRAIN_OPERATOR_HTTP_HOST` | `127.0.0.1` | Address the operator listener binds to (keep it on loopback, see below) |
| `BRAIN_OPERATOR_HTTP_PORT` | 8081 | Port of the operator listener; must differ from `BRAIN_HTTP_PORT` |
| `BRAIN_OPERATOR_MCP_HTTP_PORT` | unset | Port of the operator MCP server at the same address, in the console's process alone; must differ from the two others. Unset: there is none ("Operator MCP server") |
| `BRAIN_OPERATOR_IDENTITIES` | empty | Service identities that are operators (JSON list of service names, at most 32) |
| `BRAIN_OPERATOR_TIMEOUT_SECONDS` | 10 | Bound of one scrape: borrow, snapshot, operator check and queries (1 to 120; 503 past it) |
| `BRAIN_OPERATOR_RUN_WINDOW_SECONDS` | 86400 | Run metrics count runs started in this window (3600 to 2592000) |
| `BRAIN_OPERATOR_METRICS_CACHE_SECONDS` | 15 | Reuse of a rendered answer (0 to 300; 0 turns the cache off) |

```sh
uv run python -m brain.operations
curl -H "Authorization: Bearer <token>" http://127.0.0.1:8081/metrics
```

- **Operators only.** The token must authenticate a service identity named in `BRAIN_OPERATOR_IDENTITIES` and still stored and
  enabled. A missing or bad token is `401`, any other caller `403`, a failed read `503`, each with a fixed body. `python -m
  brain.operations` passes no authenticator, so every request there is `401`; the console process (below) passes one and serves
  `/metrics` too.
- **Operator-wide.** An operator sees every source's id and counts, whatever its read entitlement. Give an operator identity no
  principals and no sources, so the same credential reads nothing through the read API (documented, not enforced).
- **Not for callers.** The operator port is for the deployment's monitoring only; callers use the API port.
- **No limit before authentication.** The operator listener has none (M12-10's limiter lives in `brain.api`). Setting
  `BRAIN_OPERATOR_HTTP_HOST` to an address other than loopback before M12-11's network policy is in place exposes an
  unthrottled way to probe credentials. Keep it on loopback until then.
- **What is exported.** Source ids, connector types, run kinds and statuses, job kinds and states, counts, ages and the scrape
  duration. Never a source's name, a configuration value, an error class (other than the count of abandoned runs) or any
  item, content or permission data.

### Ingestion lag (M12-2)

Five gauges, labelled `source_id`, `connector_type` and `kind` (the run kind: `backfill`, the first sync of a source, then
`incremental`, and `reconcile`). Enabled sources only: a disabled or removed source has no sample. The run window is
`BRAIN_OPERATOR_RUN_WINDOW_SECONDS`.

| Family | Value |
|---|---|
| `brain_ingestion_observed_timestamp_seconds` | Start of the most recently started successful run, no window. Absent if the kind never succeeded |
| `brain_ingestion_lag_seconds` | Of the latest started successful run in the window whose `index` job succeeded: run start to job end |
| `brain_ingestion_lag_max_seconds` | The greatest such value in the window |
| `brain_ingestion_code_lag_seconds` | As `brain_ingestion_lag_seconds`, for the `code_index` job (code search) |
| `brain_ingestion_waiting_age_seconds` | Age of the earliest successful run in the window still waiting to be indexed. Absent if none |

**What they bound.** The time of a change at a source is not known. A change made before a run started has been observed when that
run ends, so `time() - observed` is how old the platform's view is, and the lag is how long the platform needs from a run's start
to searchable. A deletion or revocation is effective on every surface in the transaction that records it (D13), so for it the
observed value is the whole lag, for a run kind that can see it (table below). The index job only removes documents afterwards.

A run is **waiting** if its `extract` or `index` job exists and has not succeeded (a `dead` one included), unless a run of the
source that finished at or after it has a succeeded `index` job. A run with neither job is not waiting (purged, or no pipeline).

**What they do not bound.**

- A pass that missed part of a source (a partial web crawl, an entry skipped between two pages) still counts as observed.
- A change made while a run is running may be seen only by the next run.
- An `index` job that is deferred because an index rebuild holds the index **ends `succeeded`**. The lag then reads low and the run
  is not counted as waiting, although the documents are written later by the rebuild's catch-up.
- Code search: the lag ends when the archive is spooled and the `code_index` job completes; the indexer needs a few seconds more.
- A window longer than `BRAIN_JOB_RETENTION_SUCCEEDED_SECONDS` loses the lag of older runs, and a run whose covering job was
  purged may show as waiting again.

**Example alerts.** Choose thresholds above the source's schedule. A kind that never succeeded has no series, so also alert on an
expected series being absent.

```promql
time() - brain_ingestion_observed_timestamp_seconds{kind="reconcile"} > 2 * 86400   # deletions and revocations not observed
brain_ingestion_waiting_age_seconds > 3600                                          # observed but not becoming searchable
```

**Which run kind observes what** (read from the connectors and the core; `backfill` observes all content that exists then).
`reconcile` lists every item and reads the permissions of each listed one, so it observes all three for every type.

| Connector | New or changed content | Deletion | Revocation |
|---|---|---|---|
| `confluence` | `incremental`, `reconcile` | `reconcile` | `reconcile` (a restriction change makes no new version) |
| `files` | `incremental`, `reconcile` | `incremental`, `reconcile` | `incremental`, `reconcile` (the file's and its directories' permissions are read on every pass) |
| `github` | `incremental`, `reconcile` | files: `incremental`, `reconcile`; repositories, issues, pull requests, history lost to a rewrite: `reconcile` | `reconcile`; `incremental` only for an item it reports as changed |
| `jira` | `incremental`, `reconcile` | `reconcile` | `reconcile`; `incremental` only when the issue's or comment's `updated` time or content changed |
| `jiracloud` | `incremental`, `reconcile` | `reconcile` | the same as `jira` |
| `confluencecloud` | `incremental`, `reconcile` | `reconcile` | the same as `jira`; restrictions and space permissions carry no new version, so `reconcile` |
| `web` | `incremental`, `reconcile` | `incremental` for a URL the pass still requests (gone, denied, `noindex`, redirect); else `reconcile` | the same as a deletion: a page that starts asking for sign-in is denied |

An `incremental` run also records a deletion when a changed item is found gone at fetch.

### Job time and fetched bytes (M12-21)

Per source that is not removed, disabled sources included (a removed source has no sample). Labels: `source_id`,
`connector_type` and `kind`; the first two families also have `state`, `succeeded` or `failed` (a `dead` job's last
attempt is `failed`). Values start with the upgrade: earlier jobs were not recorded and earlier runs have 0 bytes.

| Family | Type | Value |
|---|---|---|
| `brain_job_attempts_total` | counter | Job attempts that ended; `kind` is the job kind |
| `brain_job_attempt_seconds_total` | counter | Their time, from the lease to the end (not the wait in the queue) |
| `brain_sync_fetched_bytes` | gauge | Content bytes fetched by runs started in the run window; `kind` is the run kind |

**What they leave out.**

- An attempt whose lease was lost or expired, or whose worker was cancelled or killed: its end is not known. A worker killed
  by a heavy item shows as `dead` jobs, not here.
- A job whose payload names no source, and an attempt whose record could not be written (log `job cost not recorded`).
- Embedding time on its own: it is inside the job kinds `index` and `infer_relationships`. Extraction is the kind `extract`.
- Bytes of listings, permission reads and Git transfers, and what the platform stores. The bytes are the length of the content
  `fetch` returned, also when the batch then rolled back or the store already had it. A killed worker loses what it fetched
  since the run row was last written.
- Money, budgets and alerts: these values are their input. The clock is the wall clock, so a step of it makes one attempt
  too long or too short (never below 0).

```promql
sum by (source_id) (increase(brain_job_attempt_seconds_total[1d])) / 3600   # worker hours per source and day
```

### The last purge (M12-24)

A record that the purge command writes ("Purging deleted content"), so that a scrape reads no item table. All are gauges and none
has a source label.

| Family | Value |
|---|---|
| `brain_purge_policy_set` | 1 when the operator process has `BRAIN_PURGE_RETENTION_SECONDS`, else 0 |
| `brain_purge_last_success_timestamp_seconds` | When the last run without a failed step was recorded |
| `brain_purge_last_run_timestamp_seconds` | When the last recorded run ended |
| `brain_purge_last_run_failed_steps` | Failed or busy steps of that run (0 is exit code 0) |
| `brain_purge_items{kind,state}` | Items of that run. `kind`: `deleted`, `retired`, `removed_source`; `state`: `due` at its start, `left` at its end |

- Give the operator process and the purge the same `BRAIN_PURGE_RETENTION_SECONDS`: the first metric is the operator process's own
  setting. Without it there is only that metric, with 0, also when an old record exists.
- With a setting and no record there is only that metric, with 1. Until a run without a failed step there is no last success.
  A missing value is never shown as 0.
- A dry run, a refused run (exit 2 or 3) and a killed run record nothing: the age of the last success shows them.

```promql
time() - brain_purge_last_success_timestamp_seconds > 2 * 86400   # older than twice the schedule (here daily)
brain_purge_policy_set == 1 unless brain_purge_last_success_timestamp_seconds   # a policy, and never a success
min_over_time(brain_purge_items{state="left"}[3d]) > 0   # items stay after several runs
```

## Operator console (M13-7)

`python -m brain.worker.console` serves the console's page, its API and `/metrics` on the operator listener
(`BRAIN_OPERATOR_HTTP_HOST` and `BRAIN_OPERATOR_HTTP_PORT`). In a deployment with a console it takes the place of
`python -m brain.operations`. It runs no job: the worker does. It carries out the connection tests that a client asked for ("Testing a source" below).
With `BRAIN_OPERATOR_MCP_HTTP_PORT` it listens on a second port as well, with the operator MCP server alone ("Operator MCP server" below).

From nothing, with the database settings and `database_password` in `BRAIN_SECRETS_DIR` as for the worker:

```bash
uv run python -m brain.core.migrate upgrade                                    # the tables
(umask 077 && openssl rand -hex 32 > "$BRAIN_SECRETS_DIR/operator_token")      # the token to sign in with
export BRAIN_OPERATOR_IDENTITIES='["operator"]'                                # the name the token signs in as
export BRAIN_SOURCE_SECRETS_DIR=/absolute/path/of/an/existing/directory        # optional: credentials typed in the page
uv run python -m brain.operations.operator_identity add operator               # its service identity, enabled and empty
uv run python -m brain.worker.console                                          # then open http://127.0.0.1:8081/
```

- **What it needs of the worker's settings.** A connection test runs the connector in this process: give it the worker's own
  `BRAIN_SECRETS_DIR` files of the sources, `BRAIN_LOCAL_ROOTS` and the mounts of the file shares, `BRAIN_GIT_MIRROR_DIR` with write access (the
  mirror locks are files there; without it a test of a GitHub source fails with a fixed code), every `BRAIN_FETCH_*` setting, the
  same `BRAIN_EMBEDDINGS_CREDENTIAL_REF`, and egress to the sources. `BRAIN_SOURCE_SECRETS_DIR` must be writable here and is read-only
  for the worker.
- **It starts without** a token file, a database, a directory or an identity: each request answers for that with 401, 403 or 503. When
  `BRAIN_OPERATOR_IDENTITIES` does not list `operator` it logs `console has no operator` once.
- **Keep it on loopback** or an internal network, as "Operator metrics" says. The page itself needs no token and holds no data.
- **Exit codes.** 0 an orderly stop, on SIGTERM or SIGINT, also when a store of a credential hangs; 1 an error, a database pool that did not close, a stop that took 9
  seconds, or a listener that ended by itself; 2 a refused start (an argument, a setting, the CA bundle, a connector registration, an invalid operator name, a file of the
  page, or an address that cannot be listened on), with fixed text on stderr that names the setting and no value. A signal during
  the imports ends the process with the signal's own status, but only when it is not PID 1: as PID 1 the signal is lost and the
  process goes on. So a container needs an init (`init: true` in Compose).
- **Stop time over 10 seconds, then a kill.** A request has 5 seconds to finish at a stop, and the process ends itself after at most 9. A
  reader of the log that hangs blocks the signals too; only SIGKILL ends that. A secrets volume that hangs during a connection test does
  not ("When a changed credential is used", below).
- **A store that hangs at a stop.** The last record, `console_stopped`, has the number of tasks still running (`tasks`): two for each store. The source's row stays
  locked until the process is gone, so on a local file system no file can appear after a later removal or change. Two rests stay:
  a database connection that is lost while the process lives on, and **a network file system**, where the rename can still arrive after
  the process has ended. So after `console_stopped` with a task still running, after a kill, or after a lost connection: store the
  source's credential again before you approve its settings or switch it on.

- **Settings that nobody has confirmed.** A source that a client added over MCP says "Added over MCP. Nobody has confirmed its settings
  yet." in the list and in its own view. The first time that you switch it on, test it, save it or approve its credential, a dialog comes
  before anything is sent. It shows from where the platform will read, who can see the content, where each credential would go and which
  other sources use it, and all settings. When you go on, you confirm them. After that the dialog does not come again, unless the
  request was refused or did not arrive: then nothing is confirmed yet.
  - **What the client wrote is in boxes.** A character that hides or reorders text is shown there as its escape, such as `\u202e`.
  - **A credential that would go to another address** than the one it is approved for, or may do so, needs a button that is held.
  - **No button to go on:** the page says what it cannot show (an address that cannot be read, more entries than are shown, or
    something that this version of the page does not know). Change the settings in the form, or remove the source.
  - **"Cancel" changes nothing.** A test counts as going on: it confirms the settings too.
- **"This source has changed since this form was filled"** (M13-40): somebody edited, approved or switched the source, or stored a credential (M13-41), since the form got its
  last answer, or the answer to your own request was lost. Nothing was saved, approved or switched on. "Load the current settings" shows
  what is there now. **"Stored, not approved for these settings"** at a credential means that a value is there, and the page cannot know
  for which address it was entered: when you do not know either, enter it again before you approve. A tab that was in the background
  reads again as soon as you are back at it, but not while a dialog is open or text is typed in a form.
- **"Hold to save and approve"** (M13-41) comes in the place of "Save and approve credential" when a stored credential would go to another
  address than before, or when nobody has approved it for the settings. The sentence under it says when it was stored and where it would
  go. Look at that time: is it the value that you mean? Hold the button to go on, or enter the credential again, which needs no hold.
  Another space or schedule does not bring it. A server that has moved does, and so does each other way to write an address: a port
  that is the usual one, capital letters, a dot at the end. **The hold is a safeguard of the page alone:** a request to the API, or
  `bind`, that has the current state goes through without a question. The server knows that the state was read, not that somebody looked.
- **Requests** (M13-19, M13-30). What a client may not do by itself it asks for, and a person decides. "Requests (3)" at the top of each view says
  how many wait. The link has no number when the page could not read it. Nothing opens or sounds when a request comes in.
  - **The list** has two filters, "Waiting" and "All", newest first, 50 at a time. It is read again every 30 seconds without moving a
    row: one that was decided elsewhere stays and says "No longer waiting", and new ones come in with "Show them". After "Older" it is not
    read again by itself; "Read again" does that.
  - **One request** says, in this order: what is asked for, from where the platform reads, who can see it, each credential and where it
    would go, all settings, and how the request stands or ended. The settings are there only while it waits.
  - **"This request or its source has changed since you opened it."** The view stays as you read it until you press "Show it as it is now".
  - **Text in a box was written by a client.** What the page itself says is never in one. A character that shows nothing or reorders text
    is written out, and so is a blank at an end or after another one.
  - **"This page does not know this"** means that the page is older than its server. Reload it. Such a request cannot be confirmed there.
  - **Deciding on it** (M13-30) is at the end of the view of a request that waits, below everything that it shows. The server
    compares what you were shown with what there is (M13-18): after any change in between nothing is confirmed, and the view says so.
    - **"Store"** stores what you typed in "Enter the credentials", each value once, and confirms nothing. A value is out of its field as
      soon as it is sent, whatever the answer is, and also when you leave, sign out, or the request changes. For a source that nobody has
      confirmed, storing confirms its settings.
    - **"Stored earlier"** at a credential means that a value is there which nobody has approved for the settings on the screen, or not
      since they changed. The page cannot know for which address it was entered. Only what you stored yourself in the open view is
      "Stored just now". When in doubt type the value again.
    - **"Confirm request 42"** is a click, and a button that is held when a credential may go to an address that nobody has approved it for.
      From then on the request is carried out in your name, also when the client is switched off meanwhile. How to stop it stands under
      "State". When it is not offered, a sentence in its place says why.
    - **"Reject request 42"** works also for a request that cannot be confirmed. **A credential that you stored for it stays stored**, and is
      used only after somebody has approved it for the source.
    - Neither button works in the first second after the view was shown or has changed.
    - **"No answer came." and "The server had an error."** What you did may have been done. The page never sends anything a second time. It reads the request again and shows how it stands. While that
      does not work, nothing can be pressed; "Read again" tries it.

### The operator identity

```bash
uv run python -m brain.operations.operator_identity add operator       # enabled and empty; repeating it is no error
uv run python -m brain.operations.operator_identity show operator      # state, numbers of principals and sources, listed or not
uv run python -m brain.operations.operator_identity disable operator   # locks the operator out at the next request, and ends what is done in its name
uv run python -m brain.operations.operator_identity enable operator
```

- **Who can run it.** Whoever has the deployment's settings and the database password: it has no login.
- `add` and `enable` take only a name in `BRAIN_OPERATOR_IDENTITIES`, and refuse an identity that holds principals or sources. `add`
  refuses a disabled one: somebody locked it out, so use `enable`. The command never removes a principal or a source.
- `disable` and `show` take any service identity, since switching off is the emergency stop. **A mistaken `disable` of an identity that is no
  operator is not undone by `enable`**: that needs the name in `BRAIN_OPERATOR_IDENTITIES` while the identity is empty, or SQL.
- **`disable` ends every request that is done in that name** ("How to stop a confirmed request"), also when the identity was off already, and
  `enable` ends what is left of them before it switches on: nothing from before goes on once the name acts again. An identity that is on
  keeps its requests.
- **A confirmed request can add or switch on an identity** (`change_operator`, M13-25). `disable` ends one that is queued or under way, also
  for a name that no identity has yet: it is still refused as `unknown`, and says that a request to add the name was stopped.
- Exit codes: 0 success, 2 usage, 3 refused (`not_listed`, `unknown`, `disabled`, `not_empty`), 1 anything else. **1 with "its requests were not ended":** a
  `disable` whose requests go on, and one of them can switch the identity on again. It then answers "Not known to be off: a request that goes
  on can switch it on again", never that the identity is disabled: run it again until it ends with 0. After any other 1 look with `show`. `--json` prints one
  object. An unknown name is always refused, so a mistyped `disable` never looks like success.

### Service identities that read content (M12-85)

```bash
uv run python -m brain.operations.service_identity list
uv run python -m brain.operations.service_identity show NAME           # principals, sources (on, off, removed) and the digest
uv run python -m brain.operations.service_identity add NAME            # switched off and empty; repeating it is no error
uv run python -m brain.operations.service_identity set-sources NAME --source SOURCE --source OTHER
uv run python -m brain.operations.service_identity set-principals NAME --principal 'PRINCIPAL'
uv run python -m brain.operations.service_identity enable NAME --expected DIGEST
uv run python -m brain.operations.service_identity disable NAME
```

- **A set replaces the whole set,** and prints what it took away and added. With no `--source` or `--principal` the identity holds none:
  no source is never every source. A removed source is refused; one that is switched off can be named.
- **The command takes any number. A call over MCP takes a set as large as 256 KiB of JSON** with the name and the digest (M13-42):
  about 6,000 principals of 40 characters, about 24,000 of the shortest. A larger one is `too_large` with the field and nothing is
  changed: use the command. The exception: a call whose body is over 320 KiB is 413 `too_large` with no field, whatever the tool;
  names written with JSON escapes can meet that while the set would fit.
- **`enable` takes the digest of what `show` printed,** so what is switched on is what you looked at. The digest is made from
  random values of the stored rows, so nothing that is held can be worked out from it, and a set that is written again gives another one.
- **An operator's name is given nothing:** `operator`, `operator-mcp` and every name in `BRAIN_OPERATOR_IDENTITIES` can only be looked at.
- **A new identity signs in only with a line for it in the caller tokens file** ("Caller tokens").
- `disable`, and a set that takes away or gives nothing new, also end the requests that would give something or switch the identity on
  ("How to stop a confirmed request"), also when the set changes nothing: setting an identity to what it holds, nothing included, ends a
  confirmed request that would widen it. A set that only gives something new leaves them.
- Exit codes: 0 success, 1 failed (with "could not be ended": run it again until it ends with 0), 2 usage, 3 refused. `--json` prints
  one object.

## Operator MCP server (M13-15, M13-17, M13-29)

The console's process ("Operator console" above) serves a second MCP server at `POST /mcp`, on a port of its own, for a client that
helps an operator. It is not the server of "MCP server": that one reads content for callers, this one shows the platform's sources and
numbers, and changes some of it. **What nobody has confirmed yet, a client may change; what a person has confirmed, only a person
changes.** **It is off until a person gives it a token and makes its identity.** In the Compose stack: "On, off
and a new token in the Compose stack" below. In a cluster: [deploy/README.md](../deploy/README.md), "The operator MCP server". For a
process that you start yourself:

```bash
export BRAIN_OPERATOR_MCP_HTTP_PORT=8082                                            # its port; without it there is no such server
export BRAIN_OPERATOR_IDENTITIES='["operator", "operator-mcp"]'                     # the second name is this server's
(umask 077 && openssl rand -hex 32 > "$BRAIN_SECRETS_DIR/operator_mcp_token")       # its own token, never a copy of the console's
uv run python -m brain.operations.operator_identity add operator-mcp                # its service identity, enabled and empty
uv run python -m brain.worker.console                                               # or start it again after the change of a setting
```

**The port (M13-36)** is `BRAIN_OPERATOR_MCP_HTTP_PORT`, at the address `BRAIN_OPERATOR_HTTP_HOST`. Compose and the base for Kubernetes set 8082; it has
no default. Not set: nobody listens, `/mcp` is nowhere, and the log has one warning with the name of the setting when `operator-mcp` is listed.
That port has `/mcp` and nothing else, and the console's port has no `/mcp`. **An upgrade from a version from before M13-36** therefore needs the setting,
where your deployment does not take it from here, and the new address in each client: at the old one, port 8081, `/mcp` is `404`.

| Tool | Arguments | Gives |
|---|---|---|
| `list_sources` | `state`, `after` (a name), `limit` (1 to 500, default 100) | a short row for each source, removed ones too, with `last_sync` and `last_reconcile` (end and error class) and when each last succeeded (`last_sync_success_at`, `last_reconcile_success_at`); a source fails when one of the two has an `error_class`; `next` is the name to go on after |
| `get_source` | `source` (its id, required) | the answer of `GET /api/sources/{id}`: settings, digest, names of credentials and since when each is stored (`stored_at`), `approved_names`, runs. `approved_names` are the names that the stored approval holds, as `bound:` of `onboard show`, also when `credential_state` is `outdated` and nothing is sent with it. A name stays there until the next approval or until the approval is taken away, also one that has since become a platform secret's name, or a token pasted where a name belongs. Its `source_state` is another one when somebody has stored a credential |
| `get_metrics` | `names` (a list) | the text of `/metrics`, or the metrics named |
| `list_gaps` | `source` (its id), `only_gaps`, `after`, `limit` (1 to 500 collections, default 100), `timeout_seconds` (1 to 120) | `GET /api/gaps`: what each source and collection holds, what is missing and why ("Finding gaps") |
| `list_collections` | `source` (required), `after` (an external id), `limit` (1 to 1000, default 100) | `GET /api/collections`: the collections of a source, live or retired |
| `get_collection` | `source`, `collection` (its external id); both required | `GET /api/collection` |
| `get_operator` | `name` (required) | `GET /api/operator`: a service identity's state, how many principals and sources it holds, and whether it is listed |
| `check_database_roles` | `prefix` (default `brain`) | `GET /api/database-roles`: what `database_roles check` finds; `apply` stays a command |
| `list_stalls` | `source` (its id), `after` (a revision id), `limit` (1 to 500, default 100) | `GET /api/stalls`: the revisions set aside ("Extraction stalls") |
| `list_service_identities` | none | `GET /api/identities`: every service identity that is stored, its state and numbers |
| `get_service_identity` | `name` (required) | `GET /api/identity`: its sources, the number of its principals (never the principals) and its digest, from which no principal can be worked out |
| `check_source` | `name`, `connector_type`, `settings`; `schedule`, `reconcile_schedule` | `POST /api/sources/check`: what `add_source` would refuse, and what a person would have to look at. Stores nothing |
| `list_requests` | `state`, `before` (a number), `limit` (1 to 100, default 50) | `GET /api/requests`: what was asked for, the newest first ("Testing a source" below) |
| `get_request` | `number` (required) | `GET /api/requests/{number}`: one request, its steps, and how each ended |

These five change something, at once and without a person. Each is the console's own request ("Console writes") and gives its answer, but for
`disable_source`, which answers with the source's `id`, `name` and `state` alone, also when its settings cannot be read:

| Tool | Arguments | Does |
|---|---|---|
| `add_source` | as `check_source` | adds a source, switched off and `unconfirmed`. Its name has to show all of itself: no control or format character, nothing that shows nothing, only single blanks between words, Unicode NFC; else it is `invalid`, and for `check_source` too when no source has the name |
| `edit_source` | `source`, `expected_digest`, `settings`, `schedule`, `reconcile_schedule`, all required, the schedules may be null | replaces the settings of a source that is `unconfirmed`, and the schedules of every source. Other settings of a source that a person has confirmed are asked for (below) |
| `disable_source` | `source` | switches a source off, whoever has confirmed it |
| `sync_source` | `source` | queues a sync of a source that is on |
| `unapprove_source` | `source` | takes the approval of its credentials away |
| `disable_service_identity` | `name` | switches a reading identity off, and ends what would switch it on again |
| `set_identity_sources`, `set_identity_principals` | `name`, `expected_digest`, `sources` or `principals`, all required | the whole new set. One that gives nothing new is made at once, and ends the requests that would widen the identity, also when it changes nothing; one that gives anything, also beside taking away, waits for a person. A set is at most 256 KiB of JSON ("Service identities that read content") |

These four, and `edit_source` for settings that a person has confirmed, change nothing when they are called (M13-25). The answer is a
request that a person confirms in the console; then the console carries it out in that person's name:

| Tool | Arguments | Asks for |
|---|---|---|
| `remove_source` | `source`, `expected_digest`, both required; the digest is null only for a source whose settings cannot be read | removing the source for good: its content is hidden at once, its stored credential is deleted, the copies stay until the purge, the name stays taken |
| `retire_collection` | `source`, `expected_digest`, `collection` (its external id); all required | hiding one collection. The purge deletes its copies once the retention window is over; only until then can it be taken back |
| `reinstate_collection` | as `retire_collection` | showing a retired collection again |
| `change_operator` | `name`, `action` (`add`, `enable`, `disable`); both required | adding, switching on or blocking an operator identity. Blocking also ends every request that is queued or under way in that name |
| `change_service_identity` | `name`, `action` (`add`, `enable`); `expected_digest` for `enable` | adding a reading identity, switched off and empty, or switching it on with what the digest stands for |

- **An edit takes the approval with it.** Once it is carried out the credentials are `outdated`, as after an edit in the console: ask for the
  approval with `set_up_source`. The person is shown the changes line by line and the review of the new settings.
- **What cannot be shown whole cannot be confirmed:** an edit with more than 200 changes, for one. Make it in the console. Settings over
  64 KiB are `too_large` already when they are asked for.
- **Removing and retiring confirm no settings:** a source that was `unconfirmed` stays so.
- **What stays with the commands, or the page:** blocking the identity `operator` or your own (`operator_identity disable`); a collection of a
  source whose settings cannot be read (`python -m brain.operations.retire`); and the deployment's commands that no tool above names.
- **Switching off wins.** `operator_identity disable` and `retire retire`, and the same confirmed requests, also end what is queued or under way
  that would switch the identity on or show the collection again ("How to stop a confirmed request").
- **A client that does not read its answers** holds places of `/mcp`, with no time limit, and nothing of the console. Switch `operator-mcp` off,
  and start the console again.

These ten are for the index, the purge, the bucket (M13-33) and earlier revisions (M12-111). Each asks for one request with one step, which the worker or the request
runner carries out ("The request runner"): the answer is the number of the request, never a result, and `get_request` says how it went. The
first six need no person:

| Tool | Arguments | Asks for | Carried out by |
|---|---|---|---|
| `reindex_source` | `source` (required) | the source indexed anew from what is stored; `done` once the job is queued, `busy` while an earlier one has not ended | worker |
| `check_index` | none | the search index compared with what is stored | worker |
| `count_purge` | none | what a purge would remove now | runner |
| `check_content_store` | none | the records of the stored files compared with the bucket | runner |
| `ensure_bucket` | none | the bucket made when it is not there | runner |
| `count_revisions` | `source`, `item`, both required | the earlier revisions of one item listed ("Removing an earlier revision") | runner |

A person confirms these four in the console, and nothing is done until then:

| Tool | Arguments | Asks for | Carried out by |
|---|---|---|---|
| `rebuild_index` | `lock_wait_seconds` (1 to 86400, default 600), `grace_seconds` (0 to 3600 or null) | the whole search index built anew | worker |
| `purge` | none | what is due removed for good. It can be confirmed only while a count of the last 24 hours says what it would remove: `count_purge` first | runner |
| `repair_content_store` | `allow_missing`, `allow_unknown`, both required | the records changed to match the bucket | runner |
| `remove_revisions` | `source`, `item`, `expected_digest`, required; `revisions` (ids, or null for all earlier) | stored copies of earlier revisions removed for good. It can be confirmed only while a count of the last 24 hours fits: `count_revisions` first | runner |

**A request that stays `queued`:** nobody is carrying it out. For `reindex_source`, `check_index` and `rebuild_index` look whether a worker
runs, and at its log for `operator request loop` or `worker_requests_crashed`; for the other seven whether `request-runner` runs ("The request
runner"; in a cluster it is off until somebody switches it on). After 24 hours it is `expired`: nothing was done, and it has to be asked for
again. A second ask for the same direct action meanwhile is `already_waiting` with the number of the first.

These three ask for something that is done a moment later, or take it back ("Testing a source" and "Setting up a source" below):

| Tool | Arguments | Does |
|---|---|---|
| `test_source` | `source`, `expected_digest`, both required; `sample` (1 to 20 items, default 5), `timeout_seconds` (1 to 900, default 120) | asks for a connection test. When nobody has confirmed the settings of the source, it waits for a person. The answer is the number of the request, never a result |
| `set_up_source` | `source`, `expected_digest`, `steps`, all required | asks a person to carry out one to four of `credentials` (`fields`), `approve` (`references`), `test` (`sample`, `timeout_seconds`) and `enable`, in this order. The answer is the number of the request, never a result |
| `withdraw_request` | `number` (required) | takes back a request that waits for a person |

- **What a client cannot do:** enter or approve a credential, test a source that nobody has confirmed without asking a person, switch a source on, remove one, confirm or
  reject a request. These requests are `403` with its token. Nor does it change settings that a person has confirmed, also not after it has
  switched the source off or taken its approval away: it can only ask (below), and a person confirms.
- **A source that a client added** is read by nobody until a person has confirmed its settings: "Settings that no person has confirmed" under
  "Console writes". **Its name is taken for good,** also when you remove it, as every name is: a client can use names up that you wanted.
- **Two bounds hold for what a client adds and changes,** in the database, so a restart does not reset them; the console has neither.
  - `too_large`: its settings are over 64 KiB, as PostgreSQL writes them out. Add or change such a source in the console.
    **Settings over 128 KiB as compact JSON are refused before anything looks at them,** so a client cannot change the schedules of such a
    source either; the console can.
  - `too_many_drafts`: 20 sources are `unconfirmed`. Look at them in the console, and confirm or remove them; each makes a place. When a
    client fills the places again with sources that you do not want, lock it out (below) and look at what it was told.
- **Connecting.** Streamable HTTP, `POST` only, JSON answers, no session: the protocol version `2026-07-28` and the older ones with a
  handshake (`2025-11-25`). One request for each connection: every answer says `Connection: close`. The client sends one header:

  ```json
  {"mcpServers": {"the-brain-operator": {"type": "http", "url": "http://127.0.0.1:8082/mcp", "headers": {"Authorization": "Bearer <the content of operator_mcp_token>"}}}}
  ```

- **Where the client runs.** On the operator's machine or in the internal network, where the listener can be reached. A client that runs
  on somebody else's servers cannot reach it, and the listener is not for the internet. **A client needs no way to the console's port,** so a proxy or a policy
  of the network should give it none: see "Whoever reaches the console's port" below.
- **What leaves.** The client sends what a tool answers to the provider of its model: names of sources, their settings and addresses, names and external ids of
  collections, the names of operator identities that are asked for, names of the database's roles, login users and objects, names of
  adapters, error classes, counts, times, among them when a credential was stored (`stored_at`, of a source and of a request), the revision ids of stalled items, and of the requests who confirmed or rejected each. `check_database_roles` tells the provider how the
  database's users are called, and some can be persons. It also names objects of the whole database, outside the platform's schema too, says what weakens it (extra
  attributes, rights given to a user by name), and answers for each `prefix` in the same PostgreSQL. No password is among it. The name and the external id of
  a collection can be the address of a site or the name of a person, for a personal space. The counts of `list_gaps` include items that nobody may see: they are for
  operators, not for users. If that must not
  leave, do not connect a client.
- **Secrets.** A credential that was entered in the console, or that is kept in a file, is never in an answer; its name is. **A secret that
  somebody wrote into an ordinary setting can be shown**, a key in an address or a header for example, and goes to that provider too. The
  console shows the same. Look through the settings before you connect a client: replace such a secret, enter the new one as a credential.
- **Never give a client the console's token.** With it a client could confirm in the console what a person must confirm, and a client keeps
  its token in a file. Each token opens its own door only: the console's is `401` at `/mcp`, and this one at `/api` and `/metrics`.
- **Both files with the same token:** `/mcp` refuses everyone and the console goes on. The log says once `operator token not usable` with
  `file` `operator_mcp_token` and `reason` `same_as_operator`. Then **replace both**: the console's token has been in a client's hands. `reason`
  `operator_unreadable`: the file `operator_token` is there and cannot be read, so the two cannot be compared.
- Everything else about the file is as in "Operator token": 32 to 4096 characters, read on every request, one warning for each state. Without
  the file the console works and `/mcp` is `401`.
- **Refusals.** `401`: no token, a wrong one, no usable file (none, empty, too short, the same as the console's), or, where the file is mounted
  alone, one that was replaced without a restart. `403`: `operator-mcp` is not in `BRAIN_OPERATOR_IDENTITIES`, or any `Origin` header is
  sent (no browser is a client); at a tool call also when the identity does not exist or is disabled. `404`: the port is the
  console's, 8081, which was the address before M13-36; the process is `python -m brain.operations`, which has no such endpoint; or a proxy before it does
  not pass `/mcp` on. **No connection at all:** `BRAIN_OPERATOR_MCP_HTTP_PORT` is not set. `405`: another method
  than `POST`. `413`: a body over 320 KiB,
  or more than 2 KiB of it are something else than the arguments of the tool (the client's name, its capabilities, the id of the request; an
  ordinary client sends a few hundred bytes there). `503`: the file of the token could not be read within 4 seconds (`reason` `slow` in the
  log, "Operator token"), which says nothing about the token: try again. Or the body did not come within `BRAIN_OPERATOR_TIMEOUT_SECONDS`,
  or 16 requests with the token are under way (from before the body to the end of the answer),
  or it is a body of more than 8 KiB while four of those are under way, or its turn did not come within that time ("Large bodies take turns" below).
  **The connection ends without an answer:** the call was too large, the server was busy, or it was refused, each of them before all of the call was
  read. A server that answers early closes the connection, and a client that is still sending can lose the answer: it did with bodies of 50 KB and
  more, never with 3 KB, so `list_sources` tells whether the token is good. Or all 64 connections were taken (below). **For a call that changes something,
  look at the source before you call again.**
- **Errors of a tool:** `unknown_tool`, `invalid` with the name of the argument, the console API's own `not_found`, `invalid`, `busy` and
  `old_server` (as JSON, "Console API"; a tool that changes something has those of "Console writes" and the three above),
  `rate_limited <seconds>` and `unavailable`. After `unavailable` from a tool that changes something nobody knows whether it was done.
- **Limits,** for all clients together, counted in the console's process and begun anew with it: 120 calls a minute and 4 at once; of these 10 a
  minute that change something or ask for it, and 30 added sources an hour. In the database: 30 requests an hour (`too_many_requests`), and for each
  source one test that is not finished (`already_waiting`). **`disable_source` is held back by none of them.** It has places of its own: one
  call for each source, two at once over all, and ten that wait. None of the limits counts the console's page or its API, so a person can
  switch a source off while a client uses all of its own. The page also needs database connections: the call that works and two `disable_source` can
  each hold one until `BRAIN_OPERATOR_TIMEOUT_SECONDS`, and a `list_gaps` beside them with a larger `timeout_seconds` for up to 120 seconds,
  so keep `BRAIN_DATABASE_POOL_MAX` over 4 (default 10).
- **One call works at a time,** in the order in which they came, and the next begins after a pause as long as the last one took, of at most a
  second. So a client that calls the tools in a loop leaves most of the time to the person at the page. A call whose turn has not come within
  `BRAIN_OPERATOR_TIMEOUT_SECONDS` gets `rate_limited 1`, and nothing was done. `disable_source`, the list of the tools and the page have no
  turn. `list_gaps` has one of its own beside that of the others, since it can read for up to 120 seconds: a second one waits for the first.
  A call that waits keeps its place among the 4 at once, so four `list_gaps` refuse the other tools but `disable_source` meanwhile.
- **Large bodies take turns before they are parsed,** since a parse holds back the page too, and it comes before any limit sees the call. Of the
  bodies of more than 8 KiB one is parsed at a time, in the order in which they came, with a pause as after a call. Its turn is over when its
  tool begins, and then the call waits for its turn among the calls. At most four are held at once, from the end of their
  reading to the end of their answers; a fifth is `503` at once, and nothing was done: send it again after a second. A body whose client has
  left before its turn is not parsed. The tools without settings send less than 8 KiB and wait for none of this, `disable_source` among them.
  **What this does not hold back:** a client that sends without a pause on many connections still takes some of the page's time. In the
  measurements a person's switching off then took under a second in the middle, and up to a few seconds on a machine that other work filled.
  **If it takes long or ends with an error, look whether the source is off. If it is not, switch it off with the command below,** which needs
  nothing of the console. An empty token file ("Off, at once" below) ends the reading of bodies: the token is looked at before a body is read.
- **At most 64 connections are open at the port of `/mcp`.** One more is closed at once, without an answer, and the log says
  `operator mcp connections refused`, at most once a minute. A connection that has not sent the head of its request within 10 seconds is
  closed. **What that leaves:** the 16 places of requests need a good token, the 64 need none. One silent connection every 0.16 seconds is enough
  to keep them all, and then no client gets through. The page goes on, and a person switches sources off as always. A proxy can bound
  the connections of each client. Such a client also fills the log, with a record for each request, hundreds to some thousands a second, so let what keeps the
  logs rotate them (Kubernetes does; Docker's default `json-file` does not unless it is told).
- **The port of `/mcp` reads little before the token is looked at** (`brain.core.http_reads`), since the page waits while a request is parsed:
  2 KiB at a time, a head of at most about 16 KiB and 100 lines (more is `400`), and some 10 KiB of a body. The rest is read as the server
  asks for it, which it does only for the right token. A call with 300 KB takes a tenth of a second longer for it.
- **Whoever reaches the console's port, 8081, can stop the page by opening connections without end,** without a token. The server cannot tell a person from anybody else there, so it has no bound. A person's request can then wait for a minute and more and end with an error, `503`
  with a good token too. The page comes back by itself within about half a minute once they stop. Who may reach that port is for the network
  or a proxy that bounds the connections of each client and takes the whole request before it passes it on
  (deploy/README.md, "A proxy in front of the console and the operator MCP server"). The command below switched a source off meanwhile.
- **A command switches a source off without the console,** also when the page does not answer: `python -m brain.worker.onboard disable NAME`
  ("Source onboarding", with the line for the Compose stack).
- **A client that does not read its answers** holds its places, of the 16, without a limit of time. That blocks `/mcp` for every client, not the
  console. Four such answers to large bodies are enough to keep out every large call of the others. Disabling the identity refuses the next
  call but frees no place that is held. A restart of the console does, and it ends the
  page's connections and every call under way too, a connection test included. A proxy can bound it (deploy/README.md, "A proxy in front of the
  console and the operator MCP server").
- **A client that leaves.** Its statement in PostgreSQL is cancelled, and its places (of the 16, of the 4 calls at once, the one of the
  long `list_gaps`) and its database connection are free when the statement has ended there, usually at once. When the server does not
  answer the cancel request, the connection is closed after a few seconds. **Such a lost statement can go on until its time limit**, whatever closed the
  connection, a restart of PostgreSQL too. So it holds one of the 4 for that limit and 1 second more: 11 seconds by default, 121 for the longest
  `list_gaps`. Four of them hold back every tool but `disable_source` for that time (`rate_limited 1`); a lost `disable_source` takes one of its
  own two places. The console page goes on working.
- **A client that leaves while it changes something.** Cancelled before the commit, nothing is written; during the commit the change is there as a
  whole or not at all. The server cannot say which, and never repeats it by itself; the call keeps its place in the limits in time. The record
  `tool call` says `cancelled`. The console's record beside it is `console write` when the change is there. `console write not stored` with
  `CancelledError`, or no such record, says nothing of it: look with `list_sources`, or in the console.
- **A long `list_gaps` is one for both doors,** a lost one too: while a client has one, a person who asks the console's API for one gets `busy`.
  A second one of a client waits for the turn of the first ("One call works at a time"), and gets `busy` when that one was lost or the page has one.
- **A stop while PostgreSQL does not answer:** a call over `/mcp` that is under way can hold the end of the console for its whole 9 seconds. It then ends with
  exit code 1 and `console_crashed` with `StopTimeout` in the log. A change that is cut there is stored as a whole or not at all, and nobody
  knows which: look with `list_sources` or in the console.
- In the older protocol version (`2025-11-25`) a call whose client has gone ends at its time limit, not at once.
- **No name is checked.** The server does not look at the `Host` header; the token protects it. A proxy is the place to refuse a name.
- **Locking the client out:** `uv run python -m brain.operations.operator_identity disable operator-mcp` refuses every tool call from the next
  one on; emptying the file refuses everything. A change that was let in before can still be stored for as long as
  `BRAIN_OPERATOR_TIMEOUT_SECONDS`. The console's identity is another one. **What was asked for before that is another matter:** see "Switching the
  client off" under "Testing a source".
- **Logs.** One record for each call, `tool call`, with the tool, the outcome, `channel` `mcp` and the id of the source when it is about one; no
  argument, name or setting. The console's records of a change (`console write`, `console write refused`, `console write not stored`) say with
  `channel` whether it came from the page (`console`) or from a client (`mcp`). What becomes of a request is in `operator request`, with its number and
  the `event`: `asked`, `withdrawn`, `confirmed`, `rejected`, `started`, `step`, `ended` (with the code) or `lost`; `confirmed` and `rejected` name who
  decided, and `step` the operator in whose name it was done. A refused token or
  identity is `operator refused` with `door` `mcp` or `console`. **A proxy before it must not log bodies.**
- **For a developer: every command, option, route and action has a line** in `src/brain/operations/operator_tools_policy.py`. A new one
  without a line, or a line for one that is gone, fails `tests/operations/test_operator_parity.py`. The line names the tool that does it or the
  item that will bring it; the reasons why something is not done over MCP are a closed list (`docs/work/M13-plan.md`).

### Testing a source (M13-29)

The client looks at the source with `get_source`, asks with `test_source` and the `settings_digest` that it got, and reads with `get_request` how it
went, a few seconds later. The test reads the first items of the source with its credentials and stores nothing, as the button "Test
connection" does. The console's process carries it out, one after the other, by itself: there is nothing to switch on.

- **A source whose settings nobody has confirmed waits for a person** (M13-18), since a test sends the credential to the address in the settings.
  The request is `waiting` for up to 24 hours, then it is `expired`. At most 20 wait at a time (`too_many_requests`), and one for each
  source (`already_waiting`). A person finds it under "Requests" in the console, sees the settings, and confirms or rejects it.
  - **Who can confirm or reject:** a person in the console, never a client: with the token of `/mcp` it is refused.
  - **Confirming confirms the settings too,** those on the screen and no others: when the source, its approval, a stored credential or the
    request has changed since, it is `changed`, and nothing is confirmed. From then on the test is done in the name of who confirmed it.
  - **While the client is switched off, nobody can confirm what it asked for** (`asker_off`). Rejecting works.
- **The settings are those that the client looked at.** When they, or a schedule, were changed before the test read them, it ends with `changed`. Look again and
  ask again.
- **A person goes first.** When somebody tests a connection in the console, a client's test that is at work is stopped and ends with `gave_way`; ask
  again. The same when a person confirms a request, at once, or within a minute when that was in another process of the console. The other way
  round the client's test waits, up to 5 minutes, then it ends with `busy`. **A test that a person confirmed gives way to nobody:** meanwhile
  "Test connection" is `503`. It waits for a person's test as a client's does, and in the queue it goes before those that nobody confirmed.
- **The states** of a request:

  | `state` | Meaning |
  |---|---|
  | `waiting` | a person has to confirm it, under "Requests" in the console |
  | `queued` | it will be carried out. When the console does not run, that is after its next start |
  | `running` | it is being carried out, or the console was killed less than five minutes ago |
  | `done`, `failed` | it has ended. `failed_code` says why it failed, and `result` what became of each step, with the report of a test |
  | `rejected`, `withdrawn` | a person rejected it, or the client took it back. Nothing was done |
  | `expired` | it waited, or was in the queue, for 24 hours. Nothing was done, and nothing will be |
  | `lost` | the process that carried it out has stopped, and nobody knows what was done. Or it was in the queue and was ended there, because the client was switched off (below): then nothing was done |

- **`failed_code` of a test:** `test_failed` (the test ran, and its report says which call failed and why), `changed`, `removed`, `gave_way`, `busy`,
  `stopped` (the console was stopped, it stood still for too long, or the request was ended because somebody switched off what it is for), `not_allowed` (the identity in whose name it is done, the client's or that of the person who confirmed it, was disabled or is not listed any more),
  `credential_entry_off` (the directory of the entered credentials cannot be read), `unavailable` (PostgreSQL did not answer), `invalid` (this version
  does not know the request) and `error` (the platform made a mistake; the log has the class of the error).
- **`lost`: what to do.** Nothing repeats it. A test changes nothing, so ask for another one; the lost one is not in its way. It happens when the
  console was killed during a test, or stopped while a connector did not end. Until the lease of the request is over, up to five minutes, it is still
  shown as `running`, and a new test of that source is `already_waiting`.
- **An orderly stop of the console** ends a test that is at work with `stopped`. What is in the queue stays there for the next start.
- **A connection test that a client asked for goes on when its source is edited, removed or switched off, or its approval is taken away,**
  with the credential and the address that it began with, until it ends, up to its `timeout_seconds`, 15 minutes at most. To end it: "Test
  connection" of any source on the page, at once, or disable `operator-mcp`, within about two minutes. **One that a person confirmed** gives
  way to nobody and does not end with `operator-mcp`: it ends within about two minutes when the operator who confirmed it is disabled
  ("How to stop a confirmed request"), and not when the source is switched off. A set-up whose
  later step would switch the source on, or approve its credentials, is ended by switching off, or by taking the approval away.
- **Switching the client off** with `operator_identity disable operator-mcp`:
  - a test that is at work ends within about two minutes, with `not_allowed`, or with `stopped` when the identity was enabled again meanwhile;
  - one in the queue is ended at once, and shown as `lost`. It is not carried out, also when the identity is enabled again;
  - one that waits for a person stays, and nobody can confirm it while the client is off;
  - one that a person has confirmed goes on ("How to stop a confirmed request");
  - with its name taken off `BRAIN_OPERATOR_IDENTITIES` instead, which needs a restart, one in the queue ends with `not_allowed` at its turn;
  - **taking the token away alone stops no request.** Disable the identity as well;
  - **for what the worker and the runner carry out** (the eight above) disabling is the way too: what a client asked for, and nobody had to
    confirm, is not carried out once the client is disabled, and what a person has confirmed goes on. Taking its name off
    `BRAIN_OPERATOR_IDENTITIES` alone does not stop these two processes.
- **After a restore of the database** the queue of the backup is there again: `python -m brain.operations.decisions sources-off` empties it before
  anything is started ("After a restore of the database" in [deploy/README.md](../deploy/README.md)).
- **Without the rights** of the role `brain_console` for `operator_requests` (an upgrade without `database_roles apply`) these five tools are
  `unavailable`, and the log has `operator request loop` with `InsufficientPrivilege` every 30 seconds. Everything else works.

### Setting up a source (M13-39)

A client that added a source asks with `set_up_source` for what a person has to do next, and **one confirmation in the console sets the source
up.** It tells the person the number of the request, and reads with `get_request` what became of it.

1. **The client asks** with the `settings_digest` that it got. `credentials` names fields, each written in the settings as `console:<field>`;
   `approve` names every credential that the settings name, no more and no fewer; a name that is the platform's own is `invalid`. When this server has
   no directory for entered credentials, `credentials` is `credential_entry_off`. Nothing is stored by asking. A request with more than a
   test waits for a person, as a test of settings that nobody has confirmed does ("Testing a source" for the 24 hours and the bounds).
2. **A person opens it** under "Requests", types the credential there and stores it, and confirms. **The value is never given to the client or
   its model.** Confirming looks again that each field of the request is stored (`not_ready`, or `credential_entry_off`), and it confirms the
   settings on the screen, as for a test.
3. **The console carries the steps out** one after the other, in the name of who confirmed. `credentials` stores nothing: it looks that the
   files are there. `approve` and `enable` are the page's, with the digest of the request; their records have the number of the request and
   `channel` `mcp`. The first step that does not work ends the request: what was done stays done, the rest is `not_started`.

- **`failed_code` of a set-up**, besides those of a test: `changed` (the settings or a schedule are others), `changed_since` (the source was
  changed after the confirmation, also when it was changed back: a person's edit, or switching off a source that was on), `not_ready` (a
  credential is not stored, or is being stored), `credential_entry_off`, `invalid` (a name has become the platform's own), `removed`,
  `not_allowed`, `stopped` and `unavailable` (the step is `unknown`: nobody knows whether it was done). Ask again for what is left; a step
  that is done already changes nothing.
- **A request that a person rejects leaves a credential that was typed for it stored,** and unapproved: nothing reads it. A person removes
  it with the source, or stores another.
- **A request with `lost`** says nothing about its steps. Look at the source, and ask again.

### On, off and a new token in the Compose stack (M13-23)

`up` starts the stack with this server off: `secrets/operator_mcp_token` is there and empty, and the identity `operator-mcp` does not exist.
`up`, `make-dev-secrets.sh` and an upgrade leave it so, and never touch a token or an identity that you made. The stack has to be up for the
commands of the identity; on one that is not, they end with an error and change nothing.

1. **On.** Write a token of its own into the file, never the console's, and make the identity. Neither needs a restart:

   ```bash
   openssl rand -hex 32 >secrets/operator_mcp_token
   BRAIN_UID=$(id -u) docker compose run --rm --no-deps operator-mcp-identity
   BRAIN_UID=$(id -u) docker compose run --rm --no-deps operator-mcp-identity python -m brain.operations.operator_identity show operator-mcp
   ```

   The last line has to say `state: enabled`, `principals: 0`, `sources: 0` and `listed: true`.
2. **The client.** Its address is `http://127.0.0.1:8082/mcp` and its one header `Authorization: Bearer <the content of secrets/operator_mcp_token>`,
   as in "Connecting" above. Keep the token in a file that only the client's user can read, or in the client's own store for secrets: not on a
   command line, where every process of the machine sees it, and not in a file that is shared or committed. The first call is `list_sources`.
3. **When it is refused.** `401`: the token, "Refusals" above has each reason. `403`: the identity (`show` above), or the client sends an
   `Origin` header. `404`: another process answers there, or the address is the old one, port 8081. No connection at all: the console does not run, or
   its `BRAIN_OPERATOR_MCP_HTTP_PORT` is not set, as in a stack from before M13-36.
4. **A new token.** Write it in place, then give it to the client. The one before it is refused at once:

   ```bash
   openssl rand -hex 32 >secrets/operator_mcp_token
   ```

   Compose mounts the file itself. After an editor, `mv`, `rm` with `make-dev-secrets.sh`, or anything else that puts another file in its place,
   the console keeps the old file, and **the old token works, whatever the new file says and also after an `up`,** until a restart, which ends the page's connections and every call under way, a connection test included:

   ```bash
   docker compose restart console
   ```

   When both files held the same token, replace both ("Rotate the token" under "Dev stack" for the console's).
5. **Off, at once,** from the client's next call on:

   ```bash
   BRAIN_UID=$(id -u) docker compose run --rm --no-deps operator-mcp-identity python -m brain.operations.operator_identity disable operator-mcp
   ```

   This refuses the tool calls. It does not stop the reading of bodies: a client that floods goes on taking some of the page's time. A connection
   test that the client asked for and that is at work ends within about two minutes. One in the queue is ended by the command itself: nobody carries it
   out, also when you enable the identity again. One that waits for a person cannot be confirmed while the client is off; one that a
   person has confirmed goes on ("How to stop a confirmed request").

   It is the same for what the worker and the request runner carry out: what the client asked for and nobody had to confirm is not carried
   out either, and what a person has confirmed goes on. Taking the name off `BRAIN_OPERATOR_IDENTITIES` alone does not stop those two
   processes.

   For good, and against a client that floods: empty the file as well, in place. Everything is `401` then, `initialize` too, and no body is read
   any more, from the next request on. This alone stops no request that was asked for before, so disable the identity too:

   ```bash
   truncate -s 0 secrets/operator_mcp_token
   ```

   **Only if the console still has this file.** When it was replaced or deleted at any time since the console started, or you do not know, the
   old token still works after this: also run the restart under 4.

   The console and its token go on working in each case. An identity that was disabled stays so, also after an `up`, and the first command under
   "On" refuses it with exit 3: somebody locked it out. The way back is a command of its own. **If the token
   leaked, write a new one first,** as under 4: `enable` lets in whoever has the one in the file. **Then, before `enable`, reject every request that waits under Requests:** the
   server cannot tell his requests from yours, and after `enable` they could be confirmed again. **And look through what he can have changed,**
   in the console: the sources that nobody has confirmed, those that were switched off or lost their approval, and the schedules of all. The
   server cannot tell what he did from what your own client did; the records with `channel` `mcp` have the time and the source. **Look only
   `BRAIN_OPERATOR_TIMEOUT_SECONDS` (10 s by default) after the `disable`, or after a restart of the console:** a change that was let in
   before it and waits for a lock is still stored.

   ```bash
   BRAIN_UID=$(id -u) docker compose run --rm --no-deps operator-mcp-identity python -m brain.operations.operator_identity enable operator-mcp
   ```

   **A lock-out lasts as long as the database volume,** as for the console ("Dev stack"): after `down -v` the token is still in the file, and the
   one-shot makes an enabled identity again. If the token leaked, replace it first.
6. **What the client sees** goes to the provider of its model: "What leaves" and "Secrets" above.

`scripts/dev/smoke-operator-mcp.sh` runs these commands on the running stack, with synthetic data, and leaves the server off as it was. It
refuses, and changes nothing, when somebody has switched it on.

Tests: `uv run pytest tests/operations/test_mcp_*.py tests/operations/test_draft_bounds.py tests/operations/test_operator_parity.py tests/worker/test_console_mcp*.py tests/worker/test_console_ports*.py tests/core/test_http_reads.py` needs PostgreSQL.
`uv run pytest tests/operations/test_request_tools.py tests/operations/test_request_answers.py tests/operations/test_request_performer.py tests/operations/test_request_quiet.py tests/operations/test_request_confirm.py tests/operations/test_request_decisions.py tests/operations/test_request_place.py tests/operations/test_off_ends_requests.py tests/operations/test_off_ends_requests_commands.py tests/worker/test_off_ends_requests.py tests/worker/test_console_requests.py tests/worker/test_console_confirm.py`
are those of the requests, and need PostgreSQL; the last two need the `BRAIN_TEST_S3_*` variables too, and the last one Chrome.
`uv run pytest tests/operations/test_manifests_operator_mcp.py` needs nothing; it holds the commands above to those of the script.
`uv run pytest tests/operations/test_mcp_jobs.py tests/operations/test_request_jobs.py` are those of the eight tools, and need PostgreSQL,
the object store and OpenSearch.

## Console API (M13-5, M13-6)

The console process ("Operator console", above) serves these routes: `create_operator_app(..., connector_types=...)` adds them. The reads:

| Route | Answer |
|---|---|
| `GET /api/sources` | Every source, removed ones too, with its state, next runs, credential state and latest runs. The settings of a removed source are not read: `settings_digest` is null and `credential_state` is `outdated` |
| `GET /api/sources/{id}` | One source with its settings, references, the names that its approval holds (`approved_names`), what to look at in them (`review`) and newest 50 runs; 404 for any other value |
| `GET /api/gaps` | The object of `gaps --json` in pages, each source with its `id`. Query: `source` (an id), `only_gaps` (`true` or `false`), `after`, `limit` (1 to 500 collections, default 100), `timeout_seconds` (1 to 120) |
| `GET /api/collections` | The object of `retire list --json`. Query: `source` (required), `after` (an external id), `limit` (1 to 1000, default 100) |
| `GET /api/collection` | The object of `retire show --json`. Query: `source` and `collection` (an external id), both required |
| `GET /api/operator` | The object of `operator_identity show --json`. Query: `name` (required) |
| `GET /api/database-roles` | `prefix`, `differences` (the lines of `database_roles check`) and `total`. Query: `prefix` (default `brain`) |
| `GET /api/requests` | The requests of clients, the newest first, without what their steps say. Query: `state`, `before` (a number), `limit` (1 to 100, default 50) |
| `GET /api/requests/{number}` | One request with its steps, its result and, while it waits, all that a person looks at before confirming it |
| `GET /api/stalls` | The extraction stalls: `source`, `revision_id`, `reason`, `extractor`, `attempts`, `first_at`, `last_at`. Query: `source` (an id), `after` (a revision id), `limit` (1 to 500, default 100) |

- **The two of the requests (M13-29)** are for the page and the tools alike. Their JSON is "The contract" in `docs/work/M13-18.md`. `POST /api/requests` and
  `POST /api/requests/{number}/withdraw` are for the operator MCP server alone: with the console's token they are 403.
  `POST /api/requests/{number}/confirm` and `/reject` (M13-18) are for the console alone: at the port of `/mcp` they are 403. The body of `confirm` is
  what the person was shown: `shown_digest` (`settings_digest`), `shown_state` (`source_state`), both null for a request about no source, and
  `asked_at`; that of `reject` is `{}`. 409 is `changed`, `asker_off`, `removed`, `already_decided` or `expired`.
- **The other six (M13-20)**, from `/api/gaps` on, are the reads of four commands and of the query of "Extraction stalls", for the tools of the operator MCP server;
  the page has no view of them. The bodies are ASCII: any other character of a name is written with an escape.
  - **Pages.** A page ends at `limit` or before it would pass 256 KiB, never without one row. `next` is null, or what to give as `after`
    with the same query. **Each page is a snapshot of its own**, so two pages can be of two states of the catalog. The list of
    `differences` has no pages: past 256 KiB it is cut, and `total` is larger than its length.
  - **A source that is removed between two pages of `/api/gaps`:** no row of another source is lost or given twice; what was left of the
    removed one is not shown, as in the report without a name. With `source` the walk goes on through it.
  - **Refusals** are `{"error": {"code", "field", "message"}}`: 404 `not_found` with the field `source`, `collection` or `name`; 422 `invalid`
    with the field, or null for a key that the route does not have; 409 `busy` and `old_server` (before PostgreSQL 16). All but `busy` come after the operator check.
  - **`timeout_seconds`** replaces `BRAIN_OPERATOR_TIMEOUT_SECONDS` for that one read. Above the setting it is a long read, and one runs at a
    time in the process; the next is 409 `busy` at once. After a 503 ask for one `source`, a smaller `limit` or more time: the whole of a source is
    counted for each page, so a small `limit` helps only where there are many sources.
  - **The Compose stack** has one database user and none of the six roles, so `/api/database-roles` says of each that it does not exist.
  - The address holds names (`source`, `name`, an external id). The platform logs the route alone; a proxy before it must not log queries.

- `python -m brain.operations` passes no types and keeps its two routes. The JSON is in `docs/work/M13-9.md` (decisions 23 and 24), and the tests check every answer against it.
- **Who may call them.** Operators only, through the same check as `/metrics`: the same 401, 403 and 503, and
  `BRAIN_OPERATOR_TIMEOUT_SECONDS` bounds the catalog read. The 404 is given only after the check. Nothing is cached.
- **Names, never values.** A credential entered in the console is shown as `console:<field>`, a reserved name that is not the
  source's own as `console:(not usable)`, and a file the operator placed by its name.
- **Settings the catalog would refuse** can only be in a row written with SQL. A value under a `*_ref` key that is no secret name,
  and any value under a key such as `password`, is shown as null.
- **A pasted credential** under a `*_ref` key has the form of a name when it holds only letters, digits, `_`, `.` and `-`. Adding or
  editing a source, by the command below too, refuses a name that looks like a credential (M12-40): over 64 characters; a part
  between `_`, `.` and `-` of 16 or more characters that are not letters of one case; 20 or more characters with a lower-case letter,
  an upper-case letter and a digit; or a UUID that stands by itself between `_`, `.` or `-` or at an end of the name (M12-54), as in a token that is a short prefix and a UUID. Of `console:<field>` the field is judged. Name a secret file in lower-case words
  joined by `_`: a name such as `confluenceProductionToken` is refused too. **A limit:** a short token, a password made of words, a
  token of letters of one case and a token cut into short parts are still taken for a name, and operators see them. One that was stored before stays visible until
  the settings are edited, and an edit that keeps it is refused. If it was approved, it also stays in `approved_names` of `get_source` until the next
  approval or until the approval is taken away. Replace it, and rotate the credential at its source.
- **Settings that cannot be read at all** (a number of over 4300 digits, or one too large for a float) can only be written with SQL too.
  That source is listed with the credential state `outdated`, its detail is 503, and `source settings not readable` is logged with its
  id. Every other source works. It can be switched off in the list; its page does not load, so to remove it repair the row with
  SQL or send the `DELETE` by hand. Both hold although their answer is 503.
- **Credential state** is the first that applies: `not_needed`, `missing`, `outdated`, `unapproved`, `ready`. It does not say that
  a placed file exists. A platform secret's name (`database_password`) can never be approved: the state stays `unapproved`, or is
  `outdated` first when the source was approved for other settings.
- **`BRAIN_SOURCE_SECRETS_DIR` unset, unusable or too slow** (5 seconds): the routes still answer, with `credential_entry` false
  and a source with an entered credential `missing`. When it is set but could not be read, `credential directory not readable` is
  logged with the class name, and `credentials_left` of a removed source is true, since nothing proves that the files are gone.
- **Before you unset the directory, delete the files in it.** Without the setting the platform looks nowhere, so `credentials_left` is
  false although files may remain.
- **A hung directory** (a dead mount) holds one thread of the process, and later requests wait at most 5 seconds each. At shutdown a
  waiting request is answered within that time and the process then ends without waiting for the thread.

### Console writes (M13-6)

| Request | What it does |
|---|---|
| `POST /api/sources` | Adds a source, switched off |
| `POST /api/sources/check` | The body of `POST /api/sources`: refuses what adding would refuse and says what a person would have to look at (`review`); for the name of a live source of the same type it checks a change of that one. Stores nothing |
| `PUT /api/sources/{id}` | Replaces the settings and both schedules; the switch stays |
| `PUT /api/sources/{id}/credentials/{field}` | Stores a credential that the settings name as `console:<field>` |
| `POST /api/sources/{id}/approve` | Binds exactly the given names to the current settings |
| `POST /api/sources/{id}/unapprove` | Takes that approval away, whatever the settings are now; the stored values stay; repeating is no error. Ends the requests that would approve again; 503 when it could not, and the approval is gone: repeat it. The page has no button for it |
| `POST /api/sources/{id}/test` | One dry run of the settings with the given `expected_digest`, else 409 `changed`; at most 135 seconds; one at a time in the process, another one is 503. A test that a client asked for gives way to it, unless a person confirmed that one: then this is 503 |
| `POST /api/sources/{id}/enable` | Switches on the settings with the given `expected_digest`, else 409 `changed`; repeating with the `source_state` of the last answer is no error, the same body again is `changed` |
| `POST /api/sources/{id}/disable` | Switches off, whatever the settings are now; repeating is no error. Ends the requests that would switch it on; 503 when it could not, and the source is off: repeat it, a person with the command `onboard disable NAME` |
| `POST /api/sources/{id}/sync` | Queues a sync unless one waits |
| `DELETE /api/sources/{id}` | Removes the source for good, then its credential files |

- **The state that was shown** (`source_state`, M13-40). Every answer for a source has it beside `settings_digest`. An edit, a stored
  credential, an approval and a switch-on send it back as `shown_state`; every other value, and none, is 409 `changed`. It is another
  one after each edit, approval, `unapprove` and switch, also when the settings are the same again: then the stored credential can be
  one that somebody entered for another address. So take it from the last answer, never from an older one: each write answers with the
  source as it is then. A connection test does not take it. A page that was open over the update to this version has to be reloaded.
- **It takes in which credential is stored** (M13-41): it is another one after each credential that somebody stores, also when the text is
  the same, and `references` says in `stored_at` since when each is stored. So a value that somebody else has entered since you looked is
  neither approved nor sent to an address that you typed: 409 `changed`. The directory is listed for this while the source is locked, for at
  most a second; when it cannot be read then, storing a credential and approving one that was entered in the console are 409
  `credential_entry_off`, and other requests are `changed` once, until the source is read again. Switching off and removing are committed without a look. An answer whose state is not the last one
  that you got means that somebody else was there: read the source again before you go on.
- **`credential_entry_off` for a store and an approval, `changed` for an edit and a switch-on, each time,** also after you read the source
  again, with nobody else at work: the secrets volume needs more than a second to list the directory, and less than the five that reading a
  source has. A source without a credential is refused too, and an approval of references to files only is `changed`. The log of the console says `credential directory not readable` with `TimeoutError` for each. Reading it again does not
  help; make the volume faster (its server, the network, a full disk), then send the request again. Switching off goes through meanwhile.
- **"Switch off" while a secrets volume hangs.** The switch itself waits for no volume. The answer reads the directory after it is
  committed, so it can take up to five seconds more. It can also be 503: the second is for one request; requests for one source wait for
  each other, so many at once can take the time that a request has (`BRAIN_OPERATOR_TIMEOUT_SECONDS`, 10). The source may be off all
  the same. Look at it again, and switch it off once more: that does no harm, and it also ends the requests that would switch it on.
- **Settings that no person has confirmed** (`unconfirmed`, M13-28) are those that a client wrote over MCP. The answers for one source have
  `review`: from where the platform will read, who will see it, and which other sources use the same credentials. An edit, a stored
  credential, an approval, a test and a switch-on by a person confirm the settings with the digest that was sent; switching off, a sync and
  a removal do not. A schedule is nothing that is confirmed: a client can change that of every source.
  For a source with the mark these five requests also need
  `"unconfirmed_shown": true`: who sends them has shown a person, for exactly this digest, that nobody has confirmed the settings. Without
  the key, or with false, the answer is 409 `changed`. So a page that was open over an update cannot confirm what it did not show. For
  every other source the key means nothing.
- **After a 503 the outcome can be unknown.** Send the request again: a write that did happen is then refused as `changed` or
  `name_taken`, or repeating it is no error. `disable` and `DELETE` commit before their answer is read, so they hold although the
  answer is a 503. So does `unapprove`.
- **Time.** The body, the transactions of a request together, and each use of the credential directory have a limit of their own:
  `BRAIN_OPERATOR_TIMEOUT_SECONDS` for the first two, 5 seconds for the last. With the defaults the slowest write takes up to 40 seconds.
  The page waits 60 seconds for a write, 30 for a read and 150 for the connection test, so keep that setting at 15 or below.
- **A `DELETE` whose answer did not come** holds when it reached the server, and can be repeated: a second one is no error and tries
  the credential files again.
- **A volume that hangs while a credential is written** keeps the row of that one source locked, and one database connection, until
  the volume answers: its requests are 503, every other source works, and credentials of other sources cannot be stored
  meanwhile (409 `credential_entry_off`). Restarting the console ends it ("A store that hangs at a stop", above). If the connection dies
  in that moment, or the volume is a network file system, a file can appear after a removal; nothing can read it, and repeating the
  `DELETE` removes it.
- **A database session that is lost while a credential is written** (M12-62) does not free the source for a change in the console: an
  edit and an approval of it are 503 until the store has ended; `disable`, `DELETE`, a sync and the reads work. A store whose session
  was lost before the file was put in place stores nothing and is 409 `credential_entry_off`: store the credential again. The command
  below and another console process do not know of the store. So do not change and approve a source with the command while a store of
  its credential hangs: the credential typed for the old address could then be stored for the new one, and the next sync sends it there.
  On a dead path to the database a store can wait for minutes before it learns that its session is gone; restarting the console ends it.
  **After a change made while a store was hanging,** store the credential for the new address again before the source is switched on.
  First stop the console process whose store hangs, and store again only when the volume answers and that process has ended: another
  process does not wait for it, and a rename that comes late would put the credential for the old address over the new one.
- **A changed source and its credential.** Storing a credential removes an approval that is for other settings, also when the store
  then fails: approve again. A running job, or a test, that started before the change keeps the old address with the old credential.
  A credential that is stored after the change is never sent to the old address ("When a changed credential is used", below).
- A credential that the settings no longer name stays on disk, unreadable, until the source is removed.
- **A test while a secrets volume hangs** says `credential_entry_off` when the credential directory cannot be listed, and otherwise
  fails with `secret-unavailable` after 5 seconds. A source that is changed while the test reads its credential is 409 `changed`. The
  console goes on working.
- **A test of a dead file share** ends in time, but its thread stays until the share answers or the process ends.
- **A key path of the settings** (`config.sites[0].token_ref`) has at most 512 characters, by the command below too. A stored source with a
  longer one keeps working and must be shortened at its next edit.
- **An address with a user name or password in it** (`https://user:...@host`) is refused in the settings, by the command below too. So is a
  name under a `*_ref` key that looks like a credential ("A pasted credential", above). Under any other key a pasted secret is not
  found: operators see it, so remove it and rotate it at its source.
- **Log.** `console write` (action, source id, changed or not) after each commit, `console write refused` with the code, `console write
  not stored` when an audit record of onboarding came from a transaction that was then not committed, and `outdated approval removed`.
- **Database rights** of the process (M12-11): `SELECT` on what `/metrics` and the dry run read, `INSERT` and `UPDATE` on `sources`, `INSERT`,
  `UPDATE` and `DELETE` on `source_secret_bindings`, `INSERT` on `jobs`.

## Source onboarding

**Before a source with real content:** no real source system has been tried; connecting one is a decision of whoever runs the
installation. **A text that was cleaned at the source stays readable here until a sync has brought the new one.** What is made sure is
narrower: a reader whom a read of an item's permissions **newly names** gets its text only if the source still gave that text after the
read (M12-100), and, where the read does not say that it was true at one moment, only if two reads in a row name him (M12-104).

**Known cases that this does not cover.** The list is of the most important ones and not complete; the work files named, with
`docs/work/M12-106.md` and `docs/work/M12-118.md`, have the rest:

- **Somebody who joins a group or team that the item names already** is not new to the platform, and sees the stored text until the
  next sync that succeeds, also when something was taken out of it before he joined (`docs/work/M12-100.md`, "Out"). After a rewritten
  Git history that can last until a reconcile has reached the item ("A GitHub history that was rewritten"). So when something
  confidential is taken out at the source, run a sync, or a reconcile after a rewritten history, and see that it succeeded before
  anybody is added to such a group.
- **A withdrawal that a mixed read hides:** who lost an item, and is still named by a read that was put together while rights changed
  again, keeps it until the next reconcile that reads it unmixed (`docs/work/M12-104.md`, decision 3).
- **Changes within the two reads,** seconds apart: a level of rights that is closed and opened again, or an item that is moved
  (`docs/work/M12-104.md`, decision 1).
- **A content that comes back unseen** between two reads, on a source whose revision is a hash of the content (`docs/work/M12-100.md`,
  follow-ups).
- **A title or link that changes without a new revision** is not always asked about, so a new reader can see the former one
  (`docs/work/M12-100.md`, amendment 3, point 15).
- **Earlier revisions** open to whoever joins a group that could read them then. Those stored by a version of the platform before
  M12-100 and M12-104 keep the readers recorded for them (`docs/work/M10-17.md`, decision 6); to be rid of these, start with a new
  installation or remove the copies ("Removing an earlier revision").

A source is added with `python -m brain.worker.onboard` (M12-8). Write a definition file (TOML, at most 64 KiB):

```toml
name = "team-wiki"
connector_type = "confluence"          # a registered type: confluence, confluencecloud, files, github, jira, jiracloud, web
schedule = "*/30 * * * *"              # optional: five-field cron, UTC
reconcile_schedule = "0 2 * * *"       # optional; without it, permission evidence runs out

[config]                               # the connector's own settings; no secret values, only names
base_url = "https://wiki.example.org"
token_ref = "team_wiki_token"          # the name of a file in BRAIN_SECRETS_DIR
spaces = ["TEAM"]
```

```bash
uv run python -m brain.worker.onboard check wiki.toml                 # validate; writes nothing
uv run python -m brain.worker.onboard add wiki.toml                   # create the source, disabled; prints the digest
uv run python -m brain.worker.onboard show team-wiki                  # digest, state, referenced names and their places, when a credential was stored, binding
uv run python -m brain.worker.onboard bind team-wiki --digest D --secret team_wiki_token   # exactly these names
uv run python -m brain.worker.onboard bind team-wiki --digest D --source-state S --secret ui.ID.token   # one entered in the console
uv run python -m brain.worker.onboard dry-run team-wiki               # drive the connector once; prints counts
uv run python -m brain.worker.onboard enable team-wiki                # switch it on
uv run python -m brain.worker.onboard update team-wiki wiki.toml      # new configuration or schedules
uv run python -m brain.worker.onboard unbind team-wiki                # its connector reads no secret from the next job on
uv run python -m brain.worker.onboard disable team-wiki               # switch it off, the emergency stop
```

- **Who can run it.** Whoever has the deployment's settings and the database password: it has no login. Anyone who can run it decides
  which secret files a source's connector reads.
- **Run it with the worker's settings and secrets directory.** `BRAIN_EMBEDDINGS_CREDENTIAL_REF` and `BRAIN_FETCH_ALLOW` must be the
  worker's exact values: the refusal of the embeddings credential follows the first, and the egress of a dry run follows the tool's own
  `BRAIN_FETCH_ALLOW`, not the worker's. For a dry run the same holds for `BRAIN_LOCAL_ROOTS` (file shares), `BRAIN_GIT_MIRROR_DIR` (GitHub:
  the dry run fills the source's mirror there), `BRAIN_SOURCE_SECRETS_DIR` and the other `BRAIN_FETCH_*` settings.
- **`update` voids the binding** when the configuration changed: the source stays enabled, and from the next job on its connector reads
  no secret until you bind again with the new digest. A change of only the schedules keeps the binding.
- **`bind`** takes the digest that `add`, `update` or `show` printed, so it binds only what you reviewed. A platform secret (the database
  password, a content store key, the embeddings credential and so on) is refused by name, in a definition too.
- **A credential that was entered in the console** (`ui.<id>.<field>`) is bound only with `--source-state`, the `source_state` that `show`
  prints (M13-40); for a file in `BRAIN_SECRETS_DIR` it can be left out, and is compared when it is there. When somebody has changed
  the source since, also there and back again, `bind` is refused: run `show` again. `show` has a `note` while such a credential is not
  approved for the settings: when you do not know for which address it was entered, enter it again in the console first.
  `stored` says when each was stored that somebody entered in the console, one that the settings do not name too, or null. `source_state`
  is another one after each such store (M13-41), so `bind` is refused when somebody has entered another value since `show`. When the tool
  cannot read `BRAIN_SOURCE_SECRETS_DIR`, `show` says so in place of the times, and `bind` of such a credential is refused with
  `credential_entry_off`; a file in `BRAIN_SECRETS_DIR` is bound all the same.
- **`enable`** needs a binding that is current and covers every referenced name. The dry run is advisory: `enable` does not ask for it.
- **`disable` is the emergency stop** (M13-35). It asks nothing back and has no option but `--json`, and it needs the database alone: no
  console, no MCP server, no worker. It works for every source that is not removed, also for one whose settings cannot be read. In the
  Compose stack:

  ```bash
  BRAIN_UID=$(id -u) docker compose run --rm --no-deps operator-identity python -m brain.worker.onboard disable team-wiki
  ```

  - **The source is off when the command has ended with exit code 0, and only then.** `changed` says whether it was on before. 3 is a name
    that no source has, or a removed source, and 2 a line that it does not understand: nothing was done. After 1 run it again: that does no
    harm, and `changed` says whether the source was still on. With "its requests were not ended" the source is off, and a request goes on that
    would switch it on again.
  - It ends every request in the queue or under way that would switch the source on, and `unbind` those that would approve its credentials
    ("How to stop a confirmed request"). No other one ends with it.
  - Quote a name with blanks. Before one that begins with `-` put `--`: `python -m brain.worker.onboard disable -- -h`. It has no `--help`.
  - Readers no longer find its content, and it gets no further job. A job that runs goes on to its end.
  - **When somebody holds the source,** for example a console that stands still in the middle of a write, the command waits as long as that
    takes. When it has waited for 10 seconds it says so on stderr: restart the console (`docker compose restart console`), which frees
    the source, and the command goes on by itself. Ended with Ctrl+C while it waits it gives exit code 1, and the source is still on,
    unless it was just being stored: run it again.
  - **When the page stood still, restart the console in any case and run the command once more.** When it goes on, the console can still carry
    out a "Switch on" that somebody had clicked before. `changed` says whether the source had been switched on again.
  - **`python -m brain.operations.onboard` is not a command.** Whatever stands behind it, it does nothing, says so and ends with 2.
- **Settings that nobody has confirmed** (M13-28): those that a client wrote over MCP. For such a source
  `show` also prints `unconfirmed: true`, the settings and each of the two schedules as one line of JSON, and `review`, one line of JSON for each entry: `addresses` (from
  where the platform will read; `understood: false` comes first), `access` (who will see the content) and `credentials` (where each secret
  would go, and which other sources use it; `new` and `changed` need a closer look). Read them, then give the digest that `show` printed:
  `dry-run team-wiki --digest D`, `enable team-wiki --digest D`. Without `--digest` both are refused, and with another digest than that of
  the settings of now too. The first command that goes through confirms the settings. **The digest is of the settings alone:** a client can change
  the schedules at any time, so look at them as well, but nothing holds them. For every other source `--digest` is optional.
- **When a changed credential is used** (M12-66). A job reads the credentials of its source once, before it begins, and keeps them to its
  end. So does a dry run or a connection test.
  - A file that you replace is used by the next job. The settings are looked at again after the files were read, so a job never sends a
    credential to an address that was changed before the credential was stored. When the source is changed twice in those moments, the job
    ends with `SourceChanging` and is tried again, and a dry run is refused.
  - **To take a credential away from a job that runs, change it at the source itself** (revoke the token there). Unbinding, switching off
    or removing the source, or deleting the file, reaches the next job only.
  - A token that you replace on a schedule has to be valid for longer than the longest job, since a job does not read the file again.
  - **A volume that hangs** costs a job at most 5 seconds for each look: the job goes on without the credentials of that directory, so it
    fails with `SecretUnavailable` when its connector asks for one, and is tried again. The log has `source secrets not read` with the
    source id, the number of names (`unread`) and the kind of error. Sources without a credential go on working, and so do the
    heartbeats, the stop of the worker and the console. A dead `BRAIN_SOURCE_SECRETS_DIR` does not touch credentials in
    `BRAIN_SECRETS_DIR`; a dead `BRAIN_SECRETS_DIR` ends both kinds, since the two directories are compared at each read. When the volume
    answers again, the next job works; nothing has to be restarted. Each of these jobs holds its runner for the 5 seconds, so many
    sources on a dead volume slow the others down: with two runners, twenty of them in front of a source that works cost it about 50
    seconds.
  - **A link in `BRAIN_SECRETS_DIR`** to a file whose name starts with `ui.` is refused.
- **`dry-run`** works on a disabled source too. It calls `discover`, reads one page of changes from the beginning, and reads the evidence and
  content of the first `--sample` items (default 5, at most 20) within `--timeout` seconds (default 120, at most 900). It stores nothing in
  the database, the content store or the index, and prints counts and fixed codes only, never a title, path or error text. It passes when
  no call failed and every sampled item was readable.
- **Output.** `key: value` lines on stdout, or one JSON object with `--json`; a refusal is `refused: <why>`. Log records go to stderr. Secret
  names are printed for you to review; they are never logged. A value is never printed.
- **A limit of `check`.** It applies the platform's own rules. A connector checks its settings when it runs, so use the dry run for that.
- **Exit codes.** 0 success; 2 usage; 3 refused (validation, an unknown or removed source, the enable gate); 4 the dry run did not pass;
  1 anything else, with fixed text on stderr.
- **`failed_code` of a dry run,** in the command, the console's test and the report over MCP. `failed_call` is the call that failed. A
  sampled item that could not be read is counted under `outcomes` by the same codes.

  | `failed_code` | What it means | What to do |
  |---|---|---|
  | `settings-refused` | the connector cannot read the source with these settings, by their form or because they name something the source does not have. `failed_setting` is the setting it refuses, when it knows it and the settings have it | correct that setting, or look at all of them (one may be missing), and run the dry run again |
  | `root-refused` | the local folder of a file share is not under the folders the operator allows (`BRAIN_LOCAL_ROOTS`), or is not in canonical form | name a folder under them, or have the operator list it in `BRAIN_LOCAL_ROOTS` for the process that runs the test and for the worker |
  | `secret-unavailable` | a credential could not be read | check that it is stored, and approved or bound for the current settings |
  | `fetch-refused` | the platform's network rules do not allow the address | check the address and `BRAIN_FETCH_ALLOW` |
  | `contract-violation` | the connector gave an answer the platform does not accept | report it: it is a fault of the connector |
  | `connector-error` | the connector could not read the source, for any other reason (no answer, a refused sign-in, a folder that is not there) | check that the source answers, the credential and the settings |
  | `timeout` | the dry run did not end in `--timeout` seconds | check the source, or run it with a longer `--timeout` |

### A self-hosted Jira: issues that leave while a sync reads (M06-25)

A sync of a source of type `jira` reads its search in pages of 50 issues and keeps the offset between them. If issues are deleted,
moved away or hidden from the account so that the search holds no more than that offset, the pass starts again from the beginning.

**A limit:** if the search shrinks but still holds more than the offset, issues that were not read yet move up past it, and nothing
shows that. The next pass reads those changed since 36 hours before this pass began; older changes come with a reconcile, so give
the source a `reconcile_schedule`. A self-hosted Confluence has the same limit, also where its search ends before the offset.

### A self-hosted Jira without access tokens (M06-17)

Use a personal access token (`token_ref`) where there is one: Jira Server and Data Center have them from 8.14 on. Before 8.14
there is none, and a source of type `jira` then signs in with HTTP basic:

```toml
[config]
base_url = "https://jira.example.org"
username = "brain-reader"
password_ref = "brain_jira_password"   # the name of a secret file, or console:password
projects = [{ key = "EXAMPLE" }]
```

- The settings have `token_ref`, or `username` and `password_ref`; both, one of the two alone or none is refused. A password
  goes over `https` only, also where `BRAIN_FETCH_ALLOW` allows a token without encryption. `username` is visible ASCII without
  `:`. It is an ordinary setting and is shown with the settings; the password is a secret.
- **Give it an account of its own with few rights:** read access to the projects and what the permission reads need. A password
  can do everything that its account can do.
- **A wrong password can lock the account.** One attempt of a job sends a refused password once and then nothing more, but a
  job is tried up to five times and the next scheduled run begins anew. Jira can then ask for a CAPTCHA and refuses every
  request with a password, the right one too, so a source with a wrong password can lock its account within one run. The
  worker's log has `jira refused the sign-in` with the reason `sign_in` or `sign_in_locked`; the run records only the class of
  the error. Switch the source off, sign in to Jira once in a browser with that account to lift the lock, store the right
  password, and switch the source on again.
- **Which answers end the use of the password:** a `401`; Jira's login reason header; a redirect (a sign-in page, for one);
  an answer that cannot be decoded or whose headers are too large; and a `200` that is not JSON. A network fault, a time-out,
  an answer over the size bound and a `5xx` do not: the next item is read. So a proxy or a maintenance page that answers in
  one of the first ways also ends the job, and the next one tries again.
- **Older versions.** The resources the connector reads were compared with the REST reference of Jira 8.5 and 8.13, from the
  documentation only: no installation was tried. Where a version does not give the state of a user, no user is named by name;
  groups and project roles with groups work. Content with a security level stays hidden, as with every self-hosted Jira.

### A self-hosted Confluence without access tokens (M06-18)

**Content of a Confluence before 9.1 is visible to nobody** ("Who sees a self-hosted Confluence" above): there is no list of who
may view a space. It is synced and stays hidden, whichever way the source signs in. So signing in with a password shows nothing
on such a version; personal access tokens exist from 7.9 on.

Use a token (`token_ref`) where there is one. Before 7.9 a source of type `confluence` signs in with HTTP basic:

```toml
[config]
base_url = "https://wiki.example.org"
username = "brain-reader"
password_ref = "brain_confluence_password"   # the name of a secret file, or console:password
spaces = [{ key = "EXAMPLE" }]
```

- The settings have `token_ref`, or `username` and `password_ref`; both, one of the two alone or none is refused. A password
  goes over `https` only, also where `BRAIN_FETCH_ALLOW` allows a token without encryption. `username` is visible ASCII without
  `:`. It is an ordinary setting and is shown with the settings; the password is a secret.
- **Give it an account of its own with few rights:** read access to the configured spaces. A password can do everything that
  its account can do.
- **A wrong password can lock the account.** One attempt of a job sends a refused password once and then nothing more, but a
  job is tried up to five times and the next scheduled run begins anew. After a few failures Confluence asks for a CAPTCHA and
  refuses every request with a password, the right one too, so a source with a wrong password can lock its account within one
  run. The worker's log has `confluence refused the sign-in` with the reason `sign_in` or `sign_in_locked`; the run records
  only the class of the error. Switch the source off, sign in to Confluence once in a browser with that account (or have an
  administrator reset its failed logins), store the right password, and switch the source on again.
- **Which answers end the use of the password:** a `401`; Confluence's login reason header; a redirect (a sign-in page, for
  one); an answer that cannot be decoded or whose headers are too large; and a `200` of the REST API that is not JSON. A
  network fault, a time-out, an answer over the size bound and a `5xx` do not: the next item is read. A download of an
  attachment may be any type of file, so its type never ends the use of the password.
- **Attachments** are asked for with `os_authType=basic`, without which Confluence does not read a password outside its REST
  API.
- **A page in place of an attachment.** Where a sign-in stands before the pages but not before the REST API, a download can be
  answered with the sign-in page. A download answered as `text/html` or `application/xhtml+xml`, for an attachment that
  Confluence records as another type, is an error of that item: nothing of the answer is stored and the other items are
  read. As after any other failed read, the item is in no search result and cannot be read, in an earlier revision either,
  until a reconcile or a later version reads it; the earlier revision is kept, not shown. The worker's log has
  `confluence download refused` with the reason `attachment_type`; the run records only the class of the error. With a token
  and with a password. **The limit:** for an attachment recorded as HTML, or as `application/octet-stream` (also where
  Confluence records no usable type), a sign-in page cannot be told from the file and is stored as it. Neither can a page
  whose answer has no single valid `Content-Type`. What was stored before this check stays until the attachment has a new
  version.
- **Older versions.** The resources the connector reads were compared with the REST reference of Confluence 7.4, from the
  documentation only: no installation was tried. Versions before 7.4 are not covered.

### Jira Cloud (M06-13)

A Jira in Atlassian Cloud is a source of type `jiracloud`. A self-hosted Jira (Server or Data Center) is the type `jira`.

```toml
connector_type = "jiracloud"

[config]
base_url = "https://site.example.org"    # the site, https, no path: the link that readers see
account = "brain-reader@example.org"     # the e-mail address of the account that the token belongs to
token_ref = "brain_jiracloud_token"      # the name of a secret file, or console:token
projects = [{ key = "EXAMPLE" }]
# api_base_url = "https://api.atlassian.com/ex/jira/<cloud id>"   # for a token with scopes
```

- **Where the token goes.** To `base_url`, or to `api_base_url` when the key is there: then `base_url` is only the link. A token
  with scopes is used on Atlassian's gateway, so it needs `api_base_url`. The settings review shows the address that the token
  goes to; `account` is shown like any other setting and the review never holds its value.
- **The account and its rights** (`docs/work/M06-12.md` decision 10). Give it an account of its own, used for nothing else.
  It browses the configured projects and sees every issue in them. It **administers those projects** (for their permission
  schemes and roles; without this their content stays hidden) and has **Administer Jira** (for the members of a security
  level; without this, secured issues stay hidden and the others work). A right that is taken away hides what depends on it
  at the next reconcile.
- **Use a token with read scopes only,** and so set `api_base_url`. *Administer Jira* is a wide right, and a token without
  scopes has all of the account's rights: the connector sends only `GET`, but whoever gets hold of such a token can
  administer the whole site. Which scopes the reads need has not been tried on a real site.
- **The token expires**, within a year at most. The source then fails with a sign-in error, and its content disappears from
  results once the freshness window has passed. Store the new token before that.
- **Projects that are not read** (`docs/work/M06-22.md`): archived, deleted and team-managed projects, service projects and
  product discovery projects. Such a project alone is left out: its collection and its own item stay, the item listed as
  `skipped` with the reason `project_not_read`, and the log of `discover` counts them (`projects_not_read`). The next reconcile
  removes its issues and comments, and nobody sees its item; a sync alone removes nothing. When the project can be read again,
  a reconcile brings it back.
- **What fails the whole source** with a configuration error, and deletes and renews nothing: a configured project that the site
  does not give (`404` or `410`: a wrong key, or the account may not see it), an answer about a project that is not understood,
  and no configured project that can be read. What was read before stays visible until the freshness window has passed. Correct
  `projects` or the account's rights.
- **A sync that fails with `a Jira listing could not be read to its end`** can be a pass of changes over its last page: 10,000
  pages of up to 50 issues for each project that is read. The pass keeps its checkpoint, so every later sync of this source
  fails the same way, and nothing resets it. The reconcile goes on and brings the changes at its own schedule. Look first for
  why the site pages without end. To have the sync back, remove the source (`DELETE /api/sources/{id}`, or the console) and add
  it again under a new name; its first sync starts from the beginning. The new source is approved and switched on anew, and
  until it has read the site nothing of it is found.
- **Freshness.** Set `BRAIN_PERMISSION_FRESHNESS__jiracloud` no longer than the reconcile interval.
- **Identities** (`docs/work/M06-11.md` decision 9). Readers are named by account id and group id: the identity mapping must
  give a caller the `jiracloud:` principals of their own account and groups, and remove them when the membership ends.
- **Not tried on a real site.** The requests and answers follow the vendor's published documentation only. In particular it is
  not known whether an issue carries `archived` there; if not, an archived issue stays visible until a reconcile no longer
  lists it.

### Confluence Cloud (M06-16)

A Confluence in Atlassian Cloud is a source of type `confluencecloud`. A self-hosted Confluence (Server or Data Center) is the
type `confluence`.

```toml
connector_type = "confluencecloud"

[config]
base_url = "https://site.example.org"    # the site, https, no path (not /wiki): the link that readers see
account = "brain-reader@example.org"     # the e-mail address of the account that the token belongs to
token_ref = "brain_confluencecloud_token"  # the name of a secret file, or console:token
spaces = [{ key = "EXAMPLE" }]           # global and collaboration spaces; no personal spaces
# api_base_url = "https://api.atlassian.com/ex/confluence/<cloud id>"   # for a token with scopes
```

- **Where the token goes.** To `base_url`, or to `api_base_url` when the key is there: then `base_url` is only the link. A token
  with scopes is used on Atlassian's gateway, so it needs `api_base_url`. The settings review shows the address that the token
  goes to; `account` is shown like any other setting and the review never holds its value. The download of an attachment may be
  redirected once; the other address gets no credential.
- **The account and what it must be let in to** (`docs/work/M06-15.md` decision 11). Give it an account of its own, used for
  nothing else, that may use Confluence and view the configured spaces. **It sees only what it was let in to:** a page whose
  view restriction leaves it out is not synced, and goes at the next reconcile when the restriction is added (with the pages
  below it and its attachments); it comes back when the account is let in. A page below something that the account cannot see
  stays hidden. A token with read scopes is recommended; the only `POST` of the connector looks accounts up and changes
  nothing. Which scopes the reads need has not been tried on a real site.
- **The token expires**, within a year at most. The source then fails with a sign-in error, and its content disappears from
  results once the freshness window has passed. Store the new token before that. A single read with an expired token can be
  answered as if the item did not exist, so before an item counts as gone the connector asks who is signed in; without an
  account the read is an error and nothing is deleted.
- **One configured space that cannot be read stops the listing of the whole source.** A space in `spaces` that is missing,
  archived or of another type fails `discover` with a configuration error: the other spaces are not listed or reconciled
  either, and their content is hidden once the freshness window has passed. Take that space out of `spaces`.
- **A site that is changing over to space roles is hidden meanwhile:** which of the two systems holds is not said, so no
  permission is read. It comes back with the first reconcile after the change.
- **Who sees less here than at the source.** A guest is never let in by access for "all licensed users": only where a group or
  the guest's account is named at every level. A restricted page lets in only those whom the restriction names for reading; who
  is named there only to edit is not let in.
- **Freshness.** Set `BRAIN_PERMISSION_FRESHNESS__confluencecloud` no longer than the reconcile interval.
- **Identities** (`docs/work/M06-14.md` decision 11). Readers are named by account id and group id: the identity mapping must
  give a caller the `confluencecloud:` principals of their own account and groups, and remove them when the membership ends.
  It gives **no `confluencecloud:` principal at all** (no user, group or `licensed` principal) to an account that is
  deactivated or has no access to Confluence on the site (no licence, unless it is a guest), and it gives the `licensed`
  principal to nobody without a licence and to no guest.
- **Not tried on a real site.** The requests and answers follow the vendor's published documentation only.

### A GitHub history that was rewritten (M05-26)

After a force-push that takes commits out of a branch, the next sync sees that the history of the repository is another one. From
that batch on an older revision is not cited at a commit of the former history, and a reconcile of the source is asked for at once.
That reconcile gives every file the link of the new head and deletes the commits and files that are gone. Nothing has to be started
by hand. An ordinary push asks for no reconcile.

- **What is accepted: until that reconcile reaches an item,** a current citation has the former link, for whoever could read the
  item before and for whoever joins their team. The item of a commit that was removed is still found until then.
- **To end it at once when something was removed on purpose.** No command starts a reconcile. Two ways exist:
  - **A sync** (the console's "Sync now", or the next one of the schedule). While no whole reconcile has listed the new history,
    the end of each pass asks for one again, at most one in a clock hour. This is the way after a reconcile that failed or whose
    listing was not whole.
  - **Another `reconcile_schedule`,** set back afterwards (`onboard update`, or the console; a change of only the schedules keeps
    the binding). The scheduler takes the latest due time that is past, so a time of day that was not in the schedule before gives
    a job at the next tick, for its last due time, and one more when it comes.

  Neither adds a job beside a reconcile that is queued, runs or waits for the end of a rate limit: that one does the same work.
  Then look at the source's runs: only a reconcile that **succeeded** has reached everything. One that is held back by a rate
  limit, or whose listing was not whole, has not.
- **Removing something needs more than this.** GitHub's documentation ("Removing sensitive data from a repository") says that
  after a rewrite the commits may still be reached by their ids in cached views at GitHub and through pull requests that refer to
  them, until GitHub Support removes them. Follow that page. The platform also keeps the removed text in its mirror and content
  store, for older revisions and for nobody new, until the purge ("Purging deleted content").

### Exclude rules of a web source (M12-47, M12-55, M12-59)

`exclude` of a `web` source is a list of rules, each with at least one of `host` and `path_prefix`, and optionally `scheme`, `port` and
`subdomains`. A page that a rule covers is not part of the source, whatever `include`, a link or a sitemap says.

- **What a rule does not name, it does not limit.** Without `port` it covers every port, without `host` every host, without `scheme` both
  schemes. Write `port` to shut out one port only. In an `include` rule a missing `port` still means the default port of the scheme.
- **`path_prefix` covers every spelling of its paths that servers commonly answer with the same page.** `/private/` covers `/private/a`,
  `//private/a`, `/private%2Fa`, `/private%5Ca`, `/private%252Fa`, `/PRIVATE/a`, `/private;v=1/a` and `/;x/private/a`, not `/private` or
  `/privateer/a`. On a server that keeps upper and lower case apart this shuts out more than the rule says; the pass counts such a page as
  `excluded`. An `include` rule compares plain text, with case.
- **End a prefix with `/`** when it names one directory. A prefix without a slash at its end covers every name that begins so, whatever
  accents its last letter has besides: `/prive` covers `/privet/a`, `/priv%C3%A9/a` and `//prive%CC%81/a`, and
  `/priv%C3%A9` covers an `é` with a dot below too, not `/prive/a`. A Korean syllable at the end covers those that add a final consonant,
  and a vowel sign of some Indic scripts those that Unicode writes as two signs, of which it is the first
  (`/%E0%A6%95%E0%A7%87` covers `/%E0%A6%95%E0%A7%8B/a`).
- **An unclear path is covered by every exclude rule whose scheme, host and port fit, whatever its prefix,** and by an `include` rule only
  when its prefix is `/`: servers take it for different pages. Unclear are an encoded `..` or one with a `;` (`/x/..%2Fprivate/a`,
  `/x/..;/private/a`), a slash or backslash that is encoded behind a `;` (`/;%2Fx/a`), and more than three levels of encoding.
- **A prefix that spells out a form means that form:** `//` covers `//a`, not `/a`; `/;x/` covers `/;x/a` alone; `/docs;v=1/` does not cover
  `/docs/a`.
- **Not covered,** because only the server knows: a rewrite or an alias, `index.html` for `/`, a page that takes its path from the query,
  trailing dots and spaces of Windows file names (`/private./a`), `%u0070` escapes, full-width letters, overlong UTF-8, letters in an old
  one-byte encoding (`/priv%E9/a` for `/privé/`), the Turkish dotted and dotless i, control characters (`/private%09/a`), the
  `/(S(x))/` that ASP.NET puts before a path, and, for a prefix without a slash at its end, a Greek letter with an iota subscript that
  carries a further accent. Nor, on a server that ignores letter case, the capital of a Greek letter with both a circumflex and an iota
  subscript (`U+1FB7`, `U+1FC7`, `U+1FF7`) in a whole name: `/%E1%BE%B7/` does not cover `//%E1%BE%BC%CD%82/a`.
  To be sure, name what belongs to the source with `include`, or shut the area out at the server.
- **A redirect to an excluded address is still followed:** the pass requests the address (each time it reads the page that redirects, and
  again after a 429, a 503 or a timeout) and drops the answer. The page is not stored, named or shown. An exclude rule says what is part of
  the source, not what may be requested: do not rely on it for an address where a request does something.
- **A page that redirects to another spelling of its own address** stays a page when only its escapes, the default port or a dropped query
  parameter differ. When the address in the redirect has an escaped `.` or `..` segment (`/docs//%2e%2e/private/a`), the answer can come
  from elsewhere: the page counts as `redirected` and is not part of the source, with or without an exclude rule. The same when the page
  at the end of the redirect is over the size limit, or is refused at that moment.
- **Pages that are indexed already** stay visible until the next reconcile that ends, or until the permission freshness window ends. A
  sync does not remove them, and a reconcile that a passing failure cuts deletes nothing.
- **A rule that covers a seed, or an address of `sitemaps`,** contradicts the settings: from then on every sync and reconcile fails
  (`WebConfigError`) and nothing is deleted. Storing the settings does not check this; the dry run does (`discover` fails with
  `settings-refused`). A sitemap that robots.txt or a sitemap index names is only left out.
- **Upgrade:** up to M12-47 an exclude rule without `port` covered the default port only. A stored source with such a rule and pages on
  another port excludes more after the upgrade. Up to M12-55 `path_prefix` was a plain, case-sensitive prefix. A stored source whose seed
  or `sitemaps` address is another spelling of an excluded path (`/Docs/` excluded, `/docs/` the seed) fails from then on; one whose other
  pages are loses them with the next reconcile that ends. **A source without any exclude rule can be hit too:** an unclear address below an
  `include` prefix other than `/`, also one derived from the seeds, is out of scope now, so such a page leaves the source and such a seed
  makes it fail. Any exclude rule whose scheme, host and port fit shuts out an unclear seed too, whatever its prefix, and the source fails.
- **Upgrade past M12-59:** a prefix without a slash at its end excludes more. Up to then `/prive` did not cover `/priv%C3%A9/a` or
  `//prive%CC%81/a`; a stored source with such a rule loses such pages with the next reconcile that ends, and fails if one is its seed or in
  `sitemaps`. A prefix that ends at an escaped `..` (`/x/%252e%252e`) no longer covers `/x/..foo`. A page that redirects to itself through
  an escaped dot segment goes with the next sync or reconcile that reads it, in any source.
- **Run the dry run** of a web source after the upgrade, and after a change of its rules.

### A web source over its limits (M12-53)

A pass is incomplete when `max_pages`, `max_depth` or another limit cut it, or when it could not read a sitemap to its end or the links of a
page. That includes a sitemap whose host has an unreadable robots.txt, one that redirects out of scope, an index in an index, and `Sitemap`
lines past the hundredth of a robots.txt; not one that the rules or robots.txt refuse. An incomplete pass says nothing about the pages it
did not reach. After such a pass a reconcile asks for each page that the source holds and the pass did not request, once. A dry run does the
same.

- **What happens to such a page.** It answers: it stays, with its present content. It is gone, denied, `noindex`, a redirect or a copy of
  another page, or the rules shut it out: it is deleted. It fails, or is not asked: it is kept, and nobody can see it until a sync or a
  reconcile reads it again.
- **A host that goes down in the middle** hides its pages that were not asked yet, until the next reconcile that can read them. After 20
  known pages that failed on one host the rest of that host is not asked either. Other hosts go on.
- **At most `max_pages` such pages are asked in one run,** and a tenth of that more for pages that are hidden. First those that readers can
  see, then hidden ones in random order. The rest stays hidden. The worker then logs the warning `web known pages left unasked` with the
  source id and the number (`count`). The remedy is a higher `max_pages`, or a narrower scope.
- **The cost** is one request for each page asked, with the crawl delay between two, and up to four for one that fails. A page that is over
  the item limit, or that redirects to a refused address, can be asked a second time, with attempts of its own. A reconcile can take twice as
  long as the pass alone. So can a dry run: raise `--timeout` (default 120 seconds). With 10,000 pages in the pass and 10,000 more asked, a
  crawl delay over four seconds makes a reconcile longer than a day, the freshness window, and pages are hidden meanwhile: narrow the scope,
  or split the source.
- **A page that lost its last link** goes with the first complete pass. On a site that no pass sees whole it stays while it answers 200:
  nobody can tell it from a page that was not reached. To remove it, take it down at the server or exclude it.
- **A passing failure in the pass itself** (429, 5xx, no answer, or the robots.txt of a page's host that cannot be read) still ends the
  reconcile with nothing deleted and no known page asked.
- **Upgrade:** up to M12-53 a reconcile deleted the pages that a cut pass did not reach. They come back by themselves, as the same items,
  with the first sync or reconcile that reaches them. A page that no pass reaches does not: raise `max_pages` or `max_depth`, or add a seed.

### A web source that is full (M12-68)

A site can make new addresses for ever: a calendar, a session in the path, filters that combine. So the pages that one web source holds
have a bound together, 192 MiB, where a page counts six times the length of its address and 1,792 bytes. That is about 90,000 pages with
short addresses (100,000 at 40 characters), and about 14,000 with 2,048 characters. There is no setting for it.

- **At the bound the source takes in no new page, and it deletes nothing for it.** The pages it holds are updated, asked for and deleted as
  before. Each pass that leaves pages out logs the warning `web source is full` with the source id and their number (`count`), and answers
  from the source say `scope_incomplete`. The warning names no address.
- **It can be past the bound:** runs that are cut, or two worker processes at one source, can take it there, to 280 MiB at most with one
  worker process and 44 MiB more for each further one.
- **New pages of the whole source are missing until there is room,** also those of its other hosts and areas.
- **A page that moves keeps its place at the new address** if that is no longer than the old one, or if there is room for the rest. Two
  exceptions, in which the old page goes and the new address is missing until there is room: the source is more than 44 MiB over the bound
  (over 236 MiB; the query below shows it), or it is over the bound at all and the sync stopped between the old address and the new one. If a
  reconcile found the redirect by itself, because no pass reaches the page, the new address is taken in by a later pass as any new page: it
  can be missing until there is room.
- **What to do:** see which area fills the source, then add an exclude rule for it or narrow the scope. The next reconcile deletes the pages
  that the rule covers, and the sync after it takes in what was left out.

  ```sql
  SELECT split_part(external_id, '/', 3) AS host,
         split_part(split_part(external_id, '/', 4), '?', 1) AS area,
         count(*) AS pages,
         pg_size_pretty(sum(6 * length(external_id) + 1792)) AS taken,
         pg_size_pretty(sum(sum(6 * length(external_id) + 1792)) OVER ()) AS taken_by_the_source
  FROM assets
  WHERE source_id = '<source id>' AND deleted_at IS NULL AND current_revision_id IS NOT NULL
  GROUP BY 1, 2 ORDER BY sum(6 * length(external_id) + 1792) DESC LIMIT 20;
  ```

  If the area is needed as well, give it a source of its own.
- **Memory:** with one source at the bound a worker needed at most 477 MiB of its 1,536 for a reconcile, and 141 MiB for a sync. The bound is
  for each source, so with `BRAIN_WORKER_CONCURRENCY` above 1 the figures of several full sources add up. Reading what the source holds takes
  6 to 10 seconds at the start of each pass of a source with 99,000 pages.
  Deleted pages are not counted in the bound and take none of this memory. Their rows stay in the database ("What stays" under
  "Purging deleted content"), so a site that moves its pages all the time still raises what the database takes on the disk: about 4 kB
  and its index entries for a page with an address of 2,048 characters.
- **Upgrade:** a source that is over the bound already keeps every page it has.

### A robots.txt over the bound (M12-77)

What it costs to check one address grows with the rules of the site's robots.txt that have a `*` before their end, such as `/*?print=` or
`/*.pdf$`. Those that apply to the crawler may have 32,768 characters together. That is about 1,300 rules of 25 characters. There is no
setting for it.

- **What counts:** every character of such a rule but the `*`, also a final `$`. A letter outside ASCII counts six or more, since it is
  `%C3%A9` in the form that is compared; a rule with 25 such letters is 150 characters, and about 200 of them reach the bound. Each rule
  counts once for `Allow` and once for `Disallow`. **What does not count:** rules without a `*`, or with one only at their end
  (`/private/`, `/private/*`, `/page$`), repeated rules, and groups for other crawlers.
- **Past the bound the host is closed,** as if its robots.txt could not be read: no page of it is asked for, whatever its rules allow, and
  its `Sitemap` lines are not read. The worker logs one warning for each pass, `web robots rules over the bound`, with the source id and the
  number of hosts (`count`; two ports or schemes of one host count twice). It names no address: look at the robots.txt of each host of the
  source.
- **Nothing is deleted.** Every reconcile that meets a seed, a link or a sitemap entry on that host ends as failed (`CrawlIncomplete`), also
  for the other hosts of the source. The pages that are indexed stay visible until their permission evidence runs out
  (the freshness window, a day by default), and are hidden then. They come back by themselves once the rules can be used again.
- **The remedy is the site's:** fewer rules with a `*`, or a group for the crawler's own name with only the rules it needs. If the site is
  not yours to change, leave that host out of the scope: the next reconcile that ends then deletes its indexed pages.
- **What a costly site takes from the worker's other jobs.** A site within the bound can still make each address cost some milliseconds,
  and a page can link 5,000 of them: up to about 25 seconds of CPU for such a page, and days for a source of thousands of them. No job loses
  its lease by that, but each wait of the worker's other jobs can last 50 ms longer, so they are much slower as long as such a pass runs: a
  sync of 100 short pages that takes 6 seconds alone took 25 to 150 beside one and up to 8 minutes beside three (one CPU, as in
  Compose). These waits add up over the passes that run at once, so a large download or a new connection of another job can pass its time
  limit (`BRAIN_FETCH_TOTAL_TIMEOUT_SECONDS`, `BRAIN_DATABASE_CONNECT_TIMEOUT`) and is tried again later. With the default
  `BRAIN_WORKER_CONCURRENCY` of 1, two such passes can take both runners, and then the other jobs wait until one has ended ("Runners and the
  pool"). The remedies are a lower `max_pages`, a narrower scope, or disabling the source.
- **Upgrade:** a site that was read up to M12-77 and is past the bound is closed from then on. Look for the warning after the first sync.

### A long host name in an address (M12-90)

The connector refuses a host name that no address needs before it works out its normal form, since that costs more the longer the name is.
There is no setting for it.

- **Refused is a host with letters outside ASCII and more than 512 characters** as it stands in the address, even when most of them would
  go away (soft hyphens, accents written apart). As before, so is a name of more than 253 characters in its ASCII (`xn--`) form, and one
  with a label of more than 63.
- **In a page or a sitemap** such an address is counted as `link_invalid` or `sitemap_url_invalid` and left out; the others are followed.
  **In the settings** (`seeds`, `include`, `exclude`, `sitemaps`) it is an invalid entry: every sync fails with `WebConfigError`
  and "Test connection" with `settings-refused`, never with the text itself.
- **Upgrade:** nothing that is indexed changes, because stored addresses are in ASCII.

## Retiring a collection

`python -m brain.operations.retire` (M12-5) is the operator's command that hides a whole collection and can show it again.

```sh
uv run python -m brain.operations.retire list SOURCE [--after ID] [--limit N]   # 1 to 1000, default 100
uv run python -m brain.operations.retire show SOURCE COLLECTION
uv run python -m brain.operations.retire retire SOURCE COLLECTION
uv run python -m brain.operations.retire reinstate SOURCE COLLECTION
```

- **Who can run it.** It needs the deployment's settings and the database password (the `BRAIN_DATABASE_*` settings and the
  secret `database_password`), has no login of its own and has no network listener. Whoever can run it is the operator.
- **Exact names.** `SOURCE` is the source's name and `COLLECTION` the collection's external id, matched exactly (no case
  folding, prefix or pattern). Put `--` before a value that starts with `-`, or write `--after=ID`.
- **Retiring** hides every item of the collection from every caller and service identity, on every surface, in the transaction
  that records it. Nothing is deleted, and the operator counts keep the collection's items (marked retired).
- **Reinstating** shows the items again where their permission evidence is still fresh. **Search finds them only after the next
  sync, reconcile or `reindex` of the source,** if an index job ran while the collection was retired (each sync has one): that job took
  them out of the index, and until then the gap report counts them as `not_indexed`. After a long retirement nothing shows
  until a reconcile of the source has refreshed the evidence. An item that the source changed while the collection was retired stays
  hidden until its next change or the next reconcile, since the change may have withdrawn a right (M12-96); after a sync that read the
  source from its beginning, that is the whole collection. **Nothing starts a reconcile but its schedule,** and the command does not
  either: a source without a `reconcile_schedule` needs one, or those items stay hidden. Items that were purged return only
  when the source is read again; within the retention window nothing is purged.
- **Syncs** of the source go on, but skip a retired collection: its items are neither fetched nor read, and all that is written
  of a change is that the item must be read again before anybody sees it. Deletions the source reports still apply. A live item the
  source reports under a retired collection is hidden too.
- **Copies.** Index documents of retired items are never served and leave the index when it is refreshed or rebuilt. Stored
  copies are removed only by the purge, once the collection has been retired for the retention window ("Purging deleted content").
- **A whole source** is not retired: disable it (`sources.enabled`; the onboarding command enables only, the console of M13-6 will do both).
- **Confirmed requests.** A person can also confirm `retire_collection` and `reinstate_collection` of a client in the console ("Operator
  MCP server"). `retire` ends a reinstatement that is queued or under way, also when the collection is retired already. When it cannot, it
  retires all the same and says "Not known to be retired: a request that goes on can reinstate it" with exit code 1: run it again until it
  ends with 0.
- **Output.** `key: value` lines on stdout (`list`: one collection per line, fields separated by TAB, then `next: ID` when a
  further page exists); `--json` prints one JSON object. Control, invisible and bidirectional characters and the backslash in
  names and ids are printed escaped (`\x1b`, `\u202e`, `\\`); to pass such an id back, take the raw value from `--json`.
- **Exit codes.** 0 success, also when nothing changed (`changed: false`); 2 usage; 3 `refused: unknown source` or
  `refused: unknown collection`; 1 any other failure. After a failure the state is not reported: run `show`.
- **Logs** go to stderr as JSON, so stdout holds the result alone. Each change writes one record (`collection retired` or
  `collection reinstated`, with the source and collection ids only).

## Purging deleted content

`python -m brain.operations.purge` (M12-6) removes the stored copies of content whose retention window has passed (spec D13): text,
titles, paths and URLs, index documents, code shards, Git mirrors, extraction results and blobs. **It cannot be undone.** What is
purged comes back only if it still exists at its source and the source is read again.

```sh
export BRAIN_PURGE_RETENTION_SECONDS=2592000              # 30 days; an example, the window is the owner's decision
uv run python -m brain.operations.purge --dry-run         # counts what is due, reads the catalog alone, changes nothing
uv run python -m brain.operations.purge [--json]
```

- **The setting.** `BRAIN_PURGE_RETENTION_SECONDS`, from one day (86400) to 3650 days. It is unset by default, and then the command
  refuses and nothing is ever purged. The window is measured by the database's clock. If this process's clock differs from it by more
  than 300 s, the command refuses: one of the two is wrong.
- **What is due.** An item that was deleted that long ago, every item of a collection retired that long ago, and every item of a
  source removed that long ago. A live item is never due, whatever its permission evidence says, and disabling a source makes
  nothing due. Blobs and extraction records that nothing refers to go after 24 hours, whatever the window.
- **Who can run it, and where.** It has no login and no listener: whoever can run it with the deployment's settings and secrets
  (database, content store, OpenSearch, Zoekt) is the operator. It needs the worker's Git mirrors (`BRAIN_GIT_MIRROR_DIR`) and Zoekt
  spool (`BRAIN_ZOEKT_SPOOL_DIR`) mounted read-write; without a mirror directory or a spool setting that step does nothing.
- **Scheduling.** Nothing in the platform starts it; the deployment does, once a day for example. Run `--dry-run` first after every
  change of the window. One run at a time: a second one is refused. It can run beside the worker. A stopped run is finished by the next.
- **When a removal has to be certain, run it again.** A run that lost its own database session has a failed step (`record`, `mirrors`
  or another) and ends with 1. A run can also end with 0, and without a failed step, although a sync or a code index job of the source
  lost its session meanwhile: a mirror or a blob of what the run removed can be back, or a shard can still be there, though no search
  gives it. An archive that such a job left in the spool of the code index is replaced by the run itself, by a request to remove the
  repository (M12-78, M08-31). One that the
  indexer has just turned into a shard, before Zoekt lists it, the run does not see, and that job can have been lost long before
  the purge. What makes a removal certain, in this order: a run; then the indexer has worked and its spool is empty (`docker
  compose exec zoekt-indexer ls -A /data/spool` lists nothing; on Kubernetes `ls -A /data/spool/requests` in the container
  `indexer` of the deployment `zoekt`); then a minute passes, so that Zoekt has seen what is there; and only then a further run
  ends with 0 and shows `repositories` 0 and `waiting` 0. The look into the spool after that run instead of before it proves
  nothing, and neither do two zeros of a run whose code step was busy or failed, or that has no `BRAIN_ZOEKT_URL` or no spool: it
  did not look. Each further run removes a mirror or a shard that came back, and the first one more than 24 hours later a blob
  ("Locks that guard a write outside PostgreSQL"). For a disabled source no code index job runs, so only a purge puts a left-over
  shard right.
- **Code search after a purge (M08-31).** A repository whose shard, or whose waiting archive, holds a purged file is asked to be
  removed, also when its source is enabled. The text goes with the indexer's next pass, whatever the indexer can take, or before the
  next archive of a pass at work: at the latest when that one archive is done, up to 1800 s and a minute. The repository
  is missing from code search until the source's first `code_index` job after that pass, which comes with its next sync; its files are
  found through the document index meanwhile. As a rule few are concerned: the job after the deletion of a file has long made
  an archive without it. **With an indexer that is far behind it can be many repositories in one purge:** only the two newest
  manifests of each are kept, so one that changed twice or more since the shard that Zoekt serves is asked to go too, with the
  good archive that waits. A good repository can also be taken out when Zoekt has not listed its new shard yet.
- **Output.** `name: count` lines on stdout (`due name: count` with `--dry-run`), or one JSON object with `--json`. `waiting` counts
  the repositories that Zoekt still serves until its indexer has worked; the next run should show 0. Each step that did not finish has
  a line `busy: STEP source ID (CLASS)` or `failed: ...`, and the run goes on with the rest. Logs go to stderr. Neither holds a name,
  a path or an error's text.
- **Exit codes.** 0 done; 1 a step failed or was busy, for example during a rebuild of the document index (run it again); 2 usage or
  settings; 3 `refused: no retention policy`, `refused: another purge is running` or `refused: the clocks disagree`, with nothing done.
- **The record.** A real run ends by replacing the one row of `purge_record` with its times, how many steps failed and how many items
  were due and are left ("The last purge" under "Operator metrics"). A count or the record that fails is the step `record`: exit 1,
  what was purged stays purged, and the old row stays.
- **What stays.**
  - The external id of a deleted or retired item, which can hold a path, with its collection: this is how the item is recognised
    when it returns. So the row of every item that a source ever deleted stays on the disk, for good, or until the source is removed:
    the purge takes the rows of a removed source. The name of a removed source stays taken, and its sync runs stay.
  - Live items that their source denies, or that nobody may see, with their titles, paths and copies. They stay invisible.
  - The history of a live repository in its mirror, deleted files included, as at the source.
  - The mirror of a retired repository that its source still lists: the next sync clones it again, and the next purge removes it again.
  - Backups, older versions in a bucket with versioning, and deleted documents in OpenSearch segments until they merge. Their
    retention is set where they are kept.

## Removing an earlier revision

`python -m brain.operations.revisions` (M12-111) counts and removes the stored copies of earlier revisions of **one item**: their
text, extraction results and source blob. It needs no retention window and does not wait for one. **It cannot be undone.**

```sh
uv run python -m brain.operations.revisions count  --source NAME --item EXTERNAL_ID [--json]
uv run python -m brain.operations.revisions remove --source NAME --item EXTERNAL_ID \
  (--all-earlier | --revision ID [--revision ID ...]) --expected DIGEST [--json]
```

- **Count first.** It lists the earlier revisions (id, source revision, when fetched, size, how many other revisions hold the
  same bytes, state) and prints a `digest` of that list. `remove` takes that digest: when the list has changed since, nothing is
  removed (`refused: changed`). No title, text or hash is printed.
- **What is removed.** The revision's row stays, emptied and marked removed: reading an old citation of it answers as for a
  revision that never existed. At most 100 revisions in one removal. The current revision is never removed.
- **Shared bytes stay.** Bytes that another revision holds, of this or another item, are kept and stay readable there; the
  output says how many revisions hold them.
- **A copy, not a ban.** If the source reports a removed revision as current again, it is fetched and stored as new.
- **Three steps.** The rows are marked in one transaction, from which on nothing reads the text. Then the index, extraction and
  blob are removed, and the rows are finished. A run that stopped, or ended with `not finished`, is completed by the same command
  (a finishing run does not compare the digest).
- **It waits for jobs (M12-130).** An `extract`, `infer_relationships`, `code_index`, `index` or `reindex` job that took a
  revision before it was replaced can write its text, or what was made of it, after the first step. While such a job is
  `running` for a source that has a revision with the same bytes, those bytes are not touched: the revision is `not finished`,
  the report has `waits_for` with the kind of job, and the same command finishes once the job has ended. A later job of that
  source makes it wait too, and every `running` job counts, also one whose lease has ended, since a worker stops a handler
  only at the next beat that reaches the database: **after a worker was killed, start it** so that its job is run again and
  ends. What the ended job stored is then taken out like the rest, so a result it has just put makes the command wait 24 hours
  more (`waits_until`). A document that an `index` job wrote late stands until the next `index` job of the source
  (`waits_for: index`). An `index` job does nothing for a source that is
  switched off, so then the removal ends only after the source is on again.
- **The record.** As soon as the first step has committed, the log has `revisions_removing` with the source, item and revision
  ids and who asked; `revisions_removed` follows with the numbers when the run ends. A lock or deadlock after the first step
  leaves the removal `not finished` (exit 1; over MCP `incomplete`).
- **Exit codes.** 0 done; 1 something is left, or the database or a store failed (run the same command again); 2 usage or
  settings; 3 refused, with nothing changed.
- **Refusals.** `unknown_source`, `unknown_item`, `unknown_revision`; `current_revision` (also one that became current since the
  count); `changed` (count again); `too_many`; `too_young, from TIME` (bytes put within the last 24 hours, as for the purge);
  `busy` (a sync of the source holds the item, and the first step changed nothing); `index_behind` (the document index still has to take the item's current revision:
  run it again after the worker has indexed it).
- **Who can run it.** Whoever has the settings and secrets of the purge. With "Database roles" a removal needs a member of
  `brain_purge`; `brain_operator` can count (sizes show as unknown) and cannot remove.
- **A legal hold.** The platform has no hold of its own. While one is in force, do not run `remove`, keep the purge CronJob
  suspended and the request runner off; `count` changes nothing.
- **What is not reached.** The source and its history; the Git mirror, until it is made anew; clones, backups and old versions
  of the bucket; and whoever has already read the text. **A password that was in a file must be changed; removing the copy is no
  cure.** To make the mirror of a repository anew after its history was cleaned at the source: stop the worker, remove that
  repository's mirror under `BRAIN_GIT_MIRROR_DIR` and start the worker; the next run clones it again. Code search shards made
  before can hold old text until they are archived again; no search gives it. An `extract` job that ends **between storing a
  result, or its parts, and recording it** (its worker killed, the database lost, a statement that did not go through) leaves a
  blob with that text which no record names: the removal finishes without it, nothing reads it and no count shows it, and only
  the general purge collects it ("Purging deleted content"), which needs a retention window. An `index` job that is stopped
  between writing its documents and noting them can in the same way leave one in the index that the removal does not see; no
  search gives it, and the next `index` job of the source takes it out.
- **From an MCP client** the same is `count_revisions` and, after a person's confirmation, `remove_revisions`, which the request
  runner carries out ("The request runner"). A confirmation needs a count of the item, of the last 24 hours, that still fits.

## Checking the bucket

`python -m brain.core.content_check` (M12-32) compares the bucket with the ledger `content_objects`. An object without a row
(a `put` that crashed between the object and its row, or an object restored from a backup) is **adopted**: it gets a row, so that a
purge can find it. A row whose object is gone is deleted when the object was last put at least 24 hours ago, so that the next
`extract` job makes a lost extraction result again and the source's next reconcile fetches an item whose source blob is lost. A
part of a large result ("Parts of large extraction results") that is gone counts as a lost result (`lost_results`), and the next
`extract` job makes it again. The check itself deletes no object.

The index job notices a lost result too, when it has to write the item ("A lost extraction result"), and has it made again without
the check. An installation that ran an earlier version can hold items that were indexed without their text and count as done: after
the update, `reindex` each source once if the check has ever shown `lost_results`.

**The purge deletes, for good, every adopted object that nothing in this database refers to**, 24 hours after the check at the
earliest.

```sh
uv run python -m brain.core.content_check --dry-run       # counts and refusals, changes nothing
uv run python -m brain.core.content_check [--json]
```

- **A bucket belongs to one deployment alone.** Two deployments that share one are not supported: the purge of one deletes blobs
  that both hold, and the check of one can adopt, and its purge then delete, the other's.
- **Run neither the check nor the purge while a database or a bucket is being restored.**
- **Who can run it.** As the purge: no login and no listener, whoever has the deployment's settings and secrets (database, content
  store) is the operator. It can run beside the worker and beside a purge. Nothing in the platform starts it.
- **Refusals** (exit 3, nothing is written; both can hold at once):
  - `refused: too many objects are missing`: the bucket holds no blob and a row would go, or more than 10 rows and more than one in
    ten of the rows at least 24 hours old would go. `--allow-missing` lifts this one.
  - `refused: too many objects have no row`: there is an object and none of the bucket's has a row, or more than 10 have none.
    `--allow-unknown` lifts this one.
- **After a refusal**, first check the settings of the bucket (`BRAIN_CONTENT_STORE_*`) and of the database (`BRAIN_DATABASE_*`):
  most often one of the two is the wrong one. Then check the restore: whether the database backup is older than the bucket, or the
  bucket is restored only in part. Use a flag last, and run `--dry-run` with it first.
- **What passes without a flag.** In a bucket that also holds objects of this database, a run adopts up to 10 objects that are not
  its own, and a repeated run can adopt 10 more. A `put` at work, or a purge running meanwhile, can raise a count for a moment:
  at worst a refusal, and the next run is right.
- **Output**, counts only, on stdout (`--json`: one object, with `refused` when refused): `objects` (blobs in the bucket), `rows`
  (rows of the ledger), `adopted`, `lost_results`, `lost_sources`, `lost_unused` (rows deleted, by what names the blob) and
  `foreign` (keys under `sha256/` that are no blob's key: never touched; keys outside `sha256/` are not listed). With `--dry-run`
  and before a refusal these are what the first, counting pass found: what would be done.
- **Lost sources** (`lost_sources`) are source blobs that a revision names. For the current revision of an item the source's next
  reconcile fetches it again ("Lost source content"). What is left to you: an item that its source no longer gives, a source without
  a reconcile schedule, and an older revision. For those restore the object from a backup and run the check, which gives it its row
  back (with `--allow-unknown` when there are more than 10).
- **Every week.** Only the check finds a loss that no job meets, so let it run by itself. On Kubernetes the CronJob `content-check` does.
  Elsewhere a line in the crontab of the user who runs the stack; for Compose, Sundays at 03:41, with that user's id and the
  directory of `compose.yaml`:

  ```
  41 3 * * 0 cd /srv/the-brain && BRAIN_UID=1000 docker compose run --rm --no-deps -T request-runner python -m brain.core.content_check
  ```

  The line uses the service `request-runner` for its database user. Compose as it comes has one user for all, the owner of the tables.
  With "Database roles" the check needs a member of `brain_purge` (`brain_purge_user`), the only one of the six roles that may delete
  rows of `content_objects`; as the worker's user it ends with 1 as soon as a row has to go.

  Every exit but 0 needs a look: cron mails what was printed, not the code, so watch for a line `refused:` or `content_check:`. Take the
  line out while a database or a bucket is being restored.
- **Exit codes.** 0 done; 1 the store or the database failed, or (`content_check: LimitReached`) the bucket or the ledger changed
  during the run so that more would be deleted or adopted than the counting pass allows: what was done until then stays, and a new
  run starts over; 2 usage or settings; 3 refused.

## The request runner

`python -m brain.operations.request_runner` (M13-22) carries out what an operator asked for and that needs the rights of the purge. It
takes no arguments and has no listener: it looks into the queue twice a minute, one request at a time. A client asks for these over MCP
("Operator MCP server").

| Action | The same as | Needs a person's confirmation |
|---|---|---|
| `count_purge` | `python -m brain.operations.purge --dry-run` | no |
| `purge` | `python -m brain.operations.purge` | **yes** |
| `check_content_store` | `python -m brain.core.content_check --dry-run` | no |
| `repair_content_store` | `python -m brain.core.content_check`, with `--allow-missing` and `--allow-unknown` as the request says | **yes** |
| `ensure_bucket` | `python -m brain.core.s3_content_store ensure-bucket` | no |
| `count_revisions` | `python -m brain.operations.revisions count` ("Removing an earlier revision") | no |
| `remove_revisions` | `python -m brain.operations.revisions remove` | **yes** |

- **It deletes for good, as the purge does.** A purge is carried out only by the window that the last count before the confirmation was made
  with. Without such a count it is `not_counted`, and with another window since then `window_changed`; nothing is deleted in either case.
- **Settings and secrets** are those of the purge, database user included. It starts without a window, a bucket or an index, and an action that
  needs one fails with a code. **`BRAIN_PURGE_RETENTION_SECONDS` has to be the same in the runner and in the console**, which shows it to the
  person who confirms. In the Compose stack neither has it, so there a purge and its count are always `no_window`.
- **Codes of a request:** `no_window`, `not_counted`, `window_changed`, `clocks_differ`, `busy` (another purge is at work, the scheduled one too),
  `refused` (a limit of the bucket check, "Checking the bucket"; nothing was written), `incomplete` (steps of a purge stopped, or the bucket
  changed during a repair: what was done stays done), `unavailable` (the database, the store or the index does not answer), `stopped`,
  `not_allowed` (whoever confirmed it, or asked for what needs nobody, is switched off), `error` with the class of the error.
  Of the revisions (M12-111): `current_revision`, `too_young`, `list_changed`, `index_behind`, `too_many`.
- **At most four hours for one request;** then it is cancelled and `stopped`. The next purge goes on where it was.
- **At a stop** it cancels what runs, which has 20 seconds. Exit codes: 0 a clean stop; 1 work was left behind, which is `lost` in the queue and is
  never taken again, or an error; 2 arguments or settings. Give it 30 seconds before it is killed.
- **Never more than one of it.** Two would do no harm and help nothing.
- **During a legal hold it has to be off,** as the scheduled purge has. In a cluster it is off until somebody switches it on
  ([deploy/README.md](../deploy/README.md), "The request runner"). In the Compose stack it runs, without a window.

### How to stop a confirmed request

A connection test, the steps that set a source up, and the confirmed changes (an edit, the removal of a source, a collection, an operator
identity) are what the console carries out; a purge and a repair of the bucket the request runner; a rebuild of the index the worker.

Switching off the client that asked does not stop a request that a person has confirmed: it is carried out in the name of that person. To stop
it, do one of these:

- Switching a source off ends every request that would switch it on. Taking its approval away ends every request that would approve its
  credentials. This holds also when the source was off, or there was no approval, already. For a source that is off or a draft, switch it off
  with the command `python -m brain.worker.onboard disable NAME`: the switch on the page can only switch such a source on. **Do not count on it
  for any other request.** One that tests the connection goes on. One that approves the credentials can go on when you only switch the source
  off: take the approval away as well.
- A confirmed change has its own way as well:
  - an edit: "Save other settings for the source yourself. The request then finds that they have changed, and does nothing."
  - retiring a collection: "It can be taken back: reinstate the collection, before the purge has deleted its copies."
  - taking a collection back: "Retire the collection."
  - adding or allowing an operator: "Disable that identity."
  - removing a source, blocking an operator: only the sentence for every request. It is done in one moment.
  - a purge: "Stop the process `request-runner`. What was deleted by then cannot be brought back."
  - a repair of the bucket: "Stop the process `request-runner`. What was changed by then stays changed."
  - a rebuild of the index: only the sentence for every request. The search goes on with the index that is in use.
- **A purge or a repair:** disable the operator that confirmed it, and enable it again (as below) before `request-runner` is started, so
  that nothing of it is left in the queue. That alone is enough as well; stopping the process is only faster.
- For every request, whatever it does, or when you are in doubt: disable the operator that confirmed it. The page of the request names it.
  First look with `operator_identity show NAME`: `listed` must be true, `principals` and `sources` 0, else it cannot be enabled again with this
  command. Then `operator_identity disable NAME`, then `operator_identity enable NAME`. This ends everything that is under way or in the queue in
  that name: what is in the queue at once, what is under way within about two minutes.
- If a token has leaked, disable the operator and do not enable it before it has a new token ("Off, at once").

What was done by then stays done.

**Exit code 1 with "its requests were not ended, run this again":** the source is off, or its approval is gone, and the requests go on. Of an operator the
command says "Not known to be off: a request that goes on can switch it on again", and of a collection "Not known to be retired": a request that is
under way can have switched it on, or shown it, at that moment. Somebody held a request or the whole table (a migration, an index that is
built), or the role of the command lacks a
right (`database_roles apply`). Run the same line again until it ends with 0: only then is it over. On the page and over MCP the same is
`unavailable`. The page then shows the source as off, and its switch can only switch it on: repeat it with
`python -m brain.worker.onboard disable NAME`.

**The request runner's own.** A purge, or a repair of the bucket: stop the process `request-runner`. It ends within 30 seconds. A rebuild of
the index is the worker's: disable the operator that confirmed it; it ends within about two minutes, and the search goes on with the index
that is in use.

Before you start `request-runner` again, make sure that nothing of it is left in the queue: else it goes on with the next request.

What was done by then stays done. What a purge has deleted cannot be brought back.

In the Compose stack (a cluster: [deploy/README.md](../deploy/README.md), the same title):

```bash
docker compose stop request-runner
```

A `docker compose up` starts it again as well, so do not run one before the queue is empty.

Then take every request out of the queue, those that wait for the worker too, as the owner of the tables. They are shown as `lost`, and nobody
takes them; who still wants one asks for it again.

```sql
UPDATE operator_requests SET state = 'running', started_at = now(), lease_until = now() WHERE state = 'queued';
```

Only then:

```bash
docker compose start request-runner
```

The commands above: `python -m brain.operations.operator_identity disable NAME`, and `show` and `enable` like it ("The operator identity").

Tests: `uv run pytest tests/operations/test_request_runner.py tests/operations/test_runner_*.py` needs PostgreSQL, the object store, OpenSearch and
Zoekt. `scripts/dev/smoke-request-runner.sh` tries it on the running stack.

## After a restore

For a database restored from a backup, and for a failover to a replica that lagged behind. **Everything that people decided since then is
lost:** settings of sources and what they exclude, sources switched off or removed, approvals taken back, retired collections, service
identities switched off or cut. Nothing reports that, and a reconcile does not mend it: it reads by the old settings. So readers stay out
and every source is off until a person has looked at it. Whoever stops halfway has shown nothing.

1. **Stop everything that uses the database:** the API, the MCP server, the console, the worker, the request runner, the schedules; no
   purge, `content_check` or `rebuild_index`. Before a restore wait until the process of every worker has **ended**:
   a reconcile that goes on over it can show a deleted item again. After a failover end them at once (a second signal, or a kill).
2. **If the old database still answers, save what people decided. Leave this step out once the database was restored or a replica
   took over.** `$BACKUPS` is where your backups are, outside the checkout:

   ```bash
   umask 077
   BRAIN_UID=$(id -u) docker compose run --rm --no-deps -T operator-identity python -m brain.operations.decisions save > "$BACKUPS/decisions-$(date -u +%Y%m%dT%H%M%SZ).json"
   ```

   Go on only when it ended with 0: step 3 can overwrite the database that it came from. **Keep the file as safely as a backup:** it holds addresses,
   names and principals, and a secret in the settings that is not the value of a key such as `password`; who can change it decides what you see.
   **Make one after each change of what people decide, and at least each day:** the old database may not answer when you need one.
3. **Restore the database and the directory of entered credentials together** ("Entered source credentials"). Then, after a failover too:
   - `python -m brain.core.migrate upgrade`, then, if you use the roles, `python -m brain.operations.database_roles apply` and
     `check` ("Database roles"). A copy of the whole server (a volume, a base backup, a replica) also has the logins and passwords of its
     day, and perhaps its `pg_hba.conf`: set the passwords again and look at the logins.
   - If the bucket is older or newer than the database: `python -m brain.core.content_check --dry-run` ("Checking the bucket").
4. **Switch every source off,** before any process starts: `python -m brain.operations.decisions sources-off`, run as in step 2. **Keep what it
   prints:** a source that it does not name was off already. No reader sees an item of a source that is off. **It also takes every request out of the
   queue** that a client or a person had asked for and the processes would carry out by themselves, **a purge that was confirmed before the restore
   too.** They are shown as `lost` then; who still wants one asks for it again. When a process still holds a row it ends with 1 after 30 seconds and
   has changed nothing: stop that process, and run this step again. A sync that goes on does **not** hold it up. Then
   `operator_identity disable operator-mcp`, if there is one. (Their table refuses a dump of the data alone,
   unless the triggers are off.)
5. **Put right what `compare` shows,** first what gives more access now than before. **A file counts only if it was made** from the database that was
   **lost, before the restore or the failover** (with more than one, before the first; for one that nobody started, ask the platform of the database)
   **and after the moment that the database came back to:** of the backup or the recovery; of a replica, asked before it is restarted,
   `SELECT pg_last_xact_replay_timestamp() AT TIME ZONE 'UTC';`. Take the newest, by the time that `compare` prints first. Its word:
   - `may-count`, `cannot-tell`: these rules decide;
   - `a-replica`: never: what had not reached that replica is missing. Only what it shows as off or taken away is worth a look;
   - `shows-nothing`: never, unless the data alone was put into the same tables **after** the file was made: then they decide.

   **If none counts, or in doubt, a person looks at each source before it is switched on, and what they do not know stays off.**

   ```bash
   BRAIN_UID=$(id -u) docker compose run --rm --no-deps -v "$BACKUPS/decisions-TIME.json:/decisions.json:ro" operator-identity \
     python -m brain.operations.decisions compare /decisions.json
   ```

   It ends with 4 with a difference, else with 0. **A source may be switched on, once all is right, only when it was `on` in the file and step 4 named
   it:** one that step 4 did not name was off in the database that came back, where somebody may have switched it off since. **A line without `more`
   can be a decision made there too:** give no access back because of the file alone. Settings that are `unreadable`, or have a value `that is not
   shown`, you compare yourself. Run it again at the end: such a value may show only then. For what was decided after the file go by your own records.
   - **First every service identity, before the console starts:** the console's own `operator`, which whoever has a token that was lost
     could use at once, and those that read content (`decisions save` lists them all).
     Look with `operator_identity show` at each name in `BRAIN_OPERATOR_IDENTITIES`: an older backup brings back one that was disabled since.
     `operator-mcp` stays disabled.
     `operator_identity disable NAME` for each that was switched off, or had sources or principals taken away. For one that reads content,
     look with `service_identity show NAME`, put its whole sets right with `set-sources` and `set-principals`, and only then
     `enable NAME --expected DIGEST` ("Service identities that read content").
   - **Then start the console.** For every source, in this order:
     - whether it was removed: remove it again, and nothing else is to be done for it;
     - the settings: scope, exclude rules, what counts as public, addresses. **No connection test and no `dry-run` before they are right:**
       both send the credential, also for a source that is off;
     - the credential: put it in again if you changed the settings, or have no file to compare with. That holds for one that was entered
       in the console and for a file in `BRAIN_SECRETS_DIR`: the older one would go to the newer address;
     - the approval: `onboard unbind` if it was taken back, or approve again if you changed the settings;
     - the retired collections: `retire retire`;
     - when all of it is right, switch the source on.
   - `operator-mcp` last: first reject in the console every request that waits for a person there, and only then `operator_identity enable operator-mcp`.
6. **`rebuild_index rebuild`,** with the worker still stopped ("Rebuilding the document index").
7. **Note the time (`SELECT now();`), then start the worker.** A source is ready when **both** hold:
   - a reconcile of it began after that time and succeeded (its runs in the console);
   - this, with the time that you noted, does not name it any more:

   ```sql
   SELECT s.name, count(*) FROM sources s JOIN assets a ON a.source_id = s.id
     JOIN permission_evidence e ON e.id = a.current_evidence_id LEFT JOIN collections c ON c.id = a.collection_id
     WHERE s.enabled AND a.deleted_at IS NULL AND c.retired_at IS NULL AND e.status = 'known' AND e.read_at < 'TIME'
     GROUP BY s.name;
   ```

   The first alone is not enough: a reconcile out of the backup that is taken up again looks like a new one, and at a rate limit it ends
   well without reading everything again. The SQL counts the items that would be shown by rights that were read before. The SQL alone
   is not enough either: a source without such an item in the backup is never named, and what is new comes with its first reconcile.

   **Switch off again every source that does not get ready.** One without a `reconcile_schedule` never does unless you give it one. When
   all are ready, look at `retire list` again: a collection that was first seen and retired since the backup is back only now, and
   `retire retire` takes it. If one that you know was retired is not there, a pass can have missed it: keep its source off.
8. **Start the API and the MCP server,** and last the schedules and the request runner, where it was on.

**Later:** a source that you switch on, or a collection that you reinstate, is shown by the rights of the backup until its next reconcile
has ended. So do it as in step 7, `retire list` included, with the API and the MCP server stopped. They can run when the permission
freshness window (`BRAIN_PERMISSION_FRESHNESS_SECONDS`, a day by default, or that of its type) has passed since the backup and no
collection of the source was retired since.

**Not about access:** what was purged since is back, and its retention begins anew. Sources added since are gone, but not their entered
credentials: replace those at their source. **Who may call is not in the database either:** the file `caller_tokens` is as it is now, so a
caller whose line was taken out since stays out, and one that was added since has a token but perhaps no identity in the restored
database.

## Finding gaps

`python -m brain.operations.gaps` (M12-3) shows, per source and collection, how many items are in each state, why, what
extraction and indexing left out, and how many items nobody can see because their permissions could not be read.

```sh
uv run python -m brain.operations.gaps [SOURCE] [--only-gaps] [--json] [--timeout-seconds N]   # N: 1 to 120, default 60
```

- **For operators only.** The numbers are not filtered by permission: a denied or failed item is a gap that nobody may see. It
  needs the deployment's settings and the database password, as `brain.operations.retire` does, and has no login and no
  listener. Since M13-20 an operator can also ask for it over MCP, with the tool `list_gaps` ("Operator MCP server"), or at `GET /api/gaps`
  on the console's listener. Do not pass its output on to users. It names no item: to look at one, use the source itself.
- **`SOURCE`** is the exact name of a source (no case folding or pattern). Without it, every source that is not removed is
  shown; a removed one only when named (`state: removed`).
- **Per source**: `name` (`source` in the lines), `state` (`on`, `off`, `draft`, `removed`), `last_pass` (when the latest sync or
  reconcile that **succeeded** ended) and `partial` (that pass did not observe the whole source). Both are `-` (`null`) if none has.
  Then `last_sync_error` and `last_reconcile_error` (M12-131): the error class of the latest sync and of the latest reconcile,
  `-` (`null`) when that run succeeded, goes on, or there was none. **Both are of the latest run only:** while the next attempt
  of a source that always fails goes on, the field is empty, and `last_pass` is still old. For the times of the runs, see
  `get_source` ("Operator MCP server") or the console.
- **Per collection** that has a live item: its external id and name (`-` for the items without one), `retired`, the items in the
  states `discovered`, `indexed` (fetched and stored), `stale`, `denied`, `skipped` and `failed`, `total` (the live items) and
  `without_state` (live items in none of the six; it should be 0). Deleted items count nowhere.
- **`reason` lines** say why items are `stale`, `denied`, `skipped` or `failed`. A reason is shown only when it is a code (letters,
  digits and `_`, at most 100). `other` counts every other text a connector gave, and the reasons after the 50 most frequent
  of a collection and state. No answer to a user holds a reason.
- **`gap` lines** count live items whose current revision was fetched. An item can be in several; a count of zero has no line:

| `gap` | Meaning |
|---|---|
| `not_extracted` | The extract job has made nothing of the revision yet, or set it aside ("Extraction stalls") |
| `no_extractor` | No extractor takes the media type |
| `extraction_failed` | The extraction failed; `code` says how |
| `not_indexed` | The index holds nothing of the item, or another revision. It also counts items that nobody may see (without known permission evidence): the index leaves them out on purpose. Not shown for a retired collection, whose items leave the index on purpose |
| `index_incomplete` | Vectors or chunks are missing; `code` says why |
| `pages_without_text` | Documents (not pages) of which the extraction read no text from at least one page or slide, whether there was none or OCR did not read it ("Pages without text" below). The item is indexed and in no other state for it; no page or document is named |
| `code_not_indexed` | Only for a source of GitHub: files that code search does not have (M08-31). The document index can have them all the same. Not shown for a retired collection. `code` says why |
| `permission_unknown` | The connector could not establish the permissions from what the source says, or a late read contradicts the current one. Nobody sees the item (M12-50) |
| `permission_error` | The read of the permissions failed, or a change of the item could not be applied and the platform hid it. Nobody sees the item |
| `permission_missing` | The item has no permission evidence at all. Nobody sees the item |

- **The codes of `code_not_indexed`.** They say what the last `code_index` job of the source saw; the report does not ask Zoekt.
  Between the job that gives an archive and the next one nobody has looked, and there is no line.

  | `code` | Files |
  |---|---|
  | `not_served` | The indexer took the archive of their repository, and Zoekt did not serve it when the last job looked. See "Code search" for what to do. An older version of some can still be found |
  | `waiting` | An archive that an earlier job gave still waited at the last job: the indexer is down or behind. After a `reindex` these can also be files that Zoekt serves |
  | `left_out` | The newest archive of their repository does not hold them: over 1 MiB or `BRAIN_MAX_ITEM_BYTES`, without a blob in the mirror, a path that is not UTF-8, or past the first 1 GiB. Also a file that came or changed since the last job, which the next one takes |
  | `no_archive` | Their repository has no archive: before its first `code_index` job; after a purge asked to remove it, until the first job after the indexer's pass; when every file is left out; without a mirror |

  **Without a code index (`BRAIN_ZOEKT_URL` or `BRAIN_ZOEKT_SPOOL_DIR` unset on the worker) every file of a GitHub source is counted as
  `no_archive`,** also with `--only-gaps`. That is true, and the report cannot know whether it is meant: pass over the line there.
- **What to do about a `permission_` line.** The items are stored and stay hidden until a sync or reconcile reads their
  permissions. `permission_error`: check that the source answers, that its credential may read permissions, and the `reason`
  lines; a pass that reads the permissions again clears the line. `permission_unknown`: look at the permissions in the source
  itself (for a file share, a file whose owner or group has fewer rights than others, for example), mend them and sync.
  `permission_missing`: queue a reconcile; if the line stays, it is a defect to report. The report names no item and no
  reason; the dry run of a source counts them before it is switched on. An item whose content could not be read either is not
  in these lines: it is counted in its state, such as `denied`, `skipped` or `failed`. A line that stays the same is not
  always a fault: a source can hold items whose rights the platform does not calculate, and those stay hidden on purpose.
  Items with `known` permissions are not counted, even when these let nobody in, nor are permissions that are too old (the
  scheduler warns of those). A retired collection has no `permission_` line.
- **`--only-gaps`** leaves out the collections whose every item is `indexed` and that have no `gap` line.
- **Output.** Lines on stdout, fields separated by TAB, one block per source; `--json` prints one object, `{"sources": [...]}`.
  Names are escaped in the lines as for `retire`; `--json` gives them back unchanged.
- **Snapshot.** All numbers of a run are from one read-only snapshot. `--timeout-seconds` bounds each statement, not the run.
- **Exit codes.** 0 success, with or without gaps; 2 usage; 3 `refused: unknown source`; 1 any other failure. Logs go to stderr.

## Container image

```bash
docker build -t brain:dev .                    # multi-stage image from uv.lock (uv sync --locked --no-dev)
docker run --rm --read-only --tmpfs /tmp --user 12345:0 -p 127.0.0.1:8000:8000 brain:dev   # any user ID in group 0, read-only root
curl -fsS localhost:8000/healthz               # {"status":"ok"}
```

The runtime stage has no compiler, no `uv` and no `pip`. It holds only `/app/.venv`, `/app/migrations` and the Debian `git` and `ca-certificates` packages (M05-7). It runs as user `10001` with group 0, and the default command
is `python -m brain.api`. The image sets `BRAIN_HTTP_HOST=0.0.0.0` (the code default is `127.0.0.1`, which a published
port cannot reach); `BRAIN_HTTP_PORT` stays `8000`. The service writes nothing to disk. Secrets are read only from
files under `BRAIN_SECRETS_DIR` (default `/run/secrets`), never from environment variables.

## Dev stack (Docker Compose)

```bash
scripts/dev/make-dev-secrets.sh                  # random dev secrets in secrets/ (git-ignored); safe to run again
BRAIN_UID=$(id -u) docker compose up -d --wait   # every service; returns when all are healthy and the one-shots exited 0
docker compose down -v                           # stop and delete the stack's data, the credentials typed in the console too
```

**The operator console** is then at http://127.0.0.1:8081/. Sign in with the content of `secrets/operator_token`. More below
("The console in the stack").

- `make-dev-secrets.sh` creates `secrets/postgres_password`, `s3_access_key`, `s3_secret_key`, `s3_config.json` and
  `smb_password` (the one login account of the Samba stand-in; 32 random alphanumeric characters; mode 0600, directory 0700), `operator_token`
  (what signs you in to the console; the same form and mode), `operator_mcp_token` (mode 0600 and **empty**: the operator MCP server is off until
  you write a token into it, "Operator MCP server"; the script never writes into it, and says in one line whether it has content; do not rotate this one by deleting it) and the four `opensearch_*` files (mode 0444; see "The search index" below), and keeps any file that already exists. Delete a file to rotate it. It prints nothing
  secret. Compose mounts these as `secrets:` files under `/run/secrets` (`brain` sees `postgres_password` as
  `database_password`). It never writes through a symlink: if `secrets/` or one of these files is a symlink (or not a
  regular file) it exits non-zero naming the path, before writing anything, and leaves the link alone; new files are written
  to a temporary file in `secrets/` and renamed into place. Delete the link yourself if you want the script to create a file there.
- Compose does not change the owner of a mounted file, so `brain` runs as your own user ID (`BRAIN_UID`, group 0).
  Without `BRAIN_UID` it runs as `10001`, which cannot read your 0600 files.
- `BRAIN_UID=0` (what `$(id -u)` gives when you are root, or in some CI containers) runs `brain` as root. That drops the non-root
  property the image is built for. It is acceptable only for this local dev stack. The recommended way is a non-root user who owns
  `secrets/`; only that user's ID needs to read the 0600 files.
- Services (all pinned to a version tag; ports are published on `127.0.0.1` only): `s3-init` is a one-shot service that creates the
  content store bucket and exits 0; `brain` starts after it. `migrate` is a one-shot that runs `python -m brain.core.migrate upgrade`
  from the image (idempotent) and exits 0.
- `worker` (M08-10) is `python -m brain.worker` from the same image, user, read-only root and secrets as `brain`, with no published
  port and only `BRAIN_DATABASE_HOST`, `BRAIN_CONTENT_STORE_ENDPOINT`, `BRAIN_TIKA_ENDPOINT`, `BRAIN_OFFICE_EXTRACTOR_ENDPOINT`, `BRAIN_GIT_MIRROR_DIR`, `BRAIN_SOURCE_SECRETS_DIR`, `BRAIN_ZOEKT_URL`, `BRAIN_ZOEKT_SPOOL_DIR`, `BRAIN_SEARCH_URL`, `BRAIN_SEARCH_USERNAME` and `BRAIN_SEARCH_CA_FILE` set. It starts
  after `postgres`, `opensearch`, `s3`, `tika` and `office-extractor` are healthy and `s3-init`, `migrate`, `spool-init`, `git-mirrors-init` and `source-credentials-init` exited 0. Its healthcheck checks that PID 1 is `python -m brain.worker` (it has no HTTP
  endpoint; readiness through the job heartbeat is M12's); a worker that refuses to start exits 2, so `up --wait` fails.
- `office-extractor` (M07-17) is `python -m brain.extraction.office_service` from the same image and user, read-only, no
  capability, `/tmp` a 64 MiB tmpfs, no secret, volume, port or variable, `restart: unless-stopped`. It and `tika` are in the network
  `extraction` alone (`internal`, gateway mode `isolated`: **Docker Engine 28.0 or later**), the worker in that and the default one.
  `scripts/dev/smoke-extraction-network.sh` checks it on the running stack.
- `request-runner` (M13-22) is `python -m brain.operations.request_runner` ("The request runner") from the same image, user and hardening as `worker`,
  with the secrets, the spool and the Git mirrors that a purge needs, no published port, and 30 seconds to stop.
- **The console in the stack** (M13-8). `console` is `python -m brain.worker.console` ("Operator console" above) from the same image,
  user and hardening as `worker`, published on `127.0.0.1:8081` and, for the operator MCP server, `127.0.0.1:8082` only. Inside the stack it listens on every interface, so the other
  containers reach it too, and need the token. **In a checkout from before M13-8, run `scripts/dev/make-dev-secrets.sh` again** before the
  next `up`: it adds `secrets/operator_token` and keeps the others. Without that file `up` fails with "bind source path does not exist". The same
  holds for a checkout from before M13-23 and `secrets/operator_mcp_token`, which it makes empty.
  - **Two one-shots.** `operator-identity` runs `operator_identity add operator`, so a fresh stack has its operator. It exits 3, and the console does
    not start, when the enabled identity holds principals or sources. An identity that is disabled counts as disabled, whatever it holds: the
    console starts and answers 403. `source-credentials-init` gives the volume below to `${BRAIN_UID}:0` with
    mode 2770 and exits 1 when the mount point is a link or not a directory, and then neither `console` nor `worker` starts.
  - **The volume `source-credentials`** (`/data/source-credentials`, `BRAIN_SOURCE_SECRETS_DIR`) holds the credentials typed in the console: read-write in
    `console`, read-only in `worker`, in no other service. They are not encrypted, and `docker compose down -v` deletes them. Back it
    up and restore it together with the database ("Entered source credentials", "Backup and restore").
  - **The healthcheck is liveness only** (`GET /healthz`). `console` is healthy also with a missing token, a locked-out operator, no
    database or an unusable volume: each request answers for that with 401, 403 or 503.
  - **Rotate the token.** The container keeps the old file, and the old token works, until it is restarted:

    ```bash
    rm secrets/operator_token && scripts/dev/make-dev-secrets.sh
    docker compose restart console
    ```

  - **Lock the operator out.** Deleting `secrets/operator_token` locks nobody out of a running console. These do:

    ```bash
    # at the next request; stays after an `up`
    BRAIN_UID=$(id -u) docker compose run --rm --no-deps operator-identity python -m brain.operations.operator_identity disable operator
    docker compose stop console              # until the next `up`
    truncate -s 0 secrets/operator_token     # in place, at once; until the file is made again
    ```

    With a disabled operator the stack starts as usual, `operator-identity` says so in its log, and the console answers 403 to the right
    token. The way back is on purpose a command of its own:

    ```bash
    BRAIN_UID=$(id -u) docker compose run --rm --no-deps operator-identity python -m brain.operations.operator_identity enable operator
    ```

  - **A lock-out lasts as long as the database volume.** It is a row in the database and the token is a file, so after `down -v` the
    next `up` makes the identity again, enabled, and the same token works. **If the token leaked, rotate it before you run `enable`, and
    before an `up` that follows a `down -v`.**
  - **Settings of a connection test** must be equal in `worker` and `console`, or the test does not tell what a sync does:
    `BRAIN_SOURCE_SECRETS_DIR`, `BRAIN_LOCAL_ROOTS`, `BRAIN_EMBEDDINGS_CREDENTIAL_REF`, `BRAIN_MAX_ITEM_BYTES`, every `BRAIN_GIT_*` and every `BRAIN_FETCH_*`,
    and the SMB library's `LM_COMPAT_LEVEL`, `NTLM_ALLOW_WEAK_KEYS` and `PYSPNEGO_LOG_CFG`.
    `check-compose-services.sh` fails otherwise.
  - **The operator MCP server** is `http://127.0.0.1:8082/mcp`, off until you switch it on ("Operator MCP server"). `operator-mcp-identity`, in the
    profile `operator-mcp`, makes its identity when you run it; `up` never does.
  - `scripts/dev/smoke-console.sh` checks all of this on the running stack. It makes a new operator token and restarts services. It runs
    `smoke-operator-mcp.sh` too, so it refuses, before it changes anything, when you have switched the operator MCP server on.
- **Git mirrors** (M08-12). The named volume `git-mirrors` is mounted read-write in `worker`, `console` (M13-8: a connection test of a GitHub source uses the mirrors and their locks) and `request-runner` (M13-22: a purge deletes them) only, at `/data/git-mirrors`, and
  `BRAIN_GIT_MIRROR_DIR=/data/git-mirrors` points the mirror store there (the GitHub connector and the code index job use it). The
  one-shot `git-mirrors-init` (the worker's image, root with only `CHOWN` and `FOWNER`) gives the mount point to
  `${BRAIN_UID}:0` with mode 0700 and exits 1 if it is a link or not a directory, and then none of the three starts. It puts
  nothing into the volume. No other service mounts it, the indexer included. The volume has no size bound of its own
  (`BRAIN_GIT_MAX_MIRROR_BYTES` bounds each mirror; a quota is the deployment's). `scripts/dev/smoke-git-mirrors.sh` checks all of
  this on the running stack and syncs a synthetic repository in the worker.
- **A changed `BRAIN_UID`** leaves the mirrors already in the volume owned by the old user, so `worker`, `console` and `request-runner` cannot read them: the
  init sets the owner of the mount point only. To recover, stop and remove `worker`, `console`, `request-runner` and `git-mirrors-init`, remove the volume
  `<project>_git-mirrors` (`brain_git-mirrors` unless you chose another project name), then `up` with the new `BRAIN_UID`. The new
  user must be able to read the files in `secrets/`:

  ```bash
  docker compose rm --stop --force worker console request-runner git-mirrors-init
  docker volume rm brain_git-mirrors
  BRAIN_UID=<new user id> docker compose up -d --wait
  ```

  This deletes only the mirrors (never use `docker compose down -v` for this: it deletes every volume). The next sync clones them
  again, and file changes of that sync may appear only after the next reconcile (M05-11 decision 4). The volume `source-credentials` needs
  nothing: its files are read through their group, and a new value replaces a file.
- **The Zoekt archive indexer** (M08-10; the spool contract is `docs/work/M08-5.md` decision 3). The worker writes index requests
  `<name>.<snapshot>.tar` and removal requests `<name>.delete` (`<name>` is `brain-<source UUID>-r<id>`) into the `zoekt-spool`
  volume at `/data/spool`, each as a dot file renamed into place. `zoekt-indexer` runs `scripts/zoekt-indexer/indexer.sh /data/spool
  /data/index` in the pinned Zoekt image: every 2 s it deletes every entry that is a link, not a regular file or not a valid name,
  takes the newest archive per name, runs `zoekt-archive-index -incremental=false -disable_ctags
  -parallelism 1 -shard_limit 50000000 -name <name> -branch <snapshot> -commit <snapshot> -index /data/index/.staging <file>` (timeout
  1800 s, SIGKILL a minute later; output discarded), renames
  the new shards into `/data/index` and then deletes every other `<name>_v*` file there (M08-14); a `.delete` deletes every
  `<name>_v*` file. Then it deletes the request. It logs only `indexed`, `index_failed`, `removed` and `discarded`
  with a validated name. Every `.delete` that waits is done at the beginning of a pass and again before each archive of it: an
  archive of the same repository that is not newer goes with it, and a newer one is indexed afterwards (M08-31). When it starts, before the first pass, it removes `/data/index/.staging`, where an indexer that was killed
  at work leaves a half-made shard; it does so only when the index is a directory and no link, and exits 1 when it cannot (M12-78).
  It touches `/tmp/indexer-alive`, which the healthcheck and the probes read, after every request and pass, and every second while the
  tool works, up to a minute past its timeout. While the tool works `/data/index/.at-work` names its request: an indexer that starts, finds the spool in order and
  finds there the name of an archive that still waits was killed at it, drops that one request (`status=killed`) and exits 1 if it
  cannot remove the mark. At SIGTERM it ends the tool (with SIGKILL after five seconds), removes the mark and exits 143; the request stays. A path argument that ends
  in `/`, `/.` or `/..` is a usage error, since a link behind such an ending would be followed (M08-30).
  Before every pass it checks the spool (a directory, not a link, writable, no sticky bit, nothing for
  others) and exits 1 otherwise. `spool-init` (one-shot, root with no capability) runs `indexer.sh --init /data/spool`: `chmod 2770`,
  then it requires owner 0, group 0, mode 2770, else exits 1, and neither the worker nor the indexer starts. The indexer runs as the
  image's user plus group 0 (`group_add`), so it reads and deletes the worker's group-0 files. Only `spool-init`, `worker`, `request-runner` and
  `zoekt-indexer` mount the spool; only `zoekt-indexer` and the `zoekt-index` tool write the index (`zoekt` mounts it read-only).
  `docker compose logs zoekt-indexer` shows what it did.
  `brain` 8000; `postgres` 16 on 5432 (user `brain`, database `brain`); `opensearch` 3.x single node, no published
  port (see "The search index" below); `s3` (SeaweedFS) on 8333. Each has a
  healthcheck and `brain` starts only when the other three are healthy. `samba`, `tika` and `zoekt` (below) start with the
  rest; only the worker waits for one of them (`tika`). The licence (Apache-2.0) and maintenance statements about
  SeaweedFS, and the reasons against MinIO, are as understood when this was written, not re-verified; re-check them before anyone
  relies on them (for example before production, M12).
- **The search index** (M08-17). `opensearch` runs with its security plugin on and TLS on 9200, and publishes no port. `worker` and
  `brain` reach it at `https://opensearch:9200` as the user `admin`, with the CA certificate and the password as mounted files. The
  smaller roles of M08-18 are not used here. The node has no other account: the image's demo installer, which adds six accounts whose password
  is their name, never runs, and the healthcheck passes only when `admin` can log in and is the node's one account.

  | File in `secrets/` | Mode | Mounted in |
  |---|---|---|
  | `opensearch_password` | 0444 | `opensearch`, `worker`, `brain` |
  | `opensearch_ca.pem` | 0444 | `opensearch`, `worker`, `brain` |
  | `opensearch_server.pem` (names `opensearch`, `localhost`, `127.0.0.1`; 365 days) | 0444 | `opensearch` |
  | `opensearch_server_key.pem` | 0444 | `opensearch` |

  They are 0444 because the image reads them as its own user; the 0700 directory `secrets/` keeps other users of the machine out. The CA's
  private key is not kept. `make-dev-secrets.sh` needs `openssl`. **In a checkout from before M08-17, run it again** before the next `up`: it
  adds these files and keeps the others.
  - **New certificates.** The script makes the three certificate files again when one is missing, they do not fit together, or they end
    within 30 days. Compose does not recreate a container because only a secret's file changed, so then run
    `BRAIN_UID=$(id -u) docker compose up -d --wait --force-recreate opensearch worker brain`.
  - **A volume of the plain node** (from before M08-17) works: the first secured start adds the accounts and keeps the indexes.
  - **A new password, or an unhealthy `opensearch`.** The accounts are stored in the volume `<project>_opensearch-data` at the first secured
    start, and later starts use those. So after a new `opensearch_password` the node answers 401 and stays unhealthy. The same holds for a
    volume with any other account in it, such as one that was once secured with the demo accounts. A restart or a new container does not
    help, and such a volume must not stay in use, because its demo passwords are public: **remove the volume.**

    ```bash
    docker compose rm --stop --force opensearch
    docker volume rm brain_opensearch-data        # <project>_opensearch-data
    BRAIN_UID=$(id -u) docker compose up -d --wait --force-recreate opensearch worker brain
    ```

    This deletes only the index. The `index` job after each source's next sync writes that source again from the catalog and the content
    store; `docker compose exec worker python -m brain.worker.reindex --source NAME` does it at once. Never use
    `docker compose down -v` for this: it deletes every volume.
  - An `index` job that fails with `IndexBlocked`: the disk is nearly full (over 90 %, OpenSearch refuses a new index). Free some space;
    see "A disk that is nearly full" under "Search index".
- The dev stack is for local work only. Its credentials are generated on your machine, and the CI service containers
  use different, fixed synthetic ones.
- Troubleshooting (issue #30): if `up` failed with "address already in use" for a published port, free the port, then run
  `docker compose down` (or `docker compose up -d --wait --force-recreate brain`) before `up` again. A plain second `up`
  can report `brain` healthy while publishing no port: `docker port <project>-brain-1` prints nothing and `curl localhost:8000/readyz`
  is refused. Another `up`, or `down` then `up`, recovers.

Checks that `compose-smoke` runs (all plain bash with `jq`, under `scripts/dev/`; each has a `test-*.sh` that you can run
without Docker; `test-compose-config.sh` needs the `docker compose` plugin, but no daemon):

```bash
scripts/dev/test-check-pinned-images.sh && scripts/dev/test-check-containers.sh && scripts/dev/test-make-dev-secrets.sh
scripts/dev/test-check-secret-leaks.sh                                    # the secret check, with stub docker and git
scripts/dev/test-check-compose-services.sh                                # the configuration check, on synthetic JSON
scripts/dev/test-compose-config.sh                                        # every profile is rendered and checked
scripts/dev/test-check-jvm-heaps.sh                                       # Tika's forked-JVM heap check, on a fake /proc tree
scripts/dev/test-zoekt-indexer.sh                                         # the indexer with a stub zoekt-archive-index (non-root; dash or sh)
scripts/dev/compose-config.sh --images | scripts/dev/check-pinned-images.sh           # every image has a tag other than latest, or a digest
scripts/dev/compose-config.sh --format json | scripts/dev/check-compose-services.sh           # see below
docker inspect $(docker compose ps -q) | scripts/dev/check-containers.sh  # the stack: ports on 127.0.0.1 only; no PASSWORD/SECRET/TOKEN/... variable
docker inspect <container> | scripts/dev/check-containers.sh --read-only # also: HostConfig.ReadonlyRootfs is true
docker inspect $(docker compose ps -q) | scripts/dev/check-containers.sh --limits   # also: a memory and a CPU limit (Memory, NanoCpus above 0)
scripts/dev/check-build-context.sh                                       # the build context holds no secrets/ or .env* file
scripts/dev/smoke-zoekt-indexer.sh                                       # the running stack: a synthetic request indexed, found, removed
scripts/dev/smoke-git-mirrors.sh                                         # the running stack: the mirror volume, a synthetic sync, the init's refusals
scripts/dev/smoke-console.sh                                             # the running stack: the console, its volume and mounts, lock-out, rotation, stops, leaks
scripts/dev/smoke-operator-mcp.sh                                        # the running stack: the operator MCP server off, on and off again (smoke-console.sh runs it)
scripts/dev/smoke-search-index.sh                                        # the running stack: the secured index, wrong settings refused, a synced document found
scripts/dev/smoke-console-browser.sh                                     # the running stack in Chrome: a source added, synced and removed in the console (below)
scripts/dev/smoke-operator-journey.sh                                    # the running stack in Chrome: a source set up and removed over MCP, a hostile client (below)
```

The job `static` runs `scripts/dev/check-pinned-actions.sh` (its test: `test-check-pinned-actions.sh`): every `uses:` under `.github/` is a local
path or a full commit id with the version in a comment. To raise a version of an action: change the comment and the commit together, take the commit
from the action's release page, and look at the lines "Download action repository" in the run's log.

**Not run by `ci`:** `scripts/dev/smoke-decisions-origin.sh` (M12-97) tries which database a file of `decisions save` is of, with real replicas and
restores. Run it when `src/brain/operations/decisions_origin_calc.py`, `_made` in `decisions_commands.py`, the script or the PostgreSQL image in
`compose.yaml` changes, and put its output into that pull request. It takes about 70 s and needs docker and uv, but no running stack.

`smoke-console-browser.sh` (M13-13) needs Chrome (`BRAIN_TEST_CHROME`, or in the `PATH`) and the Python environment of `uv sync --locked`, and
fails without them. It goes the operator's whole way on the console's page, against a synthetic issue tracker in a container that only the
script adds. It checks that nothing is fetched without an entry in `BRAIN_FETCH_ALLOW`, who finds the synced issue before and after the removal, and
that neither the entered credential nor the operator token is in an answer, a log, `docker inspect` or a dump of the database.
**It makes `worker` and `console` again twice**: with the entry for the tracker, and at the end with the committed configuration. It takes about a
minute and removes its source, container and files, also when it fails or is stopped by a signal; what a killed run left, the next run removes.
The row of the removed source stays. With `--interrupted`, as in CI, it is first stopped once and killed once in the middle.

`smoke-operator-journey.sh` (M13-24) needs what `smoke-console-browser.sh` needs. A client of the MCP library asks on the operator MCP server,
a person in Chrome confirms on the console's page, and readers with and without the right ask the readers' MCP server and the read API. A second
client does whatever it reads: nothing that needs a person may come of it. **It refuses, changing nothing,** when the operator MCP server is set
up, when `secrets/caller_tokens` has an entry, when a request is waiting, queued or running, or when the hour has too few requests over MCP left
(a run asks up to 20 of the 30, `--way` 2; it says how long to wait). **It changes and takes back:** it switches the operator MCP server on,
starts `mcp`, makes `worker`, `console`, `brain` and `mcp` again, adds an entry in `BRAIN_FETCH_ALLOW` for its synthetic tracker and tokens in
`secrets/caller_tokens`. At its end, also after a failure or a signal, these are gone, its sources are removed, what waits is rejected and its
identities are off. **What stays:** the rows of removed sources, of requests and of the reading identities `synthetic-journey-*`. `--way` runs
the way alone; `--interrupted`, as in CI, stops it once and kills it once first (8 minutes at most on CI's runner). To run it often, use a stack
of your own with a new database (`docker compose down -v`), never delete rows.

`compose-config.sh` is `docker compose --profile '*' config` of the repository (set `COMPOSE_FILE` for other files): every
profile, so a service under any of them is checked. `check-pinned-images.sh` treats a registry port as a port, not a tag: `localhost:5000/img` is unpinned, `registry.example:5000/team/img:1.2`
and `name@sha256:<digest>` are pinned. `check-containers.sh` allows a `*_FILE` variable that points under `/run/secrets` and
`BRAIN_SOURCE_SECRETS_DIR=/data/source-credentials` (this name with this value), and nothing else that matches the pattern. A line break in such a value is always a violation. The message names the variable and never prints the value. It also fails on input with no JSON value and
on an entry that is not a container. `check-build-context.sh` plants sentinel files in
`secrets/` and as `.env.<random>`, builds `scripts/dev/context-probe.Dockerfile` (it copies the whole context) with the repository's
`.dockerignore`, and fails if a sentinel or any top-level entry outside the allow-list is in it.

## Samba, Tika and Zoekt stand-ins

Three more services in `compose.yaml` (M04-9), for the file-share connector (M04-10), extraction (M07-4) and code search (M08-5).
The worker uses `tika` (`BRAIN_TIKA_ENDPOINT`). The file share connector reads any SMB server its source names, `samba` included, so
`samba` has no setting and no Compose dependency (see "SMB file shares"). Nothing in `brain` asks the `zoekt` web server yet; code search
adds its setting and the dependency when it first does.
Ports are on `127.0.0.1` only, with the host port from a variable; `tika` is in the closed network `extraction` and has none:

| Service | Port (variable, default) | What it is |
|---|---|---|
| `samba` | `BRAIN_SMB_PORT`, 1445 (container 445) | Samba 4.24 as a standalone server, one share `brain-test`, the synthetic users and groups of `scripts/dev/samba/users.list` (`fs-user-a`..`c`, `fs-group-x`..`z`, fixed IDs), one login account `brain_test` whose password is the secret file `secrets/smb_password`. SMB 3.1.1 only, always encrypted, NTLMv2 only, no guest, no anonymous listing; NT ACLs are stored in the `user.NTACL` attribute (`acl_xattr`: it needs no extra capability, unlike a mapping to POSIX ACLs, and the share is an ordinary volume). The share is empty at start. Only five capabilities are added (each commented in `compose.yaml`) |
| `tika` | none in the stack (M07-17); `test-services.sh` gives its own a free port | Apache Tika server 4.3.0, the plain image. `scripts/dev/tika/tika-config.json`: no pipes, fetchers or emitters, no per-request configuration; the parsing child JVM has `-Xmx512m` (`pipes.forkedJvmArgs`) and the server process `-Xmx256m` (`JDK_JAVA_OPTIONS`, the image's entrypoint takes no JVM options). Read-only root, `/tmp` is a 128 MiB tmpfs. `GET /version`, `PUT /tika` with `Accept: text/plain` |
| `zoekt` | `BRAIN_ZOEKT_PORT`, 6070 | `zoekt-webserver` with the JSON API (`POST /api/search`, `GET /healthz`) over the `zoekt-index` volume, mounted read-only. **Zoekt has no authentication** and returns every indexed shard to any caller: the port stays on loopback and permission filtering is the platform's job (M08-5) |
| `zoekt-index` | none | One-shot tool, profile `tools`, not started by `up`: `docker compose --profile tools run --rm --no-deps -v /path/to/repo:/repos/r:ro zoekt-index zoekt-git-index -index /data/index /repos/r` |

Images (as understood when written, not re-verified; re-check licences and maintenance before relying on them, M12): `quay.io/samba.org/samba-server:v0.10`
(the Samba project's container images from the samba-in-kubernetes team; build files MIT, Samba GPL-3.0; Fedora base; ships `smbd`, `smbclient`, `smbcacls`
and `smbcontrol`, so the healthcheck and the tests need no other image; about 770 MB; for development and tests only, never in the `brain` image),
`apache/tika:4.3.0` (Apache Tika, Apache-2.0, build files Apache-2.0; Ubuntu base, JRE only; the plain tag, not `-full`, which adds OCR and GIS tools; it has neither `curl` nor `wget`, so the healthcheck is a shell-only
HTTP request) and `ghcr.io/sourcegraph/zoekt:0.0.0-20261211025200-273b279f1963` (Zoekt, Apache-2.0, build files Apache-2.0; Alpine, non-root; one image holds the web server and the indexing tools; Zoekt has no release
tags, this tag is one build's timestamp and commit and does not move). Docker Hub is anonymous and rate-limited per address: a `429` on a pull means wait, not that the image is gone.

**Resource limits.** Every long-running service has `mem_limit` and `cpus`, for a 4-CPU, 16 GB machine shared by several agents' stacks: `brain` 512 MiB (and so has `mcp`, profile `mcp`, which is not in the sum below), `postgres` 512 MiB, `opensearch` 1.5 GiB (512 MiB heap),
`s3` 512 MiB, `samba` 512 MiB, `tika` 1536 MiB, `zoekt` 512 MiB, `worker` 1536 MiB (one answer of an extraction service being decoded at a time, as with the default `BRAIN_WORKER_CONCURRENCY` of 1, so raise the limit with it, M07-5), `office-extractor` 768 MiB (it parses Office files in a child process, M07-17), `console` 384 MiB, `zoekt-indexer` 1 GiB; the long-running services of the default stack add up to 9856 MiB (the one-shots: `s3-init` 128 MiB, `migrate`, `operator-identity` and `operator-mcp-identity`, which only a person starts, 256 MiB each, `spool-init`, `git-mirrors-init` and `source-credentials-init` 32 MiB each); no service has more than 2 CPUs. A service above its memory limit is killed by the kernel.
`docker stats --no-stream` after a run shows the peak against each limit. `check-compose-services.sh` (needs `jq`; `test-check-compose-services.sh` runs it on synthetic JSON without Docker) fails, naming the service and the rule
and never a value, when any service has an image without an exact version tag or digest (`latest`, `main`, `3` and `3.2` are floating; `postgres`, `chrislusf/seaweedfs` and `quay.io/samba.org/samba-server` are exact at two numbers,
listed in the script), a published port not on `127.0.0.1`, `privileged`, `volumes_from`, `devices`, a `host`, `service:` or `container:` value of `pid`, `ipc`, `network_mode`, `userns_mode`, `uts` or `cgroup`, a `container_name` or a variable whose name looks like a secret (`PASSWORD`, `PASSWD`, `PASSPHRASE`, a `PASS` word or word end such as `SMB_PASS`, `SECRET`, `TOKEN`, `ACCESS_KEY`, `API_KEY`, `PRIVATE_KEY`; a `*_FILE` under
`/run/secrets` is allowed, and `BRAIN_SOURCE_SECRETS_DIR` with exactly `/data/source-credentials`), a `-full` image tag (Tika's OCR and GIS extras), a capability added outside the list in the script (only `samba` adds `CHOWN`, `FOWNER`, `SETUID`, `SETGID`, `DAC_OVERRIDE`, and `git-mirrors-init` and `source-credentials-init` add `CHOWN` and `FOWNER`), or, for the
hardened services named in the script, no `cap_drop: [ALL]`, no `no-new-privileges`, or a writable root file system (the services that are read-only in `compose.yaml`); or when a long-running service (not `restart: "no"`, not profile-only) has no healthcheck or no memory or CPU limit.
It also holds **allowlists** (M08-10 decision 6, M08-17 decision 5), over the configuration Compose renders (never `compose.yaml` itself): every service must be in its mount table, and each service's volumes must be exactly its row (each entry compared as the whole rendered object: a named volume by its top-level key, a bind as the repository root plus a fixed path, read-only) and its tmpfs targets in its row; every key of a service must be in that service's key set (so `use_api_socket`, `develop`, `extra_hosts`, `labels` and any new key fail); `build` must be exactly the repository root and `Dockerfile`; `group_add` is allowed only as `["0"]` on `zoekt-indexer`; `security_opt` only as `no-new-privileges:true`; `init` and `stop_grace_period` only on `console`, which must have exactly `true` and `15s`. The settings a connection test shares with the worker must be equal in `worker` and `console` ("The console in the stack"). A service's `networks` is its row of the networks table (`tika` and `office-extractor` in `extraction` alone, `worker` in both, every other absent or only the default network), and top-level `networks` holds only the default network and `extraction`, the latter `internal`, with IPv6 off and the one driver option `gateway_mode_ipv4: isolated`, as Compose renders them (so no external network such as `host`). `office-extractor` must have `restart: unless-stopped`. Each service's secrets must be exactly its row of the secrets table (source and target; no `mode`, `uid` or `gid`), so the server key of `opensearch` and the two operator tokens of `console` cannot reach another service. `operator-mcp-identity` must be in the profile `operator-mcp` alone, and no service may wait for it: only a person starts it. The mount table, the key sets and the secrets table name the same services. Top-level keys are only `name`, `networks`, `secrets`, `services` and `volumes`; every top-level volume is in the table and exactly `{name: <project>_<key>}` (no `external`, `driver`, `driver_opts` or other name); every top-level secret is in the table of secret files and exactly `{name: <project>_<key>, file: secrets/<its file>}`. **A new service, mount, secret or service key fails until a reviewed change adds it to these tables** (with a fixture in `test-check-compose-services.sh` where a new kind of value appears). The check covers only what Compose renders from the repository's files, not `docker compose run -v` or another `-f` file added by hand. No input fails.

**Start them for tests: `scripts/dev/test-services.sh`.** It starts `samba`, `tika`, `zoekt`, `zoekt-indexer` and `opensearch-secure` from the same `compose.yaml` under a project named `brain-<suffix>` with ports Docker chooses on `127.0.0.1`, a
fresh `mktemp -d` directory (mode 0700) holding the generated `smb_password` (file 0600), the Zoekt index directory and the indexer's spool (mode 0700), and prints the `BRAIN_TEST_*` variables below. It downloads the images that are missing first, with up to three tries (`scripts/dev/pull-images.sh`, M12-88); nothing else is tried again. `zoekt` and
`zoekt-indexer` run as your own user and group there, so what your tests write into the spool and the index is readable and removable by both; the indexer needs no `spool-init` and no image build. On a shared machine, agents use it
with a suffix of their own instead of `docker compose up` with the default project (which clashes on fixed ports and names), and run `down` when done:

The plain OpenSearch of the backend tests is `opensearch-plain` (M08-17; profile `test`): security plugin off, plain http on `127.0.0.1:9200`, no volume. `docker compose up` does not start it; naming it does (see "Backend tests against real services").

`opensearch-secure` (M08-11; it has the image's demo accounts, so for tests only; profile `test`, so `docker compose up` never starts it, and it has no port in `compose.yaml`) is the pinned `opensearch` image with the security plugin on
and TLS on 9200, at most 1.5 GiB and 2 CPUs. The script makes, with `openssl`, a synthetic CA and a certificate for `localhost` and `127.0.0.1`, and a random password for the user `admin`,
in the same temporary directory (files 0444, because the image runs as its own user; the 0700 directory keeps others out), and removes them on `down`. The password reaches the image through the
entrypoint, which reads the file, so it is not in `docker inspect`. It starts in about 30 s to 2 minutes, and is the slowest of the services.

```bash
eval "$(scripts/dev/test-services.sh up mytask)"   # project brain-mytask; or without a suffix for a random one (printed on a # line)
scripts/dev/check-test-env.sh                      # every variable is set (the spool a 0700 directory of yours), Tika, Zoekt, an SMB and a secured OpenSearch login answer
uv run pytest
scripts/dev/test-services.sh down mytask           # removes the containers, volumes, network and the temporary directory
```

`smoke-stand-ins.sh` (the behaviour of the three services on the running dev stack: login, write, wrong password, anonymous, guest and SMB1 refused, an NT ACL for a synthetic group set and read back;
Tika's version and text extraction, no `/pipes`, no fetch header, the heap limits (`scripts/dev/tika/check-jvm-heaps.sh` in the container: every forked JVM, found by its first argument ending in `/java`, has exactly `-Xmx512m`, and at least one exists; the server has `-Xmx256m`); a synthetic Git repository indexed with `zoekt-index` and found through the published port, and an absent identifier not found),
`check-secret-leaks.sh` (the generated Samba password, or the secret file given as its argument, is in no tracked file, `docker compose config`, `docker inspect` or log, every profile included; reports found, not found or check failed per place (a failed command is never "not found"), never the value. Known limit: the one-shot `zoekt-index` runs are `docker compose run --rm`, so their log is gone before the check runs), `smoke-zoekt-indexer.sh` (the spool is 2770 group 0 in the worker; a synthetic request written in the worker by the M08-5 rule, with group 0, is indexed within 60 s and found in `brain-<uuid>-r<id>` at its snapshot through Zoekt's port, and a `.delete` removes it; `brain` has no `/data/spool`; `zoekt` cannot write `/data/index`) and `smoke-test-services.sh` (two
`test-services.sh` runs at once: different ports, passwords and spools, both answer, each indexer indexes and removes a request the host user writes into its spool, `check-test-env.sh` fails without the spool variable, the password of each `opensearch-secure` is in neither its `docker inspect` nor its log, both leave nothing behind) are the `compose-smoke` steps for these services.

## Backend test shards in CI (M01-10)

CI runs the backend tests as parallel shard jobs (`tests-<slug>`), each with its own service containers, three jobs without services (`tests-<job>`, M12-83) for the tests that need none, the job `scorecard` (M11-4: the run of the shard `corpus` over the public corpus, judged after the shards), and a final job named `ci` that is green only when every one of them, `static` and
`compose-smoke` succeeded. The shards are written in one place, `scripts/dev/ci-shards.toml`, whose header says how to add a test directory and how to rebalance. Locally:

```bash
python3 scripts/dev/ci_shards.py matrix              # the matrix of the shards with services (JSON)
python3 scripts/dev/ci_shards.py plain               # the matrix of the jobs without services (JSON)
CI=true uv run python scripts/dev/ci_shards.py run free --junit-dir <tmp>   # a job without services, as CI runs it (no BRAIN_TEST_* set; a skipped test is red)
uv run python scripts/dev/ci_shards.py times <tmp>   # judge the map by the JUnit files of several runs, <tmp>/<run>/junit-<slug>.xml (the map's header says how to fetch them)
uv run python scripts/dev/ci_shards.py check         # every test id is in exactly one shard (collection only, no services)
uv run pytest tests/search                           # run one directory; a shard is its `paths` and `--ignore`s (`matrix`), with the BRAIN_TEST_* services below
uv run python scripts/dev/ci_shards.py run-shard <slug> --junit-dir <tmp>   # a shard with services, as CI runs it (M12-121, below)
uv run python -m pytest scripts/dev/test_ci_shards.py -q   # tests of the check
uv run python -m pytest scripts/dev/test_scorecard_gate.py -q   # tests of the judge of the job `scorecard` (M11-4; how to run it: evaluation/README.md)
```

**A shard in two processes (M12-121).** A shard with `beside` runs those files in a second pytest process next to the rest, and the files of `alone` after both, with nothing beside them. A new test file needs no line: it runs in the first process. Put it in `alone` when it is a leak suite (`check` refuses one with a neighbour), has a limit on time or memory, or stops a process. The second process has PostgreSQL, OpenSearch, object store and stand-ins of its own; `run-shard` reads their addresses from `BESIDE_BRAIN_TEST_*` and starts nothing while one is missing or the same as the first's. To run such a shard here, start two sets of services (two `test-services.sh` suffixes and a second PostgreSQL, OpenSearch and object store) and export the second set's variables with the prefix `BESIDE_`. Without them, run the shard's parts one by one: `ci_shards.parts` names them.

## Backend tests against real services

```bash
BRAIN_UID=$(id -u) docker compose up -d --wait postgres opensearch-plain s3   # opensearch-plain: 127.0.0.1:9200, plain http
eval "$(scripts/dev/test-env.sh)" && uv run pytest
```

`scripts/dev/test-env.sh` prints `export` lines built from `secrets/` for the running dev stack (including the Samba variables; the Zoekt
and Tika variables come only from `scripts/dev/test-services.sh`, because the dev stack's index and spool are named volumes and its Tika publishes no port); the output contains
secrets, so use it only with `eval`. The CI `ci` job sets the same variables for its throwaway service containers, using
fixed synthetic values (commented in `.github/workflows/ci.yml`). Backend tests skip when a variable is unset locally and
fail in CI (`brain.testing.services` reads them: a missing variable skips the test locally and fails it when `CI=true`).

Each test session gets a fresh database `brain_test_<random>` on that server with every migration applied, dropped at the end
(`brain.testing.postgres`; the URL's role needs `CREATEDB`). A migrated database is a copy of a template, `brain_test_tmpl_<random>`,
for which each test process runs `migrations/` once (for each server and user) and which it drops when it ends; a killed process
leaves it, to be dropped by hand like its databases. Tests use the `pg_conn` fixture (rolled back after each test), or
`empty_database_url` for a database of their own. The network guard (`brain.testing.netguard`) is installed from
`tests/conftest.py` for the whole run: it blocks every non-loopback `connect`, `connect_ex` and `sendto` with
`NetworkAccessBlocked`, never resolves names, and has no allowance for any host, so the `BRAIN_TEST_*` services must be
published on the loopback interface (the Compose stack and the CI service containers are). The socket guard sees Python sockets only (httpx, asyncio, `socket`); libpq (psycopg) opens its own, so it
cannot intercept PostgreSQL. Instead `services.database_url()` (used by every test connection built from
`BRAIN_TEST_DATABASE_URL`, and by `temporary_database` and `rolled_back_connection`) checks the URL first and raises
`NetworkAccessBlocked` unless every `host` and `hostaddr` is a loopback IP literal or an absolute Unix-socket directory; names and
`service` entries are blocked, `PGHOST`, `PGHOSTADDR` and `PGSERVICE` are checked too, and nothing is resolved. A PostgreSQL connection
built by hand from some other string is not checked, so take the URL from `services.database_url()`.

| Variable | Meaning |
|---|---|
| `BRAIN_TEST_DATABASE_URL` | PostgreSQL connection URL for a database the tests may create and drop tables in |
| `BRAIN_TEST_OPENSEARCH_URL` | Base URL of an OpenSearch node the tests may create and delete indexes on |
| `BRAIN_TEST_S3_ENDPOINT` | Endpoint URL of the S3-compatible store (path-style requests) |
| `BRAIN_TEST_S3_ACCESS_KEY` | Access key for that store |
| `BRAIN_TEST_S3_SECRET_KEY` | Secret key for that store |
| `BRAIN_TEST_SMB_HOST` | Host of the Samba stand-in (always `127.0.0.1`: the network guard has no allowance for another) |
| `BRAIN_TEST_SMB_PORT` | Port of the Samba stand-in (SMB over TCP) |
| `BRAIN_TEST_SMB_SHARE` | Name of the share (`brain-test`; empty at start) |
| `BRAIN_TEST_SMB_USER` | The login account (`brain_test`) |
| `BRAIN_TEST_SMB_PASSWORD_FILE` | Path of a file holding that account's password; the password itself is never in a variable |
| `BRAIN_TEST_SMB_SHARE_DIR` | The share's root as a host directory (mode 0777), where the tests create files, links and FIFOs (from `test-services.sh` only) |
| `BRAIN_TEST_TIKA_URL` | Base URL of the Tika server (`GET /version`, `PUT /tika/xml`) |
| `BRAIN_TEST_ZOEKT_URL` | Base URL of the Zoekt web server (`GET /healthz`, `POST /api/search`) |
| `BRAIN_TEST_ZOEKT_INDEX_DIR` | A host directory the tests may write index shards into, which that Zoekt web server serves (from `test-services.sh` only) |
| `BRAIN_TEST_ZOEKT_SPOOL_DIR` | The spool of that run's `zoekt-indexer` (mode 0700, yours): requests written into it by the M08-5 rule are indexed into `BRAIN_TEST_ZOEKT_INDEX_DIR` or removed from it (from `test-services.sh` only) |
| `BRAIN_TEST_OPENSEARCH_SECURE_URL` | `https` base URL of the OpenSearch with its security plugin on (this and the next three from `test-services.sh` only) |
| `BRAIN_TEST_OPENSEARCH_SECURE_CA_FILE` | PEM file of the synthetic CA that signed its certificate (`localhost`, `127.0.0.1`) |
| `BRAIN_TEST_OPENSEARCH_SECURE_USERNAME` | Its user (`admin`) |
| `BRAIN_TEST_OPENSEARCH_SECURE_PASSWORD_FILE` | Path of a file holding that user's password; the password itself is never in a variable |

Tests of `tests/connectors/files/` that need known evidence fail with one message when the suite runs as the kernel's overflow user or group (65534, `nobody`), which never becomes a principal; use another unprivileged user.

Agent framework:

```bash
python3 -m pytest scripts/agents/tests -q      # tests of the agent framework
python3 scripts/agents/schedule.py             # what the Orchestrator would do next
python3 scripts/agents/merge_gate.py <pr>      # whether a PR may merge
```

Optional guard: set `BRAIN_FORBIDDEN_TERMS` to a comma-separated list (case-insensitive) of terms that must never
appear in any tracked file or file name. `test_no_forbidden_references_anywhere` then fails if one does, and is
skipped when the variable is unset. Keep the list in your own environment, never in the repository.

```bash
BRAIN_FORBIDDEN_TERMS="term1,term2" python3 -m pytest scripts/agents/tests -q
```

## Console page (M13-9)

The operator console's page is static files in `src/brain/console/` (no Python, no build step). Its tests in `tests/console/` drive the Chrome of
the machine through `--remote-debugging-pipe` with the standard library only, against a stub of the API on `127.0.0.1`. They need no service.

```bash
uv run pytest tests/console                  # about 4 minutes; skipped without Chrome locally, failed in CI
BRAIN_TEST_CHROME=/path/to/chrome uv run pytest tests/console   # a Chrome or Chromium that is not on PATH
# "never true: ... #main > *" with an empty page: Chrome drops what it loads (net::ERR_NETWORK_CHANGED) when a
# Docker network or container comes or goes on the same machine. Run it again without that beside it.
uv run python -m tests.console.serve         # open the page against the stub: prints its address and a synthetic token
```

`tests/console/contract/` holds one example per answer of the console API (`docs/work/M13-9.md`, decisions 23 and 24), and
`tests.console.contract_check.problems(request, status, body)` checks an answer against that contract. M13-5 and M13-6 run it on their real answers.

## Queue maintenance (M12-9)

The worker process (`engine.serve`) runs a maintenance loop: it marks `sync_runs` rows that no live job attempt owns as `failed` (`counts.error_class` `RunAbandoned`), and deletes finished jobs (`succeeded`, `dead`) past their window, in batches of 1000. The newest job of each scheduler key (sync and reconcile, per source) and the jobs of a still-open pipeline run are kept. `sync_runs` rows are never deleted. Settings:

| Variable | Default | Meaning |
|---|---|---|
| `BRAIN_JOB_RETENTION_SUCCEEDED_SECONDS` | `604800` (7 days) | Age (from `updated_at`) at which a `succeeded` job is deleted (1 day to 10 years) |
| `BRAIN_JOB_RETENTION_DEAD_SECONDS` | `2592000` (30 days) | The same for a `dead` job (1 day to 10 years) |
| `BRAIN_SYNC_RUN_STALE_GRACE_SECONDS` | `300` | Time after a lease expired before its run is swept (0 to 86400) |
| `BRAIN_MAINTENANCE_INTERVAL_SECONDS` | `300` | Pause between maintenance ticks (10 to 86400) |

Lease, retry, sweep and retention times come from each process's own clock, so a deployment on several hosts needs synchronised clocks.
