#!/usr/bin/env bash
# Assert safety properties of running containers, from `docker inspect` JSON on stdin (needs jq):
#   docker inspect $(docker ps -q) | scripts/dev/check-containers.sh
#   docker inspect brain-readonly  | scripts/dev/check-containers.sh --read-only
# Fails (exit 1, one line per violation on stderr) when, for any container:
#   a. a published port is bound to an address other than 127.0.0.1;
#   b. an environment variable name matches PASSWORD|SECRET|TOKEN|ACCESS_KEY|API_KEY|PRIVATE_KEY
#      (case-insensitive), unless it is a *_FILE variable pointing under /run/secrets, or it is on
#      the allow-list below;
#   c. with --read-only, the root filesystem is not read-only (HostConfig.ReadonlyRootfs).
# Only variable names are printed, never values. No containers on stdin fails too (fail closed).
set -euo pipefail

require_read_only=false
case "${1:-}" in
  --read-only) require_read_only=true ;;
  "") ;;
  *)
    echo "usage: check-containers.sh [--read-only] < docker-inspect.json" >&2
    exit 2
    ;;
esac

# Names that match the pattern but hold no secret, with the reason. Keep this empty unless an image
# sets such a variable itself; a name goes here only with a comment saying why.
allow_names='[]'

violations="$(jq -r --argjson readonly "$require_read_only" --argjson allow "$allow_names" '
  def secretish: test("PASSWORD|SECRET|TOKEN|ACCESS_KEY|API_KEY|PRIVATE_KEY"; "i");
  def file_secret: (.name | test("_FILE$")) and (.value | test("^/run/secrets/[^/]")) and (.value | contains("..") | not);
  if length == 0 then "no containers to check"
  else
    .[] | (.Name | ltrimstr("/")) as $n | . as $c |
    (
      [ [($c.NetworkSettings.Ports // {}), ($c.HostConfig.PortBindings // {})][]
        | to_entries[] | .key as $p | (.value // [])[]
        | select(.HostIp != "127.0.0.1")
        | "\($n): port \($p) is published on \(if .HostIp == "" then "all interfaces" else .HostIp end), not 127.0.0.1" ]
      + [ ($c.Config.Env // [])[]
        | (capture("^(?<name>[^=]*)=(?<value>.*)$")? // {name: ., value: ""})
        | select((.name | secretish) and (file_secret | not) and ((.name as $x | $allow | index($x)) == null))
        | "\($n): environment variable \(.name) looks like a secret" ]
      + [ if $readonly and ($c.HostConfig.ReadonlyRootfs != true) then "\($n): root filesystem is not read-only" else empty end ]
      | unique | .[]
    )
  end
')"

if [ -n "$violations" ]; then
  printf '%s\n' "$violations" >&2
  exit 1
fi
