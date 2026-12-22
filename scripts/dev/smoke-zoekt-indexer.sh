#!/usr/bin/env bash
# End-to-end check of the Zoekt archive indexer on the running dev Compose stack (M08-10 criteria 6
# and 7; compose-smoke runs it). It talks to the project `docker compose` picks (set
# COMPOSE_PROJECT_NAME for another one). Needs curl and jq on the host.
#   scripts/dev/smoke-zoekt-indexer.sh
# From inside the `worker` container it writes index and removal requests by the M08-5 rule (a dot
# temporary file, mode 0640, fsync, rename) and checks that `zoekt-indexer` processes them and that
# the result is (or is no longer) found through Zoekt's published port. The fixture is SYNTHETIC: a
# random repository name and one generated text file, no real content.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root"

pass() { echo "ok: $*"; }
die() {
  echo "FAIL: $*" >&2
  exit 1
}

# The spool as the worker sees it: group 0, mode 2770 (spool-init, M08-10 decision 4).
mode="$(docker compose exec -T worker stat -c '%a %g' /data/spool)"
[ "$mode" = "2770 0" ] || die "the spool in the worker reads '$mode', not '2770 0'"
pass "the spool in the worker is mode 2770, group 0"

# The API service has no spool, and the Zoekt web server cannot write its index.
docker compose exec -T brain python -c "import os, sys; sys.exit(os.path.lexists('/data/spool'))" ||
  die "the brain container has /data/spool"
pass "the brain container has no /data/spool"
if docker compose exec -T zoekt sh -c 'touch /data/index/.write-probe' >/dev/null 2>&1; then
  docker compose exec -T zoekt sh -c 'rm -f /data/index/.write-probe' >/dev/null 2>&1 || true
  die "zoekt can write /data/index"
fi
pass "zoekt cannot write /data/index"

uuid="$(cat /proc/sys/kernel/random/uuid)"
name="brain-$uuid-r$((RANDOM % 1000 + 1))"
literal="synthetic-zoekt-indexer-$(LC_ALL=C tr -dc 'a-z0-9' </dev/urandom | head -c 16 || true)"
snapshot="$(printf '%s' "$name $literal" | sha256sum | cut -c1-64)"
port="$(docker compose port zoekt 6070 | head -n 1 | sed 's/.*://')"

# spool <request file name> [literal]: write the request from inside the worker by the M08-5 rule and
# print the group of the file as written. With a literal, the request is a PAX archive holding one
# synthetic file with it; without, an empty file.
spool() {
  docker compose exec -T -e "REQ=$1" -e "LITERAL=${2:-}" worker python -c '
import io, os, tarfile
req, literal = os.environ["REQ"], os.environ["LITERAL"]
data = b""
if literal:
    body = ("synthetic fixture for the indexer smoke: " + literal + "\n").encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tar:
        info = tarfile.TarInfo("synthetic/notes.txt")
        info.size, info.mode, info.mtime = len(body), 0o644, 0
        tar.addfile(info, io.BytesIO(body))
    data = buf.getvalue()
tmp = "/data/spool/." + req + ".tmp"
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
try:
    os.fchmod(fd, 0o640)
    os.write(fd, data)
    os.fsync(fd)
    print(os.fstat(fd).st_gid)
finally:
    os.close(fd)
os.rename(tmp, "/data/spool/" + req)
'
}

# gone <request file name>: wait up to 60 s for the indexer to delete the request.
gone() {
  for _ in $(seq 1 60); do
    docker compose exec -T -e "REQ=$1" worker python -c \
      'import os, sys; sys.exit(os.path.lexists("/data/spool/" + os.environ["REQ"]))' && return 0
    sleep 1
  done
  return 1
}

# hits: the files Zoekt returns for the literal, as "<repository> <version>" lines.
hits() {
  curl -fsS -m 10 -X POST -H 'Content-Type: application/json' \
    -d "{\"Q\":\"\\\"$literal\\\"\",\"Opts\":{}}" "http://127.0.0.1:$port/api/search" |
    jq -r '.Result.Files // [] | .[] | "\(.Repository) \(.Version)"'
}

gid="$(spool "$name.$snapshot.tar" "$literal")"
[ "$gid" = 0 ] || die "the request was created with group $gid, not 0"
pass "the worker created the request with group 0"
gone "$name.$snapshot.tar" || die "the index request is still in the spool after 60 s"
pass "the indexer took the index request within 60 s"
found=""
for _ in $(seq 1 30); do
  found="$(hits)"
  [ -n "$found" ] && break
  sleep 1
done
[ "$found" = "$name $snapshot" ] || die "the search did not return the synthetic file in $name at its snapshot"
pass "Zoekt finds the literal in repository brain-<uuid>-r<id> at version <snapshot>"

spool "$name.delete" >/dev/null
gone "$name.delete" || die "the removal request is still in the spool after 60 s"
for _ in $(seq 1 30); do
  found="$(hits)"
  [ -z "$found" ] && break
  sleep 1
done
[ -z "$found" ] || die "the repository is still found after its removal request"
pass "a removal request removes the repository: the search finds nothing"

echo "smoke-zoekt-indexer: ok"
