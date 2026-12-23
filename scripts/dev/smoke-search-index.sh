#!/usr/bin/env bash
# End-to-end check of the search index of the running dev Compose stack (M08-17 criteria 1, 4, 5, 6 and
# 7; compose-smoke runs it). It talks to the project `docker compose` picks (set COMPOSE_PROJECT_NAME for
# another one) and needs jq and openssl on the host. It restarts `opensearch` once.
#   scripts/dev/smoke-search-index.sh
# Everything is SYNTHETIC: one generated text served by the fake connector of brain.testing, made-up
# principals, and the certificates and password of make-dev-secrets.sh. No secret is printed or passed
# as an argument. The source it adds is disabled at the end.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root"

pass() { echo "ok: $*"; }
die() {
  echo "FAIL: $*" >&2
  exit 1
}
random_word() { LC_ALL=C tr -dc 'a-z0-9' </dev/urandom | head -c 16 || true; }

started="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
extra="smoke-extra-$(random_word)"
source_id=""

# account <PUT|DELETE>: add or remove one more account (random password) through the security API.
account() {
  docker compose exec -T -e "VERB=$1" -e "NAME=$extra" worker python - <<'PY'
import os, secrets, ssl, httpx
password = open("/run/secrets/search_password").read()
context = ssl.create_default_context(cafile="/run/secrets/search_ca.pem")
body = {"password": secrets.token_urlsafe(24) + "-Aa1"} if os.environ["VERB"] == "PUT" else None
answer = httpx.request(
    os.environ["VERB"],
    "https://opensearch:9200/_plugins/_security/api/internalusers/" + os.environ["NAME"],
    json=body, auth=("admin", password), verify=context, trust_env=False, timeout=30,
)
assert answer.status_code in (200, 201), answer.status_code
PY
}

disable_source() {
  docker compose exec -T -e "SOURCE=$source_id" worker python - <<'PY'
import os, psycopg
from brain.config import Settings
from brain.core.db import connection_kwargs
with psycopg.connect(**connection_kwargs(Settings())) as conn:
    conn.execute("UPDATE sources SET enabled = false WHERE id = %s", (os.environ["SOURCE"],))
PY
}

account_added=false
cleanup() {
  [ "$account_added" = false ] || account DELETE >/dev/null 2>&1 || echo "could not remove the account $extra" >&2
  [ -z "$source_id" ] || disable_source >/dev/null 2>&1 || echo "could not disable source $source_id" >&2
}
trap cleanup EXIT

node="$(docker compose ps -q opensearch)"
[ -n "$node" ] || die "opensearch is not running"

# --- criterion 1: the node ------------------------------------------------------------------------

published="$(docker inspect "$node" | jq -c '.[0] | [(.HostConfig.PortBindings // {}), (.NetworkSettings.Ports // {})]
  | map(to_entries[] | select((.value // []) | length > 0) | .key)')"
[ "$published" = "[]" ] || die "opensearch publishes $published"
pass "opensearch publishes no port"

docker compose exec -T worker python - <<'PY' || die "the node does not answer as a secured node must"
import http.client, socket, ssl
import httpx

ca = "/run/secrets/search_ca.pem"
password = open("/run/secrets/search_password").read()
client = httpx.Client(
    base_url="https://opensearch:9200", verify=ssl.create_default_context(cafile=ca),
    trust_env=False, timeout=30,
)

plain = http.client.HTTPConnection("opensearch", 9200, timeout=10)
try:
    plain.request("GET", "/")
    answer = plain.getresponse()
except (OSError, http.client.HTTPException):
    print("ok: plain http gets no answer")
else:
    raise SystemExit(f"plain http is answered with {answer.status}")

assert client.get("/").status_code == 401
print("ok: a request without credentials gets 401")
demo = ["readall", "kibanaro", "anomalyadmin", "logstash", "snapshotrestore", "kibanaserver", "admin"]
for name in demo:
    status = client.get("/", auth=(name, name)).status_code
    assert status == 401, f"{name} with its own name as password gets {status}"
print("ok: the six demo accounts and admin:admin get 401")
listed = client.get("/_plugins/_security/api/internalusers", auth=("admin", password))
assert listed.status_code == 200, listed.status_code
assert sorted(listed.json()) == ["admin"], sorted(listed.json())
print("ok: the security API lists admin and no other account")
try:
    socket.create_connection(("opensearch", 9300), timeout=10).close()
except ConnectionRefusedError:
    print("ok: port 9300 refuses a connection from another container")
else:
    raise SystemExit("port 9300 accepts a connection from another container")
PY

for service in worker brain; do
  docker compose exec -T "$service" python - <<'PY' || die "$service cannot read the cluster"
import asyncio
from brain.config import Settings
from brain.search.opensearch_client import OpenSearchClient

async def main():
    settings = Settings()
    assert settings.search_url == "https://opensearch:9200"
    client = OpenSearchClient(settings)
    try:
        await client.alias_indexes(settings.search_index)
    finally:
        await client.aclose()

asyncio.run(main())
PY
  pass "$service reads the cluster through the platform's client with its own settings"
done

# --- the healthcheck: a log-in, and exactly one account -------------------------------------------

probe="$(docker inspect "$node" | jq -r '.[0].Config.Healthcheck.Test[1]')"
healthy() { docker compose exec -T opensearch /bin/sh -c "$1" >/dev/null 2>&1; }
healthy "$probe" || die "the healthcheck's own command fails on the healthy node"
file=/run/secrets/opensearch_password
wrong="${probe//$file//tmp/smoke-wrong-password}"
[ "$wrong" != "$probe" ] || die "the healthcheck does not read $file, so it does not log in"
random_word | docker compose exec -T opensearch /bin/sh -c 'cat >/tmp/smoke-wrong-password'
! healthy "$wrong" || die "the healthcheck passes with a wrong password"
pass "the healthcheck passes with the password and fails with another one"
account_added=true
account PUT || die "could not add an account"
! healthy "$probe" || die "the healthcheck passes with a second account on the node"
account DELETE || die "could not remove the account $extra"
account_added=false
healthy "$probe" || die "the healthcheck fails after the second account is gone"
pass "the healthcheck fails while the node has a second account"

# --- criterion 7: who holds which file ------------------------------------------------------------

ca_public="$(openssl x509 -in secrets/opensearch_ca.pem -noout -pubkey)"
for path in secrets/*; do
  public="$(openssl pkey -in "$path" -pubout 2>/dev/null </dev/null || true)"
  [ "$public" != "$ca_public" ] || die "$path is the private key of the CA"
done
# shellcheck disable=SC2046
holders="$(docker inspect $(docker compose --profile '*' ps -q) | jq -r '.[]
  | .Config.Labels["com.docker.compose.service"] as $s | .Mounts[]?
  | select(.Source | endswith("/secrets/opensearch_server_key.pem")) | $s + " " + .Destination')"
[ "$holders" = "opensearch /usr/share/opensearch/config/tls/server-key.pem" ] ||
  die "the server key is mounted in: ${holders:-nothing}"
keys="$(docker compose exec -T opensearch grep -rl 'PRIVATE KEY' config)"
[ "$keys" = config/tls/server-key.pem ] || die "private keys in the node's configuration: $keys"
pass "the server key is mounted in opensearch only, and nothing holds the CA's key"

# --- criterion 5: it fails closed -----------------------------------------------------------------

other_ca="$(openssl req -x509 -newkey rsa:2048 -nodes -sha256 -days 2 -subj '/CN=Another synthetic CA' \
  -keyout /dev/null 2>/dev/null)"
docker compose run --rm --no-deps -T -e "OTHER_CA=$other_ca" worker python - <<'PY' || die "a wrong setting was accepted"
import asyncio, os, secrets
from pathlib import Path
from pydantic import ValidationError
from brain.config import Settings
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_errors import IndexRejected, IndexUnavailable

async def create(settings, name):
    client = OpenSearchClient(settings)
    try:
        await client.create_index(name, {}, exists_ok=False)
    finally:
        await client.aclose()

async def main():
    Path("/tmp/other-ca.pem").write_text(os.environ["OTHER_CA"])
    Path("/tmp/wrong").mkdir()
    Path("/tmp/wrong/search_password").write_text(secrets.token_urlsafe(24))
    cases = {
        "another CA file": ({"search_ca_file": Path("/tmp/other-ca.pem")}, IndexUnavailable),
        "no CA file": ({"search_ca_file": None}, IndexUnavailable),
        "a wrong password": ({"secrets_dir": Path("/tmp/wrong")}, IndexRejected),
    }
    right = OpenSearchClient(Settings())
    for what, (change, error) in cases.items():
        name = "smoke-refused-" + secrets.token_hex(6)
        try:
            await create(Settings(**change), name)
        except error:
            pass
        else:
            raise SystemExit(f"{what}: no error")
        assert await right.index_mapping(name) is None, f"{what}: the index was written"
        print(f"ok: {what} gives {error.__name__} and writes nothing")
    await right.aclose()
    try:
        Settings(search_url="http://opensearch:9200")
    except ValidationError as refused:
        assert "must be https" in str(refused), "refused for another reason"
        print("ok: http://opensearch:9200 is refused by the settings")
    else:
        raise SystemExit("http://opensearch:9200 was accepted")

asyncio.run(main())
PY

# --- criterion 4: a synced item is findable -------------------------------------------------------

# The one-off runs only the sync, on a job it leases in the transaction that adds it, so the running
# worker (which does not know the fake connector) never sees that job. The jobs that follow the sync
# are left to the running worker.
word="synthetic$(random_word)"
group="fake:group/smoke-$(random_word)"
source_id="$(docker compose run --rm --no-deps -T -e "WORD=$word" -e "GROUP=$group" worker python - <<'PY'
import asyncio, contextlib, os
from brain.config import Settings
from brain.core import connector_api, db, ingest, jobs
from brain.core.catalog import sources
from brain.core.engine_env import Env
from brain.core.job_registry import AFTER_RUN
from brain.core.job_types import utc_now
from brain.core.s3_content_store import S3ContentStore
from brain.testing.fake_connector import FakeBackend, FakeConnector
from brain.worker import registry

async def main():
    word = os.environ["WORD"]
    backend = FakeBackend()
    text = f"A synthetic document about {word}.\n".encode()
    backend.add("doc", "docs/smoke.txt", text, principals=[os.environ["GROUP"]])
    connector_api.register("fake", lambda: FakeConnector(backend))
    settings = Settings()
    async with contextlib.AsyncExitStack() as stack:
        database = db.Database(settings)
        await database.open()
        stack.push_async_callback(database.close)
        env = Env(settings, database.connection, S3ContentStore(settings, database.connection), utc_now)
        handlers = await registry.job_handlers(env, stack)
        after = tuple(sorted(h.kind for h in handlers if h.after == AFTER_RUN))
        async with env.connect() as conn, conn.transaction():
            source = await sources.upsert(conn, name=f"smoke-{word}", connector_type="fake")
            assert source.schedule is None and source.reconcile_schedule is None
            wanted = await jobs.enqueue(conn, "sync", {"source_id": str(source.id)}, f"smoke:{word}")
            job = await jobs.lease(conn, f"smoke-{word}", ["sync"], 600)
            assert job is not None and job.id == wanted, "another sync job is due"
        await ingest.sync(env, job, after_run=after)
        async with env.connect() as conn:
            await jobs.complete(conn, job)
        print(source.id)

asyncio.run(main())
PY
)" || die "the sync of the synthetic document failed"
[[ "$source_id" =~ ^[0-9a-f-]{36}$ ]] || {
  shown="$source_id"
  source_id=""
  die "the sync printed no source id: $shown"
}
pass "a synthetic document was synced by the real sync into a source without a schedule"

# find <seconds>: the document search of the platform, in `brain`: found for a subject with the group
# within the bound, and nothing for a subject without it.
find_document() {
  docker compose exec -T -e "WORD=$word" -e "GROUP=$group" -e "SOURCE=$source_id" -e "BOUND=$1" brain python - <<'PY'
import asyncio, os, time
from uuid import UUID
import psycopg
from brain.config import Settings
from brain.core.db import connection_kwargs
from brain.core.principals import Subject, parse_principal
from brain.permissions.evaluator import freshness_from_settings
from brain.permissions.scope_policy import EffectiveScope
from brain.search.document_search import search_documents
from brain.search.opensearch_client import OpenSearchClient

async def main():
    settings, source = Settings(), UUID(os.environ["SOURCE"])
    client = OpenSearchClient(settings)

    async def search(principal):
        subject = Subject("user", "smoke", [parse_principal(principal)])
        scope = EffectiveScope(frozenset({source}), subject.principals, narrowed=False)
        async with await psycopg.AsyncConnection.connect(
            **connection_kwargs(settings), autocommit=True
        ) as conn:
            found = await search_documents(
                conn, subject, scope, os.environ["WORD"], limit=10, client=client,
                freshness=freshness_from_settings(settings), alias=settings.search_index, embedder=None,
            )
        return found.hits

    try:
        end = time.monotonic() + float(os.environ["BOUND"])
        while not (hits := await search(os.environ["GROUP"])):
            if time.monotonic() > end:
                raise SystemExit("not found within the bound")
            await asyncio.sleep(1)
        assert len(hits) == 1 and hits[0].asset.source_id == source
        assert await search("fake:group/smoke-other") == (), "found for another subject"
    finally:
        await client.aclose()

asyncio.run(main())
PY
}
find_document 180 || {
  docker compose logs --no-color --since "$started" --tail=20 worker >&2
  die "the synced document is not found, or is found for another subject"
}
pass "the running worker indexed it: brain finds it for the granted subject and nothing for another"

failed="$(docker compose logs --no-color --no-log-prefix --since "$started" worker |
  jq -R 'fromjson? | select(.kind == "index" and (.msg | test("failed|not recorded|no handler|lease lost")))' | jq -s length)"
[ "$failed" = 0 ] || die "the worker's log has $failed failed index job(s)"
docker compose logs --no-color --no-log-prefix --since "$started" worker |
  jq -R 'fromjson? | select(.kind == "index" and .msg == "job succeeded")' | jq -s -e "length > 0" >/dev/null ||
  die "the worker's log has no succeeded index job"
pass "the worker's log has a succeeded index job and no failed one"

# --- criterion 6: a restart keeps the index -------------------------------------------------------

docker compose restart opensearch >/dev/null 2>&1
for _ in $(seq 1 150); do
  state="$(docker inspect -f '{{.State.Health.Status}}' "$node")"
  [ "$state" != healthy ] || break
  sleep 2
done
[ "$state" = healthy ] || die "opensearch is $state after a restart"
find_document 30 || die "the document is not found after a restart of opensearch"
pass "the document is still found after a restart of opensearch"

echo "smoke-search-index: ok"
