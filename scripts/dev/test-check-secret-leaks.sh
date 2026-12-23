#!/usr/bin/env bash
# Tests for check-secret-leaks.sh with stub `docker` and `git` commands first in PATH and a synthetic
# secret. No Docker and no repository content is read. Needs bash and coreutils.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
check="$here/check-secret-leaks.sh"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir "$work/bin"
sentinel="synthetic-leak-sentinel-0123456789"
printf '%s\n' "$sentinel" >"$work/secret"
: >"$work/empty"
failures=0

# The stubs record each argument as <arg>. A place is git, ps, config, inspect or logs:
#   STUB_FAIL=<place>  writes an error and exits with a status of the real command's kind;
#   STUB_LEAK=<place>  writes the secret on the first line, then at least 1 MiB more;
#   STUB_ALL=<place>   writes the secret only when every profile was asked for;
#   STUB_EMPTY=1       `ps` lists no container.
cat >"$work/bin/docker" <<'STUB'
#!/usr/bin/env bash
{ printf '<%s>' "$@"; echo; } >>"$STUB_LOG"
profile=""
if [ "$1" = compose ]; then
  [ "$2" = --profile ] && profile="$3"
  shift
  while [ "${1:-}" = --profile ]; do shift 2; done
fi
place="$1"
if [ "${STUB_FAIL:-}" = "$place" ]; then
  echo "stub error" >&2
  exit 1
fi
if [ "${STUB_LEAK:-}" = "$place" ]; then
  echo "$STUB_SECRET"
  head -c 2000000 /dev/zero | tr '\0' x | fold -w 100
  exit
fi
if [ "${STUB_ALL:-}" = "$place" ] && [ "$profile" = '*' ]; then
  echo "$STUB_SECRET"
fi
case "$place" in
  ps)
    [ -n "${STUB_EMPTY:-}" ] && exit 0
    echo c1
    # A container of a profile that only "every profile" lists.
    if [ "$profile" = '*' ]; then echo c-profiled; fi
    ;;
  inspect)
    case " $* " in
      *" c-profiled "*) [ "${STUB_ALL:-}" = ps ] && echo "$STUB_SECRET" ;;
    esac
    echo '[]'
    ;;
  *) echo "clean $place output" ;;
esac
STUB
cat >"$work/bin/git" <<'STUB'
#!/usr/bin/env bash
if [ "${STUB_FAIL:-}" = git ]; then
  echo "fatal: stub error" >&2
  exit 128
fi
if [ "${STUB_LEAK:-}" = git ]; then
  echo "file: $STUB_SECRET"
  head -c 2000000 /dev/zero | tr '\0' x | fold -w 100
  exit 0
fi
exit 1
STUB
chmod +x "$work/bin/docker" "$work/bin/git"

fail() {
  echo "FAIL: $what: $1" >&2
  printf '%s\n' "$out" | head -n 20 >&2
  failures=$((failures + 1))
}

# run <description> <wanted exit> <secret file> [VAR=value...]; sets `out` and `what`.
run() {
  what="$1"
  local want="$2" file="$3" status=0
  shift 3
  : >"$work/log"
  out="$(env PATH="$work/bin:$PATH" STUB_LOG="$work/log" STUB_SECRET="$sentinel" "$@" "$check" "$file" 2>&1)" || status=$?
  [ "$status" -eq "$want" ] || fail "exit $status, wanted $want"
  case "$out" in
    *"$sentinel"*)
      out="(withheld)"
      fail "the output holds the secret"
      ;;
  esac
}
says() { grep -q -x -F -- "$1" <<<"$out" || fail "no line '$1'"; }
silent() { if grep -q -F -- "$1" <<<"$out"; then fail "has '$1'"; fi; }

places=("tracked files" "docker compose config" "docker inspect" "docker compose logs")
stubs=(git config inspect logs)

run "clean run" 0 "$work/secret"
for place in "${places[@]}"; do says "$place: not found"; done

# Every profile, as one argument that the shell did not expand.
for call in '<compose><--profile><*><ps><-aq>' '<compose><--profile><*><config>' \
  '<compose><--profile><*><logs><--no-color>' '<inspect><c1><c-profiled>'; do
  grep -q -x -F -- "$call" "$work/log" || fail "docker was not called as $call"
done
for stub in ps config logs; do
  run "a leak only every profile shows ($stub)" 1 "$work/secret" STUB_ALL="$stub"
  silent "check failed"
done

# A leak on the first line of long output is found.
for i in "${!places[@]}"; do
  run "leak in long output of ${places[$i]}" 1 "$work/secret" STUB_LEAK="${stubs[$i]}"
  says "${places[$i]}: found"
done

# A command that fails is not "not found".
for i in "${!places[@]}"; do
  run "failing ${places[$i]}" 1 "$work/secret" STUB_FAIL="${stubs[$i]}"
  says "${places[$i]}: check failed"
  silent "${places[$i]}: not found"
  silent "stub error"
done
run "failing ps" 1 "$work/secret" STUB_FAIL=ps
says "containers: check failed"
for place in "docker compose config" "docker inspect" "docker compose logs"; do silent "$place: not found"; done
silent "stub error"

run "no containers" 1 "$work/secret" STUB_EMPTY=1
silent "docker inspect: not found"
run "missing secret file" 1 "$work/absent"
silent "not found"
run "empty secret file" 1 "$work/empty"
silent "not found"

# A grep that fails is not "not found" either.
printf '#!/bin/sh\ncat >/dev/null\nexit 2\n' >"$work/bin/grep"
chmod +x "$work/bin/grep"
what="failing grep"
status=0
out="$(env PATH="$work/bin:$PATH" STUB_LOG="$work/log" STUB_SECRET="$sentinel" "$check" "$work/secret" 2>&1)" || status=$?
rm "$work/bin/grep"
[ "$status" -eq 1 ] || fail "exit $status, wanted 1"
for place in "docker compose config" "docker inspect" "docker compose logs"; do
  says "$place: check failed"
  silent "$place: not found"
done

if [ "$failures" -ne 0 ]; then
  echo "test-check-secret-leaks: $failures failure(s)" >&2
  exit 1
fi
echo "test-check-secret-leaks: ok"
