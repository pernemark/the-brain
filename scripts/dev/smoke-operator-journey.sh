#!/usr/bin/env bash
# The whole journey of an operator over MCP on the running dev Compose stack (M13-24; compose-smoke runs
# it): a client of the MCP library asks on http://127.0.0.1:8082/mcp, a person in Chrome confirms on
# http://127.0.0.1:8081, readers with and without the right ask the readers' MCP server and the read API,
# and a client does whatever it reads. The source is a SYNTHETIC issue tracker in a container that only
# this script adds, which also answers under an attacker's name (docs/work/M13-24.md; the Python is in
# scripts/dev/operator_journey/).
#   scripts/dev/smoke-operator-journey.sh                 # once
#   scripts/dev/smoke-operator-journey.sh --way           # only the way: add, set up, find, remove
#   scripts/dev/smoke-operator-journey.sh --interrupted   # stopped by TERM, then by KILL, then once
# It needs Chrome (BRAIN_TEST_CHROME, or in the PATH), the locked Python environment (`uv sync --locked`),
# curl, jq and openssl, and BRAIN_UID, if it is set, must be your own user ID.
# IT REFUSES TO BEGIN, changing nothing: when the operator MCP server is set up, when
# secrets/caller_tokens has an entry, when a request is waiting, queued or running, or when fewer
# requests over MCP are left in the hour than it asks (30 are counted; a run asks up to 20, --way 2).
# It switches the operator MCP server on, starts `mcp`, MAKES `worker`, `console`, `brain` and `mcp`
# AGAIN, and at its end, also on a failure and on a signal, takes back: the tokens, its entry in
# BRAIN_FETCH_ALLOW, its containers and files; it switches its identities off, removes its sources and
# rejects what still waits. THESE ROWS STAY: the removed sources, the reading identities
# synthetic-journey-* (switched off) and the requests. A killed run is cleaned up by the next one. No
# secret is printed or passed as an argument.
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
  echo "smoke-operator-journey: refused, nothing was changed: $*" >&2
  exit 1
}
random_word() { LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 32 || true; }

[ -z "${BRAIN_UID:-}" ] || [ "$BRAIN_UID" = "$(id -u)" ] || refuse "BRAIN_UID is not your own user ID"
export BRAIN_UID="${BRAIN_UID:-$(id -u)}"
prefix=synthetic-journey- # of the names of its sources and reading identities
tracker=synthetic-tracker # the service of the override
url=http://127.0.0.1:8081
python="$root/.venv/bin/python"
[ -x "$python" ] || die "no Python environment: run uv sync --locked"
for command in curl jq docker openssl; do
  command -v "$command" >/dev/null || die "$command is missing"
done
project="$(docker compose config --format json | jq -r .name)"
[ -n "$project" ] || die "the Compose project has no name"
temp="${TMPDIR:-/tmp}"
temp="${temp%/}"
mine="brain-operator-journey.$project." # of the private directory

# shellcheck source=scripts/dev/operator_mcp_commands.sh
. scripts/dev/operator_mcp_commands.sh

sql() { docker compose exec -T postgres psql -qAt -v ON_ERROR_STOP=1 -U brain -d brain -c "$1" </dev/null; }
trackers() { docker ps -aq --filter "label=com.docker.compose.project=$project" --filter "label=com.docker.compose.service=$tracker"; }
left_files() { find "$temp" -maxdepth 1 -name "$mine*" -user "$(id -u)"; }
live_sources() { sql "SELECT id FROM sources WHERE name LIKE '$prefix%' AND removed_at IS NULL"; }
# A row past its time is `expired` or `lost` for the product (brain.core.operator_request_reads):
# nothing takes it again and no person can end it. So it is not open; smoke-request-runner.sh leaves a
# `lost` one on purpose.
open_requests() {
  sql "SELECT number FROM operator_requests WHERE state IN ($1)
    AND NOT (state = 'waiting' AND expires_at <= now())
    AND NOT (state = 'queued' AND coalesce(decided_at, asked_at) + interval '24 hours' <= now())
    AND NOT (state = 'running' AND lease_until <= now()) ORDER BY number"
}

# api <method> <path> [body]: with the token of the file, which goes to curl on its standard input.
api() {
  { printf 'Authorization: Bearer ' && tr -d '\n' <secrets/operator_token && echo; } |
    curl -fsS --noproxy '*' --max-time 60 -X "$1" -H @- -H 'Content-Type: application/json' ${3:+--data-binary "$3"} -o /dev/null "$url$2"
}
reject_waiting() {
  local number numbers
  numbers="$(open_requests "'waiting'")" || return 1
  for number in $numbers; do api POST "/api/requests/$number/reject" '{}' || return 1; done
}
remove_sources() {
  local id ids
  ids="$(live_sources)" || return 1
  for id in $ids; do api DELETE "/api/sources/$id" || return 1; done
}
idle() { # no request is queued or running: a performer finishes what a killed run started
  for _ in $(seq 1 90); do
    [ -z "$(open_requests "'queued','running'")" ] && return 0
    sleep 2
  done
  return 1
}
disable_identities() {
  local names
  names="$(sql "SELECT name FROM service_identities WHERE name LIKE '$prefix%' AND enabled")" || return 1
  [ -n "$names" ] || return 0
  # All of them in one container.
  # shellcheck disable=SC2086
  BRAIN_UID=$(id -u) docker compose run --rm --no-deps -T operator-identity python -c 'import sys
from brain.operations.service_identity import main
sys.exit(any([main(["disable", name]) for name in sys.argv[1:]]))' $names >/dev/null 2>&1 </dev/null || return 1
}

# take_back <directory>: what the run of this directory leaves behind, this one or a killed one. The
# file `before` in it says how the identity operator-mcp was.
take_back() {
  local ids before
  before="$(cat "$1/before")"
  docker compose up -d --no-build --no-deps --wait --wait-timeout 120 console >/dev/null 2>&1 || return 1
  reject_waiting || return 1
  idle || return 1
  reject_waiting || return 1
  remove_sources || return 1
  disable_identities || return 1
  # Only the lines of this script, written back into the same file, which is mounted.
  grep -v " $prefix" secrets/caller_tokens >"$1/callers" || true
  cat "$1/callers" >secrets/caller_tokens
  token_off || return 1
  if [ "$before" = unknown ]; then
    sql "DELETE FROM service_identities AS i WHERE i.name = 'operator-mcp'
      AND NOT EXISTS (SELECT FROM service_identity_principals AS p WHERE p.name = i.name)
      AND NOT EXISTS (SELECT FROM service_identity_sources AS s WHERE s.name = i.name)" >/dev/null || return 1
  else
    identity_disable >/dev/null 2>&1 </dev/null || return 1
  fi
  ids="$(trackers)" || return 1
  # shellcheck disable=SC2086
  [ -z "$ids" ] || docker rm -f $ids >/dev/null || return 1
  docker compose --profile mcp rm -sf mcp >/dev/null 2>&1 || return 1
  docker compose up -d --no-build --no-deps --wait --wait-timeout 120 worker console brain >/dev/null 2>&1 || return 1
}
tidy() {
  local directory
  for directory in $(left_files); do
    [ ! -f "$directory/before" ] || take_back "$directory" || return 1
    rm -rf "${directory:?}"
  done
}

# clean: nothing of a run is left.
clean() {
  local found
  [ -z "$(trackers)" ] || die "the tracker's container is left"
  [ -z "$(left_files)" ] || die "a temporary directory is left"
  [ -z "$(live_sources)" ] || die "a source is left"
  [ -z "$(open_requests "'waiting','queued','running'")" ] || die "a request is left open"
  [ -z "$(sql "SELECT name FROM service_identities WHERE name LIKE '$prefix%' AND enabled")" ] || die "an identity is left on"
  [ ! -s secrets/operator_mcp_token ] || die "secrets/operator_mcp_token has content"
  ! grep -q " $prefix" secrets/caller_tokens || die "secrets/caller_tokens has an entry of the run"
  [ -z "$(docker compose --profile mcp ps -aq mcp)" ] || die "the container of mcp is left"
  for service in worker console; do
    docker inspect "$(docker compose ps -aq "$service")" | jq -e '.[0] | .State.Running and (.Config.Env | all(startswith("BRAIN_FETCH_ALLOW") | not))' >/dev/null ||
      die "$service does not run, or has still an entry in BRAIN_FETCH_ALLOW"
  done
  found="$(ps -eo args)"
  case "$found" in *"$mine"*) die "a process of the run is left" ;; esac
}

bound() { PYTHONDONTWRITEBYTECODE=1 "$python" scripts/dev/operator_journey/journey_bound.py "$@"; }

# may_start <requests>: the four refusals. Nothing is changed by looking.
may_start() {
  local said query
  said="$(scripts/dev/smoke-operator-mcp.sh --may-start 2>&1 </dev/null)" || refuse "the operator MCP server is set up: ${said##*refused, nothing was changed: }"
  [ -f secrets/caller_tokens ] || refuse "secrets/caller_tokens is not there"
  [ ! -s secrets/caller_tokens ] || refuse "secrets/caller_tokens has an entry"
  [ -z "$(open_requests "'waiting','queued','running'")" ] || refuse "a request is waiting, queued or running"
  query="$(bound --query)" || die "the bound cannot be read"
  said="$(sql "$query" | bound "$1")" || die "the requests of the last hour cannot be counted"
  [ -z "$said" ] || refuse "$said"
}

# --- stopped in the middle ------------------------------------------------------------------------

if [ "${1:-}" = --interrupted ]; then
  tidy || die "what an earlier run left cannot be taken back"
  may_start 23
  output="$(mktemp)"
  run=
  trap '[ -z "$run" ] || { kill "$run" 2>/dev/null && wait "$run"; } || true; rm -f "$output"' EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  for signal in TERM KILL; do
    "${BASH_SOURCE[0]}" >"$output" 2>&1 &
    run=$!
    reached=false
    for _ in $(seq 1 600); do
      if [ "$signal" = TERM ]; then
        grep -qx "ok: the first request is asked for" "$output" && reached=true
      elif grep -qx "ok: the first request is asked for" "$output"; then
        [ -z "$(open_requests "'running'")" ] || reached=true
      fi
      [ "$reached" = false ] || break
      kill -0 "$run" 2>/dev/null || break
      sleep 0.3
    done
    [ "$reached" = true ] || {
      cat "$output" >&2 # the run has looked through its own messages
      die "the run to stop did not come far enough"
    }
    kill "-$signal" "$run"
    status=0
    wait "$run" 2>/dev/null || status=$?
    run=
    if [ "$signal" = TERM ]; then
      [ "$status" = 143 ] || die "a run stopped by TERM exits $status: $(tail -n 3 "$output")"
      clean
      pass "a run stopped by TERM after its first request left nothing"
    else
      [ "$status" = 137 ] || die "a killed run exits $status"
      [ -n "$(trackers)" ] && [ -n "$(live_sources)" ] || die "the killed run left nothing, so the next one shows nothing"
      pass "a run killed while a request was running left its source and its container"
    fi
  done
  "${BASH_SOURCE[0]}"
  pass "the run after a killed one passes and leaves nothing"
  exit 0
fi

# --- one run --------------------------------------------------------------------------------------

needed=20
way=()
case "${1:-}" in
  "") ;;
  --way) needed=2 way=(--way) ;;
  *) die "usage: smoke-operator-journey.sh [--way|--interrupted]" ;;
esac
tidy || die "the stack is not up, or what an earlier run left cannot be taken back"
may_start "$needed"

work=
child=
finish() {
  local status=$?
  trap - EXIT
  trap '' INT TERM HUP
  if [ -n "$child" ]; then
    kill "$child" 2>/dev/null || true
    wait "$child" 2>/dev/null || true
  fi
  if [ "$status" != 0 ] && [ -n "$work" ]; then
    # The log of the tracker, unless a secret is in it.
    for id in $(trackers); do
      docker logs "$id" 2>&1 | sed '/"path": "\/healthz"/d' | tail -n 20 >"$work/tracker.txt" || true
      echo "the tracker:" >&2
      "$python" scripts/dev/console_browser/console_leaks.py show "$work/tracker.txt" "$work/credential" secrets/operator_token secrets/operator_mcp_token >&2 || true
    done
  fi
  tidy || {
    echo "FAIL: the clean-up did not end; run this script again" >&2
    [ "$status" != 0 ] || status=1
  }
  (clean) || [ "$status" != 0 ] || status=1
  [ "$status" != 0 ] || echo "smoke-operator-journey: ok"
  exit "$status"
}
trap finish EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

said="$(identity_show 2>/dev/null </dev/null)" && before=disabled || before=unknown
work="$(mktemp -d "$temp/$mine""XXXXXXXX")"
echo "$before" >"$work/before"
random_word >"$work/credential"
[ "$(wc -c <"$work/credential")" = 32 ] || die "no random credential"
token_on
if [ "$before" = unknown ]; then
  identity_add >"$work/identity.log" 2>&1 </dev/null || die "the identity operator-mcp cannot be made"
else
  identity_enable >"$work/identity.log" 2>&1 </dev/null || die "the identity operator-mcp cannot be enabled"
fi
pass "the operator MCP server is on"

# In the background, so that a signal is taken at once. Chrome's profile goes into the directory too.
TMPDIR="$work" PYTHONPATH="$root:$root/scripts/dev/console_browser" PYTHONDONTWRITEBYTECODE=1 "$python" \
  scripts/dev/operator_journey/journey.py "$work" "synthetic$(random_word)" "${way[@]}" &
child=$!
status=0
wait "$child" || status=$?
child=
[ "$status" = 0 ] || exit "$status"
tidy || die "the clean-up failed"
clean
pass "nothing is left: no container, file, token, live source, open request, identity that is on, or entry"
