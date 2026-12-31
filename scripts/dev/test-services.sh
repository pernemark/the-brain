#!/usr/bin/env bash
# Start the Samba, Tika, Zoekt and secured OpenSearch stand-ins and the Zoekt archive indexer for tests, from the same compose.yaml as the dev stack,
# under a project name of its own, with ephemeral loopback ports (M04-9). CI and agents use it, so
# two runs on one machine never clash:
#   eval "$(scripts/dev/test-services.sh up [SUFFIX])"   # starts the services, exports BRAIN_TEST_*
#   scripts/dev/test-services.sh down SUFFIX             # removes the project, volumes and temp directory
# SUFFIX is lower-case letters, digits and "-" (at most 20); the project is `brain-<SUFFIX>`. Without
# a suffix, `up` picks a random one and prints it on a `# suffix:` line. Never the default project
# `brain`, never a fixed host port. Use it, with a suffix of your own, instead of `docker compose up`
# with the default project on a shared machine, and run `down` when you are done.
#
# Credentials, the Zoekt index directory, the indexer's spool and the Samba share's root live in one
# fresh `mktemp -d` directory (mode 0700; files 0600; the index directory 0755, the spool 0700, the
# share 0777, emptied by `down` from inside a container because its files carry the server's ids). `zoekt` and
# `zoekt-indexer` run as your own user and group, so the shards and requests your tests write are
# readable and removable by both, and `down` can delete them; `zoekt-indexer` needs no `spool-init`
# (and no image build) here, because the spool is your own 0700 directory (M08-10 decision 7).
# `opensearch-secure` (M08-11) gets a certificate for `localhost` and 127.0.0.1 from a CA made for this
# run (openssl; the CA's key is never mounted) and a random admin password. The image runs as its own
# user, not yours, so the files it reads are 0444; the 0700 directory above them keeps other users out.
# Nothing is written to the repository. The output of `up` names the password FILE, never the
# password. All progress goes to stderr; stdout is only `export` lines and `#` comment lines.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
label_dir="dev.brain.test-services-dir"

usage() {
  echo "usage: test-services.sh up [SUFFIX] | down SUFFIX" >&2
  exit 2
}

valid_suffix() { [[ "$1" =~ ^[a-z0-9][a-z0-9-]{0,19}$ ]]; }

# The options of the project's own compose command, set in `options`; profile `test` holds
# opensearch-secure.
compose_options() { # compose_options <project> <directory>
  options=(--project-directory "$root" -p "$1" --profile test -f "$root/compose.yaml" -f "$2/override.yaml")
}

compose() { # compose <project> <directory> <arguments>
  local options
  compose_options "$1" "$2"
  shift 2
  docker compose "${options[@]}" "$@"
}

# Remove a directory only if it is one this script made: a real directory, not a link, owned by the
# caller, named like mktemp's result, carrying the marker file.
remove_dir() {
  local dir="$1" base
  [ -n "$dir" ] && [ -e "$dir" ] || return 0
  base="${dir##*/}"
  if [ -d "$dir" ] && [ ! -L "$dir" ] && [ -O "$dir" ] && [[ "$base" == brain-test-services.* ]] &&
    [ -f "$dir/.brain-test-services" ]; then
    rm -rf -- "$dir"
  else
    echo "test-services: not removing $dir (not a directory made by this script)" >&2
  fi
}

# Empty the share's host directory with a throw-away container of the samba image, as root, when the
# stand-in could not do it itself (it had stopped): its files carry the server's ids, not the caller's.
clear_share() {
  local dir="$1" image
  [ -n "$dir" ] && [ -d "$dir/share" ] && [ ! -L "$dir/share" ] || return 0
  [ -n "$(ls -A "$dir/share" 2>/dev/null)" ] || [ ! -r "$dir/share" ] || return 0
  image="$(docker compose --project-directory "$root" -f "$root/compose.yaml" config --format json 2>/dev/null | jq -r '.services.samba.image' 2>/dev/null || true)"
  [ -n "$image" ] && [ "$image" != null ] || return 0
  docker run --rm --network none -v "$dir/share:/share" --entrypoint find "$image" /share -mindepth 1 -delete \
    >&2 || true
}

# Everything that belongs to a project, found by Compose's own labels: used when Compose cannot load
# the configuration (the temporary directory is gone, or a half-made project).
sweep() {
  local project="$1" ids
  ids="$(docker ps -aq --filter "label=com.docker.compose.project=$project")"
  # shellcheck disable=SC2086
  [ -z "$ids" ] || docker rm -f -v $ids >/dev/null
  ids="$(docker volume ls -q --filter "label=com.docker.compose.project=$project")"
  # shellcheck disable=SC2086
  [ -z "$ids" ] || docker volume rm -f $ids >/dev/null
  ids="$(docker network ls -q --filter "label=com.docker.compose.project=$project")"
  # shellcheck disable=SC2086
  [ -z "$ids" ] || docker network rm $ids >/dev/null
}

down() {
  local suffix="$1" project dir id
  valid_suffix "$suffix" || usage
  project="brain-$suffix"
  dir=""
  id="$(docker ps -aq --filter "label=com.docker.compose.project=$project" --filter "label=$label_dir" | head -n 1)"
  if [ -n "$id" ]; then
    dir="$(docker inspect -f "{{ index .Config.Labels \"$label_dir\" }}" "$id" 2>/dev/null || true)"
  fi
  if [ -n "$dir" ] && [ -f "$dir/override.yaml" ]; then
    # The share's host directory holds files of the server's own ids (M04-20 decision 14): they are
    # removed from inside the container, as root, before it stops.
    compose "$project" "$dir" exec -T samba find /share -mindepth 1 -delete >&2 || true
    compose "$project" "$dir" down -v --remove-orphans >&2 || true
  fi
  sweep "$project"
  clear_share "$dir"
  remove_dir "$dir"
  # A run that failed half way has no container with the label; the directory name carries the suffix.
  for dir in "${TMPDIR:-/tmp}"/brain-test-services."$suffix".??????; do
    [ ! -e "$dir" ] || remove_dir "$dir"
  done
  echo "test-services: $project removed" >&2
}

# 32 random alphanumeric characters on standard output, only ever redirected to a file.
random_value() {
  local value
  value="$(LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 32 || true)"
  [ "${#value}" -eq 32 ] || {
    echo "test-services: could not read random bytes" >&2
    return 1
  }
  printf '%s' "$value"
}

# The synthetic CA and the server certificate of opensearch-secure (M08-11): what the container reads
# goes to <tls directory>, the CA's key and the request stay in <private directory>.
make_certificates() { # make_certificates <tls directory> <private directory>
  local tls="$1" ca="$2"
  printf '%s\n' "subjectAltName=DNS:localhost,IP:127.0.0.1" "basicConstraints=CA:FALSE" \
    "extendedKeyUsage=serverAuth" >"$ca/server.ext"
  {
    openssl req -x509 -newkey rsa:2048 -nodes -sha256 -days 30 -subj "/CN=Synthetic test CA" \
      -keyout "$ca/ca-key.pem" -out "$tls/ca.pem" &&
      openssl req -newkey rsa:2048 -nodes -sha256 -subj "/CN=localhost" \
        -keyout "$tls/server-key.pem" -out "$ca/server.csr" &&
      openssl x509 -req -sha256 -days 30 -in "$ca/server.csr" -CA "$tls/ca.pem" -CAkey "$ca/ca-key.pem" \
        -set_serial "0x$(openssl rand -hex 8)" -extfile "$ca/server.ext" -out "$tls/server.pem"
  } >"$ca/openssl.log" 2>&1 || {
    cat "$ca/openssl.log" >&2
    echo "test-services: openssl could not make the certificates" >&2
    return 1
  }
  chmod 0444 "$tls/ca.pem" "$tls/server.pem" "$tls/server-key.pem"
  chmod 0755 "$tls"
}

up() {
  local suffix="${1:-}" project dir
  if [ -z "$suffix" ]; then
    suffix="$(LC_ALL=C tr -dc 'a-z0-9' </dev/urandom | head -c 8 || true)"
  fi
  valid_suffix "$suffix" || usage
  project="brain-$suffix"
  if [ -n "$(docker ps -aq --filter "label=com.docker.compose.project=$project")" ]; then
    echo "test-services: $project already exists; choose another suffix or run down $suffix" >&2
    exit 1
  fi

  umask 077
  dir="$(mktemp -d "${TMPDIR:-/tmp}/brain-test-services.$suffix.XXXXXX")"
  chmod 0700 "$dir"
  touch "$dir/.brain-test-services"
  ok=false
  # shellcheck disable=SC2064
  trap 'if [ "$ok" != true ]; then down '"$suffix"' >/dev/null 2>&1 || remove_dir '"$dir"'; fi' EXIT

  # Random passwords in files; the values are never printed. OpenSearch wants an upper-case and a
  # lower-case letter, a digit and a special character: the fixed ending has one of each.
  random_value >"$dir/smb_password"
  chmod 0600 "$dir/smb_password"
  random_value >"$dir/opensearch_secure_password"
  printf '%s' '-Aa1' >>"$dir/opensearch_secure_password"
  chmod 0444 "$dir/opensearch_secure_password"
  mkdir "$dir/opensearch-tls" "$dir/opensearch-ca"
  make_certificates "$dir/opensearch-tls" "$dir/opensearch-ca"
  mkdir "$dir/index" "$dir/spool" "$dir/share"
  chmod 0755 "$dir/index"
  chmod 0700 "$dir/spool"
  # The share's root on the host (M04-20 decision 14): the stand-in gives it to its login account,
  # mode 0777, so tests can also create links, FIFOs and files in it directly.
  chmod 0777 "$dir/share"

  # The same services as compose.yaml with the loopback ports chosen by Docker, the password file,
  # the Zoekt index directory and spool of this run, and a label that tells `down` where the directory
  # is. Zoekt and the indexer run as the caller (see the header).
  #
  # The indexer of these tests looks into its spool five times a second, not every 2 s (M12-101):
  # hundreds of tests wait for it. It is the shipped script, one pass with `--once` in a loop, so
  # that indexer.sh and compose.yaml stay what is shipped. As there, a pass that fails ends the
  # container, and the word to stop reaches the pass at work, which leaves its archive for the next
  # start.
  cat >"$dir/override.yaml" <<YAML
services:
  samba:
    ports: !override ["127.0.0.1::445"]
    volumes: !override
      - "$root/scripts/dev/samba:/etc/samba-dev:ro"
      - "$dir/share:/share"
    labels:
      $label_dir: "$dir"
  tika:
    # The stack's Tika is in a closed network and publishes nothing (M07-17). Tests ask it from the
    # host, so this one is in the default network of the test project, with a loopback port.
    networks: !override [default]
    ports: !override ["127.0.0.1::9998"]
  zoekt:
    user: "$(id -u):$(id -g)"
    ports: !override ["127.0.0.1::6070"]
    volumes: !override ["$dir/index:/data/index:ro"]
  zoekt-indexer:
    user: "$(id -u):$(id -g)"
    depends_on: !reset {}
    command: !override
      - /bin/sh
      - -c
      - |
        trap 'kill "\$\$!" 2>/dev/null; wait "\$\$!"; exit 143' TERM
        while :; do
          /bin/sh /etc/zoekt-indexer/indexer.sh --once /data/spool /data/index &
          wait "\$\$!" || exit
          sleep 0.2
        done
    volumes: !override
      - "$root/scripts/zoekt-indexer:/etc/zoekt-indexer:ro"
      - "$dir/spool:/data/spool"
      - "$dir/index:/data/index"
  opensearch-secure:
    ports: ["127.0.0.1::9200"]
    entrypoint:
      - /bin/bash
      - -c
      - |
        set -eu
        OPENSEARCH_INITIAL_ADMIN_PASSWORD="\$\$(cat /run/secrets/opensearch_secure_password)"
        export OPENSEARCH_INITIAL_ADMIN_PASSWORD
        exec ./opensearch-docker-entrypoint.sh opensearch
    secrets: [opensearch_secure_password]
    volumes: ["$dir/opensearch-tls:/usr/share/opensearch/config/tls:ro"]
secrets:
  smb_password:
    file: "$dir/smb_password"
  opensearch_secure_password:
    file: "$dir/opensearch_secure_password"
YAML
  chmod 0600 "$dir/override.yaml"

  echo "test-services: starting $project" >&2
  local services=(${ONLY:-samba tika zoekt zoekt-indexer opensearch-secure}) options
  # The images first, with three tries (M12-88); the start below has one.
  compose_options "$project" "$dir"
  # `tika` is built (M07-6): its base image first, with the same tries, then the build, which is not tried again.
  "$root/scripts/dev/pull-images.sh" --image "$(sed -n 's/^ARG TIKA_IMAGE=//p' "$root/Dockerfile")"
  compose "$project" "$dir" build tika >&2
  "$root/scripts/dev/pull-images.sh" "${options[@]}" "${services[@]}"
  compose "$project" "$dir" up -d --wait --wait-timeout 300 "${services[@]}" >&2

  port() { # port <service> <container port>: the host port Docker chose, on 127.0.0.1
    local mapped
    mapped="$(compose "$project" "$dir" port "$1" "$2" | head -n 1)"
    case "$mapped" in
      127.0.0.1:*) printf '%s' "${mapped##*:}" ;;
      *)
        echo "test-services: $1 is not published on 127.0.0.1" >&2
        exit 1
        ;;
    esac
  }
  emit() { printf 'export %s=%q\n' "$1" "$2"; }

  local smb_port tika_port zoekt_port secure_port
  has() { [[ " ${services[*]} " == *" $1 "* ]]; }
  smb_port="$(port samba 445)"
  if has tika; then tika_port="$(port tika 9998)"; fi
  zoekt_port="$(port zoekt 6070)"
  if has opensearch-secure; then secure_port="$(port opensearch-secure 9200)"; fi
  echo "# suffix: $suffix (stop with: scripts/dev/test-services.sh down $suffix)"
  emit BRAIN_TEST_SMB_HOST 127.0.0.1
  emit BRAIN_TEST_SMB_PORT "$smb_port"
  emit BRAIN_TEST_SMB_SHARE brain-test
  emit BRAIN_TEST_SMB_USER brain_test
  emit BRAIN_TEST_SMB_PASSWORD_FILE "$dir/smb_password"
  emit BRAIN_TEST_SMB_SHARE_DIR "$dir/share"
  has tika && emit BRAIN_TEST_TIKA_URL "http://127.0.0.1:$tika_port"
  emit BRAIN_TEST_ZOEKT_URL "http://127.0.0.1:$zoekt_port"
  emit BRAIN_TEST_ZOEKT_INDEX_DIR "$dir/index"
  emit BRAIN_TEST_ZOEKT_SPOOL_DIR "$dir/spool"
  if has opensearch-secure; then
  emit BRAIN_TEST_OPENSEARCH_SECURE_URL "https://127.0.0.1:$secure_port"
  emit BRAIN_TEST_OPENSEARCH_SECURE_CA_FILE "$dir/opensearch-tls/ca.pem"
  emit BRAIN_TEST_OPENSEARCH_SECURE_USERNAME admin
  emit BRAIN_TEST_OPENSEARCH_SECURE_PASSWORD_FILE "$dir/opensearch_secure_password"
  fi
  ok=true
}

case "${1:-}" in
  up)
    [ "$#" -le 2 ] || usage
    up "${2:-}"
    ;;
  down)
    [ "$#" -eq 2 ] || usage
    down "$2"
    ;;
  *) usage ;;
esac
