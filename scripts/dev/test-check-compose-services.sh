#!/usr/bin/env bash
# Tests for check-compose-services.sh against synthetic `docker compose config --format json`
# fixtures. No Docker needed; needs bash and jq. One passing stack, then one failing variant per rule
# and per bypass of the mount allowlist (M08-10 criterion 1).
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
check="$here/check-compose-services.sh"
# The repository root as the check resolves it; the fixture's paths are under it, as Compose renders them.
root="$(cd "$here/../.." && pwd -P)"
failures=0

# The passing stack: the shape `compose-config.sh --format json` renders for
# compose.yaml (Compose v5.7.1), with commands, healthchecks and environment shortened. @ROOT@ stands
# for the repository root. Synthetic: no value here is a real secret.
good_template='
{
  "name": "brain",
  "networks": {"default": {"name": "brain_default", "ipam": {}}, "extraction": {"name": "brain_extraction", "ipam": {}, "internal": true, "enable_ipv6": false, "driver_opts": {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"}}},
  "services": {
    "brain": {"cap_drop":["ALL"],"cpus":1,"command":null,"entrypoint":null,"environment":{"BRAIN_DATABASE_HOST":"postgres"},"image":"brain:dev","mem_limit":"402653184","networks":{"default":null},"read_only":true,"secrets":[{"source":"postgres_password","target":"database_password"},{"source":"s3_access_key","target":"content_store_access_key"},{"source":"s3_secret_key","target":"content_store_secret_key"},{"source":"opensearch_password","target":"search_password"},{"source":"opensearch_ca","target":"search_ca.pem"},{"source":"caller_tokens","target":"caller_tokens"}],"security_opt":["no-new-privileges:true"],"tmpfs":["/tmp"],"user":"10001:0","build":{"context":"@ROOT@","dockerfile":"Dockerfile"},"depends_on":{"opensearch":{"condition":"service_healthy"},"postgres":{"condition":"service_healthy"},"s3":{"condition":"service_healthy"},"s3-init":{"condition":"service_completed_successfully"}},"healthcheck":{"test":["CMD","true"],"interval":"5s"},"ports":[{"mode":"ingress","host_ip":"127.0.0.1","target":8000,"published":"8000","protocol":"tcp"}]},
    "migrate": {"restart":"no","cap_drop":["ALL"],"cpus":1,"command":["true"],"entrypoint":null,"environment":{"BRAIN_DATABASE_HOST":"postgres"},"image":"brain:dev","mem_limit":"268435456","networks":{"default":null},"read_only":true,"secrets":[{"source":"postgres_password","target":"database_password"}],"security_opt":["no-new-privileges:true"],"tmpfs":["/tmp"],"user":"10001:0","build":{"context":"@ROOT@","dockerfile":"Dockerfile"},"depends_on":{"postgres":{"condition":"service_healthy"}}},
    "opensearch": {"cap_drop":["ALL"],"security_opt":["no-new-privileges:true"],"secrets":[{"source":"opensearch_password","target":"/run/secrets/opensearch_password"},{"source":"opensearch_ca","target":"/usr/share/opensearch/config/tls/ca.pem"},{"source":"opensearch_server","target":"/usr/share/opensearch/config/tls/server.pem"},{"source":"opensearch_server_key","target":"/usr/share/opensearch/config/tls/server-key.pem"}],"cpus":2,"command":null,"entrypoint":["/bin/bash","-c","true"],"environment":{},"image":"opensearchproject/opensearch:3.10.1","mem_limit":"1610612736","networks":{"default":null},"volumes":[{"type":"volume","source":"opensearch-data","target":"/usr/share/opensearch/data","volume":{}}],"healthcheck":{"test":["CMD","true"],"interval":"5s"}},
    "opensearch-plain": {"profiles":["test"],"cpus":2,"command":null,"entrypoint":null,"environment":{},"image":"opensearchproject/opensearch:3.10.1","mem_limit":"1610612736","networks":{"default":null},"healthcheck":{"test":["CMD","true"],"interval":"5s"},"ports":[{"mode":"ingress","host_ip":"127.0.0.1","target":9200,"published":"9200","protocol":"tcp"}]},
    "opensearch-secure": {"profiles":["test"],"cap_drop":["ALL"],"cpus":2,"command":null,"entrypoint":null,"environment":{"DISABLE_SECURITY_PLUGIN":"false"},"image":"opensearchproject/opensearch:3.10.1","mem_limit":"1610612736","networks":{"default":null},"security_opt":["no-new-privileges:true"],"healthcheck":{"test":["CMD-SHELL","true"],"interval":"5s"}},
    "postgres": {"cpus":1,"command":null,"entrypoint":null,"environment":{"POSTGRES_PASSWORD_FILE":"/run/secrets/postgres_password"},"image":"postgres:16.16-bookworm","mem_limit":"536870912","networks":{"default":null},"secrets":[{"source":"postgres_password","target":"/run/secrets/postgres_password"}],"volumes":[{"type":"volume","source":"postgres-data","target":"/var/lib/postgresql/data","volume":{}}],"healthcheck":{"test":["CMD","true"],"interval":"5s"},"ports":[{"mode":"ingress","host_ip":"127.0.0.1","target":5432,"published":"5432","protocol":"tcp"}]},
    "s3": {"cpus":1,"command":["true"],"entrypoint":["/bin/sh","-c","install -m 0400 -o seaweed -g seaweed /run/secrets/s3_config /tmp/s3_config.json && exec /entrypoint.sh \"$$@\"","s3-entrypoint"],"image":"chrislusf/seaweedfs:4.58","mem_limit":"536870912","networks":{"default":null},"secrets":[{"source":"s3_config","target":"/run/secrets/s3_config"}],"tmpfs":["/tmp"],"volumes":[{"type":"volume","source":"s3-data","target":"/data","volume":{}}],"healthcheck":{"test":["CMD","true"],"interval":"5s"},"ports":[{"mode":"ingress","host_ip":"127.0.0.1","target":8333,"published":"8333","protocol":"tcp"}]},
    "s3-init": {"restart":"no","cap_drop":["ALL"],"cpus":1,"command":["true"],"entrypoint":null,"environment":{},"image":"brain:dev","mem_limit":"134217728","networks":{"default":null},"read_only":true,"secrets":[{"source":"s3_access_key","target":"content_store_access_key"},{"source":"s3_secret_key","target":"content_store_secret_key"}],"security_opt":["no-new-privileges:true"],"tmpfs":["/tmp"],"user":"10001:0","build":{"context":"@ROOT@","dockerfile":"Dockerfile"},"depends_on":{"s3":{"condition":"service_healthy"}}},
    "samba": {"cap_add":["CHOWN","FOWNER","SETUID","SETGID","DAC_OVERRIDE"],"cap_drop":["ALL"],"cpus":1,"command":["true"],"entrypoint":["/etc/samba-dev/entrypoint.sh"],"image":"quay.io/samba.org/samba-server:v0.10","mem_limit":"536870912","networks":{"default":null},"secrets":[{"source":"smb_password","target":"/run/secrets/smb_password"}],"security_opt":["no-new-privileges:true"],"volumes":[{"type":"bind","source":"@ROOT@/scripts/dev/samba","target":"/etc/samba-dev","read_only":true,"bind":{}},{"type":"volume","source":"samba-share","target":"/share","volume":{}}],"healthcheck":{"test":["CMD","true"],"interval":"5s"},"ports":[{"mode":"ingress","host_ip":"127.0.0.1","target":445,"published":"1445","protocol":"tcp"}]},
    "spool-init": {"restart":"no","cap_drop":["ALL"],"cpus":0.5,"command":["true"],"entrypoint":null,"image":"ghcr.io/sourcegraph/zoekt:0.0.0-20261211025200-273b279f1963","mem_limit":"33554432","networks":{"default":null},"read_only":true,"security_opt":["no-new-privileges:true"],"user":"0:0","volumes":[{"type":"volume","source":"zoekt-spool","target":"/data/spool","volume":{}},{"type":"bind","source":"@ROOT@/scripts/zoekt-indexer","target":"/etc/zoekt-indexer","read_only":true,"bind":{}}]},
    "office-extractor": {"cap_drop":["ALL"],"cpus":1,"command":["true"],"entrypoint":null,"build":{"context":"@ROOT@","dockerfile":"Dockerfile"},"image":"brain:dev","mem_limit":"805306368","networks":{"extraction":null},"read_only":true,"restart":"unless-stopped","security_opt":["no-new-privileges:true"],"tmpfs":["/tmp:size=64m"],"user":"10001:0","healthcheck":{"test":["CMD","true"],"interval":"5s"}},
    "tika": {"cap_drop":["ALL"],"cpus":2,"command":["true"],"entrypoint":null,"environment":{"JDK_JAVA_OPTIONS":"-Xmx256m","OMP_THREAD_LIMIT":"1"},"build":{"context":"@ROOT@","dockerfile":"Dockerfile","target":"tika"},"image":"brain-tika:4.3.0","mem_limit":"1610612736","networks":{"extraction":null},"read_only":true,"security_opt":["no-new-privileges:true"],"tmpfs":["/tmp:size=128m"],"volumes":[{"type":"bind","source":"@ROOT@/scripts/dev/tika","target":"/etc/tika","read_only":true,"bind":{}}],"healthcheck":{"test":["CMD","true"],"interval":"5s"}},
    "worker": {"cap_drop":["ALL"],"cpus":1,"command":["true"],"entrypoint":null,"environment":{"BRAIN_DATABASE_HOST":"postgres","BRAIN_GIT_MIRROR_DIR":"/data/git-mirrors","BRAIN_SOURCE_SECRETS_DIR":"/data/source-credentials"},"image":"brain:dev","mem_limit":"402653184","networks":{"default":null,"extraction":null},"read_only":true,"secrets":[{"source":"postgres_password","target":"database_password"},{"source":"s3_access_key","target":"content_store_access_key"},{"source":"s3_secret_key","target":"content_store_secret_key"},{"source":"opensearch_password","target":"search_password"},{"source":"opensearch_ca","target":"search_ca.pem"}],"security_opt":["no-new-privileges:true"],"tmpfs":["/tmp"],"user":"10001:0","volumes":[{"type":"volume","source":"zoekt-spool","target":"/data/spool","volume":{}},{"type":"volume","source":"git-mirrors","target":"/data/git-mirrors","volume":{}},{"type":"volume","source":"source-credentials","target":"/data/source-credentials","read_only":true,"volume":{}}],"build":{"context":"@ROOT@","dockerfile":"Dockerfile"},"depends_on":{"migrate":{"condition":"service_completed_successfully"},"postgres":{"condition":"service_healthy"},"s3":{"condition":"service_healthy"},"s3-init":{"condition":"service_completed_successfully"},"spool-init":{"condition":"service_completed_successfully"}},"healthcheck":{"test":["CMD","true"],"interval":"5s"}},
    "console": {"cap_drop":["ALL"],"cpus":1,"command":["true"],"entrypoint":null,"environment":{"BRAIN_DATABASE_HOST":"postgres","BRAIN_GIT_MIRROR_DIR":"/data/git-mirrors","BRAIN_OPERATOR_HTTP_HOST":"0.0.0.0","BRAIN_SOURCE_SECRETS_DIR":"/data/source-credentials"},"image":"brain:dev","mem_limit":"402653184","networks":{"default":null},"read_only":true,"secrets":[{"source":"postgres_password","target":"database_password"},{"source":"operator_token","target":"/run/secrets/operator_token"},{"source":"operator_mcp_token","target":"/run/secrets/operator_mcp_token"}],"security_opt":["no-new-privileges:true"],"tmpfs":["/tmp"],"user":"10001:0","build":{"context":"@ROOT@","dockerfile":"Dockerfile"},"depends_on":{"postgres":{"condition":"service_healthy"}},"init":true,"stop_grace_period":"15s","volumes":[{"type":"volume","source":"git-mirrors","target":"/data/git-mirrors","volume":{}},{"type":"volume","source":"source-credentials","target":"/data/source-credentials","volume":{}}],"ports":[{"mode":"ingress","host_ip":"127.0.0.1","target":8081,"published":"8081","protocol":"tcp"},{"mode":"ingress","host_ip":"127.0.0.1","target":8082,"published":"8082","protocol":"tcp"}],"healthcheck":{"test":["CMD","true"],"interval":"5s"}},
    "operator-identity": {"restart":"no","cap_drop":["ALL"],"cpus":1,"command":["true"],"entrypoint":null,"environment":{"BRAIN_DATABASE_HOST":"postgres","BRAIN_OPERATOR_IDENTITIES":"[\"operator\"]"},"image":"brain:dev","mem_limit":"268435456","networks":{"default":null},"read_only":true,"secrets":[{"source":"postgres_password","target":"database_password"}],"security_opt":["no-new-privileges:true"],"tmpfs":["/tmp"],"user":"10001:0","build":{"context":"@ROOT@","dockerfile":"Dockerfile"},"depends_on":{"postgres":{"condition":"service_healthy"}}},
    "source-credentials-init": {"restart":"no","cap_add":["CHOWN","FOWNER"],"cap_drop":["ALL"],"cpus":0.5,"command":["true"],"entrypoint":null,"image":"brain:dev","mem_limit":"33554432","networks":{"default":null},"read_only":true,"security_opt":["no-new-privileges:true"],"user":"0:0","build":{"context":"@ROOT@","dockerfile":"Dockerfile"},"volumes":[{"type":"volume","source":"source-credentials","target":"/data/source-credentials","volume":{}}]},
    "git-mirrors-init": {"restart":"no","cap_add":["CHOWN","FOWNER"],"cap_drop":["ALL"],"cpus":0.5,"command":["true"],"entrypoint":null,"image":"brain:dev","mem_limit":"33554432","networks":{"default":null},"read_only":true,"security_opt":["no-new-privileges:true"],"user":"0:0","build":{"context":"@ROOT@","dockerfile":"Dockerfile"},"volumes":[{"type":"volume","source":"git-mirrors","target":"/data/git-mirrors","volume":{}}]},
    "zoekt": {"cap_drop":["ALL"],"cpus":1,"command":["true"],"entrypoint":null,"image":"ghcr.io/sourcegraph/zoekt:0.0.0-20261211025200-273b279f1963","mem_limit":"536870912","networks":{"default":null},"read_only":true,"security_opt":["no-new-privileges:true"],"tmpfs":["/tmp"],"volumes":[{"type":"volume","source":"zoekt-index","target":"/data/index","read_only":true,"volume":{}}],"healthcheck":{"test":["CMD","true"],"interval":"5s"},"ports":[{"mode":"ingress","host_ip":"127.0.0.1","target":6070,"published":"6070","protocol":"tcp"}]},
    "zoekt-index": {"profiles":["tools"],"restart":"no","cap_drop":["ALL"],"cpus":1,"command":["true"],"entrypoint":null,"environment":{},"image":"ghcr.io/sourcegraph/zoekt:0.0.0-20261211025200-273b279f1963","mem_limit":"536870912","networks":{"default":null},"read_only":true,"security_opt":["no-new-privileges:true"],"tmpfs":["/tmp"],"volumes":[{"type":"volume","source":"zoekt-index","target":"/data/index","volume":{}}]},
    "zoekt-indexer": {"cap_drop":["ALL"],"cpus":1,"command":["true"],"entrypoint":null,"group_add":["0"],"image":"ghcr.io/sourcegraph/zoekt:0.0.0-20261211025200-273b279f1963","mem_limit":"1073741824","networks":{"default":null},"read_only":true,"security_opt":["no-new-privileges:true"],"tmpfs":["/tmp"],"volumes":[{"type":"bind","source":"@ROOT@/scripts/zoekt-indexer","target":"/etc/zoekt-indexer","read_only":true,"bind":{}},{"type":"volume","source":"zoekt-spool","target":"/data/spool","volume":{}},{"type":"volume","source":"zoekt-index","target":"/data/index","volume":{}}],"depends_on":{"spool-init":{"condition":"service_completed_successfully"}},"healthcheck":{"test":["CMD","true"],"interval":"5s"}}
  },
  "secrets": {"postgres_password":{"name":"brain_postgres_password","file":"@ROOT@/secrets/postgres_password"},"s3_access_key":{"name":"brain_s3_access_key","file":"@ROOT@/secrets/s3_access_key"},"s3_config":{"name":"brain_s3_config","file":"@ROOT@/secrets/s3_config.json"},"s3_secret_key":{"name":"brain_s3_secret_key","file":"@ROOT@/secrets/s3_secret_key"},"smb_password":{"name":"brain_smb_password","file":"@ROOT@/secrets/smb_password"},"opensearch_ca":{"name":"brain_opensearch_ca","file":"@ROOT@/secrets/opensearch_ca.pem"},"opensearch_password":{"name":"brain_opensearch_password","file":"@ROOT@/secrets/opensearch_password"},"opensearch_server":{"name":"brain_opensearch_server","file":"@ROOT@/secrets/opensearch_server.pem"},"opensearch_server_key":{"name":"brain_opensearch_server_key","file":"@ROOT@/secrets/opensearch_server_key.pem"},"operator_token":{"name":"brain_operator_token","file":"@ROOT@/secrets/operator_token"},"operator_mcp_token":{"name":"brain_operator_mcp_token","file":"@ROOT@/secrets/operator_mcp_token"},"caller_tokens":{"name":"brain_caller_tokens","file":"@ROOT@/secrets/caller_tokens"}},
  "volumes": {"git-mirrors":{"name":"brain_git-mirrors"},"opensearch-data":{"name":"brain_opensearch-data"},"postgres-data":{"name":"brain_postgres-data"},"s3-data":{"name":"brain_s3-data"},"source-credentials":{"name":"brain_source-credentials"},"samba-share":{"name":"brain_samba-share"},"zoekt-index":{"name":"brain_zoekt-index"},"zoekt-spool":{"name":"brain_zoekt-spool"}}
}
'
# `mcp` is `brain` with another command and port, in a profile of its own (M12-37), and
# `operator-mcp-identity` is `operator-identity` with another command, in one too (M13-23). `request-runner`
# is `worker` without the entered credentials, with variables and a stop of its own (M13-22), in the
# default network alone.
good="$(printf '%s' "$good_template" | jq -c --arg root "$root" '
  walk(if type == "string" then sub("^@ROOT@"; $root) else . end)
  | .services.mcp = (.services.brain + {"profiles": ["mcp"], "command": ["python", "-m", "brain.mcp"]})
  | .services.mcp.ports[0].published = "8001"
  | .services["operator-mcp-identity"] = (.services["operator-identity"] + {"profiles": ["operator-mcp"]})
  | .services["request-runner"] = (.services.worker + {"stop_grace_period": "30s", "networks": {"default": null},
      "environment": {"BRAIN_DATABASE_HOST": "postgres", "BRAIN_CONTENT_STORE_ENDPOINT": "http://s3:8333",
        "BRAIN_GIT_MIRROR_DIR": "/data/git-mirrors", "BRAIN_ZOEKT_URL": "http://zoekt:6070",
        "BRAIN_ZOEKT_SPOOL_DIR": "/data/spool", "BRAIN_SEARCH_URL": "https://opensearch:9200",
        "BRAIN_SEARCH_USERNAME": "admin", "BRAIN_SEARCH_CA_FILE": "/run/secrets/search_ca.pem"}})
  | .services["request-runner"].volumes |= map(select(.source != "source-credentials"))')"

expect() { # expect pass|fail <description> <json> [text the message must contain]
  local want="$1" what="$2" json="$3" got=pass msg
  msg="$(printf '%s\n' "$json" | "$check" 2>&1)" || got=fail
  if [ "$got" != "$want" ]; then
    echo "FAIL: $what: should $want, got $got${msg:+: $msg}" >&2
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

# mutate <jq-filter>: the passing stack with one change ($root is the repository root).
mutate() { printf '%s' "$good" | jq -c --arg root "$root" "$1"; }

expect pass "the passing stack" "$good"

# Healthcheck.
expect fail "long-running service without a healthcheck" "$(mutate 'del(.services.tika.healthcheck)')" "tika: no healthcheck"
expect fail "disabled healthcheck" "$(mutate '.services.tika.healthcheck = {"disable": true}')" "tika: no healthcheck"
expect fail "healthcheck test NONE" "$(mutate '.services.tika.healthcheck.test = ["NONE"]')" "tika: no healthcheck"
expect fail "the worker without a healthcheck" "$(mutate 'del(.services.worker.healthcheck)')" "worker: no healthcheck"
expect fail "the indexer without a healthcheck" "$(mutate 'del(.services["zoekt-indexer"].healthcheck)')" "zoekt-indexer: no healthcheck"
expect pass "one-shots without a healthcheck are fine" "$(mutate 'del(.services["s3-init"].healthcheck, .services.migrate.healthcheck, .services["spool-init"].healthcheck)')"

# Image pins.
expect fail "latest tag" "$(mutate '.services.zoekt.image = "example/zoekt:latest"')" "zoekt: image is not pinned"
expect fail "no tag" "$(mutate '.services.zoekt.image = "example/zoekt"')" "zoekt: image is not pinned"
expect fail "registry port is not a tag" "$(mutate '.services.zoekt.image = "registry.example.test:5000/team/zoekt"')" "zoekt: image is not pinned"
expect fail "floating minor tag" "$(mutate '.services.zoekt.image = "example/zoekt:0.0"')" "zoekt: image is not pinned"
expect fail "floating major tag" "$(mutate 'del(.services.tika.build) | .services.tika.image = "apache/tika:4"')" "tika: image is not pinned"
expect fail "two-part tag of an image not on the short list" "$(mutate 'del(.services.tika.build) | .services.tika.image = "apache/tika:4.3"')" "tika: image is not pinned"
expect fail "branch tag" "$(mutate '.services.zoekt.image = "example/zoekt:main"')" "zoekt: image is not pinned"
expect fail "malformed digest" "$(mutate '.services.zoekt.image = "example/zoekt@sha256:abc"')" "zoekt: image is not pinned"
expect fail "floating tag on the tool" "$(mutate '.services["zoekt-index"].image = "example/tool:latest"')" "zoekt-index: image is not pinned"
expect fail "floating tag on the indexer" "$(mutate '.services["zoekt-indexer"].image = "example/zoekt:latest"')" "zoekt-indexer: image is not pinned"
expect fail "floating tag on spool-init" "$(mutate '.services["spool-init"].image = "example/zoekt:latest"')" "spool-init: image is not pinned"
expect fail "single-part tag on a short-version image" "$(mutate '.services.samba.image = "quay.io/samba.org/samba-server:v0"')" "samba: image is not pinned"
expect pass "three-part tag with a v prefix" "$(mutate '.services.zoekt.image = "example/zoekt:v1.2.3"')"
expect pass "a three-part tag behind a registry port" "$(mutate '.services.zoekt.image = "registry.example.test:5000/team/zoekt:0.0.0-20261211025200-273b279f1963"')"
expect pass "pinned by digest" "$(mutate '.services.zoekt.image = "example/img@sha256:0000000000000000000000000000000000000000000000000000000000000000"')"

# Build: only the repository root and its Dockerfile.
expect fail "build from another context" "$(mutate '.services.brain.build.context = "/tmp/elsewhere"')" "brain: build is not exactly"
expect fail "build with another Dockerfile" "$(mutate '.services.worker.build.dockerfile = "Other.Dockerfile"')" "worker: build is not exactly"
expect fail "build with an extra field" "$(mutate '.services.migrate.build.args = {"X": "1"}')" "migrate: build is not exactly"
# shellcheck disable=SC2016 # $root is a jq variable, not a shell one
expect fail "build on a service that may not build" "$(mutate '.services.zoekt.build = {"context": $root, "dockerfile": "Dockerfile"}')" "zoekt: key build is not in its key set"

# Tika is built from its own stage (M07-6), and only it has a target.
expect fail "tika built from another target" "$(mutate '.services.tika.build.target = "runtime"')" "tika: build is not exactly"
expect fail "tika built without a target" "$(mutate 'del(.services.tika.build.target)')" "tika: build is not exactly"
expect fail "tika built from another context" "$(mutate '.services.tika.build.context = "/tmp/elsewhere"')" "tika: build is not exactly"
expect fail "the upstream image by its tag alone" "$(mutate 'del(.services.tika.build) | .services.tika.image = "apache/tika:4.3.0"')" "tika: is not built from the stage tika"
expect fail "a target on another service" "$(mutate '.services.brain.build.target = "tika"')" "brain: build is not exactly"

# Published ports.
expect fail "port without a host IP (all interfaces)" "$(mutate 'del(.services.samba.ports[0].host_ip)')" "samba: port 445 is not published on 127.0.0.1"
expect fail "port on 0.0.0.0" "$(mutate '.services.samba.ports[0].host_ip = "0.0.0.0"')" "samba: port 445"
expect fail "port on a LAN address" "$(mutate '.services.samba.ports[0].host_ip = "192.0.2.10"')" "samba: port 445"
expect fail "port on ::" "$(mutate '.services.samba.ports[0].host_ip = "::"')" "samba: port 445"
expect fail "a port on the worker" "$(mutate '.services.worker.ports = [{"mode": "ingress", "host_ip": "127.0.0.1", "target": 9000, "published": "9000", "protocol": "tcp"}]')" "worker: key ports is not in its key set"

# The secured OpenSearch stand-in (M08-11) publishes nothing here; its loopback port, certificates and
# password file are the test-services override's, which this check does not read.
secure_port='{"mode": "ingress", "target": 9200, "published": "9200", "protocol": "tcp"}'
for address in 0.0.0.0 192.0.2.10 ::; do
  expect fail "opensearch-secure published on $address" "$(mutate ".services[\"opensearch-secure\"].ports = [$secure_port + {\"host_ip\": \"$address\"}]")" "opensearch-secure: port 9200 is not published on 127.0.0.1"
done
expect fail "opensearch-secure published on all interfaces" "$(mutate ".services[\"opensearch-secure\"].ports = [$secure_port]")" "opensearch-secure: port 9200 is not published on 127.0.0.1"
expect fail "opensearch-secure published on loopback" "$(mutate ".services[\"opensearch-secure\"].ports = [$secure_port + {\"host_ip\": \"127.0.0.1\"}]")" "opensearch-secure: key ports is not in its key set"
expect fail "the admin password in a variable" "$(mutate '.services["opensearch-secure"].environment.OPENSEARCH_INITIAL_ADMIN_PASSWORD = "x"')" "opensearch-secure: environment variable OPENSEARCH_INITIAL_ADMIN_PASSWORD"

# The stack's own OpenSearch (M08-17) publishes nothing; the plain node of the tests, loopback only.
for address in 127.0.0.1 0.0.0.0; do
  expect fail "opensearch published on $address" "$(mutate ".services.opensearch.ports = [$secure_port + {\"host_ip\": \"$address\"}]")" "opensearch: key ports is not in its key set"
done
expect fail "opensearch-plain published on all interfaces" "$(mutate 'del(.services["opensearch-plain"].ports[0].host_ip)')" "opensearch-plain: port 9200 is not published on 127.0.0.1"
for address in 0.0.0.0 192.0.2.10 ::; do
  expect fail "opensearch-plain published on $address" "$(mutate ".services[\"opensearch-plain\"].ports[0].host_ip = \"$address\"")" "opensearch-plain: port 9200 is not published on 127.0.0.1"
done
expect fail "opensearch-plain with the stack's volume" "$(mutate '.services["opensearch-plain"].volumes = .services.opensearch.volumes')" "opensearch-plain: mount at /usr/share/opensearch/data is not on its allowlist"
expect fail "the password in a variable of opensearch" "$(mutate '.services.opensearch.environment.OPENSEARCH_INITIAL_ADMIN_PASSWORD = "x"')" "opensearch: environment variable OPENSEARCH_INITIAL_ADMIN_PASSWORD"

# Limits.
expect fail "no memory limit" "$(mutate 'del(.services.zoekt.mem_limit)')" "zoekt: no memory limit"
expect fail "memory limit 0" "$(mutate '.services.zoekt.mem_limit = 0')" "zoekt: no memory limit"
expect fail "no CPU limit" "$(mutate 'del(.services.zoekt.cpus)')" "zoekt: no CPU limit"
expect fail "the indexer without a memory limit" "$(mutate 'del(.services["zoekt-indexer"].mem_limit)')" "zoekt-indexer: no memory limit"
expect fail "the worker without a CPU limit" "$(mutate 'del(.services.worker.cpus)')" "worker: no CPU limit"
expect fail "no limits under deploy either" "$(mutate 'del(.services.postgres.mem_limit) | .services.postgres.deploy.resources.limits = {}')" "postgres: no memory limit"
# deploy is in no key set, so limits there are refused like any other unlisted key.
expect fail "limits under deploy.resources.limits are an unlisted key" "$(mutate 'del(.services.zoekt.mem_limit) | del(.services.zoekt.cpus) | .services.zoekt.deploy.resources.limits = {"memory": "268435456", "cpus": "0.5"}')" "zoekt: key deploy is not in its key set"

# Privileges, names and namespaces.
expect fail "privileged" "$(mutate '.services.brain.privileged = true')" "brain: privileged is set"
expect fail "privileged one-shot" "$(mutate '.services["s3-init"].privileged = true')" "s3-init: privileged is set"
expect fail "container_name" "$(mutate '.services.samba.container_name = "fixed-name"')" "samba: container_name is set"
expect fail "volumes_from" "$(mutate '.services.brain.volumes_from = ["worker"]')" "brain: volumes_from is set"
expect fail "devices" "$(mutate '.services.brain.devices = [{"source": "/dev/sda", "target": "/dev/sda", "permissions": "rwm"}]')" "brain: devices is set"
for ns in pid ipc network_mode userns_mode uts cgroup; do
  for form in host service:worker container:x; do
    expect fail "$ns: $form" "$(printf '%s' "$good" | jq -c --arg k "$ns" --arg v "$form" '.services.brain[$k] = $v')" "brain: $ns shares a namespace"
  done
done

# Environment variables that look like secrets (tika is a service whose key set has `environment`).
for name in SMB_PASSWORD SMB_PASS DB_PASSWD DBPASS PASS_FILE ADMIN_PASSPHRASE DB_PASSWORD MY_SECRET GITHUB_TOKEN S3_ACCESS_KEY Api_Key SSH_PRIVATE_KEY; do
  expect fail "env $name" "$(printf '%s' "$good" | jq -c --arg n "$name" '.services.tika.environment = {($n): "x"}')" "tika: environment variable $name"
done
expect fail "a secret variable on the worker" "$(mutate '.services.worker.environment.BRAIN_DATABASE_PASSWORD = "x"')" "worker: environment variable BRAIN_DATABASE_PASSWORD"
expect pass "a name that only contains the letters PASS inside a word" "$(printf '%s' "$good" | jq -c '.services.tika.environment = {PASSIVE_MODE: "1", PASSENGER_COUNT: "1"}')"
expect fail "_FILE variable outside /run/secrets" "$(mutate '.services.postgres.environment.POSTGRES_PASSWORD_FILE = "/etc/passwd"')" "postgres: environment variable POSTGRES_PASSWORD_FILE"
expect fail "_FILE variable climbing out of /run/secrets" "$(mutate '.services.postgres.environment.POSTGRES_PASSWORD_FILE = "/run/secrets/../etc/shadow"')" "postgres: environment variable"
expect pass "_FILE variable under /run/secrets" "$(mutate '.services.postgres.environment.POSTGRES_PASSWORD_FILE = "/run/secrets/pw"')"

# Hardening.
expect fail "samba adds SYS_ADMIN" "$(mutate '.services.samba.cap_add += ["SYS_ADMIN"]')" "samba: adds capability SYS_ADMIN"
expect fail "samba adds CAP_NET_ADMIN" "$(mutate '.services.samba.cap_add += ["CAP_NET_ADMIN"]')" "samba: adds capability NET_ADMIN"
expect fail "tika adds any capability" "$(mutate '.services.tika.cap_add = ["CHOWN"]')" "tika: adds capability CHOWN"
expect fail "brain adds SYS_ADMIN" "$(mutate '.services.brain.cap_add = ["SYS_ADMIN"]')" "brain: adds capability SYS_ADMIN"
expect fail "spool-init adds CHOWN" "$(mutate '.services["spool-init"].cap_add = ["CHOWN"]')" "spool-init: adds capability CHOWN"
expect pass "samba with a smaller cap_add" "$(mutate '.services.samba.cap_add = ["CHOWN"]')"
for svc in tika office-extractor samba zoekt-index brain mcp s3-init migrate worker console operator-identity operator-mcp-identity source-credentials-init git-mirrors-init spool-init zoekt zoekt-indexer opensearch opensearch-secure; do
  expect fail "$svc without cap_drop" "$(printf '%s' "$good" | jq -c --arg s "$svc" 'del(.services[$s].cap_drop)')" "$svc: cap_drop does not include ALL"
  expect fail "$svc without no-new-privileges" "$(printf '%s' "$good" | jq -c --arg s "$svc" 'del(.services[$s].security_opt)')" "$svc: no-new-privileges is not set"
done
expect fail "tika with cap_drop of one capability" "$(mutate '.services.tika.cap_drop = ["NET_RAW"]')" "tika: cap_drop does not include ALL"
expect fail "security_opt seccomp=unconfined" "$(mutate '.services.brain.security_opt += ["seccomp=unconfined"]')" "brain: security_opt other than no-new-privileges:true"
expect fail "security_opt apparmor=unconfined" "$(mutate '.services.worker.security_opt += ["apparmor=unconfined"]')" "worker: security_opt other than"
expect fail "security_opt label=disable" "$(mutate '.services["zoekt-indexer"].security_opt += ["label=disable"]')" "zoekt-indexer: security_opt other than"
expect fail "security_opt on a service that has none" "$(mutate '.services.zoekt.security_opt = ["seccomp=unconfined"]')" "zoekt: security_opt other than"
expect fail "no-new-privileges false" "$(mutate '.services.samba.security_opt = ["no-new-privileges:false"]')" "samba: no-new-privileges is not set"
expect fail "no-new-privileges spelt with =" "$(mutate '.services.tika.security_opt = ["no-new-privileges=true"]')" "tika: security_opt other than"
for svc in brain mcp s3-init migrate worker console operator-identity operator-mcp-identity source-credentials-init git-mirrors-init spool-init office-extractor tika zoekt zoekt-index zoekt-indexer; do
  expect fail "$svc root file system writable" "$(printf '%s' "$good" | jq -c --arg s "$svc" 'del(.services[$s].read_only)')" "$svc: root file system is not read-only"
done
expect fail "tika switched to the -full image" "$(mutate '.services.tika.image = "apache/tika:4.3.0-full"')" "tika: image is a -full variant"
expect fail "a -full tag behind a registry port" "$(mutate '.services.tika.image = "registry.example.test:5000/apache/tika:4.3.0-full"')" "tika: image is a -full variant"

# group_add: only ["0"], only on zoekt-indexer.
expect fail "group_add [0] on brain" "$(mutate '.services.brain.group_add = ["0"]')" "brain: group_add is not allowed"
expect fail "group_add [0] on the worker" "$(mutate '.services.worker.group_add = ["0"]')" "worker: group_add is not allowed"
expect fail "group_add [0, 999] on zoekt-indexer" "$(mutate '.services["zoekt-indexer"].group_add = ["0", "999"]')" "zoekt-indexer: group_add is not allowed"
expect fail "group_add [999] on zoekt-indexer" "$(mutate '.services["zoekt-indexer"].group_add = ["999"]')" "zoekt-indexer: group_add is not allowed"
expect fail "group_add [] on zoekt-indexer" "$(mutate '.services["zoekt-indexer"].group_add = []')" "zoekt-indexer: group_add is not allowed"

# Service keys: an allowlist per service.
expect fail "use_api_socket on brain" "$(mutate '.services.brain.use_api_socket = true')" "brain: key use_api_socket is not in its key set"
expect fail "extra_hosts on brain (an unknown key)" "$(mutate '.services.brain.extra_hosts = ["example.invalid=192.0.2.1"]')" "brain: key extra_hosts is not in its key set"
expect fail "x-unknown inside a service" "$(mutate '.services.brain["x-unknown"] = 1')" "brain: key x-unknown is not in its key set"
for key in develop sysctls ulimits labels configs; do
  expect fail "$key on the worker" "$(printf '%s' "$good" | jq -c --arg k "$key" '.services.worker[$k] = {}')" "worker: key $key is not in its key set"
done
expect fail "environment on the indexer" "$(mutate '.services["zoekt-indexer"].environment = {"X": "1"}')" "zoekt-indexer: key environment is not in its key set"
expect fail "user on the indexer" "$(mutate '.services["zoekt-indexer"].user = "0:0"')" "zoekt-indexer: key user is not in its key set"

# Mounts: each service's exact row.
spool_mount='{"type": "volume", "source": "zoekt-spool", "target": "/data/spool", "volume": {}}'
expect fail "brain mounts zoekt-spool" "$(mutate ".services.brain.volumes = [$spool_mount]")" "brain: mount at /data/spool is not on its allowlist"
expect fail "brain mounts zoekt-spool read-only" "$(mutate ".services.brain.volumes = [$spool_mount + {\"read_only\": true}]")" "brain: mount at /data/spool"
expect fail "zoekt mounts zoekt-index read-write" "$(mutate 'del(.services.zoekt.volumes[0].read_only)')" "zoekt: mount at /data/index is not on its allowlist"
expect fail "zoekt without its index" "$(mutate 'del(.services.zoekt.volumes)')" "zoekt: mount at /data/index is missing"
expect fail "tika mounts zoekt-index" "$(mutate '.services.tika.volumes += [{"type": "volume", "source": "zoekt-index", "target": "/data/index", "read_only": true, "volume": {}}]')" "tika: mount at /data/index is not on its allowlist"
expect fail "the worker mounts zoekt-index" "$(mutate '.services.worker.volumes += [{"type": "volume", "source": "zoekt-index", "target": "/data/index", "volume": {}}]')" "worker: mount at /data/index"
expect fail "the indexer script directory read-write (indexer)" "$(mutate '.services["zoekt-indexer"].volumes[0].read_only = false')" "zoekt-indexer: mount at /etc/zoekt-indexer is not on its allowlist"
expect fail "the indexer script directory read-write (spool-init)" "$(mutate 'del(.services["spool-init"].volumes[1].read_only)')" "spool-init: mount at /etc/zoekt-indexer"
expect fail "the worker mounts the spool at another target" "$(mutate '.services.worker.volumes[0].target = "/data/other"')" "worker: mount at /data/other is not on its allowlist"
expect fail "the same mount twice" "$(mutate '.services.worker.volumes += [.services.worker.volumes[0]]')" "worker: mounts are not exactly its allowlist"
expect fail "an extra field in a mount" "$(mutate '.services.worker.volumes[0].volume = {"subpath": "x"}')" "worker: mount at /data/spool"
expect fail "a bind without its bind object" "$(mutate 'del(.services.tika.volumes[0].bind)')" "tika: mount at /etc/tika"
expect fail "a bind with options" "$(mutate '.services.tika.volumes[0].bind = {"propagation": "rshared"}')" "tika: mount at /etc/tika"
expect fail "a tmpfs mount in volumes" "$(mutate '.services.brain.volumes = [{"type": "tmpfs", "target": "/data"}]')" "brain: mount at /data is not on its allowlist"
expect fail "an extra tmpfs target" "$(mutate '.services.brain.tmpfs += ["/run"]')" "brain: tmpfs target is not on its allowlist"
expect fail "a tmpfs on a service with none" "$(mutate '.services["spool-init"].tmpfs = ["/tmp"]')" "spool-init: key tmpfs is not in its key set"
expect fail "tika tmpfs without its size" "$(mutate '.services.tika.tmpfs = ["/tmp"]')" "tika: tmpfs target is not on its allowlist"
expect fail "a service not in the table" "$(mutate '.services.extra = .services.zoekt')" "extra: service is not in the mount table"
expect fail "a bind of the Docker socket on brain" "$(mutate '.services.brain.volumes = [{"type": "bind", "source": "/var/run/docker.sock", "target": "/var/run/docker.sock", "bind": {}}]')" "brain: mount at /var/run/docker.sock"
expect fail "a bind of the Docker data directory on brain" "$(mutate '.services.brain.volumes = [{"type": "bind", "source": "/var/lib/docker", "target": "/var/lib/docker", "read_only": true, "bind": {}}]')" "brain: mount at /var/lib/docker"
expect fail "a bind from outside the repository at a listed target" "$(mutate '.services.tika.volumes[0].source = "/etc"')" "tika: mount at /etc/tika is not on its allowlist"
# shellcheck disable=SC2016 # $root is a jq variable, not a shell one
expect fail "a bind that climbs out of the repository" "$(mutate '.services.tika.volumes[0].source = ($root + "/scripts/dev/tika/../../../..")')" "tika: mount at /etc/tika"
# shellcheck disable=SC2016 # $root is a jq variable, not a shell one
expect fail "a bind of another repository directory" "$(mutate '.services.tika.volumes[0].source = ($root + "/secrets")')" "tika: mount at /etc/tika"

# Top-level volumes.
expect fail "an alias key for the spool mounted on brain" "$(mutate '.volumes.alias = {"name": "brain_zoekt-spool"} | .services.brain.volumes = [{"type": "volume", "source": "alias", "target": "/data/spool", "volume": {}}]')" "volume alias: not in the mount table"
expect fail "an alias key with the spool's name" "$(mutate '.volumes["zoekt-index"].name = "brain_zoekt-spool"')" "configuration: two volumes have one name"
expect fail "zoekt-spool declared external" "$(mutate '.volumes["zoekt-spool"].external = true')" "volume zoekt-spool: must be exactly"
expect fail "a local driver binding a host path" "$(mutate '.volumes["zoekt-index"] += {"driver": "local", "driver_opts": {"type": "none", "o": "bind", "device": "/"}}')" "volume zoekt-index: must be exactly"
expect fail "a volume of another project" "$(mutate '.volumes["zoekt-spool"].name = "other_zoekt-spool"')" "volume zoekt-spool: must be exactly"
expect fail "an undeclared top-level volume key" "$(mutate '.volumes.scratch = {"name": "brain_scratch"}')" "volume scratch: not in the mount table"

# The Git mirrors (M08-12): the worker, the console (M13-8) and the init only.
mirrors_mount='{"type": "volume", "source": "git-mirrors", "target": "/data/git-mirrors", "volume": {}}'
expect fail "zoekt-indexer mounts git-mirrors" "$(mutate ".services[\"zoekt-indexer\"].volumes += [$mirrors_mount]")" "zoekt-indexer: mount at /data/git-mirrors is not on its allowlist"
expect fail "brain mounts git-mirrors read-only" "$(mutate ".services.brain.volumes = [$mirrors_mount + {\"read_only\": true}]")" "brain: mount at /data/git-mirrors"
expect fail "the worker without the mirrors" "$(mutate 'del(.services.worker.volumes[1])')" "worker: mount at /data/git-mirrors is missing"
expect fail "git-mirrors-init mounts the spool too" "$(mutate '.services["git-mirrors-init"].volumes += [.services["spool-init"].volumes[0]]')" "git-mirrors-init: mount at /data/spool"
expect fail "git-mirrors-init adds DAC_OVERRIDE" "$(mutate '.services["git-mirrors-init"].cap_add += ["DAC_OVERRIDE"]')" "git-mirrors-init: adds capability DAC_OVERRIDE"
expect fail "git-mirrors-init with a port" "$(mutate '.services["git-mirrors-init"].ports = []')" "git-mirrors-init: key ports is not in its key set"

# The console and the entered source credentials (M13-8): `console` writes them, `worker` reads them.
credentials_mount='{"type": "volume", "source": "source-credentials", "target": "/data/source-credentials", "volume": {}}'
for svc in brain zoekt-indexer migrate operator-identity operator-mcp-identity; do
  expect fail "$svc mounts source-credentials" "$(mutate ".services[\"$svc\"].volumes += [$credentials_mount]")" "$svc: mount at /data/source-credentials is not on its allowlist"
  expect fail "$svc mounts source-credentials read-only" "$(mutate ".services[\"$svc\"].volumes += [$credentials_mount + {\"read_only\": true}]")" "$svc: mount at /data/source-credentials is not on its allowlist"
done
expect fail "source-credentials read-write in the worker" "$(mutate 'del(.services.worker.volumes[2].read_only)')" "worker: mount at /data/source-credentials is not on its allowlist"
expect fail "source-credentials read-only in the console" "$(mutate '.services.console.volumes[1].read_only = true')" "console: mount at /data/source-credentials is not on its allowlist"
expect fail "the console mounts the spool" "$(mutate '.services.console.volumes += [.services.worker.volumes[0]]')" "console: mount at /data/spool is not on its allowlist"
expect fail "source-credentials-init adds DAC_OVERRIDE" "$(mutate '.services["source-credentials-init"].cap_add += ["DAC_OVERRIDE"]')" "source-credentials-init: adds capability DAC_OVERRIDE"
expect fail "the console adds CHOWN" "$(mutate '.services.console.cap_add = ["CHOWN"]')" "console: adds capability CHOWN"
operator_token='{"source": "operator_token", "target": "/run/secrets/operator_token"}'
for svc in worker brain operator-identity migrate; do
  expect fail "operator_token in $svc" "$(mutate ".services[\"$svc\"].secrets += [$operator_token]")" "$svc: secret operator_token is not on its allowlist"
done
# The token of the operator MCP server (M13-23): `console` alone, from its own file and at its own name.
mcp_token='{"source": "operator_mcp_token", "target": "/run/secrets/operator_mcp_token"}'
while IFS= read -r svc; do
  [ "$svc" != console ] || continue
  expect fail "operator_mcp_token in $svc" "$(mutate ".services[\"$svc\"].secrets += [$mcp_token]")" "$svc: secret operator_mcp_token is not on its allowlist"
done < <(jq -r '.services | keys[]' <<<"$good")
expect fail "the console without the MCP token" "$(mutate 'del(.services.console.secrets[2])')" "console: secret operator_mcp_token is missing"
expect fail "the MCP token under the name of the console's" "$(mutate '.services.console.secrets[2].target = "/run/secrets/operator_token"')" "console: secret operator_mcp_token is not on its allowlist"
expect fail "the MCP token with a mode" "$(mutate '.services.console.secrets[2].mode = "0444"')" "console: secret operator_mcp_token is not on its allowlist"
expect fail "the console's token file as the MCP token" "$(mutate '.secrets.operator_mcp_token.file = .secrets.operator_token.file')" "secret operator_mcp_token: must be exactly"
expect fail "the MCP token in a variable of the console" "$(mutate '.services.console.environment.BRAIN_OPERATOR_MCP_TOKEN = "x"')" "console: environment variable BRAIN_OPERATOR_MCP_TOKEN looks like a secret"
# The digests of the callers' tokens (M10-19): `brain` and `mcp` alone, from their own file.
callers='{"source": "caller_tokens", "target": "caller_tokens"}'
while IFS= read -r svc; do
  [ "$svc" != brain ] && [ "$svc" != mcp ] || continue
  expect fail "caller_tokens in $svc" "$(mutate ".services[\"$svc\"].secrets += [$callers]")" "$svc: secret caller_tokens is not on its allowlist"
done < <(jq -r '.services | keys[]' <<<"$good")
for svc in brain mcp; do
  expect fail "$svc without caller_tokens" "$(mutate "del(.services.$svc.secrets[] | select(.source == \"caller_tokens\"))")" "$svc: secret caller_tokens is missing"
done
expect fail "the operator's file as the callers'" "$(mutate '.secrets.caller_tokens.file = .secrets.operator_token.file')" "secret caller_tokens: must be exactly"
# Its identity is made by a one-shot that only a person starts.
identity='.services["operator-mcp-identity"]'
expect fail "the one-shot without its profile" "$(mutate "del($identity.profiles)")" "operator-mcp-identity: profiles are not exactly operator-mcp"
expect fail "the one-shot in another profile too" "$(mutate "$identity.profiles += [\"mcp\"]")" "operator-mcp-identity: profiles are not exactly operator-mcp"
for svc in console operator-identity worker; do
  expect fail "$svc waits for the one-shot" "$(mutate ".services[\"$svc\"].depends_on[\"operator-mcp-identity\"] = {\"condition\": \"service_completed_successfully\"}")" "$svc: waits for operator-mcp-identity"
done
expect fail "the one-shot with a volume" "$(mutate "$identity.volumes = [$credentials_mount]")" "operator-mcp-identity: mount at /data/source-credentials is not on its allowlist"
expect fail "the one-shot with a port" "$(mutate "$identity.ports = [{\"mode\": \"ingress\", \"host_ip\": \"127.0.0.1\", \"target\": 8081, \"published\": \"8083\", \"protocol\": \"tcp\"}]")" "operator-mcp-identity: key ports is not in its key set"
expect fail "the one-shot without the database's password" "$(mutate "del($identity.secrets)")" "operator-mcp-identity: secret postgres_password is missing"
expect fail "the one-shot adds CHOWN" "$(mutate "$identity.cap_add = [\"CHOWN\"]")" "operator-mcp-identity: adds capability CHOWN"
for name in s3_access_key s3_secret_key opensearch_password opensearch_ca; do
  expect fail "$name in the console" "$(mutate ".services.console.secrets += [{\"source\": \"$name\", \"target\": \"$name\"}]")" "console: secret $name is not on its allowlist"
done
expect fail "the console without its token" "$(mutate 'del(.services.console.secrets[1])')" "console: secret operator_token is missing"
expect fail "the console on 0.0.0.0" "$(mutate '.services.console.ports[0].host_ip = "0.0.0.0"')" "console: port 8081 is not published on 127.0.0.1"
expect fail "the operator MCP server on 0.0.0.0" "$(mutate '.services.console.ports[1].host_ip = "0.0.0.0"')" "console: port 8082 is not published on 127.0.0.1"
expect fail "the operator MCP server on all interfaces" "$(mutate 'del(.services.console.ports[1].host_ip)')" "console: port 8082 is not published on 127.0.0.1"
expect fail "the console on all interfaces" "$(mutate 'del(.services.console.ports[0].host_ip)')" "console: port 8081 is not published on 127.0.0.1"
expect fail "the console without a healthcheck" "$(mutate 'del(.services.console.healthcheck)')" "console: no healthcheck"
expect fail "the console without a memory limit" "$(mutate 'del(.services.console.mem_limit)')" "console: no memory limit"

# How it ends: only the console has `init` and a stop time, and exactly these.
expect fail "the console without init" "$(mutate 'del(.services.console.init)')" "console: init is not what it must be"
expect fail "the console with init false" "$(mutate '.services.console.init = false')" "console: init is not what it must be"
expect fail "the console with another stop time" "$(mutate '.services.console.stop_grace_period = "10s"')" "console: stop_grace_period is not what it must be"
expect fail "the console without a stop time" "$(mutate 'del(.services.console.stop_grace_period)')" "console: stop_grace_period is not what it must be"
for value in true false; do
  expect fail "init $value on the worker" "$(mutate ".services.worker.init = $value")" "worker: init is not what it must be"
done
expect fail "a stop time on the worker" "$(mutate '.services.worker.stop_grace_period = "15s"')" "worker: stop_grace_period is not what it must be"

# What a connection test needs is equal in the worker and the console.
for name in BRAIN_FETCH_ALLOW BRAIN_FETCH_CA_FILE BRAIN_LOCAL_ROOTS BRAIN_EMBEDDINGS_CREDENTIAL_REF BRAIN_GIT_TIMEOUT_SECONDS BRAIN_MAX_ITEM_BYTES brain_fetch_allow LM_COMPAT_LEVEL NTLM_ALLOW_WEAK_KEYS PYSPNEGO_LOG_CFG; do
  for only in worker console; do
    expect fail "$name in the $only only" "$(mutate ".services[\"$only\"].environment[\"$name\"] = \"1\"")" "worker and console: $name is not set equally in both"
  done
  expect fail "$name with two values" "$(mutate ".services.worker.environment[\"$name\"] = \"1\" | .services.console.environment[\"$name\"] = \"2\"")" "worker and console: $name is not set equally in both"
  expect pass "$name with one value" "$(mutate ".services.worker.environment[\"$name\"] = \"1\" | .services.console.environment[\"$name\"] = \"1\"")"
done
expect fail "a shared setting without a value in one of them" "$(mutate '.services.worker.environment.BRAIN_FETCH_ALLOW = null')" "worker and console: BRAIN_FETCH_ALLOW is not set equally in both"
expect fail "the worker without the credential directory" "$(mutate 'del(.services.worker.environment.BRAIN_SOURCE_SECRETS_DIR)')" "worker and console: BRAIN_SOURCE_SECRETS_DIR is not set equally in both"
expect pass "a setting of the console alone" "$(mutate '.services.console.environment.BRAIN_OPERATOR_TIMEOUT_SECONDS = "15"')"

# The one exception to the secret pattern is this name with this value, in these two services (M13-13).
expect fail "BRAIN_SOURCE_SECRETS_DIR with its value in brain" "$(mutate '.services.brain.environment.BRAIN_SOURCE_SECRETS_DIR = "/data/source-credentials"')" "brain: environment variable BRAIN_SOURCE_SECRETS_DIR looks like a secret"
expect fail "BRAIN_SOURCE_SECRETS_DIR with another value" "$(mutate '(.services.worker, .services.console).environment.BRAIN_SOURCE_SECRETS_DIR = "x"')" "console: environment variable BRAIN_SOURCE_SECRETS_DIR looks like a secret"
expect fail "BRAIN_SOURCE_SECRETS_DIR with a longer path" "$(mutate '(.services.worker, .services.console).environment.BRAIN_SOURCE_SECRETS_DIR += "/x"')" "worker: environment variable BRAIN_SOURCE_SECRETS_DIR looks like a secret"
expect fail "BRAIN_OTHER_SECRETS_DIR with the path of the credentials" "$(mutate '.services.worker.environment.BRAIN_OTHER_SECRETS_DIR = "/data/source-credentials"')" "worker: environment variable BRAIN_OTHER_SECRETS_DIR looks like a secret"

# Profiles (M08-12): a service under any profile is checked, given a configuration that holds it
# (test-compose-config.sh renders one).
expect fail "a hardened service under profile x with a writable root" "$(mutate '.services["zoekt-index"].profiles = ["x"] | del(.services["zoekt-index"].read_only)')" "zoekt-index: root file system is not read-only"
expect fail "an unlisted service under profile x with a writable root" "$(mutate '.services.extra = {"profiles": ["x"], "restart": "no", "image": "example/img:1.0.0", "networks": {"default": null}}')" "extra: service is not in the mount table"

# Networks: the default one, and `extraction` with the two extraction services and the worker (M07-17).
top="configuration: top-level networks must be exactly the default network and the closed network extraction"
expect fail "no networks at all" "$(mutate 'del(.networks) | del(.services[].networks)')" "$top"
for svc in tika office-extractor; do
  expect fail "$svc in the default network too" "$(mutate ".services[\"$svc\"].networks.default = null")" "$svc: networks are not those of its row"
  expect fail "$svc in the default network alone" "$(mutate ".services[\"$svc\"].networks = {\"default\": null}")" "$svc: networks are not those of its row"
  expect fail "$svc with no networks key" "$(mutate "del(.services[\"$svc\"].networks)")" "$svc: networks are not those of its row"
done
for svc in brain postgres zoekt console; do
  expect fail "$svc as a third service in extraction" "$(mutate ".services[\"$svc\"].networks.extraction = null")" "$svc: networks are not those of its row"
done
expect fail "the worker outside extraction" "$(mutate 'del(.services.worker.networks.extraction)')" "worker: networks are not those of its row"
expect fail "the worker outside the default network" "$(mutate 'del(.services.worker.networks.default)')" "worker: networks are not those of its row"
expect fail "a service on the external host network" "$(mutate '.networks["host-net"] = {"name": "host", "external": true} | .services.tika.networks = {"host-net": null}')" "tika: networks are not those of its row"
expect fail "a service on the host network only by its key" "$(mutate '.services.brain.networks = {"host-net": null}')" "brain: networks are not those of its row"
expect fail "another network of the worker" "$(mutate '.services.worker.networks.other = null')" "worker: networks are not those of its row"
expect fail "options on the default network of a service" "$(mutate '.services.worker.networks.default = {"aliases": ["x"]}')" "worker: networks are not those of its row"
expect fail "extraction not internal" "$(mutate '.networks.extraction.internal = false')" "$top"
expect fail "extraction without internal" "$(mutate 'del(.networks.extraction.internal)')" "$top"
expect fail "extraction without the gateway option" "$(mutate 'del(.networks.extraction.driver_opts)')" "$top"
expect fail "another gateway mode" "$(mutate '.networks.extraction.driver_opts["com.docker.network.bridge.gateway_mode_ipv4"] = "nat"')" "$top"
expect fail "one more driver option" "$(mutate '.networks.extraction.driver_opts["com.docker.network.bridge.gateway_mode_ipv6"] = "nat"')" "$top"
expect fail "IPv6 on" "$(mutate '.networks.extraction.enable_ipv6 = true')" "$top"
expect fail "IPv6 left to the daemon" "$(mutate 'del(.networks.extraction.enable_ipv6)')" "$top"
expect fail "a top-level external network" "$(mutate '.networks["host-net"] = {"name": "host", "external": true}')" "$top"
expect fail "the default network as an external one" "$(mutate '.networks.default = {"name": "host", "external": true}')" "$top"
expect fail "a driver on the default network" "$(mutate '.networks.default.driver = "bridge"')" "$top"

# The service for Office files is given nothing, and comes back after it has ended itself (M07-17).
for policy in '"no"' '"on-failure"'; do
  expect fail "office-extractor restart $policy" "$(mutate ".services[\"office-extractor\"].restart = $policy")" "office-extractor: restart is not unless-stopped"
done
expect fail "office-extractor without a restart policy" "$(mutate 'del(.services["office-extractor"].restart)')" "office-extractor: restart is not unless-stopped"
expect fail "office-extractor with init" "$(mutate '.services["office-extractor"].init = true')" "office-extractor: key init is not in its key set"
expect fail "office-extractor with a variable" "$(mutate '.services["office-extractor"].environment = {"BRAIN_LOG_LEVEL": "DEBUG"}')" "office-extractor: key environment is not in its key set"
expect fail "office-extractor with a secret" "$(mutate '.services["office-extractor"].secrets = [{"source": "opensearch_ca", "target": "ca.pem"}]')" "office-extractor: secret opensearch_ca is not on its allowlist"
expect fail "office-extractor with a volume" "$(mutate '.services["office-extractor"].volumes = [{"type": "volume", "source": "zoekt-spool", "target": "/data/spool", "volume": {}}]')" "office-extractor: mount at /data/spool is not on its allowlist"
expect fail "office-extractor with a port" "$(mutate '.services["office-extractor"].ports = []')" "office-extractor: key ports is not in its key set"
expect fail "office-extractor with an unbounded /tmp" "$(mutate '.services["office-extractor"].tmpfs = ["/tmp"]')" "office-extractor: tmpfs target is not on its allowlist"
expect fail "tika with a port" "$(mutate '.services.tika.ports = []')" "tika: key ports is not in its key set"

# Top-level keys and secrets.
expect fail "a top-level configs entry" "$(mutate '.configs = {"c": {"name": "brain_c", "file": "/etc/passwd"}}')" "configuration: top-level key configs is not allowed"
expect fail "no project name" "$(mutate 'del(.name)')" "configuration: no project name"
expect fail "a secret file outside secrets/" "$(mutate '.secrets.postgres_password.file = "/etc/shadow"')" "secret postgres_password: file is not directly under"
# shellcheck disable=SC2016 # $root is a jq variable, not a shell one
expect fail "a secret file climbing out of secrets/" "$(mutate '.secrets.postgres_password.file = ($root + "/secrets/../compose.yaml")')" "secret postgres_password: file is not directly under"
# shellcheck disable=SC2016 # $root is a jq variable, not a shell one
expect fail "a secret file in a subdirectory of secrets/" "$(mutate '.secrets.postgres_password.file = ($root + "/secrets/sub/x")')" "secret postgres_password"
expect fail "a secret from the environment" "$(mutate '.secrets.postgres_password = {"name": "brain_postgres_password", "environment": "X"}')" "secret postgres_password"

# Secrets: each service's exact row, and each top-level secret its own file (M08-17).
server_key='{"source": "opensearch_server_key", "target": "server_key"}'
for svc in worker brain mcp; do
  expect fail "the server key in $svc" "$(mutate ".services[\"$svc\"].secrets += [$server_key]")" "$svc: secret opensearch_server_key is not on its allowlist"
done
for name in opensearch_ca opensearch_password; do
  expect fail "$name in migrate" "$(mutate ".services.migrate.secrets += [{\"source\": \"$name\", \"target\": \"$name\"}]")" "migrate: secret $name is not on its allowlist"
done
# The key set of a service without secrets has no such key, so both rules refuse it.
expect fail "the CA certificate in tika" "$(mutate '.services.tika.secrets = [{"source": "opensearch_ca", "target": "ca.pem"}]')" "tika: secret opensearch_ca is not on its allowlist"
expect fail "the server key in opensearch-secure" "$(mutate ".services[\"opensearch-secure\"].secrets = [$server_key]")" "opensearch-secure: secret opensearch_server_key is not on its allowlist"
expect fail "a secret with another target" "$(mutate '(.services.worker.secrets[] | select(.source == "opensearch_password")).target = "database_password_2"')" "worker: secret opensearch_password is not on its allowlist"
expect fail "the server key at the CA certificate's target" "$(mutate '(.services.worker.secrets[] | select(.source == "opensearch_ca")).source = "opensearch_server_key"')" "worker: secret opensearch_server_key is not on its allowlist"
expect fail "a secret with a mode" "$(mutate '.services.worker.secrets[0].mode = "0444"')" "worker: secret postgres_password is not on its allowlist"
expect fail "a secret missing from the worker" "$(mutate '.services.worker.secrets |= map(select(.source != "opensearch_ca"))')" "worker: secret opensearch_ca is missing"
expect fail "opensearch without any secret" "$(mutate 'del(.services.opensearch.secrets)')" "opensearch: secret opensearch_server_key is missing"
expect fail "a secret twice" "$(mutate '.services.worker.secrets += [.services.worker.secrets[0]]')" "worker: secrets are not exactly its allowlist"
# shellcheck disable=SC2016 # $root is a jq variable, not a shell one
expect fail "a CA key at top level" "$(mutate '.secrets.opensearch_ca_key = {"name": "brain_opensearch_ca_key", "file": ($root + "/secrets/opensearch_ca_key.pem")}')" "secret opensearch_ca_key: not in the table of secret files"
# shellcheck disable=SC2016 # $root is a jq variable, not a shell one
expect fail "the CA certificate's name on the server key's file" "$(mutate '.secrets.opensearch_ca.file = ($root + "/secrets/opensearch_server_key.pem")')" "secret opensearch_ca: must be exactly"
expect fail "an external secret" "$(mutate '.secrets.opensearch_ca.external = true')" "secret opensearch_ca: must be exactly"

# The MCP server has the secrets of `brain` and no volume (M12-37 decision 4).
for name in operator_token smb_password opensearch_server_key s3_config; do
  expect fail "$name in mcp" "$(mutate ".services.mcp.secrets += [{\"source\": \"$name\", \"target\": \"$name\"}]")" "mcp: secret $name is not on its allowlist"
done
expect fail "a secret missing from mcp" "$(mutate '.services.mcp.secrets |= map(select(.source != "opensearch_ca"))')" "mcp: secret opensearch_ca is missing"
for volume in source-credentials git-mirrors zoekt-spool; do
  expect fail "mcp mounts $volume" "$(mutate ".services.mcp.volumes = [{\"type\": \"volume\", \"source\": \"$volume\", \"target\": \"/data/$volume\", \"read_only\": true, \"volume\": {}}]")" "mcp: mount at /data/$volume is not on its allowlist"
done
expect fail "a source credential variable on mcp" "$(mutate '.services.mcp.environment.SOURCE_TOKEN = "x"')" "mcp: environment variable SOURCE_TOKEN"
expect fail "mcp published on all interfaces" "$(mutate 'del(.services.mcp.ports[0].host_ip)')" "mcp: port 8000 is not published on 127.0.0.1"

# Fail closed.
expect fail "no services" '{"name": "brain", "services": {}}'
expect fail "no services key" '{}'
expect fail "empty input" ''
expect fail "not JSON" 'not json'
expect fail "two documents" "$good $good"

# The request runner, which deletes stored content for good (M13-22): exactly its secrets, mounts and
# variables, one more and one less of each, no port and its own time to stop.
runner() { mutate ".services[\"request-runner\"] |= ($1)"; }
for name in postgres_password s3_access_key s3_secret_key opensearch_password opensearch_ca; do
  expect fail "the runner without $name" "$(runner "del(.secrets[] | select(.source == \"$name\"))")" "request-runner: secret $name is missing"
done
for name in operator_token operator_mcp_token smb_password; do
  expect fail "the runner with $name" "$(runner ".secrets += [{\"source\": \"$name\", \"target\": \"/run/secrets/$name\"}]")" "request-runner: secret $name is not on its allowlist"
done
for name in zoekt-spool git-mirrors; do
  expect fail "the runner without $name" "$(runner "del(.volumes[] | select(.source == \"$name\"))")" "request-runner: mount at"
done
expect fail "the runner with the entered credentials" "$(runner '.volumes += [{"type":"volume","source":"source-credentials","target":"/data/source-credentials","read_only":true,"volume":{}}]')" "request-runner: mount at /data/source-credentials is not on its allowlist"
for name in BRAIN_CONTENT_STORE_ENDPOINT BRAIN_DATABASE_HOST BRAIN_GIT_MIRROR_DIR BRAIN_SEARCH_CA_FILE BRAIN_SEARCH_URL BRAIN_SEARCH_USERNAME BRAIN_ZOEKT_SPOOL_DIR BRAIN_ZOEKT_URL; do
  expect fail "the runner without $name" "$(runner "del(.environment[\"$name\"])")" "request-runner: variable $name is missing"
done
expect fail "the runner without an environment" "$(runner 'del(.environment)')" "request-runner: variable BRAIN_DATABASE_HOST is missing"
for name in BRAIN_LOG_LEVEL BRAIN_TIKA_ENDPOINT brain_database_host; do
  expect fail "the runner with $name" "$(runner ".environment[\"$name\"] = \"1\"")" "request-runner: variable $name is not on its allowlist"
done
expect fail "the runner with a port" "$(runner '.ports = [{"mode":"ingress","host_ip":"127.0.0.1","target":8000,"published":"8002","protocol":"tcp"}]')" "request-runner: key ports is not in its key set"
expect fail "the runner without a stop time" "$(runner 'del(.stop_grace_period)')" "request-runner: stop_grace_period is not what it must be"
expect fail "the runner with the console's stop time" "$(runner '.stop_grace_period = "15s"')" "request-runner: stop_grace_period is not what it must be"
expect fail "the runner with init" "$(runner '.init = true')" "request-runner: init is not what it must be"
expect fail "the runner without a healthcheck" "$(runner 'del(.healthcheck)')" "request-runner: no healthcheck"
expect fail "the runner without a memory limit" "$(runner 'del(.mem_limit)')" "request-runner: no memory limit"
expect fail "the runner with a writable root" "$(runner '.read_only = false')" "request-runner: root file system is not read-only"
expect fail "the runner without cap_drop" "$(runner 'del(.cap_drop)')" "request-runner: cap_drop does not include ALL"
# The retention window that a person sees on the console is the one that the runner deletes by.
retention='BRAIN_PURGE_RETENTION_SECONDS'
expect pass "one retention window in both" "$(mutate ".services[\"request-runner\", \"console\"].environment.$retention = \"2592000\"")"
for only in request-runner console; do
  expect fail "a retention window in the $only only" "$(mutate ".services[\"$only\"].environment.$retention = \"2592000\"")" "request-runner and console: $retention is not set equally in both"
done
expect fail "two retention windows" "$(mutate ".services[\"request-runner\"].environment.$retention = \"2592000\" | .services.console.environment.$retention = \"86400\"")" "request-runner and console: $retention is not set equally in both"

# The mount table and the key sets name the same services (M08-12). The tables are in the check
# itself, so a copy of it with one extra row runs on the passing stack at the copy's own root.
tables_case() { # tables_case <description> <table variable> <row> <message>
  local dir copy json msg
  dir="$(mktemp -d)"
  mkdir -p "$dir/scripts/dev"
  copy="$dir/scripts/dev/check-compose-services.sh"
  awk -v start="$2='{" -v row="$3" '{ print } $0 == start { print row }' "$check" >"$copy"
  dir="$(cd "$dir" && pwd -P)"
  json="$(printf '%s' "$good_template" | jq -c --arg root "$dir" 'walk(if type == "string" then sub("^@ROOT@"; $root) else . end)')"
  if msg="$(printf '%s\n' "$json" | bash "$copy" 2>&1)"; then
    echo "FAIL: $1: should fail, passed" >&2
    failures=$((failures + 1))
  elif [ "$msg" != "$4" ]; then
    echo "FAIL: $1: expected only '$4', got: $msg" >&2
    failures=$((failures + 1))
  fi
  rm -rf "$dir"
}
tables_case "a service in the mount table with no key set and no secrets" mounts '"ghost": {"volumes": [], "tmpfs": []},' \
  "ghost: in the mount table with no key set
ghost: in the mount table with no row of secrets"
tables_case "a service with a key set and no mount row" keys '"ghost": [],' \
  "ghost: has a key set but is not in the mount table"
tables_case "a service with a row of secrets and no mount row" secrets '"ghost": [],' \
  "ghost: has a row of secrets but is not in the mount table"

# The messages name the rule and never print a value.
sentinel="hunter2-sentinel-$$"
msg="$(printf '%s' "$good" | jq -c --arg v "$sentinel" '.services.tika.environment = {SMB_PASSWORD: $v}' | "$check" 2>&1 || true)"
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

# A line break after a path in /run/secrets (M13-13).
msg="$(printf '%s' "$good" | jq -c --arg v "/run/secrets/smb_password"$'\n'"$sentinel" '.services.tika.environment = {SMB_PASSWORD_FILE: $v}' | "$check" 2>&1 || true)"
if [ "$msg" != "tika: environment variable SMB_PASSWORD_FILE looks like a secret" ]; then
  echo "FAIL: a line break in a *_FILE variable: not exactly the message with the name" >&2
  failures=$((failures + 1))
fi

if [ "$failures" -ne 0 ]; then
  echo "test-check-compose-services: $failures failure(s)" >&2
  exit 1
fi
echo "test-check-compose-services: ok"
