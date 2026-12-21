#!/usr/bin/env bash
# Run scripts/dev/test-services.sh twice at once with different suffixes and check that the two
# runs do not clash (M04-9; compose-smoke runs it): both come up healthy on different ports, the
# Samba login works on each with its own password, and both `down` runs leave no container, volume
# or temporary directory. Uses only projects it names itself (brain-<suffix>); never the default one.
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

for name in BRAIN_TEST_SMB_PORT BRAIN_TEST_TIKA_URL BRAIN_TEST_ZOEKT_URL BRAIN_TEST_ZOEKT_INDEX_DIR BRAIN_TEST_SMB_PASSWORD_FILE; do
  [ "$(value "${suffixes[0]}" "$name")" != "$(value "${suffixes[1]}" "$name")" ] || fail "both runs have the same $name"
done
# Different passwords (compared by hash; the values are not printed).
[ "$(sha256sum <"$(value "${suffixes[0]}" BRAIN_TEST_SMB_PASSWORD_FILE)")" != "$(sha256sum <"$(value "${suffixes[1]}" BRAIN_TEST_SMB_PASSWORD_FILE)")" ] ||
  fail "both runs share a password"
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
echo "smoke-test-services: two concurrent runs came up, answered, did not clash and were removed"
