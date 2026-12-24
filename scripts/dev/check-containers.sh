#!/usr/bin/env bash
# Assert safety properties of running containers, from `docker inspect` JSON on stdin (needs jq):
#   docker inspect $(docker ps -q) | scripts/dev/check-containers.sh
#   docker inspect brain-readonly  | scripts/dev/check-containers.sh --read-only
#   docker inspect $(docker compose ps -q) | scripts/dev/check-containers.sh --limits
# Fails (exit 1, one line per violation on stderr) when, for any container:
#   a. a published port is bound to an address other than 127.0.0.1;
#   b. an environment variable name matches PASSWORD|PASSWD|PASSPHRASE|PASS($|_)|SECRET|TOKEN|ACCESS_KEY|API_KEY|PRIVATE_KEY
#      (case-insensitive), unless it is a *_FILE variable pointing under /run/secrets, or it is on
#      the allow-list below. A line break in the value of such a variable is always a violation,
#      `*_FILE` included: the first line could be a path and the second the secret (M13-13);
#   c. with --read-only, the root filesystem is not read-only (HostConfig.ReadonlyRootfs);
#   d. with --limits, HostConfig.Memory or HostConfig.NanoCpus is not above zero (no memory or CPU limit).
# The options can be combined.
# Only variable names are printed, never values. Fails closed with "no containers to check" when stdin
# holds no JSON value (no bytes, blank lines) or a value that is no non-empty array, and refuses an
# entry that is not an object with a Name, a Config and a HostConfig. Several arrays one after the
# other are each checked.
set -euo pipefail

require_read_only=false
require_limits=false
for arg in "$@"; do
  case "$arg" in
    --read-only) require_read_only=true ;;
    --limits) require_limits=true ;;
    *)
      echo "usage: check-containers.sh [--read-only] [--limits] < docker-inspect.json" >&2
      exit 2
      ;;
  esac
done

# Variables that match the pattern but hold no secret, each a name WITH its value: the same name with
# another value still fails, and so does another name. A pair goes here only with a comment saying why.
#   BRAIN_SOURCE_SECRETS_DIR  the directory of the entered source credentials in `worker` and `console`
#                             (M13-8); the value is a path
allow='[{"name": "BRAIN_SOURCE_SECRETS_DIR", "value": "/data/source-credentials"}]'

violations="$(jq -rs --argjson readonly "$require_read_only" --argjson limits "$require_limits" --argjson allow "$allow" '
  def secretish: test("PASSWORD|PASSWD|PASSPHRASE|PASS($|_)|SECRET|TOKEN|ACCESS_KEY|API_KEY|PRIVATE_KEY"; "i");
  def line_break: test("[\\n\\r]");
  def file_secret: (.name | endswith("_FILE")) and (.value | test("^/run/secrets/[^/]")) and (.value | contains("..") or line_break | not);
  # Split at the first "=", not with a pattern: `.` matches no line break, and the entry would then be the name.
  def variable: (index("=") // length) as $at | {name: .[0:$at], value: .[$at + 1:]};
  def container: type == "object" and (.Name | type) == "string" and (.Config | type) == "object"
    and (.HostConfig | type) == "object";
  def check: (.Name | ltrimstr("/")) as $n | . as $c |
    (
      [ [($c.NetworkSettings.Ports // {}), ($c.HostConfig.PortBindings // {})][]
        | to_entries[] | .key as $p | (.value // [])[]
        | select(.HostIp != "127.0.0.1")
        | "\($n): port \($p) is published on \(if .HostIp == "" then "0.0.0.0" else .HostIp end), not 127.0.0.1" ]
      + [ ($c.Config.Env // [])[]
        | variable
        | select((.name | secretish) and (file_secret | not) and (. as $x | any($allow[]; . == $x) | not))
        | "\($n): environment variable \(.name) looks like a secret" ]
      + [ if $readonly and ($c.HostConfig.ReadonlyRootfs != true) then "\($n): root filesystem is not read-only" else empty end ]
      + [ if $limits and (($c.HostConfig.Memory // 0) <= 0) then "\($n): no memory limit" else empty end ]
      + [ if $limits and (($c.HostConfig.NanoCpus // 0) <= 0) then "\($n): no CPU limit" else empty end ]
      | unique | .[]
    );
  if length == 0 then "no containers to check"
  else
    .[]
    | if type != "array" or length == 0 then "no containers to check"
      else .[] | if container then check else "an entry is not a container (no Name, Config or HostConfig)" end
      end
  end
')"

if [ -n "$violations" ]; then
  printf '%s\n' "$violations" >&2
  exit 1
fi
