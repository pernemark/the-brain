#!/usr/bin/env bash
# The operator's whole way in the browser, on the running dev Compose stack (M13-13; compose-smoke runs
# it): Chrome drives the console at http://127.0.0.1:8081 and adds a source, enters its credential,
# approves, tests, switches on, sees its syncs and removes it. The source is a SYNTHETIC issue tracker in
# a container that only this script adds. Around that it checks that nothing is fetched without the
# operator's entry in BRAIN_FETCH_ALLOW, who finds the synced issue before and after the removal, and that
# neither the entered credential nor the operator token is in an answer, a log, `docker inspect` or a dump
# of the database (docs/work/M13-13.md; the Python is in scripts/dev/console_browser/).
#   scripts/dev/smoke-console-browser.sh                 # once
#   scripts/dev/smoke-console-browser.sh --interrupted   # stopped by TERM, then by KILL, then once
# It needs Chrome (BRAIN_TEST_CHROME, or in the PATH), the locked Python environment (`uv sync --locked`),
# curl and jq, and fails without them. BRAIN_UID is as for `docker compose up`, by default your user ID.
# It starts `worker` and `console` if they are stopped and MAKES BOTH AGAIN, twice: with the entry, and at
# the end without it. At its end, also on a failure and on a signal, it removes its source, its container
# and its files. The row of the removed source stays. A killed run is cleaned up by the next one. No secret
# is printed or passed as an argument.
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

export BRAIN_UID="${BRAIN_UID:-$(id -u)}"
prefix=synthetic-browser- # of the source's name
tracker=synthetic-tracker # the service of the override
url=http://127.0.0.1:8081
python="$root/.venv/bin/python"
[ -x "$python" ] || die "no Python environment: run uv sync --locked"
for command in curl jq docker; do
  command -v "$command" >/dev/null || die "$command is missing"
done
project="$(docker compose config --format json | jq -r .name)"
[ -n "$project" ] || die "the Compose project has no name"
temp="${TMPDIR:-/tmp}"
temp="${temp%/}"
mine="brain-console-browser.$project." # of the private directory

sql() { docker compose exec -T postgres psql -qAt -v ON_ERROR_STOP=1 -U brain -d brain -c "$1"; }
trackers() { docker ps -aq --filter "label=com.docker.compose.project=$project" --filter "label=com.docker.compose.service=$tracker"; }
left_files() { find "$temp" -maxdepth 1 -name "$mine*" -user "$(id -u)"; }
live_sources() { sql "SELECT id FROM sources WHERE name LIKE '$prefix%' AND removed_at IS NULL"; }
container() { docker compose ps -aq "$1"; }

# api <method> <path>: with the token of the file, which goes to curl on its standard input.
api() {
  { printf 'Authorization: Bearer ' && tr -d '\n' <secrets/operator_token && echo; } |
    curl -fsS --noproxy '*' --max-time 60 -X "$1" -H @- -o /dev/null "$url$2"
}
remove_sources() {
  local id ids
  ids="$(live_sources)" || return 1
  for id in $ids; do api DELETE "/api/sources/$id" || return 1; done
}

# tidy: what a run leaves behind, this one or a killed one. `worker` and `console` run with the committed
# configuration afterwards.
tidy() {
  local ids file removed=true
  remove_sources 2>/dev/null || removed=false # the console may be away; again below
  ids="$(trackers)" || return 1
  # shellcheck disable=SC2086
  [ -z "$ids" ] || docker rm -f $ids >/dev/null || return 1
  docker compose up -d --no-build --no-deps --wait --wait-timeout 120 worker console >/dev/null 2>&1 || return 1
  [ "$removed" = true ] || remove_sources || return 1
  left_files | while IFS= read -r file; do rm -rf "${file:?}"; done
}

# clean: nothing of a run is left (criterion 7).
clean() {
  local id ids found
  [ -z "$(trackers)" ] || die "the tracker's container is left"
  found="$(docker network inspect "${project}_default" | jq -r '.[0].Containers[].Name')" || die "the network cannot be read"
  case "$found" in *"$tracker"*) die "the tracker's network endpoint is left" ;; esac
  [ -z "$(left_files)" ] || die "a temporary directory is left"
  [ -z "$(live_sources)" ] || die "a source is left"
  found="$(docker compose exec -T console ls -A /data/source-credentials)" || die "the credential volume cannot be read"
  ids="$(sql "SELECT id FROM sources WHERE name LIKE '$prefix%'")" || die "the sources cannot be read"
  for id in $ids; do
    case "$found" in *"${id//-/}"*) die "a credential file is left" ;; esac
  done
  for service in worker console; do
    docker inspect "$(container "$service")" | jq -e '.[0] | .State.Running and (.Config.Env | all(startswith("BRAIN_FETCH_ALLOW") | not))' >/dev/null ||
      die "$service does not run, or has still an entry in BRAIN_FETCH_ALLOW"
  done
  found="$(ps -eo args)"
  case "$found" in *"$mine"*) die "a process of the run is left" ;; esac
}

# --- stopped in the middle ------------------------------------------------------------------------

if [ "${1:-}" = --interrupted ]; then
  output="$(mktemp)"
  run=
  # On a signal of its own, or a failure: the run that is under way cleans up after itself.
  trap '[ -z "$run" ] || { kill "$run" 2>/dev/null && wait "$run"; } || true; rm -f "$output"' EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  for signal in TERM KILL; do
    "${BASH_SOURCE[0]}" >"$output" 2>&1 &
    run=$!
    for _ in $(seq 1 240); do
      if grep -qx "ok: the source is on" "$output"; then break; fi
      kill -0 "$run" 2>/dev/null || break
      sleep 0.5
    done
    grep -qx "ok: the source is on" "$output" || {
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
      pass "a run stopped by TERM while its source was on left nothing"
    else
      [ "$status" = 137 ] || die "a killed run exits $status"
      [ -n "$(trackers)" ] && [ -n "$(live_sources)" ] || die "the killed run left nothing, so the next one shows nothing"
      pass "a killed run left its source and its container"
    fi
  done
  "${BASH_SOURCE[0]}"
  pass "the run after a killed one passes and leaves nothing"
  exit 0
fi
[ $# = 0 ] || die "usage: smoke-console-browser.sh [--interrupted]"

# --- one run --------------------------------------------------------------------------------------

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
      docker inspect -f '{{.State.Status}} {{.State.ExitCode}} {{.State.OOMKilled}}' "$id" >"$work/tracker.txt" 2>&1 || true
      docker logs "$id" 2>&1 | sed '/"path": "\/healthz"/d' | tail -n 20 >>"$work/tracker.txt" || true
      echo "the tracker:" >&2
      "$python" scripts/dev/console_browser/console_leaks.py show "$work/tracker.txt" "$work/credential" secrets/operator_token >&2 || true
    done
  fi
  tidy || {
    echo "FAIL: the clean-up did not end; run this script again" >&2
    [ "$status" != 0 ] || status=1
  }
  (clean) || [ "$status" != 0 ] || status=1
  [ "$status" != 0 ] || echo "smoke-console-browser: ok"
  exit "$status"
}
trap finish EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

tidy || die "the stack is not up, or what an earlier run left cannot be removed"
work="$(mktemp -d "$temp/$mine""XXXXXXXX")"
random_word >"$work/credential"
[ "$(wc -c <"$work/credential")" = 32 ] || die "no random credential"

# In the background, so that a signal is taken at once. Chrome's profile goes into the directory too.
TMPDIR="$work" PYTHONPATH="$root" PYTHONDONTWRITEBYTECODE=1 "$python" scripts/dev/console_browser/console_drive.py \
  "$work" "$prefix$(random_word)" "synthetic$(random_word)" &
child=$!
status=0
wait "$child" || status=$?
child=
[ "$status" = 0 ] || exit "$status"
tidy || die "the clean-up failed"
clean
pass "nothing is left: no container, endpoint, file, live source, credential file or entry"
