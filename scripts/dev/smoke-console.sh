#!/usr/bin/env bash
# End-to-end check of the operator console on the running dev Compose stack (M13-8 criteria 1 to 9;
# compose-smoke runs it). It talks to the project `docker compose` picks (set COMPOSE_PROJECT_NAME for
# another one), over http://127.0.0.1:8081 with the token in secrets/operator_token, and needs curl and jq
# on the host. It removes and starts `console`, `worker` and their one-shots several times, makes a
# NEW operator token (rotation), and leaves the stack up. Set BRAIN_UID as for `docker compose up`.
# Near its end it runs smoke-operator-mcp.sh (M13-23). That one refuses when somebody has switched the
# operator MCP server on, so this script asks it first and then ends before it changes anything.
# After it comes smoke-request-runner.sh (M13-22), which refuses when a request stands in the queue.
#   scripts/dev/smoke-console.sh
# Everything is SYNTHETIC: a source at a reserved host name that is never switched on, a random
# credential, a repository of brain.testing.fake_git. No secret is printed or passed as an argument.
set -euo pipefail
umask 077

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
cd "$root"

pass() { echo "ok: $*"; }
die() {
  echo "FAIL: $*" >&2
  exit 1
}
random_word() { LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 32 || true; }

url=http://127.0.0.1:8081
token_file=secrets/operator_token
principal=github:synthetic-smoke
work="$(mktemp -d)"
locked=false    # the identity may be disabled
crowded=false   # the identity may hold the principal
identity() { docker compose run --rm --no-deps operator-identity python -m brain.operations.operator_identity "$@" 2>&1; }
sql() { docker compose exec -T postgres psql -qAt -v ON_ERROR_STOP=1 -U brain -d brain -c "$1"; }
empty_identity() { sql "DELETE FROM service_identity_principals WHERE name = 'operator' AND principal = '$principal'"; }
cleanup() {
  [ "$crowded" = false ] || empty_identity >/dev/null 2>&1 || echo "could not empty the identity operator" >&2
  [ "$locked" = false ] || identity enable operator >/dev/null 2>&1 || echo "could not enable the identity operator" >&2
  rm -rf "${work:?}"
}
trap cleanup EXIT

config="$(docker compose config --format json)"
project="$(jq -r .name <<<"$config")"
image="$(jq -r .services.console.image <<<"$config")"
credentials="${project}_source-credentials"
uid="$(docker compose exec -T console id -u)" || die "the console is not running"
scripts/dev/smoke-operator-mcp.sh --may-start || die "nothing was changed: smoke-operator-mcp.sh would refuse"

container() { docker compose ps -aq "$1"; }
state() { docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$1"; }
up() { # up <service>...: start and wait, everything when no service is named
  docker compose up -d --no-build --wait --wait-timeout 300 "$@" >"$work/up.log" 2>&1
}
# retire <service>...: remove the containers, and keep their logs for the search at the end.
retire() {
  docker compose logs --no-color "$@" >>"$work/retired.log" 2>&1
  docker compose rm -sf "$@" >/dev/null 2>&1
}
header() { # header <token file> <header file>: curl reads the header from a file, never an argument
  { printf 'Authorization: Bearer ' && tr -d '\n' <"$1" && echo; } >"$2"
}
# ask <status> <none|wrong|token|old> <method> <path> [body file]: the answer is in $work/body.
ask() {
  local got data=()
  [ -z "${5:-}" ] || data=(-H 'Content-Type: application/json' --data-binary "@$5")
  got="$(curl -sS --noproxy '*' --max-time 60 -X "$3" -H "@$work/$2.header" "${data[@]}" \
    -o "$work/body" -D "$work/headers" -w '%{http_code}' "$url$4")" || die "$3 $4 has no answer"
  [ "$got" = "$1" ] || die "$3 $4 ($2 token) answers $got, not $1"
}
source_field() { jq -er ".source.$1" "$work/body"; }

cp "$token_file" "$work/old.token"
random_word >"$work/wrong.token"
: >"$work/none.header"
header "$work/wrong.token" "$work/wrong.header"
header "$token_file" "$work/token.header"
header "$work/old.token" "$work/old.header"
random_word >"$work/value"

# --- criterion 1: up ------------------------------------------------------------------------------

up || die "a second up fails: $(tail -n 5 "$work/up.log")"
for service in operator-identity source-credentials-init git-mirrors-init; do
  [ "$(state "$(container "$service")")" = "exited 0" ] || die "$service did not exit 0"
done
published="$(docker inspect "$(container console)" | jq -c '.[0].NetworkSettings.Ports | with_entries(select(.value))' --sort-keys)"
[ "$published" = '{"8081/tcp":[{"HostIp":"127.0.0.1","HostPort":"8081"}],"8082/tcp":[{"HostIp":"127.0.0.1","HostPort":"8082"}]}' ] || die "the console publishes $published"
pass "a second up returns 0, the one-shots exited 0, and the console is published on 127.0.0.1:8081 and 8082 only"

# --- criterion 2: access --------------------------------------------------------------------------

name="synthetic-smoke-$(random_word)"
jq -n --arg name "$name" '{name: $name, connector_type: "confluence", schedule: null, reconcile_schedule: null,
  settings: {base_url: "https://wiki.example.test", token_ref: "console:token", spaces: [{key: "SMOKE"}]}}' >"$work/new.json"
ask 201 token POST /api/sources "$work/new.json"
id="$(source_field id)"
digest="$(source_field settings_digest)"
state="$(source_field source_state)"
for path in /api/sources /metrics; do
  for who in none wrong; do
    ask 401 "$who" GET "$path"
    if grep -qF -e "$name" -e "$id" "$work/body"; then die "$path tells the source without the token"; fi
  done
  ask 200 token GET "$path"
  case "$path" in
    /metrics) grep -q '^# TYPE brain_' "$work/body" || die "/metrics gives no metrics to the operator" ;;
    *) grep -qF "$id" "$work/body" || die "$path does not tell the source to the operator" ;;
  esac
done
pass "/api/sources and /metrics answer 401 without the token and with a wrong one, and 200 with it"

ask 200 none GET /
grep -qi '<!doctype html>' "$work/body" || die "/ is not the page"
tr -d '\r' <"$work/headers" >"$work/headers.txt"
while IFS= read -r line; do
  [ "$(grep -ciFx -- "$line" "$work/headers.txt")" = 1 ] || die "the page has not the header: $line"
done <<'HEADERS'
Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; require-trusted-types-for 'script'; trusted-types 'none'
X-Content-Type-Options: nosniff
Referrer-Policy: no-referrer
Cross-Origin-Opener-Policy: same-origin
Cross-Origin-Resource-Policy: same-origin
Cache-Control: no-store
HEADERS
pass "/ is the page with its six headers"

# --- criterion 3: the credential volume -----------------------------------------------------------

# in_worker: what the engine's own reader gives the source in `worker`: match, other or refused.
in_worker() {
  docker compose exec -T -e "SOURCE=$id" worker python -c '
import asyncio, os, sys, uuid
import psycopg
from brain.config import Settings
from brain.core.catalog import sources
from brain.core.catalog.secret_bindings import get as get_binding
from brain.core.connector_errors import SecretUnavailable
from brain.core.db import connection_kwargs
from brain.core.engine_source import Loaded, source_for

async def main():
    settings, source_id = Settings(), uuid.UUID(os.environ["SOURCE"])
    async with await psycopg.AsyncConnection.connect(**connection_kwargs(settings)) as conn:
        loaded = Loaded(await sources.get(conn, source_id), await get_binding(conn, source_id))
    try:
        value = (await source_for(loaded, settings)).secret("token_ref").reveal()
    except SecretUnavailable:
        return "refused"
    return "match" if value == sys.stdin.read() else "other"

print(asyncio.run(main()))
' <"$work/value" | tail -n 1
}
# other_reader <user:group>: the exit code of a read of the file in a container of another user.
other_reader() {
  local status=0
  docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges --user "$1" \
    -v "$credentials:/data/source-credentials:ro" "$image" python -c '
import sys
try:
    sys.exit(0 if open(sys.argv[1]).read() else 4)
except PermissionError:
    sys.exit(3)
' "$file" || status=$?
  echo "$status"
}
stored="ui.${id//-/}." # the files of the source start with this
file="/data/source-credentials/${stored}token"

jq -n --arg digest "$digest" --arg state "$state" --rawfile value "$work/value" \
  '{expected_digest: $digest, shown_state: $state, value: $value}' >"$work/credential.json"
ask 200 token PUT "/api/sources/$id/credentials/token" "$work/credential.json"
[ "$(source_field credential_state)" = unapproved ] || die "the stored credential is $(source_field credential_state)"
found="$(docker compose exec -T console stat -c '%a %u %g %F' "$file")" || die "the credential is not in the volume"
[ "$found" = "640 $uid 0 regular file" ] || die "the credential file reads '$found'"
found="$(docker compose exec -T console stat -c '%a %u %g %F' /data/source-credentials)"
[ "$found" = "2770 $uid 0 directory" ] || die "the credential directory reads '$found'"
pass "a credential entered over the API is a file of uid $uid, group 0 and mode 0640 in a 2770 directory"

[ "$(in_worker)" = refused ] || die "the worker reads the credential before it is approved"
state="$(source_field source_state)" # as the last answer has it
jq -n --arg digest "$digest" --arg state "$state" \
  '{expected_digest: $digest, shown_state: $state, references: ["console:token"]}' >"$work/approve.json"
ask 200 token POST "/api/sources/$id/approve" "$work/approve.json"
[ "$(source_field credential_state)" = ready ] || die "the approved credential is $(source_field credential_state)"
[ "$(in_worker)" = match ] || die "the worker does not read the approved credential"
pass "the worker's own reader gives the value once the source is approved, and nothing before"

docker compose exec -T -e "NAME=synthetic-$id" worker python -c '
import errno, os, sys
try:
    open("/data/source-credentials/" + os.environ["NAME"], "x")
except OSError as error:
    sys.exit(0 if error.errno == errno.EROFS else str(error.errno))
sys.exit("created")
' || die "the worker is not refused by a read-only file system"
pass "the worker cannot create a file there: the file system is read-only"

[ "$(other_reader 54321:0)" = 0 ] || die "another user with group 0 cannot read the credential"
[ "$(other_reader 54321:54321)" = 3 ] || die "another user and group is not refused"
pass "another user with group 0 reads it, another user and group does not"

# --- criterion 4: who holds what ------------------------------------------------------------------

# Every container of the machine, the stopped ones too: "<service> <read-write>" of each mount.
all_containers="$(docker ps -aq)"
# shellcheck disable=SC2086
docker inspect $all_containers >"$work/inspect.json"
holders() { # holders <jq condition on a mount> [jq arguments...]
  local condition="$1"
  shift
  jq -r "$@" '.[] | (.Config.Labels["com.docker.compose.service"] // .Name) as $s | .Mounts[]? | select('"$condition"') | "\($s) \(.RW)"' \
    "$work/inspect.json" | sort | paste -sd, -
}
found="$(holders '.Name == $v' --arg v "$credentials")"
[ "$found" = "console true,source-credentials-init true,worker false" ] || die "source-credentials is mounted by: $found"
found="$(holders '.Name == $v' --arg v "${project}_git-mirrors")"
[ "$found" = "console true,git-mirrors-init true,request-runner true,worker true" ] || die "git-mirrors is mounted by: $found"
# A mount of a directory above the token file would show it too.
found="$(holders '.Type == "bind" and (.Source == $f or (.Source as $s | $f | startswith(($s | rtrimstr("/")) + "/")))' --arg f "$root/$token_file")"
case "$found" in
  "console true" | "console false") ;;
  *) die "operator_token is mounted by: $found" ;;
esac
running="$(jq -r '[.[] | select(.State.Running) | .Config.Labels["com.docker.compose.service"]] | map(select(endswith("-init"))) | length' \
  <(jq '[.[] | select(.Config.Labels["com.docker.compose.service"])]' "$work/inspect.json"))"
[ "$running" = 0 ] || die "an init is still running"
pass "source-credentials: console, worker (read-only) and the stopped init; operator_token: console; git-mirrors: worker, console, request-runner and the stopped init"

# --- criterion 6: the mirrors, shared through their locks -----------------------------------------

mirror='
import asyncio, os, sys, time, uuid
from pathlib import Path
from brain.core.connector_errors import MirrorFailed
from brain.core.git_location import Location
from brain.testing.fake_git import local_mirrors, make_repository

root, source = Path(os.environ["BRAIN_GIT_MIRROR_DIR"]), uuid.UUID(os.environ["SOURCE"])
url, remote = "https://git.example.test/synthetic/repo.git", Path("/tmp/synthetic-console.git")

async def sync(limit):
    if not remote.exists():
        await make_repository(remote, [{b"notes.txt": b"synthetic fixture\n"}])
    await local_mirrors(source, root, {url: remote}, git_lock_timeout_seconds=limit).sync("synthetic", url, branches=["main"])

async def main(action):
    if action == "sync":
        await sync(30)
    elif action == "open":
        store = local_mirrors(source, root, {})
        found = await store.open("synthetic")
        assert found is not None
        assert await found.read_path(await found.head("main"), b"notes.txt", max_bytes=100) == b"synthetic fixture\n"
    elif action == "hold":
        async with Location(root, source).lock("synthetic", 5):
            print("held", flush=True)
            await asyncio.to_thread(sys.stdin.read)
    elif action == "busy":
        began = time.monotonic()
        try:
            await sync(2)
        except MirrorFailed as failed:
            assert failed.reason == "busy", failed.reason
            assert time.monotonic() - began < 10
        else:
            raise SystemExit("the mirror was synced although it is locked")
    else:
        await local_mirrors(source, root, {}).remove("synthetic")

asyncio.run(main(sys.argv[1]))
'
in_mirrors() { docker compose exec -T -e "SOURCE=$id" "$1" python -c "$mirror" "$2"; } # <service> <action>
in_mirrors console sync || die "a sync through the real store fails in the console"
in_mirrors worker open || die "the worker cannot open the console's mirror"
pass "a mirror synced in the console can be read in the worker"
coproc HOLDER { in_mirrors worker hold; }
holder="$HOLDER_PID"
read -r -t 60 line <&"${HOLDER[0]}" && [ "$line" = held ] || die "the worker does not get the mirror's lock"
in_mirrors console busy </dev/null || die "a sync of a mirror locked by the worker does not end as busy"
eval "exec ${HOLDER[1]}>&-"
wait "$holder" || die "the holder of the lock failed"
in_mirrors console sync || die "the mirror is still busy after the lock was released"
in_mirrors console remove || die "the mirror cannot be removed"
pass "while the worker holds the mirror's lock a sync in the console ends as busy, and works afterwards"

# --- criterion 5: the init of the credential volume -----------------------------------------------

command_json="$(jq -c '.services["source-credentials-init"].command' <<<"$config")"
[ "$(jq -r '.[4]' <<<"$command_json")" = /data/source-credentials ] || die "the init command is not the expected shape"
# `config` renders a literal $ as $$; the container gets $.
script="$(jq -r '.[2] | gsub("\\$\\$"; "$")' <<<"$command_json")"
init_on() { # init_on <setup command>: the setup, then the init script on /tmp/case, as the service runs
  docker run --rm --network none --user 0:0 --read-only --tmpfs /tmp --cap-drop ALL --cap-add CHOWN --cap-add FOWNER \
    --security-opt no-new-privileges "$image" \
    /bin/sh -c "$1"'; exec /bin/sh -c "$1" source-credentials-init /tmp/case 12345' sh "$script"
}
init_on 'mkdir /tmp/case' || die "the init command refuses a plain directory"
for case in link file; do
  setup='mkdir /tmp/target; ln -s /tmp/target /tmp/case'
  [ "$case" = link ] || setup='touch /tmp/case'
  status=0
  message="$(init_on "$setup" 2>&1)" || status=$?
  [ "$status" = 1 ] || die "the init command on a $case exits $status, not 1"
  case "$message" in
    *"the credential root is not a directory"*) ;;
    *) die "the init command on a $case fails for another reason: $message" ;;
  esac
done
pass "the init command accepts a directory, and refuses a link and a file with exit 1"

not_started() { # not_started <service>: no container, or one that never ran
  local id
  id="$(container "$1")"
  [ -z "$id" ] || [ "$(docker inspect -f '{{.State.Status}}' "$id")" = created ]
}
jq -c '{services: {"source-credentials-init": {command: (.services["source-credentials-init"].command | .[4] = "/etc/passwd")}}}' \
  <<<"$config" >"$work/refuse.yaml"
for service in console worker; do
  retire console worker source-credentials-init
  if COMPOSE_FILE="${COMPOSE_FILE:-compose.yaml}:$work/refuse.yaml" up "$service"; then
    die "$service started although source-credentials-init was given a file"
  fi
  [ "$(state "$(container source-credentials-init)")" = "exited 1" ] || die "source-credentials-init did not exit 1"
  not_started "$service" || die "$service was started"
done
retire console worker source-credentials-init
up || die "the stack does not start again: $(tail -n 5 "$work/up.log")"
[ "$(in_worker)" = match ] || die "the credential is gone after the containers were made again"
pass "when the init refuses, neither console nor worker starts; afterwards both do, with the credential"

# --- criterion 7: lock-out ------------------------------------------------------------------------

both() { ask "$1" "$2" GET /api/sources && ask "$1" "$2" GET /metrics; } # both <status> <token>
again() { # again <what>: the console and its identity step from nothing, with the rest of the stack
  retire console operator-identity
  up || die "$1: up fails: $(tail -n 5 "$work/up.log")"
}
locked=true
identity disable operator >/dev/null || die "the operator cannot be disabled"
both 403 token
again "a locked-out operator"
[ "$(state "$(container operator-identity)")" = "exited 0" ] || die "operator-identity did not exit 0 on a disabled identity"
said="$(docker compose logs --no-color operator-identity 2>&1)"
case "$said" in
  *"is locked out; nothing was changed"*) ;;
  *) die "operator-identity does not say that the operator is locked out" ;;
esac
both 403 token
identity enable operator >/dev/null || die "the operator cannot be enabled"
locked=false
both 200 token
pass "a lock-out answers 403 at once and survives an up that returns 0; enable lets the operator in again"

crowded=true
sql "INSERT INTO service_identity_principals (name, principal) VALUES ('operator', '$principal')"
retire console operator-identity
if up; then die "up returns 0 although the identity holds a principal"; fi
[ "$(state "$(container operator-identity)")" = "exited 3" ] || die "operator-identity did not exit 3 on an identity that holds a principal"
not_started console || die "the console was started on an identity that holds a principal"
empty_identity
crowded=false
again "after the principal was removed"
both 200 token
pass "on an identity that holds a principal operator-identity exits 3 and the console does not start"

# --- criterion 8: rotation and stop ---------------------------------------------------------------

rm "$token_file"
scripts/dev/make-dev-secrets.sh >/dev/null
if cmp -s "$token_file" "$work/old.token"; then die "make-dev-secrets.sh made no new token"; fi
header "$token_file" "$work/token.header"
docker compose restart console >/dev/null 2>&1
up --no-deps console || die "the console is not healthy after its restart"
both 401 old
both 200 token
pass "after a new token file and a restart the old token gives 401 and the new one 200"

# stopped <container>: stop it; sets `code`, and `took` in milliseconds.
stopped() {
  local began
  began="$(date +%s%N)"
  docker stop "$1" >/dev/null
  took=$((($(date +%s%N) - began) / 1000000))
  code="$(docker inspect -f '{{.State.ExitCode}}' "$1")"
}
stopped "$(container console)"
[ "$code" = 0 ] && [ "$took" -lt 5000 ] || die "an idle stop took $took ms and exits $code"
last="$(docker logs --tail 1 "$(container console)" 2>/dev/null | jq -r .msg)"
[ "$last" = console_stopped ] || die "the last record after an idle stop is '$last'"
pass "an idle stop exits 0 after $took ms, and console_stopped is the last record"
for delay in 0 0.3 0.7 1.1 1.5; do
  retire console
  docker compose up --no-start --no-deps --no-build console >/dev/null 2>&1
  docker start "$(container console)" >/dev/null
  sleep "$delay"
  stopped "$(container console)"
  case "$code" in
    0 | 143) ;;
    *) die "a stop $delay s after the start exits $code" ;;
  esac
  [ "$took" -lt 5000 ] || die "a stop $delay s after the start took $took ms"
  pass "a stop $delay s after the start exits $code after $took ms"
done
up || die "the stack does not start again: $(tail -n 5 "$work/up.log")"

# --- criterion 3, the end of a source, and criterion 9: leaks -------------------------------------

both 200 token
ask 200 token DELETE "/api/sources/$id"
[ "$(source_field state) $(source_field credentials_left)" = "removed false" ] || die "the source is not removed with its credential"
left="$(docker compose exec -T console ls -A /data/source-credentials)" || die "the credential directory cannot be listed"
case "$left" in *"$stored"*) die "a credential file is still there after its source was removed" ;; esac
pass "removing the source deletes its credential file"

# --- the operator MCP server (M13-23), before the search for leaks --------------------------------

scripts/dev/smoke-operator-mcp.sh || die "smoke-operator-mcp.sh failed"

# --- the request runner (M13-22), before the search for leaks ---------------------------------------

scripts/dev/smoke-request-runner.sh || die "smoke-request-runner.sh failed"

# The tokens before and after the rotation, and the credential; the logs of removed containers too.
for secret in "$work/old.token" "$token_file" "$work/value"; do
  scripts/dev/check-secret-leaks.sh "$secret" >"$work/leaks" || die "$(basename "$secret") was found, or a check failed: $(paste -sd';' "$work/leaks")"
  if grep -qF -f "$secret" "$work/retired.log"; then die "$(basename "$secret") is in the log of a removed container"; fi
done
[ -s "$work/retired.log" ] || die "no log of a removed container was kept"
pass "both tokens and the credential are in no tracked file, rendered configuration, docker inspect or log"

echo "smoke-console: ok"
