#!/usr/bin/env bash
# The request runner on the running dev Compose stack (M13-22 criterion 8 and amendment, point 4;
# smoke-console.sh runs it, and it runs alone too): it carries out a check of the bucket that stands in the
# queue; and stopped as the guide says it ("How to stop a confirmed request", docs/developer-commands.md),
# with the queue emptied by the guide's own statement, it does not carry out what stood there.
#   scripts/dev/smoke-request-runner.sh
# It needs jq. IT TOUCHES NO REQUEST OF SOMEBODY ELSE: when one is in the queue, it ends with exit 1 and one
# line, and has changed nothing. Its requests are SYNTHETIC checks, which change nothing, and their rows stay.
# It leaves the runner up, also after a failure. No secret is printed or passed as an argument.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
cd "$root"

pass() { echo "ok: $*"; }
die() {
  echo "FAIL: $*" >&2
  exit 1
}
export BRAIN_UID="${BRAIN_UID:-$(id -u)}"
# As the owner of the tables, over the socket in the container.
sql() { docker compose exec -T postgres psql -qAt -v ON_ERROR_STOP=1 -U brain -d brain -c "$1" </dev/null; }

runner="$(docker compose ps -q request-runner)"
[ -n "$runner" ] || die "nothing was changed: the request runner is not running"
queued="$(sql "SELECT count(*) FROM operator_requests WHERE state = 'queued'")"
[ "$queued" = 0 ] || die "nothing was changed: $queued requests of somebody are in the queue"
statement="$(sed -n '/^## After a restore$/,/^## /{ s/^ *\(UPDATE operator_requests .*;\)$/\1/p; }' docs/developer-commands.md)"
[ "$(grep -c . <<<"$statement")" = 1 ] || die "nothing was changed: the guide has not one statement that empties the queue"

trap 'docker compose start request-runner >/dev/null 2>&1 || echo "could not start the request runner" >&2' EXIT

ask() { # the number of a new check of the bucket, asked for by the console's own identity
  sql "INSERT INTO operator_requests (channel, asked_by, needs_person, performer, steps, state, asked_at, expires_at)
       VALUES ('mcp', 'operator', false, 'runner', '[{\"action\": \"check_content_store\"}]', 'queued', now(), now() + interval '24 hours')
       RETURNING number"
}
# done_with <number>: until it has ended; it looks into the queue twice a minute.
done_with() {
  local state=''
  for _ in $(seq 300); do
    state="$(sql "SELECT state FROM operator_requests WHERE number = $1")"
    case "$state" in
      done) return ;;
      queued | running) sleep 1 ;;
      *) break ;;
    esac
  done
  die "the check of the bucket is $state: $(sql "SELECT failed_code, result FROM operator_requests WHERE number = $1")"
}

# --- criterion 8 ------------------------------------------------------------------------------------

[ "$(docker inspect -f '{{.State.Health.Status}}' "$runner")" = healthy ] || die "the request runner is not healthy"
[ "$(docker inspect "$runner" | jq '[.[0].NetworkSettings.Ports // {} | .[] | values] | length')" = 0 ] || die "the request runner publishes a port"
number="$(ask)"
done_with "$number"
answer="$(sql "SELECT result #>> '{steps,0,outcome}', result #>> '{steps,0,report,counts,rows}' ~ '^[0-9]+$' FROM operator_requests WHERE number = $number")"
[ "$answer" = "done|t" ] || die "the check of the bucket has no counts: $answer"
pass "a check of the bucket in the queue is carried out, and its counts are stored"

# --- how to stop a confirmed request ------------------------------------------------------------------

docker compose stop request-runner >/dev/null 2>&1 || die "the request runner cannot be stopped"
ended="$(docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$runner")"
[ "$ended" = "exited 0" ] || die "after a stop the request runner is: $ended"
taken_out="$(ask)"
sql "$statement"
docker compose start request-runner >/dev/null 2>&1 || die "the request runner does not start again"
number="$(ask)"
done_with "$number" # it takes the lower number first, so it has been at the one before
found="$(sql "SELECT state, lease_until < now(), result IS NULL FROM operator_requests WHERE number = $taken_out")"
[ "$found" = "running|t|t" ] || die "what was taken out of the queue is: $found"
pass "stopped with exit 0; what was taken out of the queue meanwhile is not carried out after the start"

echo "smoke-request-runner: ok"
