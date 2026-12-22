#!/usr/bin/env bash
# Start the Samba, Tika and Zoekt stand-ins and the Zoekt archive indexer for tests, from the same compose.yaml as the dev stack,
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

compose() { docker compose --project-directory "$root" -f "$root/compose.yaml" "$@"; }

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
  image="$(compose config --format json 2>/dev/null | jq -r '.services.samba.image' 2>/dev/null || true)"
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
    docker compose --project-directory "$root" -p "$project" -f "$root/compose.yaml" -f "$dir/override.yaml" \
      exec -T samba find /share -mindepth 1 -delete >&2 || true
    docker compose --project-directory "$root" -p "$project" -f "$root/compose.yaml" -f "$dir/override.yaml" \
      down -v --remove-orphans >&2 || true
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

  # A random alphanumeric password in a 0600 file; the value is never printed.
  local value
  value="$(LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 32 || true)"
  [ "${#value}" -eq 32 ] || {
    echo "test-services: could not read random bytes" >&2
    exit 1
  }
  printf '%s' "$value" >"$dir/smb_password"
  unset value
  chmod 0600 "$dir/smb_password"
  mkdir "$dir/index" "$dir/spool" "$dir/share"
  chmod 0755 "$dir/index"
  chmod 0700 "$dir/spool"
  # The share's root on the host (M04-20 decision 14): the stand-in gives it to its login account,
  # mode 0777, so tests can also create links, FIFOs and files in it directly.
  chmod 0777 "$dir/share"

  # The same services as compose.yaml with the loopback ports chosen by Docker, the password file,
  # the Zoekt index directory and spool of this run, and a label that tells `down` where the directory
  # is. Zoekt and the indexer run as the caller (see the header).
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
    ports: !override ["127.0.0.1::9998"]
  zoekt:
    user: "$(id -u):$(id -g)"
    ports: !override ["127.0.0.1::6070"]
    volumes: !override ["$dir/index:/data/index:ro"]
  zoekt-indexer:
    user: "$(id -u):$(id -g)"
    depends_on: !reset {}
    volumes: !override
      - "$root/scripts/zoekt-indexer:/etc/zoekt-indexer:ro"
      - "$dir/spool:/data/spool"
      - "$dir/index:/data/index"
secrets:
  smb_password:
    file: "$dir/smb_password"
YAML
  chmod 0600 "$dir/override.yaml"

  echo "test-services: starting $project" >&2
  docker compose --project-directory "$root" -p "$project" -f "$root/compose.yaml" -f "$dir/override.yaml" \
    up -d --wait --wait-timeout 300 samba tika zoekt zoekt-indexer >&2

  port() { # port <service> <container port>: the host port Docker chose, on 127.0.0.1
    local mapped
    mapped="$(docker compose --project-directory "$root" -p "$project" -f "$root/compose.yaml" -f "$dir/override.yaml" \
      port "$1" "$2" | head -n 1)"
    case "$mapped" in
      127.0.0.1:*) printf '%s' "${mapped##*:}" ;;
      *)
        echo "test-services: $1 is not published on 127.0.0.1" >&2
        exit 1
        ;;
    esac
  }
  emit() { printf 'export %s=%q\n' "$1" "$2"; }

  local smb_port tika_port zoekt_port
  smb_port="$(port samba 445)"
  tika_port="$(port tika 9998)"
  zoekt_port="$(port zoekt 6070)"
  echo "# suffix: $suffix (stop with: scripts/dev/test-services.sh down $suffix)"
  emit BRAIN_TEST_SMB_HOST 127.0.0.1
  emit BRAIN_TEST_SMB_PORT "$smb_port"
  emit BRAIN_TEST_SMB_SHARE brain-test
  emit BRAIN_TEST_SMB_USER brain_test
  emit BRAIN_TEST_SMB_PASSWORD_FILE "$dir/smb_password"
  emit BRAIN_TEST_SMB_SHARE_DIR "$dir/share"
  emit BRAIN_TEST_TIKA_URL "http://127.0.0.1:$tika_port"
  emit BRAIN_TEST_ZOEKT_URL "http://127.0.0.1:$zoekt_port"
  emit BRAIN_TEST_ZOEKT_INDEX_DIR "$dir/index"
  emit BRAIN_TEST_ZOEKT_SPOOL_DIR "$dir/spool"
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
