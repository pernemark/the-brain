#!/usr/bin/env bash
# Check that a generated secret (default: secrets/smb_password) is found nowhere it must not be
# (M04-9; compose-smoke runs it after the stack is up):
#   - in any tracked file (git grep -F);
#   - in the output of `docker compose config`;
#   - in `docker inspect` of every container of the project;
#   - in `docker compose logs`.
# The places include the `tools` profile (config, containers still present, their logs). Known limit:
# the one-shot `zoekt-index` runs are `docker compose run --rm`, so their container and its log are
# gone before this runs; the password is never given to them (they mount no secret and have no
# secret variable, which the config and inspect checks cover).
# The value is read from the file and handed to grep as a pattern FILE, never as an argument; the
# output says only "found" or "not found" per place, never the value. Exits 1 if it is found
# anywhere, and also if the secret file is missing or empty (fail closed).
#   scripts/dev/check-secret-leaks.sh [secret-file]
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root"
secret="${1:-secrets/smb_password}"

if [ ! -s "$secret" ]; then
  echo "check-secret-leaks: $secret is missing or empty" >&2
  exit 1
fi

leaked=0
report() { # report <place> <found|not found>
  echo "$1: $2"
  [ "$2" = "not found" ] || leaked=1
}

if git grep -q -F -f "$secret" -- . 2>/dev/null; then report "tracked files" found; else report "tracked files" "not found"; fi

containers="$(docker compose --profile tools ps -aq)"
[ -n "$containers" ] || {
  echo "check-secret-leaks: the project has no containers" >&2
  exit 1
}
if docker compose --profile tools config 2>&1 | grep -q -F -f "$secret"; then report "docker compose config" found; else report "docker compose config" "not found"; fi
# shellcheck disable=SC2086
if docker inspect $containers | grep -q -F -f "$secret"; then report "docker inspect" found; else report "docker inspect" "not found"; fi
if docker compose --profile tools logs --no-color 2>&1 | grep -q -F -f "$secret"; then report "docker compose logs" found; else report "docker compose logs" "not found"; fi

exit "$leaked"
