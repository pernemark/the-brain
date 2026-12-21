#!/usr/bin/env bash
# Tests for check-compose-services.sh against synthetic `docker compose config --format json`
# fixtures. No Docker needed; needs bash and jq. One passing stack, then one failing variant per rule.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
check="$here/check-compose-services.sh"
failures=0

# A passing stack: a built service, a database with a *_FILE secret, a file-share stand-in with
# two-part image version, a one-shot and a profile-only tool (no healthcheck, no limits needed).
good='{
  "services": {
    "app": {
      "image": "app:dev", "build": {"context": "."},
      "ports": [{"mode": "ingress", "host_ip": "127.0.0.1", "target": 8000, "published": "8000", "protocol": "tcp"}],
      "environment": {"APP_DATABASE_HOST": "db"},
      "mem_limit": "402653184", "cpus": 1,
      "healthcheck": {"test": ["CMD", "true"], "interval": "5s"}
    },
    "db": {
      "image": "postgres:16.16-bookworm",
      "environment": {"POSTGRES_PASSWORD_FILE": "/run/secrets/postgres_password", "POSTGRES_DB": "x"},
      "deploy": {"resources": {"limits": {"memory": "536870912", "cpus": "1.0"}}},
      "healthcheck": {"test": ["CMD-SHELL", "pg_isready"]}
    },
    "share": {
      "image": "quay.io/samba.org/samba-server:v0.10",
      "ports": [{"mode": "ingress", "host_ip": "127.0.0.1", "target": 445, "published": "1445", "protocol": "tcp"}],
      "mem_limit": "536870912", "cpus": 1,
      "healthcheck": {"test": ["CMD-SHELL", "true"]}
    },
    "extract": {
      "image": "apache/tika:4.3.0",
      "mem_limit": "1073741824", "cpus": 2,
      "healthcheck": {"test": ["CMD", "true"]}
    },
    "search": {
      "image": "registry.example.test:5000/team/zoekt:0.0.0-20261211025200-273b279f1963",
      "mem_limit": "536870912", "cpus": 1,
      "healthcheck": {"test": ["CMD", "true"]}
    },
    "samba": {
      "image": "quay.io/samba.org/samba-server:v0.10",
      "ports": [{"mode": "ingress", "host_ip": "127.0.0.1", "target": 445, "published": "1445", "protocol": "tcp"}],
      "cap_drop": ["ALL"], "cap_add": ["CHOWN", "FOWNER", "SETUID", "SETGID", "DAC_OVERRIDE"],
      "security_opt": ["no-new-privileges:true"],
      "volumes": [{"type": "bind", "source": "/x/samba", "target": "/etc/samba-dev", "read_only": true}, {"type": "volume", "source": "share", "target": "/share"}],
      "mem_limit": "536870912", "cpus": 1,
      "healthcheck": {"test": ["CMD-SHELL", "true"]}
    },
    "tika": {
      "image": "apache/tika:4.3.0", "read_only": true,
      "cap_drop": ["ALL"], "security_opt": ["no-new-privileges:true"],
      "volumes": [{"type": "bind", "source": "/x/tika", "target": "/etc/tika", "read_only": true}],
      "mem_limit": "1073741824", "cpus": 2,
      "healthcheck": {"test": ["CMD", "true"]}
    },
    "zoekt": {
      "image": "ghcr.io/sourcegraph/zoekt:0.0.0-20261211025200-273b279f1963", "read_only": true,
      "cap_drop": ["ALL"], "security_opt": ["no-new-privileges:true"],
      "volumes": [{"type": "volume", "source": "zoekt-index", "target": "/data/index", "read_only": true}],
      "mem_limit": "536870912", "cpus": 1,
      "healthcheck": {"test": ["CMD", "true"]}
    },
    "zoekt-index": {
      "image": "ghcr.io/sourcegraph/zoekt:0.0.0-20261211025200-273b279f1963", "read_only": true,
      "profiles": ["tools"], "restart": "no",
      "cap_drop": ["ALL"], "security_opt": ["no-new-privileges:true"],
      "volumes": [{"type": "volume", "source": "zoekt-index", "target": "/data/index"}]
    },
    "pinned-by-digest": {
      "image": "example/img@sha256:0000000000000000000000000000000000000000000000000000000000000000",
      "mem_limit": "536870912", "cpus": 1,
      "healthcheck": {"test": ["CMD", "true"]}
    },
    "init": {"image": "app:dev", "build": {"context": "."}, "restart": "no", "environment": {"X": "1"}},
    "tool": {"image": "example/tool:1.2.3", "profiles": ["tools"]}
  }
}'

expect() { # expect pass|fail <description> <json> [text the message must contain]
  local want="$1" what="$2" json="$3" got=pass msg
  msg="$(printf '%s\n' "$json" | "$check" 2>&1)" || got=fail
  if [ "$got" != "$want" ]; then
    echo "FAIL: $what: should $want, got $got" >&2
    failures=$((failures + 1))
  elif [ -n "${4:-}" ] && [ "$want" = fail ]; then
    case "$msg" in
      *"$4"*) ;;
      *)
        echo "FAIL: $what: message does not contain '$4': $msg" >&2
        failures=$((failures + 1))
        ;;
    esac
  fi
}

# mutate <jq-filter>: the passing stack with one change.
mutate() { printf '%s' "$good" | jq -c "$1"; }

expect pass "the passing stack" "$good"

# Healthcheck.
expect fail "long-running service without a healthcheck" "$(mutate 'del(.services.extract.healthcheck)')" "extract: no healthcheck"
expect fail "disabled healthcheck" "$(mutate '.services.extract.healthcheck = {"disable": true}')" "extract: no healthcheck"
expect fail "healthcheck test NONE" "$(mutate '.services.extract.healthcheck.test = ["NONE"]')" "extract: no healthcheck"
expect pass "one-shot without a healthcheck is fine" "$(mutate '.services.init.healthcheck = null')"

# Image pins.
expect fail "latest tag" "$(mutate '.services.search.image = "example/zoekt:latest"')" "search: image is not pinned"
expect fail "no tag" "$(mutate '.services.search.image = "example/zoekt"')" "search: image is not pinned"
expect fail "registry port is not a tag" "$(mutate '.services.search.image = "registry.example.test:5000/team/zoekt"')" "search: image is not pinned"
expect fail "floating minor tag" "$(mutate '.services.search.image = "example/zoekt:0.0"')" "search: image is not pinned"
expect fail "floating major tag" "$(mutate '.services.extract.image = "apache/tika:4"')" "extract: image is not pinned"
expect fail "two-part tag of an image not on the short list" "$(mutate '.services.extract.image = "apache/tika:4.3"')" "extract: image is not pinned"
expect fail "branch tag" "$(mutate '.services.search.image = "example/zoekt:main"')" "search: image is not pinned"
expect fail "malformed digest" "$(mutate '.services.search.image = "example/zoekt@sha256:abc"')" "search: image is not pinned"
expect fail "floating tag on the tool" "$(mutate '.services.tool.image = "example/tool:latest"')" "tool: image is not pinned"
expect fail "single-part tag on a short-version image" "$(mutate '.services.share.image = "quay.io/samba.org/samba-server:v0"')" "share: image is not pinned"
expect pass "three-part tag with a v prefix" "$(mutate '.services.search.image = "example/zoekt:v1.2.3"')"

# Published ports.
expect fail "port without a host IP (all interfaces)" "$(mutate 'del(.services.share.ports[0].host_ip)')" "share: port 445 is not published on 127.0.0.1"
expect fail "port on 0.0.0.0" "$(mutate '.services.share.ports[0].host_ip = "0.0.0.0"')" "share: port 445"
expect fail "port on a LAN address" "$(mutate '.services.share.ports[0].host_ip = "192.0.2.10"')" "share: port 445"
expect fail "port on ::" "$(mutate '.services.share.ports[0].host_ip = "::"')" "share: port 445"

# Limits.
expect fail "no memory limit" "$(mutate 'del(.services.search.mem_limit)')" "search: no memory limit"
expect fail "memory limit 0" "$(mutate '.services.search.mem_limit = 0')" "search: no memory limit"
expect fail "no CPU limit" "$(mutate 'del(.services.search.cpus)')" "search: no CPU limit"
expect fail "no limits under deploy either" "$(mutate '.services.db.deploy.resources.limits = {}')" "db: no memory limit"
expect pass "limits under deploy.resources.limits" "$(mutate 'del(.services.search.mem_limit) | del(.services.search.cpus) | .services.search.deploy.resources.limits = {"memory": "268435456", "cpus": "0.5"}')"

# Privileges and names.
expect fail "privileged" "$(mutate '.services.share.privileged = true')" "share: privileged"
expect fail "network_mode host" "$(mutate '.services.share.network_mode = "host"')" "share: network_mode"
expect fail "container_name" "$(mutate '.services.share.container_name = "fixed-name"')" "share: container_name"
expect fail "privileged one-shot" "$(mutate '.services.init.privileged = true')" "init: privileged"

# Environment variables that look like secrets.
for name in SMB_PASSWORD SMB_PASS DB_PASSWD DBPASS PASS_FILE ADMIN_PASSPHRASE DB_PASSWORD MY_SECRET GITHUB_TOKEN S3_ACCESS_KEY Api_Key SSH_PRIVATE_KEY; do
  expect fail "env $name" "$(printf '%s' "$good" | jq -c --arg n "$name" '.services.share.environment = {($n): "x"}')" "share: environment variable $name"
done
expect pass "a name that only contains the letters PASS inside a word" "$(printf '%s' "$good" | jq -c '.services.share.environment = {PASSIVE_MODE: "1", PASSENGER_COUNT: "1"}')"
expect fail "_FILE variable outside /run/secrets" "$(mutate '.services.db.environment.POSTGRES_PASSWORD_FILE = "/etc/passwd"')" "db: environment variable POSTGRES_PASSWORD_FILE"
expect fail "_FILE variable climbing out of /run/secrets" "$(mutate '.services.db.environment.POSTGRES_PASSWORD_FILE = "/run/secrets/../etc/shadow"')" "db: environment variable"
expect pass "_FILE variable under /run/secrets" "$(mutate '.services.db.environment.POSTGRES_PASSWORD_FILE = "/run/secrets/pw"')"

# Hardening of the stand-ins (the real names: samba, tika, zoekt, zoekt-index).
expect fail "samba adds SYS_ADMIN" "$(mutate '.services.samba.cap_add += ["SYS_ADMIN"]')" "samba: adds capability SYS_ADMIN"
expect fail "samba adds CAP_NET_ADMIN" "$(mutate '.services.samba.cap_add += ["CAP_NET_ADMIN"]')" "samba: adds capability NET_ADMIN"
expect fail "tika adds any capability" "$(mutate '.services.tika.cap_add = ["CHOWN"]')" "tika: adds capability CHOWN"
expect fail "an unlisted service adds a capability" "$(mutate '.services.share.cap_add = ["CHOWN"]')" "share: adds capability CHOWN"
expect pass "samba without cap_add (a smaller set)" "$(mutate '.services.samba.cap_add = ["CHOWN"]')"
expect fail "tika without cap_drop" "$(mutate 'del(.services.tika.cap_drop)')" "tika: cap_drop does not include ALL"
expect fail "tika with cap_drop of one capability" "$(mutate '.services.tika.cap_drop = ["NET_RAW"]')" "tika: cap_drop does not include ALL"
expect fail "samba without cap_drop" "$(mutate 'del(.services.samba.cap_drop)')" "samba: cap_drop does not include ALL"
expect fail "zoekt-index without cap_drop" "$(mutate 'del(.services["zoekt-index"].cap_drop)')" "zoekt-index: cap_drop"
expect fail "tika without no-new-privileges" "$(mutate 'del(.services.tika.security_opt)')" "tika: no-new-privileges is not set"
expect fail "zoekt with another security option only" "$(mutate '.services.zoekt.security_opt = ["seccomp=unconfined"]')" "zoekt: no-new-privileges"
expect fail "samba with no-new-privileges false" "$(mutate '.services.samba.security_opt = ["no-new-privileges:false"]')" "samba: no-new-privileges"
expect pass "no-new-privileges with = and true" "$(mutate '.services.tika.security_opt = ["no-new-privileges=true"]')"
expect fail "tika root file system writable" "$(mutate 'del(.services.tika.read_only)')" "tika: root file system is not read-only"
expect fail "zoekt index mounted read-write" "$(mutate 'del(.services.zoekt.volumes[0].read_only)')" "zoekt: /data/index is not mounted read-only"
expect fail "zoekt index not mounted at all" "$(mutate 'del(.services.zoekt.volumes)')" "zoekt: /data/index is not mounted read-only"
expect fail "tika configuration directory writable" "$(mutate 'del(.services.tika.volumes[0].read_only)')" "tika: /etc/tika is not mounted read-only"
expect fail "samba configuration directory writable" "$(mutate 'del(.services.samba.volumes[0].read_only)')" "samba: /etc/samba-dev is not mounted read-only"
expect pass "the indexing tool writes the index volume" "$(mutate '.services["zoekt-index"].volumes[0].read_only = false')"
expect fail "tika switched to the -full image" "$(mutate '.services.tika.image = "apache/tika:4.3.0-full"')" "tika: image is a -full variant"
expect fail "a -full tag behind a registry port" "$(mutate '.services.tika.image = "registry.example.test:5000/apache/tika:4.3.0-full"')" "tika: image is a -full variant"

# Fail closed.
expect fail "no services" '{"services": {}}'
expect fail "no services key" '{}'
expect fail "empty input" ''
expect fail "not JSON" 'not json'

# The messages name the rule and never print a value.
sentinel="hunter2-sentinel-$$"
msg="$(printf '%s' "$good" | jq -c --arg v "$sentinel" '.services.share.environment = {SMB_PASSWORD: $v}' | "$check" 2>&1 || true)"
case "$msg" in
  *SMB_PASSWORD*) ;;
  *)
    echo "FAIL: message does not name the variable: $msg" >&2
    failures=$((failures + 1))
    ;;
esac
case "$msg" in
  *"$sentinel"*)
    echo "FAIL: message prints the value" >&2
    failures=$((failures + 1))
    ;;
esac

if [ "$failures" -ne 0 ]; then
  echo "test-check-compose-services: $failures failure(s)" >&2
  exit 1
fi
echo "test-check-compose-services: ok"
