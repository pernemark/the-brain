#!/usr/bin/env bash
# Test that the configuration the Compose checks read holds every profile (M08-12): the committed
# compose.yaml passes the check through compose-config.sh, and a SYNTHETIC second file that adds a
# service under a profile of its own fails it. Rendering with `--profile tools` only would let that
# service pass. Needs bash, jq and the `docker compose` plugin (no daemon); it fails without them.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "$here/../.." && pwd -P)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

die() {
  echo "FAIL: $*" >&2
  exit 1
}

"$here/compose-config.sh" --format json | "$here/check-compose-services.sh" ||
  die "the committed compose.yaml does not pass the check with every profile"

cat >"$work/profile-x.yaml" <<'YAML'
services:
  x-writable:
    image: example.test/synthetic:1.0.0
    profiles: [x]
    restart: "no"
    command: ["true"]
YAML

if message="$(COMPOSE_FILE="$root/compose.yaml:$work/profile-x.yaml" "$here/compose-config.sh" --format json |
  "$here/check-compose-services.sh" 2>&1)"; then
  die "a service under profile x passes the check"
fi
case "$message" in
  *"x-writable: service is not in the mount table"*) ;;
  *) die "the profile-x service was not reported: $message" ;;
esac

echo "test-compose-config: ok"
