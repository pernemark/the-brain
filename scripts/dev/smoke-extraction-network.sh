#!/usr/bin/env bash
# End-to-end check of the closed network of the extraction services in the running dev Compose stack
# (M07-17 criteria 1 and 3; compose-smoke runs it). It talks to the project `docker compose` picks
# (set COMPOSE_PROJECT_NAME for another one) and needs jq and python3 on the host.
#   scripts/dev/smoke-extraction-network.sh
# 1. A synthetic Office file and a synthetic PDF are synced by a fake connector, read by the services
#    and found by search.
# 2. From inside `tika` and `office-extractor` no connection opens to a service of the default network,
#    by name and by address, nor to a server that this script starts on the host's 0.0.0.0, tried at
#    the gateway's address of each network and at the host's own addresses. The controls: the worker
#    opens all of them and resolves the names that the two must not, and a network that is `internal` without the gateway option reaches the host.
# The source it adds is disabled at the end; the server, the network and the containers it starts are
# removed.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root"

pass() { echo "ok: $*"; }
die() {
  echo "FAIL: $*" >&2
  exit 1
}
random_word() { LC_ALL=C tr -dc 'a-z0-9' </dev/urandom | head -c 16 || true; }

closed=(tika office-extractor)
suffix="$(random_word)"
control_network="smoke-control-$suffix"
work="$(mktemp -d)"
server=""
source_id=""

disable_source() {
  docker compose exec -T -e "SOURCE=$source_id" worker python - <<'PY'
import os, psycopg
from brain.config import Settings
from brain.core.db import connection_kwargs
with psycopg.connect(**connection_kwargs(Settings())) as conn:
    conn.execute("UPDATE sources SET enabled = false WHERE id = %s", (os.environ["SOURCE"],))
PY
}

cleanup() {
  [ -z "$source_id" ] || disable_source >/dev/null 2>&1 || echo "could not disable source $source_id" >&2
  [ -z "$server" ] || kill "$server" 2>/dev/null || true
  docker network rm "$control_network" >/dev/null 2>&1 || true
  rm -rf "${work:?}"
}
trap cleanup EXIT

config="$(docker compose config --format json)"
project="$(jq -r .name <<<"$config")"
image="$(jq -r .services.worker.image <<<"$config")"
container() { docker compose ps -q "$1"; }
for service in "${closed[@]}" worker brain console postgres s3 opensearch zoekt; do
  [ -n "$(container "$service")" ] || die "$service is not running"
done

# --- criterion 3: what the two services are given -------------------------------------------------

for service in "${closed[@]}"; do
  docker inspect "$(container "$service")" | jq -e --arg network "${project}_extraction" '.[0]
    | (.NetworkSettings.Networks | keys) == [$network]
      and ([(.HostConfig.PortBindings // {}), (.NetworkSettings.Ports // {})]
           | map(to_entries[] | select((.value // []) | length > 0)) | length) == 0' >/dev/null ||
    die "$service is in another network than ${project}_extraction, or publishes a port"
done
pass "tika and office-extractor are in the closed network alone and publish no port"

office="$(docker inspect "$(container office-extractor)")"
jq -e '.[0] | (.Mounts | length) == 0 and (.HostConfig.Tmpfs | keys) == ["/tmp"]' >/dev/null <<<"$office" ||
  die "office-extractor has a mount other than /tmp"
# The image's own variables, and no other: neither a setting of the platform nor a secret.
extra="$(comm -23 <(jq -r '.[0].Config.Env[] | split("=")[0]' <<<"$office" | sort) \
  <(docker image inspect "$image" | jq -r '.[0].Config.Env[] | split("=")[0]' | sort))"
[ -z "$extra" ] || die "office-extractor has variables that the image has not: $extra"
jq -e '.[0] | .HostConfig.RestartPolicy.Name == "unless-stopped" and (.HostConfig.Init != true)
  and .RestartCount == 0' >/dev/null <<<"$office" ||
  die "office-extractor: not restart unless-stopped, or with init, or it has restarted"
pass "office-extractor has /tmp alone, no secret, no variable of its own, a restart policy and no init"

# --- criterion 1: an Office file and a PDF are read and found -------------------------------------

word_office="synthetic$(random_word)"
word_pdf="synthetic$(random_word)"
group="fake:group/smoke-$(random_word)"
# The one-off runs only the sync, on a job it leases in the transaction that adds it, so the running
# worker (which does not know the fake connector) never sees that job. The jobs that follow the sync
# are left to the running worker.
source_id="$(docker compose run --rm --no-deps -T -e "OFFICE=$word_office" -e "PDF=$word_pdf" \
  -e "GROUP=$group" worker python - <<'PY'
import asyncio, contextlib, dataclasses, io, os
from docx import Document
from brain.config import Settings
from brain.core import connector_api, db, ingest, jobs
from brain.core.catalog import sources
from brain.core.engine_env import Env
from brain.core.job_registry import AFTER_RUN
from brain.core.job_types import utc_now
from brain.core.s3_content_store import S3ContentStore
from brain.testing.fake_connector import FakeBackend, FakeConnector
from brain.worker import registry

def office(word):
    made, out = Document(), io.BytesIO()
    made.add_paragraph(f"A synthetic Office file about {word}.")
    made.save(out)
    return out.getvalue()

def pdf(word):
    text = f"BT /F1 12 Tf 72 720 Td (A synthetic PDF about {word}.) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R"
        b" /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(text), text),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, at = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(objects, 1):
        at.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    table = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % each for each in at)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, table)
    return bytes(out)

# The fake says every item is plain text; these two say what they are.
class TypedConnector(FakeConnector):
    async def fetch(self, source, item_ref):
        item = await super().fetch(source, item_ref)
        kind = {
            "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "pdf": "application/pdf",
        }[item.path.rsplit(".", 1)[-1]]
        return dataclasses.replace(item, media_type=kind)

async def main():
    name = f"smoke-{os.environ['OFFICE']}"
    backend = FakeBackend()
    who = [os.environ["GROUP"]]
    backend.add("office", "docs/smoke.docx", office(os.environ["OFFICE"]), principals=who)
    backend.add("pdf", "docs/smoke.pdf", pdf(os.environ["PDF"]), principals=who)
    connector_api.register("fake", lambda: TypedConnector(backend))
    settings = Settings()
    async with contextlib.AsyncExitStack() as stack:
        database = db.Database(settings)
        await database.open()
        stack.push_async_callback(database.close)
        env = Env(settings, database.connection, S3ContentStore(settings, database.connection), utc_now)
        handlers = await registry.job_handlers(env, stack)
        after = tuple(sorted(h.kind for h in handlers if h.after == AFTER_RUN))
        async with env.connect() as conn, conn.transaction():
            source = await sources.upsert(conn, name=name, connector_type="fake")
            wanted = await jobs.enqueue(conn, "sync", {"source_id": str(source.id)}, name)
            job = await jobs.lease(conn, name, ["sync"], 600)
            assert job is not None and job.id == wanted, "another sync job is due"
        await ingest.sync(env, job, after_run=after)
        async with env.connect() as conn:
            await jobs.complete(conn, job)
        print(source.id)

asyncio.run(main())
PY
)" || die "the sync of the synthetic files failed"
[[ "$source_id" =~ ^[0-9a-f-]{36}$ ]] || {
  shown="$source_id"
  source_id=""
  die "the sync printed no source id: $shown"
}

docker compose exec -T -e "OFFICE=$word_office" -e "PDF=$word_pdf" -e "GROUP=$group" \
  -e "SOURCE=$source_id" brain python - <<'PY' || die "the Office file and the PDF are not found by search"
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
    subject = Subject("user", "smoke", [parse_principal(os.environ["GROUP"])])
    scope = EffectiveScope(frozenset({source}), subject.principals, narrowed=False)

    async def search(word):
        async with await psycopg.AsyncConnection.connect(
            **connection_kwargs(settings), autocommit=True
        ) as conn:
            found = await search_documents(
                conn, subject, scope, word, limit=10, client=client,
                freshness=freshness_from_settings(settings), alias=settings.search_index, embedder=None,
            )
        return found.hits

    try:
        end = time.monotonic() + 240
        for kind in ("OFFICE", "PDF"):
            while not await search(os.environ[kind]):
                if time.monotonic() > end:
                    raise SystemExit(f"the {kind} file is not found within the bound")
                await asyncio.sleep(1)
        async with await psycopg.AsyncConnection.connect(**connection_kwargs(settings)) as conn:
            cursor = await conn.execute(
                "SELECT DISTINCT e.extractor, e.status FROM extractions e"
                " JOIN asset_revisions r ON r.content_hash = e.content_hash"
                " JOIN assets a ON a.id = r.asset_id WHERE a.source_id = %s ORDER BY 1",
                (source,),
            )
            made = await cursor.fetchall()
        assert made == [("docling", "extracted"), ("tika", "extracted")], made
    finally:
        await client.aclose()

asyncio.run(main())
PY
docker compose logs --no-color --no-log-prefix office-extractor |
  jq -R 'fromjson? | select(.msg == "office_extraction" and .outcome == "answered")' | jq -s -e 'length > 0' >/dev/null ||
  die "office-extractor's log has no answered extraction"
pass "an Office file (read by office-extractor) and a PDF (read by tika) are found by search"

# --- criterion 1: what the two services cannot reach ----------------------------------------------

# A server of this host, on every address it has. It serves an empty directory.
mkdir "$work/empty"
: >"$work/server.log"  # there before the first read, which may come before the server's redirection
python3 -I -u -m http.server 0 --bind 0.0.0.0 --directory "$work/empty" >"$work/server.log" 2>&1 &
server=$!
port=""
for _ in $(seq 1 50); do
  port="$(sed -n 's/^Serving HTTP on 0\.0\.0\.0 port \([0-9]*\).*/\1/p' "$work/server.log")"
  [ -z "$port" ] || break
  sleep 0.2
done
[ -n "$port" ] || die "the host's server did not start"
python3 -I -c 'import socket, sys; socket.create_connection(("127.0.0.1", int(sys.argv[1])), 3).close()' "$port" ||
  die "the host's server does not answer"

# The first address of a subnet, where Docker puts a bridge's gateway, and where it has put one.
gateways() { # gateways <network>...
  docker network inspect "$@" | python3 -I -c '
import ipaddress, json, sys
for network in json.load(sys.stdin):
    for each in network["IPAM"]["Config"] or []:
        subnet = ipaddress.ip_network(each["Subnet"])
        if subnet.version == 4:
            print(each.get("Gateway") or subnet.network_address + 1)'
}
mapfile -t networks < <(docker network ls -q --filter "label=com.docker.compose.project=$project")
[ "${#networks[@]}" -ge 2 ] || die "the stack has ${#networks[@]} network(s), not two"
host_addresses="$(hostname -I | tr ' ' '\n' | grep -v ':' | grep . | sort -u)"
[ -n "$host_addresses" ] || die "the host has no address"
host_targets="$({
  gateways "${networks[@]}"
  printf '%s\n' "$host_addresses"
} | sort -u | sed "s/\$/ $port/")"

# <name> <port> of what the default network holds, then the same by address.
service_targets="$(
  for target in postgres:5432 s3:8333 opensearch:9200 zoekt:6070 brain:8000 console:8081 console:8082; do
    echo "${target%:*} ${target#*:}"
    address="$(docker inspect "$(container "${target%:*}")" |
      jq -r --arg network "${project}_default" '.[0].NetworkSettings.Networks[$network].IPAddress')"
    [ -n "$address" ] || die "${target%:*} has no address"
    echo "$address ${target#*:}"
  done
)"

# Reads "<host> <port>" lines and prints those to which a TCP connection opens.
probe='while read -r host port; do
  timeout 3 bash -c "exec 3<>\"/dev/tcp/\$0/\$1\"" "$host" "$port" 2>/dev/null && echo "$host $port"
done; true'

# Control: the worker, which is in the default network too, opens every service and the host.
opened="$(docker compose exec -T worker bash -c "$probe" <<<"$service_targets")"
[ "$opened" = "$service_targets" ] || die "the worker does not open every service: $opened"
[ -n "$(docker compose exec -T worker bash -c "$probe" <<<"$host_targets")" ] ||
  die "the worker does not reach the host's server, so the test would show nothing"

# Control: the worker resolves each name that the two services must not.
names=(example.com postgres opensearch)
for name in "${names[@]}"; do
  docker compose exec -T worker bash -c "getent hosts $name" >/dev/null ||
    die "the worker does not resolve $name, so the test would show nothing"
done

for service in "${closed[@]}"; do
  opened="$(docker compose exec -T "$service" bash -c "$probe" <<<"$service_targets")"
  [ -z "$opened" ] || die "$service opens a connection to: $opened"
  opened="$(docker compose exec -T "$service" bash -c "$probe" <<<"$host_targets")"
  [ -z "$opened" ] || die "$service reaches the host's server at: $opened"
  # No way out: no default route, so no address outside, and no name outside is answered.
  docker compose exec -T "$service" bash -c '
    awk "NR > 1 && \$2 == \"00000000\" { exit 1 }" /proc/net/route' || die "$service has a default route"
  for name in "${names[@]}"; do
    ! docker compose exec -T "$service" bash -c "getent hosts $name" >/dev/null || die "$service resolves $name"
  done
  docker compose exec -T "$service" bash -c \
    '! timeout 3 bash -c "exec 3<>/dev/tcp/192.0.2.1/443" 2>/dev/null &&
     ! timeout 3 bash -c "exec 3<>/dev/tcp/example.com/443" 2>/dev/null' ||
    die "$service opens a connection outside"
done
pass "tika and office-extractor open no connection to a service, to the host or outside"

# Control: `internal` without the gateway option leaves a way to the host.
docker network create --internal "$control_network" >/dev/null
opened="$(docker run --rm -i --network "$control_network" "$image" bash -c "$probe" \
  <<<"$(gateways "$control_network" | sed "s/\$/ $port/")")"
[ -n "$opened" ] || die "a network without the gateway option does not reach the host either: the test shows nothing"
pass "the same probe reaches the host from an internal network without the gateway option"

docker compose exec -T worker python - <<'PY' || die "the worker does not reach both services"
import httpx

client = httpx.Client(trust_env=False, timeout=30)
for url in ("http://office-extractor:8000/healthz", "http://tika:9998/version"):
    assert client.get(url).status_code == 200, url
PY
pass "the worker reaches both services"

echo "smoke-extraction-network: ok"
