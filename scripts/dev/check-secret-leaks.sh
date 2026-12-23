#!/usr/bin/env bash
# Check that a generated secret (default: secrets/smb_password) is found nowhere it must not be
# (M04-9; compose-smoke runs it after the stack is up):
#   - in any tracked file (git grep -F);
#   - in the output of `docker compose config`;
#   - in `docker inspect` of every container of the project;
#   - in `docker compose logs`.
# Every Compose profile is included (config, containers still present, their logs). Known limit:
# the one-shot `zoekt-index` runs are `docker compose run --rm`, so their container and its log are
# gone before this runs; the password is never given to them (they mount no secret and have no
# secret variable, which the config and inspect checks cover).
# Each place is read to its end and gets one of three results: "found", "not found", or "check
# failed" when the command or grep failed. The value is read from the file and handed to grep as a
# pattern FILE, never as an argument; neither it nor any output of the commands is printed. Exits 1
# if it is found anywhere or a check failed, and also if the secret file is missing or empty or the
# project has no containers (fail closed).
#   scripts/dev/check-secret-leaks.sh [secret-file]
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root"
secret="${1:-secrets/smb_password}"

if [ ! -s "$secret" ]; then
  echo "check-secret-leaks: $secret is missing or empty" >&2
  exit 1
fi

failed=0
report() { # report <place> <found|not found|check failed>
  echo "$1: $2"
  [ "$2" = "not found" ] || failed=1
}

# search <place> <command...>: looks for the secret in all the command writes. `grep -c` reads to the
# end, so the command does not die of SIGPIPE; `cat` keeps grep's output a pipe, because GNU grep
# stops at the first match when it writes to /dev/null.
search() {
  local place="$1"
  local -a status
  shift
  set +e
  "$@" 2>&1 | grep -c -F -f "$secret" 2>/dev/null | cat >/dev/null
  status=("${PIPESTATUS[@]}")
  set -e
  if [ "${status[0]}" -ne 0 ]; then
    report "$place" "check failed"
  elif [ "${status[1]}" -eq 0 ]; then
    report "$place" found
  elif [ "${status[1]}" -eq 1 ]; then
    report "$place" "not found"
  else
    report "$place" "check failed"
  fi
}

# git grep searches by itself: 0 is a match, 1 is none, anything else an error.
tracked=0
git grep -q -F -f "$secret" -- . >/dev/null 2>&1 || tracked=$?
case "$tracked" in
  0) report "tracked files" found ;;
  1) report "tracked files" "not found" ;;
  *) report "tracked files" "check failed" ;;
esac

containers="$(docker compose --profile '*' ps -aq 2>/dev/null)" || {
  report "containers" "check failed"
  exit 1
}
[ -n "$containers" ] || {
  echo "check-secret-leaks: the project has no containers" >&2
  exit 1
}
search "docker compose config" "$root/scripts/dev/compose-config.sh"
# shellcheck disable=SC2086
search "docker inspect" docker inspect $containers
search "docker compose logs" docker compose --profile '*' logs --no-color

exit "$failed"
