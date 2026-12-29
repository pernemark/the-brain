#!/usr/bin/env bash
# Check that the BRAIN_TEST_* variables of the Samba, Tika, Zoekt and secured OpenSearch stand-ins are set and that each
# service answers (needs curl and Docker; M04-9). After `eval "$(scripts/dev/test-services.sh up)"`,
# or after the dev stack and `eval "$(scripts/dev/test-env.sh)"`:
#   scripts/dev/check-test-env.sh [--no-zoekt-index]
# - Tika: GET /version answers 200 (not with --no-zoekt-index: the dev stack's Tika publishes no port);
# - Zoekt: GET /healthz answers 200 (and BRAIN_TEST_ZOEKT_INDEX_DIR is a directory and
#   BRAIN_TEST_ZOEKT_SPOOL_DIR, the indexer's spool, a directory of yours with mode 0700, not a link,
#   unless --no-zoekt-index: the dev stack keeps both in named volumes and has no such variables);
# - Samba: BRAIN_TEST_SMB_SHARE_DIR, the share's root on the host, is a directory, not a link
#   (M04-20 decision 14; not with --no-zoekt-index, since the dev stack keeps the share in a volume);
# - OpenSearch with its security plugin on (skipped with --no-zoekt-index: the dev stack does not run
#   it): over TLS verified against the CA file, 401 without credentials and 200 with the user name and
#   the password FILE; curl reads the password from standard input, never from its command line;
# - Samba: a login with the account and the password FILE lists the share, from a throw-away client
#   container (the image the stack's `samba` service uses) on the host network, so the published
#   loopback port is what is tested. The password never reaches a command line or the output.
# Prints only the names of what failed.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
need_index=true
case "${1:-}" in
  --no-zoekt-index) need_index=false ;;
  "") ;;
  *)
    echo "usage: check-test-env.sh [--no-zoekt-index]" >&2
    exit 2
    ;;
esac

failed=0
fail() {
  echo "check-test-env: $*" >&2
  failed=1
}

names=(BRAIN_TEST_SMB_HOST BRAIN_TEST_SMB_PORT BRAIN_TEST_SMB_SHARE BRAIN_TEST_SMB_USER
  BRAIN_TEST_SMB_PASSWORD_FILE BRAIN_TEST_ZOEKT_URL)
if [ "$need_index" = true ]; then
  names+=(BRAIN_TEST_TIKA_URL BRAIN_TEST_ZOEKT_INDEX_DIR BRAIN_TEST_ZOEKT_SPOOL_DIR BRAIN_TEST_SMB_SHARE_DIR BRAIN_TEST_OPENSEARCH_SECURE_URL
    BRAIN_TEST_OPENSEARCH_SECURE_CA_FILE BRAIN_TEST_OPENSEARCH_SECURE_USERNAME BRAIN_TEST_OPENSEARCH_SECURE_PASSWORD_FILE)
fi
for name in "${names[@]}"; do
  [ -n "${!name:-}" ] || fail "$name is not set"
done
[ "$failed" -eq 0 ] || exit 1

[ "$BRAIN_TEST_SMB_HOST" = 127.0.0.1 ] || fail "BRAIN_TEST_SMB_HOST is not 127.0.0.1"
for url in "$BRAIN_TEST_ZOEKT_URL" ${BRAIN_TEST_TIKA_URL:+"$BRAIN_TEST_TIKA_URL"}; do
  case "$url" in
    http://127.0.0.1:*) ;;
    *) fail "a service URL is not on 127.0.0.1" ;;
  esac
done
[ -s "$BRAIN_TEST_SMB_PASSWORD_FILE" ] || fail "BRAIN_TEST_SMB_PASSWORD_FILE is not a non-empty file"
if [ "$need_index" = true ]; then
  if [ -L "$BRAIN_TEST_SMB_SHARE_DIR" ] || [ ! -d "$BRAIN_TEST_SMB_SHARE_DIR" ]; then
    fail "BRAIN_TEST_SMB_SHARE_DIR is not a directory"
  fi
  [ -d "$BRAIN_TEST_ZOEKT_INDEX_DIR" ] || fail "BRAIN_TEST_ZOEKT_INDEX_DIR is not a directory"
  if [ -L "$BRAIN_TEST_ZOEKT_SPOOL_DIR" ] || [ ! -d "$BRAIN_TEST_ZOEKT_SPOOL_DIR" ] || [ ! -O "$BRAIN_TEST_ZOEKT_SPOOL_DIR" ] ||
    [ "$(stat -c %a "$BRAIN_TEST_ZOEKT_SPOOL_DIR")" != 700 ]; then
    fail "BRAIN_TEST_ZOEKT_SPOOL_DIR is not a directory of yours with mode 0700"
  fi
  case "$BRAIN_TEST_OPENSEARCH_SECURE_URL" in
    https://127.0.0.1:*) ;;
    *) fail "BRAIN_TEST_OPENSEARCH_SECURE_URL is not https on 127.0.0.1" ;;
  esac
  [ -s "$BRAIN_TEST_OPENSEARCH_SECURE_CA_FILE" ] || fail "BRAIN_TEST_OPENSEARCH_SECURE_CA_FILE is not a non-empty file"
  [ -s "$BRAIN_TEST_OPENSEARCH_SECURE_PASSWORD_FILE" ] || fail "BRAIN_TEST_OPENSEARCH_SECURE_PASSWORD_FILE is not a non-empty file"
fi
[ "$failed" -eq 0 ] || exit 1

[ "$need_index" = false ] || curl -fsS -m 10 -o /dev/null "$BRAIN_TEST_TIKA_URL/version" || fail "Tika does not answer /version"
curl -fsS -m 10 -o /dev/null "$BRAIN_TEST_ZOEKT_URL/healthz" || fail "Zoekt does not answer /healthz"
if [ "$need_index" = true ]; then
  secure_status() { # secure_status [curl options]: the HTTP status, or 000 (TLS or connection failure)
    curl -sS -m 10 -o /dev/null -w '%{http_code}' --cacert "$BRAIN_TEST_OPENSEARCH_SECURE_CA_FILE" "$@" \
      "$BRAIN_TEST_OPENSEARCH_SECURE_URL/_cluster/health" 2>/dev/null || true
  }
  [ "$(secure_status)" = 401 ] || fail "the secured OpenSearch does not refuse a request without credentials"
  [ "$(printf 'user = "%s:%s"\n' "$BRAIN_TEST_OPENSEARCH_SECURE_USERNAME" "$(cat "$BRAIN_TEST_OPENSEARCH_SECURE_PASSWORD_FILE")" |
    secure_status -K -)" = 200 ] || fail "the secured OpenSearch login with the password file failed"
fi

image="$(docker compose --project-directory "$root" -f "$root/compose.yaml" config --format json | jq -r '.services.samba.image')"
if ! docker run --rm --network host --user "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges \
  --read-only --tmpfs /tmp -e HOME=/tmp \
  -e "SMB_USER=$BRAIN_TEST_SMB_USER" -e "SMB_SHARE=$BRAIN_TEST_SMB_SHARE" \
  -e "SMB_HOST=$BRAIN_TEST_SMB_HOST" -e "SMB_PORT=$BRAIN_TEST_SMB_PORT" \
  -v "$BRAIN_TEST_SMB_PASSWORD_FILE:/run/secrets/smb_password:ro" \
  --entrypoint sh "$image" -c '
    umask 077
    printf "username=%s\npassword=%s\n" "$SMB_USER" "$(cat /run/secrets/smb_password)" >/tmp/auth
    smbclient "//$SMB_HOST/$SMB_SHARE" -p "$SMB_PORT" -s /dev/null -A /tmp/auth -m SMB3 -c ls >/dev/null 2>&1
  '; then
  fail "the Samba login with the password file failed"
fi

[ "$failed" -eq 0 ] || exit 1
echo "check-test-env: ok"
