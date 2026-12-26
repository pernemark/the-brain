#!/usr/bin/env bash
# The operator MCP server on the running dev Compose stack (M13-23 criteria 1, 2, 4 to 6, 8 and 9;
# smoke-console.sh runs it, and it runs alone too): it is off, a person switches it on, uses it and switches
# it off again. The commands for that are the guide's own (docs/developer-commands.md, "Operator MCP server");
# tests/operations/test_manifests_operator_mcp.py holds the two texts together. It asks over
# http://127.0.0.1:8082/mcp, and with the MCP library's own client from a container of the stack.
#   scripts/dev/smoke-operator-mcp.sh
#   scripts/dev/smoke-operator-mcp.sh --may-start    # only whether it would: exit 0, or 1 with the reason
# It needs curl, jq and openssl, and BRAIN_UID, if it is set, must be your own user ID, as in the guide.
# IT NEVER TOUCHES WHAT SOMEBODY HAS SET UP: when secrets/operator_mcp_token has content, or the identity
# `operator-mcp` is enabled or holds something, it ends with exit 1 and one line, and has changed nothing.
# Otherwise it leaves both as they were, also after a failure: the file empty, the identity disabled when it
# was disabled, and gone when it was not there. It restarts `console` twice and leaves the stack up. Its
# source is SYNTHETIC and never switched on; the row of the removed source stays. No secret is printed or
# passed as an argument.
set -euo pipefail
umask 077

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
cd "$root"

pass() { echo "ok: $*"; }
die() {
  echo "FAIL: $*" >&2
  exit 1
}
refuse() {
  echo "smoke-operator-mcp: refused, nothing was changed: $*" >&2
  exit 1
}

url=http://127.0.0.1:8081
mcp_url=http://127.0.0.1:8082/mcp
token_file=secrets/operator_mcp_token
console_token=secrets/operator_token
principal=github:synthetic-smoke-mcp
[ -z "${BRAIN_UID:-}" ] || [ "$BRAIN_UID" = "$(id -u)" ] || refuse "BRAIN_UID is not your own user ID"
export BRAIN_UID="${BRAIN_UID:-$(id -u)}" # for `up`, so that it does not make the console again as another user

# --- the commands of the guide --------------------------------------------------------------------

# Each command stands on a line of its own, as in the guide: the test compares the lines.
token_on() {
  openssl rand -hex 32 >secrets/operator_mcp_token
}
token_off() {
  truncate -s 0 secrets/operator_mcp_token
}
identity_add() {
  BRAIN_UID=$(id -u) docker compose run --rm --no-deps operator-mcp-identity
}
identity_show() {
  BRAIN_UID=$(id -u) docker compose run --rm --no-deps operator-mcp-identity python -m brain.operations.operator_identity show operator-mcp
}
identity_disable() {
  BRAIN_UID=$(id -u) docker compose run --rm --no-deps operator-mcp-identity python -m brain.operations.operator_identity disable operator-mcp
}
identity_enable() {
  BRAIN_UID=$(id -u) docker compose run --rm --no-deps operator-mcp-identity python -m brain.operations.operator_identity enable operator-mcp
}
restart() { # after a file was put in the place of the token's
  docker compose restart console
}

# --- end of the commands of the guide -------------------------------------------------------------

# --- what somebody has set up stays ---------------------------------------------------------------

# identity: what `show` tells of `operator-mcp`, in one line: unknown, or "<state> <principals> <sources> <listed>".
identity() {
  local said status=0
  said="$(identity_show 2>/dev/null </dev/null)" || status=$?
  case "$status $said" in
    "3 refused: there is no service identity of this name") echo unknown ;;
    "0 state: "*) awk '{ print $2 }' <<<"$said" | paste -sd' ' - ;;
    *) return 1 ;;
  esac
}
docker compose exec -T console true 2>/dev/null </dev/null || refuse "the console is not running"
[ -f "$token_file" ] && [ ! -L "$token_file" ] || refuse "$token_file is not there: run scripts/dev/make-dev-secrets.sh and start the stack"
[ ! -s "$token_file" ] || refuse "$token_file has content"
before="$(identity)" || refuse "the identity operator-mcp cannot be read"
case "$before" in
  unknown | "disabled 0 0 true") ;;
  "disabled "* | "enabled "*) refuse "the identity operator-mcp is set up ($before)" ;;
  *) refuse "the identity operator-mcp has an unknown state" ;;
esac
[ "${1:-}" != --may-start ] || exit 0

# --- taking back ----------------------------------------------------------------------------------

work="$(mktemp -d)"
touched=false   # the file may have content, or the identity another state
replaced=false  # the container may still have a file that is no longer there
crowded=false   # the identity may hold the principal
source=         # the synthetic source, while it is there
sql() { docker compose exec -T postgres psql -qAt -v ON_ERROR_STOP=1 -U brain -d brain -c "$1" </dev/null; }
quietly() { "$@" >>"$work/commands.log" 2>&1 </dev/null; }

take_back() {
  local failed=0
  if [ "$touched" = true ]; then
    token_off || failed=1
    if [ "$replaced" = true ]; then quietly restart || failed=1; fi
    if [ "$crowded" = true ]; then
      sql "DELETE FROM service_identity_principals WHERE name = 'operator-mcp' AND principal = '$principal'" || failed=1
    fi
    if [ "$before" = unknown ]; then
      sql "DELETE FROM service_identities AS i WHERE i.name = 'operator-mcp'
        AND NOT EXISTS (SELECT FROM service_identity_principals AS p WHERE p.name = i.name)
        AND NOT EXISTS (SELECT FROM service_identity_sources AS s WHERE s.name = i.name)" || failed=1
    else
      quietly identity_disable || failed=1
    fi
  fi
  if [ -n "$source" ]; then
    curl -fsS --noproxy '*' --max-time 60 -X DELETE -H "@$work/console.header" -o /dev/null "$url/api/sources/$source" || failed=1
  fi
  [ "$failed" = 0 ] || return 1
  touched=false replaced=false crowded=false source=
}
cleanup() {
  [ -z "${CLIENT_PID:-}" ] || kill "$CLIENT_PID" 2>/dev/null || true
  take_back >/dev/null 2>&1 || echo "smoke-operator-mcp: could not switch the operator MCP server off again: empty $token_file and look at the identity operator-mcp" >&2
  rm -rf "${work:?}"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# --- asking ---------------------------------------------------------------------------------------

header() { # header <token file> <name>: curl reads the header from a file, never an argument
  { printf 'Authorization: Bearer ' && tr -d '\n' <"$1" && echo; } >"$work/$2.header"
}
: >"$work/none.header"
header /dev/null empty
header "$console_token" console
own='{"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientInfo": {"name": "smoke", "version": "0"},
  "io.modelcontextprotocol/clientCapabilities": {}}'
jq -n '{jsonrpc: "2.0", id: 1, method: "initialize", params: {protocolVersion: "2025-11-25", capabilities: {}, clientInfo: {name: "smoke", version: "0"}}}' >"$work/initialize.json"
jq -n --argjson own "$own" '{jsonrpc: "2.0", id: 1, method: "tools/list", params: {_meta: $own}}' >"$work/tools.json"
jq -n --argjson own "$own" '{jsonrpc: "2.0", id: 1, method: "tools/call", params: {name: "list_sources", arguments: {}, _meta: $own}}' >"$work/call.json"

# send <curl arguments...>: the status; the answer is in $work/body and $work/headers.
send() {
  curl -sS --noproxy '*' --max-time 60 -o "$work/body" -D "$work/headers" -w '%{http_code}' "$@" || die "the console gives no answer"
}
# mcp <status> <token> <initialize|tools|call>: over the published port, as a client asks.
mcp() {
  local got version=2026-07-28 more=()
  case "$3" in
    initialize) version=2025-11-25 ;;
    tools) more=(-H 'Mcp-Method: tools/list') ;;
    call) more=(-H 'Mcp-Method: tools/call' -H 'Mcp-Name: list_sources') ;;
  esac
  got="$(send -X POST -H "@$work/$2.header" -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
    -H "MCP-Protocol-Version: $version" "${more[@]}" --data-binary "@$work/$3.json" "$mcp_url")"
  [ "$got" = "$1" ] || die "/mcp, $3, with the token '$2' answers $got, not $1"
  [ "$got" = 200 ] || ! grep -qF "$canary" "$work/body" "$work/headers" || die "a refusal names the source"
}
# refused <token>...: 401 for everything, `initialize` included.
refused() {
  local who what
  for who in "$@"; do
    for what in initialize tools call; do mcp 401 "$who" "$what"; done
  done
}
# serves <token>: the three answers, with the synthetic source in the list.
serves() {
  mcp 200 "$1" initialize
  jq -e '.result.serverInfo.name == "the-brain-operator"' "$work/body" >/dev/null || die "initialize gives something else"
  mcp 200 "$1" tools
  jq -e '[.result.tools[].name] | index("list_sources") != null' "$work/body" >/dev/null || die "tools/list does not list list_sources"
  mcp 200 "$1" call
  jq -e --arg name "$canary" '.result.isError == false and (.result.content[0].text | fromjson | any(.sources[]; .name == $name))' \
    "$work/body" >/dev/null || die "list_sources does not list the source"
}
# console_works: the page, its API and /metrics, with the console's own token.
console_works() {
  local path
  [ "$(send "$url/")" = 200 ] || die "the page is away"
  for path in /api/sources /metrics; do
    [ "$(send -H "@$work/console.header" "$url$path")" = 200 ] || die "$path does not answer the operator"
  done
}
# ports_apart <token>: each port has its own paths and no others.
ports_apart() {
  local path
  [ "$(send -X POST -H "@$work/$1.header" -H 'Content-Type: application/json' --data-binary "@$work/call.json" "$url/mcp")" = 404 ] ||
    die "the console's port knows /mcp"
  for path in / /api/sources /metrics /healthz; do
    [ "$(send -H "@$work/console.header" "${mcp_url%/mcp}$path")" = 404 ] || die "the port of the MCP server knows $path"
  done
}
container() { docker compose ps -aq "$1"; }
started() { docker inspect -f '{{.Id}} {{.State.StartedAt}}' "$(container "$1")"; } # started <service>
one_shots() { docker compose --profile '*' ps -aq operator-mcp-identity; }
# not_now <reason>: a run of this script is refused now, for that reason.
not_now() {
  local said status=0
  said="$(scripts/dev/smoke-operator-mcp.sh --may-start 2>&1 </dev/null)" || status=$?
  [ "$status" = 1 ] && grep -qF "refused, nothing was changed: $1" <<<"$said" || die "it would start (exit $status) although: $1"
}
healthy() { quietly docker compose up -d --no-build --no-deps --wait --wait-timeout 120 console || die "the console is not healthy after its restart"; }

# --- criterion 1: off -----------------------------------------------------------------------------

random="$(openssl rand -hex 16)"
canary="synthetic-mcp-$random"
[ -z "$(one_shots)" ] || die "a container of operator-mcp-identity is there although nobody asked for one"
refused none empty console
console_works
jq -n --arg name "$canary" '{name: $name, connector_type: "confluence", schedule: null, reconcile_schedule: null,
  settings: {base_url: "https://wiki.example.test", token_ref: "console:token", spaces: [{key: "SMOKE"}]}}' >"$work/new.json"
[ "$(send -X POST -H "@$work/console.header" -H 'Content-Type: application/json' --data-binary "@$work/new.json" "$url/api/sources")" = 201 ] ||
  die "the synthetic source cannot be added"
source="$(jq -er .source.id "$work/body")"
pass "it is off: no one-shot has run, the file is empty, /mcp is 401 with no token, an empty one and the console's, and the page works"

# --- criterion 2: each of the two alone is not enough ---------------------------------------------

running="$(started console)"
touched=true
token_on
[ "$(stat -c %a "$token_file")" = 600 ] || die "the token file is not 0600 after it was written"
cp "$token_file" "$work/first.token"
header "$token_file" first
mcp 403 first call
mcp 200 first initialize
mcp 200 first tools
if grep -qF "$canary" "$work/body"; then die "tools/list names the source"; fi
refused none empty console
pass "the token without the identity ($before): every tool call is 403, and what needs no catalog answers"

token_off
if [ "$before" = unknown ]; then
  quietly identity_add || die "the one-shot does not make the identity"
else
  status=0
  quietly identity_add || status=$?
  [ "$status" = 3 ] && [ "$(identity)" = "$before" ] || die "the one-shot exits $status on a disabled identity, or changed it"
  quietly identity_enable || die "the disabled identity cannot be enabled"
fi
[ "$(identity)" = "enabled 0 0 true" ] || die "the identity is $(identity), not enabled, empty and listed"
quietly identity_add || die "the one-shot is an error the second time"
not_now "the identity operator-mcp is set up"
refused none empty console first
pass "the identity without the token: 401 for everything, initialize included; the one-shot can be repeated"

token_on
cp "$token_file" "$work/second.token"
header "$token_file" second
serves second
ports_apart second
refused first console
[ "$(started console)" = "$running" ] || die "the console was started again"
pass "with both, and without a restart, initialize, tools/list and list_sources answer, and the source is in the list; each port has its own paths"
not_now "$token_file has content"

quietly scripts/dev/make-dev-secrets.sh || die "make-dev-secrets.sh fails while there is a token"
cmp -s "$token_file" "$work/second.token" || die "make-dev-secrets.sh changed the token"
serves second

# --- criterion 6: off and on again between two calls of one client --------------------------------

# The MCP library's own client, in one connection: a line on its input is one call of list_sources, and a
# line on its output is the HTTP status and whether the source is in the list. The token comes first.
client='
import asyncio, sys
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

async def main(url, canary):
    lines = iter(sys.stdin.readline, "")
    status = []
    async def note(response):
        status.append(str(response.status_code))
    headers = {"Authorization": "Bearer " + next(lines).strip()}
    wire = httpx2.AsyncClient(headers=headers, event_hooks={"response": [note]}, timeout=60)
    async with wire, Client(streamable_http_client(url, http_client=wire)) as client:
        print("connected", [tool.name for tool in (await client.list_tools()).tools][0], flush=True)
        for _ in lines:
            status.clear()
            try:
                answer = await client.call_tool("list_sources", {})
                said = "the source" if canary in answer.content[0].text and not answer.is_error else "something else"
            except Exception:
                said = "refused"
            print(*status, said, flush=True)

asyncio.run(main(*sys.argv[1:]))
'
answered() { # answered <line>: the next line of the client
  local line
  read -r -t 60 line <&"${CLIENT[0]}" || die "the client has no answer"
  [ "$line" = "$1" ] || die "the client says '$line', not '$1'"
}
asks() { # asks <line>: one more call of the client gives this
  echo >&"${CLIENT[1]}"
  answered "$1"
}
coproc CLIENT { docker compose run --rm --no-deps -T operator-mcp-identity python -c "$client" http://console:8082/mcp "$canary" 2>/dev/null; }
cat "$work/second.token" >&"${CLIENT[1]}"
answered "connected list_sources"
asks "200 the source"

migrated="$(started migrate)"
quietly identity_disable || die "the identity cannot be disabled"
asks "403 refused"
[ "$(started migrate)" = "$migrated" ] || die "disabling the identity ran the migrations first"
mcp 403 second call
console_works
quietly identity_enable || die "the identity cannot be enabled"
asks "200 the source"
pass "disable refuses the client's next call without running the migrations, enable lets it in, and the console works all the while"

# The leaks are looked for while the client is there, so its container and its command line are too.
secret_leaks() { # secret_leaks <token file>...
  local file
  ps -eo args >"$work/processes"
  for file in "$@"; do
    scripts/dev/check-secret-leaks.sh "$file" >"$work/leaks" || die "$(basename "$file") was found, or a check failed: $(paste -sd';' "$work/leaks")"
    if grep -qF -f "$file" "$work/processes" "$work/commands.log"; then die "$(basename "$file") is in a command line or in what a command said"; fi
  done
}
docker inspect "$(docker ps -q --filter "label=com.docker.compose.project=$(docker compose config --format json | jq -r .name)" \
  --filter label=com.docker.compose.service=operator-mcp-identity)" >"$work/client.json" || die "the client's container is not there"
if grep -qF -f "$work/second.token" "$work/client.json"; then die "the token is in the client's container"; fi
secret_leaks "$work/first.token" "$work/second.token"

# --- criterion 4: who holds the file --------------------------------------------------------------

# Every container of the machine, the stopped ones too. A mount of a directory above the file shows it too.
all_containers="$(docker ps -aq)"
# shellcheck disable=SC2086
docker inspect $all_containers >"$work/inspect.json"
found="$(jq -r --arg f "$root/$token_file" '.[] | (.Config.Labels["com.docker.compose.service"] // .Name) as $s | .Mounts[]?
  | select(.Type == "bind" and (.Source == $f or (.Source as $d | $f | startswith(($d | rtrimstr("/")) + "/")))) | $s' \
  "$work/inspect.json" | sort | paste -sd, -)"
[ "$found" = console ] || die "$token_file is mounted by: $found"
pass "of all containers only the console has the file, and no token is in the client's container or command line"

token_off
asks "401 refused"
refused second
console_works
eval "exec ${CLIENT[1]}>&-"
wait "$CLIENT_PID" || die "the client failed"
unset CLIENT_PID
pass "the file emptied in place: the client's next call is 401"

# --- criterion 6: new tokens ----------------------------------------------------------------------

token_on
cp "$token_file" "$work/third.token"
header "$token_file" third
refused second
serves third
pass "a new token written in place works at once, and the one before it is 401"

replaced=true
(set -o noclobber && openssl rand -hex 32 >"$token_file.new")
mv -f "$token_file.new" "$token_file"
cp "$token_file" "$work/fourth.token"
header "$token_file" fourth
refused fourth
mcp 200 third call # the console still has the file that is gone: what the guide warns of
quietly scripts/dev/make-dev-secrets.sh || die "make-dev-secrets.sh fails"
mcp 200 third call
quietly restart || die "the console does not start again"
healthy
refused third
serves fourth
replaced=false
pass "a file put in its place is seen after a restart of the console, and until then the old token works"

since="$(date -u +%Y-%m-%dT%H:%M:%S.%NZ)" # a restart keeps the log: a record of an earlier run is no answer
cat "$console_token" >"$token_file"
refused console fourth
console_works
docker compose logs --no-color --no-log-prefix --since "$since" console 2>&1 </dev/null | grep -F '"same_as_operator"' | grep -cF '"operator_mcp_token"' >/dev/null ||
  die "the log does not say that both files hold the same token"
pass "the console's token in both files: /mcp is 401 with it, and the console works"
# From here to the end the server has a token, so what empties the file is what takes back.
token_on
cp "$token_file" "$work/fifth.token"
header "$token_file" fifth
serves fifth

# --- criterion 5: the one-shot refuses ------------------------------------------------------------

exit_3() { # exit_3 <state>: the one-shot refuses, and the identity is still so
  local status=0
  quietly identity_add || status=$?
  [ "$status" = 3 ] || die "the one-shot exits $status on an identity that is '$1'"
  [ "$(identity)" = "$1" ] || die "the one-shot changed the identity '$1'"
  console_works
}
crowded=true
sql "INSERT INTO service_identity_principals (name, principal) VALUES ('operator-mcp', '$principal')"
exit_3 "enabled 1 0 true"
sql "DELETE FROM service_identity_principals WHERE name = 'operator-mcp' AND principal = '$principal'"
crowded=false
quietly identity_disable || die "the identity cannot be disabled"
exit_3 "disabled 0 0 true"
running="$(started console)"
quietly docker compose up -d --no-build --wait --wait-timeout 300 || die "up fails while operator-mcp is disabled"
[ -z "$(one_shots)" ] || die "up started operator-mcp-identity"
[ "$(started console)" = "$running" ] || die "up made the console again"
[ "$(identity)" = "disabled 0 0 true" ] || die "up changed the identity"
cmp -s "$token_file" "$work/fifth.token" || die "up changed the token"
mcp 403 fifth call
pass "the one-shot exits 3 on a disabled identity and on one that holds a principal; up returns 0 and does not start it"

# --- off, as before -------------------------------------------------------------------------------

take_back || die "it cannot be switched off again"
secret_leaks "$work/first.token" "$work/second.token" "$work/third.token" "$work/fourth.token" "$work/fifth.token"
docker compose logs --no-color console >"$work/console.log" 2>&1 </dev/null
grep -qF '"tool call"' "$work/console.log" || die "the console's log has no record of a call"
if grep -qF "$random" "$work/console.log"; then die "the name of the source is in the console's log"; fi
quietly scripts/dev/make-dev-secrets.sh || die "make-dev-secrets.sh fails"
healthy
[ -f "$token_file" ] && [ ! -s "$token_file" ] && [ "$(stat -c %a "$token_file")" = 600 ] || die "$token_file is not empty and 0600"
[ "$(identity)" = "$before" ] || die "the identity is $(identity), and was $before"
[ -z "$(one_shots)" ] || die "a container of operator-mcp-identity is left"
refused none empty console first second third fourth fifth
console_works
pass "it is off again, the file and the identity are as before ($before), and no token or name of a source is in a log"

echo "smoke-operator-mcp: ok"
