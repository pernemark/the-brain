#!/usr/bin/env bash
# Tests for check-containers.sh against synthetic `docker inspect` JSON. Needs bash and jq.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
check="$here/check-containers.sh"
failures=0

# container <name> <ports-json> <env-json> <readonly true|false>
container() {
  jq -n --arg name "$1" --argjson ports "$2" --argjson env "$3" --argjson ro "$4" '
    {Name: ("/" + $name), Config: {Env: $env},
     HostConfig: {ReadonlyRootfs: $ro, PortBindings: $ports}, NetworkSettings: {Ports: $ports}}'
}

expect() { # expect pass|fail <description> <json-array> [check args...]
  local want="$1" what="$2" json="$3" got=pass
  shift 3
  printf '%s\n' "$json" | "$check" "$@" >/dev/null 2>&1 || got=fail
  if [ "$got" != "$want" ]; then
    echo "FAIL: $what: should $want, got $got" >&2
    failures=$((failures + 1))
  fi
}

loop='{"8000/tcp":[{"HostIp":"127.0.0.1","HostPort":"8000"}]}'
env_ok='["PATH=/usr/bin","POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password","DISABLE_SECURITY_PLUGIN=true","PYTHONUNBUFFERED=1"]'

good="[$(container app "$loop" "$env_ok" true), $(container db '{"5432/tcp":null}' '[]' true)]"
expect pass "loopback port, *_FILE under /run/secrets, read-only" "$good" --read-only
expect pass "no --read-only flag ignores a writable root" "[$(container db "$loop" '[]' false)]"

# a. published ports
expect fail "port on 0.0.0.0" "[$(container app '{"8000/tcp":[{"HostIp":"0.0.0.0","HostPort":"8000"}]}' '[]' true)]"
expect fail "port on all interfaces (empty host IP)" "[$(container app '{"8000/tcp":[{"HostIp":"","HostPort":"8000"}]}' '[]' true)]"
expect fail "port on ::" "[$(container app '{"8000/tcp":[{"HostIp":"::","HostPort":"8000"}]}' '[]' true)]"
expect fail "port on a LAN address" "[$(container app '{"8000/tcp":[{"HostIp":"192.0.2.10","HostPort":"8000"}]}' '[]' true)]"
expect fail "one bad port among good ones" "[$(container ok "$loop" '[]' true), $(container bad '{"1/tcp":[{"HostIp":"0.0.0.0","HostPort":"1"}]}' '[]' true)]"

# b. password-like environment variables
for name in DB_PASSWORD password MY_SECRET GITHUB_TOKEN S3_ACCESS_KEY Api_Key SSH_PRIVATE_KEY POSTGRES_PASSWORD SMB_PASS DB_PASSWD DBPASS ADMIN_PASSPHRASE; do
  expect fail "env $name" "[$(container app "$loop" "[\"$name=x\"]" true)]"
done
expect pass "a name with PASS only inside a word" "[$(container app "$loop" '["PASSIVE_MODE=1","PASSENGER_COUNT=2"]' true)]"
expect fail "_FILE variable outside /run/secrets" "[$(container app "$loop" '["DB_PASSWORD_FILE=/etc/passwd"]' true)]"
expect fail "_FILE variable climbing out of /run/secrets" "[$(container app "$loop" '["DB_PASSWORD_FILE=/run/secrets/../../etc/shadow"]' true)]"
expect fail "_FILE variable naming the directory" "[$(container app "$loop" '["DB_PASSWORD_FILE=/run/secrets/"]' true)]"
expect pass "_FILE variable under /run/secrets" "[$(container app "$loop" '["DB_PASSWORD_FILE=/run/secrets/database_password"]' true)]"

# The one exception is a name with its value (M13-8).
credentials=/data/source-credentials
expect pass "the credential directory" "[$(container app "$loop" "[\"BRAIN_SOURCE_SECRETS_DIR=$credentials\"]" true)]"
for pair in "BRAIN_SOURCE_SECRETS_DIR=x" "BRAIN_SOURCE_SECRETS_DIR=" "BRAIN_SOURCE_SECRETS_DIR=$credentials/x" "BRAIN_OTHER_SECRETS_DIR=$credentials"; do
  expect fail "env $pair" "[$(container app "$loop" "[\"$pair\"]" true)]"
done

# c. read-only root filesystem
expect fail "writable root with --read-only" "[$(container app "$loop" '[]' false)]" --read-only
expect fail "ReadonlyRootfs missing with --read-only" '[{"Name":"/x","Config":{"Env":[]},"HostConfig":{},"NetworkSettings":{"Ports":{}}}]' --read-only

# d. memory and CPU limits (HostConfig.Memory in bytes, HostConfig.NanoCpus)
limited() { # limited <memory> <nanocpus>
  jq -n --argjson m "$1" --argjson c "$2" '{Name: "/lim", Config: {Env: []},
    HostConfig: {ReadonlyRootfs: true, Memory: $m, NanoCpus: $c}, NetworkSettings: {Ports: {}}}'
}
expect pass "memory and CPU limits set" "[$(limited 536870912 1000000000)]" --limits
expect fail "no memory limit (0)" "[$(limited 0 1000000000)]" --limits
expect fail "no CPU limit (0)" "[$(limited 536870912 0)]" --limits
expect fail "limits fields missing" "[$(container app "$loop" '[]' true)]" --limits
expect pass "no --limits flag ignores missing limits" "[$(limited 0 0)]"
expect pass "--limits and --read-only together" "[$(limited 536870912 1000000000)]" --limits --read-only
expect fail "--limits with --read-only on a writable root" \
  "[$(limited 536870912 1000000000 | jq '.HostConfig.ReadonlyRootfs = false')]" --limits --read-only

# Fail closed on empty or invalid input and on a bad argument.
expect fail "no containers" "[]"
# No JSON value at all, and entries that describe no container, with and without the options.
refused() { # refused <description> <stdin, byte for byte> <message> [check args...]
  local what="$1" input="$2" message="$3" out status=0
  shift 3
  out="$(printf '%s' "$input" | "$check" "$@" 2>&1)" || status=$?
  if [ "$status" -ne 1 ] || [[ "$out" != *"$message"* ]]; then
    echo "FAIL: $what $*: should exit 1 with '$message', got $status: $out" >&2
    failures=$((failures + 1))
  fi
}
for args in "" "--limits --read-only"; do
  # shellcheck disable=SC2086
  {
    refused "no bytes" "" "no containers to check" $args
    refused "blank lines" $'\n\n  \n' "no containers to check" $args
    refused "[null]" "[null]" "not a container" $args
    refused "[{}]" "[{}]" "not a container" $args
  }
done
for entry in '"x"' '{"Config":{},"HostConfig":{}}' '{"Name":"/x","HostConfig":{}}' '{"Name":"/x","Config":{}}'; do
  refused "entry $entry" "[$entry]" "not a container"
done
# Several arrays one after the other are each checked.
expect pass "two good arrays" "$good$good"
expect fail "a bad second array" "$good[{}]"
expect fail "an empty second array" "$good[]"
expect fail "not JSON" "not json"
expect fail "unknown argument" "$good" --bogus

# The message names the variable and never prints its value.
msg="$(printf '%s\n' "[$(container app "$loop" '["DB_PASSWORD=hunter2-sentinel"]' true)]" | "$check" 2>&1 || true)"
case "$msg" in
  *DB_PASSWORD*) ;;
  *)
    echo "FAIL: message does not name the variable: $msg" >&2
    failures=$((failures + 1))
    ;;
esac
case "$msg" in
  *hunter2-sentinel*)
    echo "FAIL: message prints the value" >&2
    failures=$((failures + 1))
    ;;
esac

# A line break in the value is a violation, also after a path in /run/secrets, and the message has the
# variable's name alone (M13-13).
for entry in 'DB_PASSWORD=first\nhunter2-sentinel' 'DB_PASSWORD_FILE=/run/secrets/database_password\nhunter2-sentinel' \
  'DB_PASSWORD_FILE=hunter2-sentinel\n/run/secrets/database_password' 'DB_PASSWORD_FILE=/run/secrets/a\rhunter2-sentinel' \
  "BRAIN_SOURCE_SECRETS_DIR=$credentials\\nhunter2-sentinel"; do
  status=0
  msg="$(printf '%s\n' "[$(container app "$loop" "[\"$entry\"]" true)]" | "$check" 2>&1)" || status=$?
  if [ "$status" -ne 1 ] || [ "$msg" != "app: environment variable ${entry%%=*} looks like a secret" ]; then
    echo "FAIL: a line break in ${entry%%=*}: exit $status, or not exactly the message with the name" >&2
    failures=$((failures + 1))
  fi
done
expect pass "a line break under another name" "[$(container app "$loop" '["NOTES=one\ntwo"]' true)]"

if [ "$failures" -ne 0 ]; then
  echo "test-check-containers: $failures failure(s)" >&2
  exit 1
fi
echo "test-check-containers: ok"
