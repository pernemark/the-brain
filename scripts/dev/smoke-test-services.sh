#!/usr/bin/env bash
# Run scripts/dev/test-services.sh twice at once with different suffixes and check that the two
# runs do not clash (M04-9; compose-smoke runs it): both come up healthy on different ports, the
# Samba login works on each with its own password, each has its own Zoekt spool (mode 0700) whose
# indexer indexes and removes a request the host user writes (M08-10), and both `down` runs leave no
# container, volume or temporary directory. Uses only projects it names itself (brain-<suffix>);
# never the default one. The index requests are SYNTHETIC: a random name and one generated file.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
services="$here/test-services.sh"
work="$(mktemp -d)"
tag="smoke$(LC_ALL=C tr -dc 'a-z0-9' </dev/urandom | head -c 6 || true)"
suffixes=("$tag-a" "$tag-b")
failed=0

cleanup() {
  for s in "${suffixes[@]}"; do "$services" down "$s" >/dev/null 2>&1 || true; done
  rm -rf "$work"
}
trap cleanup EXIT

fail() {
  echo "FAIL: $*" >&2
  failed=1
}

# Both at once: that is the point.
for s in "${suffixes[@]}"; do
  "$services" up "$s" >"$work/$s.env" 2>"$work/$s.err" &
done
wait
for s in "${suffixes[@]}"; do
  [ -s "$work/$s.env" ] || {
    tail -n 20 "$work/$s.err" >&2
    echo "FAIL: test-services up $s failed" >&2
    exit 1
  }
done

# Each run's variables, read in a subshell so the two sets never mix.
value() { # value <suffix> <NAME>
  (
    eval "$(grep '^export ' "$work/$1.env")"
    printf '%s' "${!2}"
  )
}
for s in "${suffixes[@]}"; do
  (
    eval "$(grep '^export ' "$work/$s.env")"
    "$here/check-test-env.sh"
  ) || fail "$s: the services do not answer"
done

# The secured OpenSearch (M08-11): its password is in no container's configuration or log (reported
# found or not found, never the value; the pattern goes to grep in a file, not on its command line).
for s in "${suffixes[@]}"; do
  secret="$(value "$s" BRAIN_TEST_OPENSEARCH_SECURE_PASSWORD_FILE)"
  id="$(docker ps -q --filter "label=com.docker.compose.project=brain-$s" --filter "label=com.docker.compose.service=opensearch-secure")"
  [ -n "$id" ] || fail "$s: opensearch-secure is not running"
  docker inspect "$id" >"$work/$s.inspect"
  docker logs "$id" >"$work/$s.log" 2>&1
  if grep -qF -f "$secret" "$work/$s.inspect" "$work/$s.log"; then
    fail "$s: the OpenSearch password is in the container's configuration or log"
  fi
  docker inspect "$id" | "$here/check-containers.sh" --limits || fail "$s: opensearch-secure breaks a container rule"
done

# check-test-env.sh fails without the spool variable.
for s in "${suffixes[@]}"; do
  if (
    eval "$(grep '^export ' "$work/$s.env")"
    unset BRAIN_TEST_ZOEKT_SPOOL_DIR
    "$here/check-test-env.sh"
  ) >/dev/null 2>&1; then
    fail "$s: check-test-env.sh passes without BRAIN_TEST_ZOEKT_SPOOL_DIR"
  fi
done

for name in BRAIN_TEST_SMB_PORT BRAIN_TEST_TIKA_URL BRAIN_TEST_ZOEKT_URL BRAIN_TEST_ZOEKT_INDEX_DIR BRAIN_TEST_ZOEKT_SPOOL_DIR BRAIN_TEST_SMB_PASSWORD_FILE BRAIN_TEST_SMB_SHARE_DIR \
  BRAIN_TEST_OPENSEARCH_SECURE_URL BRAIN_TEST_OPENSEARCH_SECURE_CA_FILE BRAIN_TEST_OPENSEARCH_SECURE_PASSWORD_FILE; do
  [ "$(value "${suffixes[0]}" "$name")" != "$(value "${suffixes[1]}" "$name")" ] || fail "both runs have the same $name"
done
# Different passwords (compared by hash; the values are not printed).
[ "$(sha256sum <"$(value "${suffixes[0]}" BRAIN_TEST_SMB_PASSWORD_FILE)")" != "$(sha256sum <"$(value "${suffixes[1]}" BRAIN_TEST_SMB_PASSWORD_FILE)")" ] ||
  fail "both runs share a password"
[ "$(sha256sum <"$(value "${suffixes[0]}" BRAIN_TEST_OPENSEARCH_SECURE_PASSWORD_FILE)")" != "$(sha256sum <"$(value "${suffixes[1]}" BRAIN_TEST_OPENSEARCH_SECURE_PASSWORD_FILE)")" ] ||
  fail "both runs share an OpenSearch password"
# One run's password does not open the other's share (each Samba has its own).
image="$(docker compose --project-directory "$here/../.." -f "$here/../../compose.yaml" config --format json | jq -r '.services.samba.image')"
if docker run --rm --network host --user "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges \
  --read-only --tmpfs /tmp -e HOME=/tmp \
  -e "SMB_PORT=$(value "${suffixes[1]}" BRAIN_TEST_SMB_PORT)" \
  -v "$(value "${suffixes[0]}" BRAIN_TEST_SMB_PASSWORD_FILE):/run/secrets/smb_password:ro" \
  --entrypoint sh "$image" -c '
    umask 077
    printf "username=brain_test\npassword=%s\n" "$(cat /run/secrets/smb_password)" >/tmp/auth
    smbclient //127.0.0.1/brain-test -p "$SMB_PORT" -s /dev/null -A /tmp/auth -m SMB3 -c ls >/dev/null 2>&1
  '; then
  fail "the password of one run opened the other run's share"
fi
# A file written over SMB lands in that run's share directory on the host, under the server's ids
# (M04-20 decision 14); `down` below must still leave no directory behind.
for s in "${suffixes[@]}"; do
  share_dir="$(value "$s" BRAIN_TEST_SMB_SHARE_DIR)"
  docker run --rm --network host --user "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges \
    --read-only --tmpfs /tmp -e HOME=/tmp \
    -e "SMB_PORT=$(value "$s" BRAIN_TEST_SMB_PORT)" \
    -v "$(value "$s" BRAIN_TEST_SMB_PASSWORD_FILE):/run/secrets/smb_password:ro" \
    --entrypoint sh "$image" -c '
      umask 077
      printf "username=brain_test\npassword=%s\n" "$(cat /run/secrets/smb_password)" >/tmp/auth
      printf "synthetic\n" >/tmp/up.txt
      smbclient //127.0.0.1/brain-test -p "$SMB_PORT" -s /dev/null -A /tmp/auth -m SMB3 \
        -c "mkdir synthetic-dir; put /tmp/up.txt synthetic-dir/up.txt" >/dev/null 2>&1
    ' || fail "$s: a file could not be written over SMB"
  [ -f "$share_dir/synthetic-dir/up.txt" ] || fail "$s: a file written over SMB is not in BRAIN_TEST_SMB_SHARE_DIR"
done

# Each run's indexer: a request the host user writes into the spool (the M08-5 rule: a dot temporary
# file, mode 0640, synced, renamed) is indexed and found through that run's Zoekt, and a removal
# request removes it. The other run's Zoekt never sees it.
# request <spool> <file name> [literal]: write one request; with a literal, a PAX archive of one file.
request() {
  local spool="$1" req="$2" literal="${3:-}" tmp
  tmp="$spool/.$req.tmp"
  if [ -n "$literal" ]; then
    mkdir "$work/src.$req"
    printf 'synthetic fixture for the test-services smoke: %s\n' "$literal" >"$work/src.$req/notes.txt"
    tar --format=pax -cf "$tmp" -C "$work/src.$req" notes.txt
  else
    : >"$tmp"
  fi
  chmod 0640 "$tmp"
  sync "$tmp"
  mv -- "$tmp" "$spool/$req"
}
waitgone() { # waitgone <path>: up to 60 s
  for _ in $(seq 1 60); do
    [ -e "$1" ] || return 0
    sleep 1
  done
  return 1
}
hits() { # hits <zoekt url> <literal>: "<repository> <version>" per file found
  curl -fsS -m 10 -X POST -H 'Content-Type: application/json' -d "{\"Q\":\"\\\"$2\\\"\",\"Opts\":{}}" "$1/api/search" |
    jq -r '.Result.Files // [] | .[] | "\(.Repository) \(.Version)"'
}
indexer_round_trip() { # indexer_round_trip <suffix> <other suffix>
  local s="$1" o="$2" spool url other_url name literal snapshot found
  spool="$(value "$s" BRAIN_TEST_ZOEKT_SPOOL_DIR)"
  url="$(value "$s" BRAIN_TEST_ZOEKT_URL)"
  other_url="$(value "$o" BRAIN_TEST_ZOEKT_URL)"
  [ "$(stat -c %a "$spool")" = 700 ] || {
    fail "$s: the spool is not mode 0700"
    return
  }
  name="brain-$(cat /proc/sys/kernel/random/uuid)-r1"
  literal="synthetic-test-services-$(LC_ALL=C tr -dc 'a-z0-9' </dev/urandom | head -c 16 || true)"
  snapshot="$(printf '%s' "$name $literal" | sha256sum | cut -c1-64)"
  request "$spool" "$name.$snapshot.tar" "$literal"
  waitgone "$spool/$name.$snapshot.tar" || {
    fail "$s: the indexer did not take the request within 60 s"
    return
  }
  found=""
  for _ in $(seq 1 30); do
    found="$(hits "$url" "$literal")"
    [ -n "$found" ] && break
    sleep 1
  done
  [ "$found" = "$name $snapshot" ] || {
    fail "$s: the indexed request is not found at its snapshot"
    return
  }
  [ -z "$(hits "$other_url" "$literal")" ] || fail "$s: the other run's Zoekt finds this run's request"
  request "$spool" "$name.delete"
  waitgone "$spool/$name.delete" || {
    fail "$s: the indexer did not take the removal request within 60 s"
    return
  }
  for _ in $(seq 1 30); do
    found="$(hits "$url" "$literal")"
    [ -z "$found" ] && break
    sleep 1
  done
  [ -z "$found" ] || fail "$s: the removed repository is still found"
}
indexer_round_trip "${suffixes[0]}" "${suffixes[1]}"
indexer_round_trip "${suffixes[1]}" "${suffixes[0]}"

dirs=()
for s in "${suffixes[@]}"; do dirs+=("$(dirname "$(value "$s" BRAIN_TEST_ZOEKT_INDEX_DIR)")"); done

for s in "${suffixes[@]}"; do "$services" down "$s" >/dev/null 2>&1 || fail "down $s failed"; done

for s in "${suffixes[@]}"; do
  [ -z "$(docker ps -aq --filter "label=com.docker.compose.project=brain-$s")" ] || fail "containers of brain-$s are left"
  [ -z "$(docker volume ls -q --filter "label=com.docker.compose.project=brain-$s")" ] || fail "volumes of brain-$s are left"
  [ -z "$(docker network ls -q --filter "label=com.docker.compose.project=brain-$s")" ] || fail "a network of brain-$s is left"
done
for d in "${dirs[@]}"; do
  [ ! -e "$d" ] || fail "temporary directory $d is left"
done

[ "$failed" -eq 0 ] || exit 1
echo "smoke-test-services: two concurrent runs came up, answered, indexed through their own spools, did not clash and were removed"
