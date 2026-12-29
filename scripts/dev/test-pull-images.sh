#!/usr/bin/env bash
# Tests of pull-images.sh and of the download in `test-services.sh up` (M12-88), with a stub `docker`,
# `sleep` and `timeout` in a temporary directory. No Docker and no network; needs bash, coreutils and
# openssl. The stub records every call; each of its downloads writes to both streams.
#   scripts/dev/test-pull-images.sh
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
script="$here/pull-images.sh"
work="$(mktemp -d)"
trap 'rm -rf -- "${work:?}"' EXIT
real_timeout="$(command -v timeout)"
failures=0
fail() {
  echo "FAIL: $*" >&2
  failures=$((failures + 1))
}
ok() { echo "ok: $*"; }

mkdir "$work/bin"
# STUB_BAD: that many downloads end with code 10 plus their number. STUB_HANG: that many hang.
# STUB_PRESENT=1: the image is there. STUB_UP_BAD=1: `compose up` fails. After 8 downloads every
# one is good, so that a script without an end of its tries is seen and ends.
cat >"$work/bin/docker" <<'STUB'
#!/usr/bin/env bash
{ printf '<%s>' "$@"; echo; } >>"$STUB_DIR/calls"
download() {
  n=$(($(cat "$STUB_DIR/downloads" 2>/dev/null || echo 0) + 1))
  echo "$n" >"$STUB_DIR/downloads"
  echo "synthetic: progress on stdout"
  [ "$n" -le "${STUB_HANG:-0}" ] && exec /bin/sleep 20
  if [ "$n" -le "${STUB_BAD:-0}" ] && [ "$n" -le 8 ]; then
    echo "synthetic: failed to copy, try $n" >&2
    exit $((10 + n))
  fi
  exit 0
}
case "$1" in
  image) [ "${STUB_PRESENT:-}" = 1 ] ;;
  pull) download ;;
  compose)
    shift
    while [[ "${1:-}" == -* ]]; do shift 2; done
    case "$1" in
      pull) download ;;
      up) [ "${STUB_UP_BAD:-}" != 1 ] ;;
      port) echo "127.0.0.1:4$3" ;;
    esac
    ;;
esac
STUB
printf '#!/bin/sh\necho "$1" >>"$STUB_DIR/pauses"\n' >"$work/bin/sleep"
# Records the limit of each try, and shortens it for the test of a download that hangs.
cat >"$work/bin/timeout" <<STUB
#!/usr/bin/env bash
echo "\$1 \$2" >>"\$STUB_DIR/limits"
kill_after="\$1" limit="\$2"
shift 2
exec "$real_timeout" "\$kill_after" "\${STUB_LIMIT:-\$limit}" "\$@"
STUB
chmod +x "$work/bin/docker" "$work/bin/sleep" "$work/bin/timeout"

# run <command>: a fresh record; the exit code in $code, the streams in $work/out and $work/err.
runs=0
run() {
  runs=$((runs + 1))
  record="$work/record$runs"
  mkdir "$record"
  : >"$record/calls"
  : >"$record/pauses"
  : >"$record/limits"
  code=0
  STUB_DIR="$record" PATH="$work/bin:$PATH" "$real_timeout" 60 "$@" >"$work/out" 2>"$work/err" || code=$?
}
same() { # same <what> <file> <expected line>...
  local what="$1" file="$2"
  shift 2
  if ! diff <([ "$#" -eq 0 ] || printf '%s\n' "$@") "$file" >"$work/diff"; then
    fail "$what"
    cat "$work/diff" >&2
  fi
}
want_code() { [ "$code" -eq "$2" ] || fail "$1: code $code, want $2"; }

pulled='<compose><-p><x><--profile><*><-f><c.yaml><pull><--policy><missing><samba><tika>'
services=(-p x --profile '*' -f c.yaml samba tika)

run "$script" "${services[@]}"
want_code "good at once" 0
same "good at once: one call" "$record/calls" "$pulled"
same "good at once: no pause" "$record/pauses"
same "a try has 4 minutes" "$record/limits" "--kill-after=10 240"
same "good at once: nothing on stdout" "$work/out"
ok "good at once"

STUB_BAD=1 run "$script" "${services[@]}"
want_code "once bad" 0
same "once bad: two calls" "$record/calls" "$pulled" "$pulled"
same "once bad: one pause" "$record/pauses" 5
same "once bad: the lines" "$work/err" "synthetic: progress on stdout" "synthetic: failed to copy, try 1" \
  "pull-images: try 1 of 3 ended with code 11; try 2 of 3 in 5 s" "synthetic: progress on stdout"
same "once bad: nothing on stdout" "$work/out"
ok "once bad, then good"

STUB_BAD=2 run "$script" "${services[@]}"
want_code "twice bad" 0
same "twice bad: three calls" "$record/calls" "$pulled" "$pulled" "$pulled"
same "twice bad: two pauses" "$record/pauses" 5 20
ok "twice bad, then good"

STUB_BAD=99 run "$script" "${services[@]}"
want_code "three times bad: the code of the last try" 13
same "three times bad: no fourth call" "$record/calls" "$pulled" "$pulled" "$pulled"
same "three times bad: two pauses" "$record/pauses" 5 20
grep -qx 'synthetic: failed to copy, try 3' "$work/err" || fail "the message of the last try is not there"
same "three times bad: nothing on stdout" "$work/out"
ok "three times bad"

STUB_HANG=1 STUB_LIMIT=1 run "$script" "${services[@]}"
want_code "a try that hangs" 0
same "a try that hangs: a second call" "$record/calls" "$pulled" "$pulled"
grep -q 'ended with code 124;' "$work/err" || fail "the hanging try was not ended by its limit"
STUB_HANG=3 STUB_LIMIT=1 run "$script" "${services[@]}"
want_code "every try hangs" 124
ok "a try that hangs is ended"

name=python:3.12-slim-bookworm
STUB_PRESENT=1 run "$script" --image "$name"
want_code "an image that is there" 0
same "an image that is there: no download" "$record/calls" "<image><inspect><$name>"
run "$script" --image "$name"
want_code "a missing image" 0
same "a missing image: one download" "$record/calls" "<image><inspect><$name>" "<pull><$name>"
STUB_BAD=99 run "$script" --image "$name"
want_code "a missing image, three times bad" 13
same "a missing image: three tries" "$record/calls" "<image><inspect><$name>" "<pull><$name>" \
  "<pull><$name>" "<pull><$name>"
same "the image form: nothing on stdout" "$work/out"
ok "one image by name"

refused() { # refused <what> <arguments>...
  local what="$1"
  shift
  run "$script" "$@"
  want_code "$what" 2
  same "$what: no call" "$record/calls"
  grep -q '^pull-images: ' "$work/err" || fail "$what: no text"
}
refused "nothing"
refused "no service" -p x --profile test
refused "an option without its value" -f
refused "an option after a service" samba --profile test
refused "an unknown option" --policy always samba
refused "an unknown option after a service" samba --include-deps
refused "a service that is no name" 'samba tika'
refused "no image name" --image
refused "two image names" --image a b
refused "an option as the image" --image --all-tags
ok "no service, or an unknown option"

# test-services.sh up: its stdout is evaluated by the callers. Each case has a TMPDIR of its own.
up() {
  local tmp="$work/tmp$((runs + 1))"
  mkdir "$tmp"
  TMPDIR="$tmp" run "$here/test-services.sh" up t1
  left="$(find "$tmp" -mindepth 1 -maxdepth 1 | wc -l)"
}
calls_of() { grep -c "<$1>" "$record/calls" || true; }

check_up() { # check_up <what>
  local dir
  dir="$(sed -n 's/^export BRAIN_TEST_SMB_PASSWORD_FILE=\(.*\)\/smb_password$/\1/p' "$work/out")"
  want_code "$1" 0
  same "$1: stdout" "$work/out" \
    "# suffix: t1 (stop with: scripts/dev/test-services.sh down t1)" \
    "export BRAIN_TEST_SMB_HOST=127.0.0.1" "export BRAIN_TEST_SMB_PORT=4445" \
    "export BRAIN_TEST_SMB_SHARE=brain-test" "export BRAIN_TEST_SMB_USER=brain_test" \
    "export BRAIN_TEST_SMB_PASSWORD_FILE=$dir/smb_password" "export BRAIN_TEST_SMB_SHARE_DIR=$dir/share" \
    "export BRAIN_TEST_TIKA_URL=http://127.0.0.1:49998" "export BRAIN_TEST_ZOEKT_URL=http://127.0.0.1:46070" \
    "export BRAIN_TEST_ZOEKT_INDEX_DIR=$dir/index" "export BRAIN_TEST_ZOEKT_SPOOL_DIR=$dir/spool" \
    "export BRAIN_TEST_OPENSEARCH_SECURE_URL=https://127.0.0.1:49200" \
    "export BRAIN_TEST_OPENSEARCH_SECURE_CA_FILE=$dir/opensearch-tls/ca.pem" \
    "export BRAIN_TEST_OPENSEARCH_SECURE_USERNAME=admin" \
    "export BRAIN_TEST_OPENSEARCH_SECURE_PASSWORD_FILE=$dir/opensearch_secure_password"
  [ "$(calls_of up)" -eq 1 ] || fail "$1: compose up $(calls_of up) times"
  grep -q '<up>.*<samba><tika><zoekt><zoekt-indexer><opensearch-secure>$' "$record/calls" ||
    fail "$1: compose up does not name the five services"
  # The download names the same project, files and services as the start.
  diff <(grep '<pull>' "$record/calls" | head -n 1 | sed 's/<pull><--policy><missing>/<CMD>/') \
    <(grep '<up>' "$record/calls" | sed 's/<up><-d><--wait><--wait-timeout><300>/<CMD>/') ||
    fail "$1: the download and the start differ"
}

# With the base image of `tika` there, the one download is that of the services.
STUB_PRESENT=1 up
check_up "up"
[ "$(calls_of pull)" -eq 1 ] || fail "up: $(calls_of pull) downloads"
ok "test-services up"
STUB_PRESENT=1 STUB_BAD=1 up
check_up "up, the download breaks once"
[ "$(calls_of pull)" -eq 2 ] || fail "up: $(calls_of pull) downloads, want 2"
ok "test-services up when the download breaks once"
STUB_PRESENT=1 STUB_BAD=99 up
want_code "up, the download breaks three times" 13
same "up, three times bad: no stdout" "$work/out"
[ "$(calls_of pull)" -eq 3 ] || fail "three times bad: $(calls_of pull) downloads"
[ "$(calls_of up)" -eq 0 ] || fail "three times bad: something was started"
[ "$left" -eq 0 ] || fail "three times bad: the directory is left"
ok "test-services up when the download breaks three times"
# `tika` is built (M07-6): its base image by digest first, with the same tries, then the build, once.
STUB_BAD=1 up
want_code "up without the base image" 0
[ "$(grep -c '^<pull><apache/tika:[0-9.]*@sha256:[0-9a-f]\{64\}>$' "$record/calls")" -eq 2 ] ||
  fail "up without the base image: it is not downloaded by its digest, twice"
[ "$(grep -c '^<compose>.*<build><tika>$' "$record/calls")" -eq 1 ] || fail "up: tika is not built once"
ok "test-services up without the base image of tika"
STUB_BAD=99 up
want_code "up, the base image never comes" 13
[ "$(grep -c '<build>\|<up>' "$record/calls")" -eq 0 ] || fail "no base image: something was built or started"
ok "test-services up when the base image does not come"
STUB_UP_BAD=1 up
want_code "a start that fails" 1
[ "$(calls_of up)" -eq 1 ] || fail "a failed start: compose up $(calls_of up) times"
[ "$left" -eq 0 ] || fail "a failed start: the directory is left"
ok "a failed start is not tried again"

if [ "$failures" -ne 0 ]; then
  echo "test-pull-images: $failures failures" >&2
  exit 1
fi
echo "test-pull-images: all passed"
