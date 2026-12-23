#!/usr/bin/env bash
# Tests of scripts/zoekt-indexer/indexer.sh (M08-10 criteria 5 and 6), with a stub
# zoekt-archive-index and stub shard files in a temporary directory. No Docker; needs bash, a POSIX
# sh (dash if installed, else sh; INDEXER_SHELL overrides), GNU or busybox coreutils and grep.
# Every name and file here is synthetic. Run it as a non-root user: root passes every write check, and
# `--init` must meet a directory the caller owns (owner not 0).
#   scripts/dev/test-zoekt-indexer.sh
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
indexer="$here/../zoekt-indexer/indexer.sh"
if [ -n "${INDEXER_SHELL:-}" ]; then
  shell="$INDEXER_SHELL"
elif command -v dash >/dev/null 2>&1; then
  shell=dash
else
  shell="sh"
fi
if [ "$(id -u)" -eq 0 ]; then
  echo "test-zoekt-indexer: run as a non-root user" >&2
  exit 2
fi

work="$(mktemp -d)"
trap 'chmod -R u+rwx "$work" 2>/dev/null || true; rm -rf -- "$work"' EXIT
failures=0
fail() {
  echo "FAIL: $*" >&2
  failures=$((failures + 1))
}
ok() { echo "ok: $*"; }

# The stub records each call (one argument per line) and prints a canary path on both streams,
# which the indexer must never log.
canary="canary-archive-path-$$/do-not-log"
mkdir "$work/bin"
cat >"$work/bin/zoekt-archive-index" <<'STUB'
#!/bin/sh
{
  echo call
  for a in "$@"; do printf 'arg:%s\n' "$a"; done
} >>"$STUB_LOG"
echo "building shard for $STUB_CANARY"
echo "warning in $STUB_CANARY" >&2
exit "${STUB_RC:-0}"
STUB
chmod 0755 "$work/bin/zoekt-archive-index"
all_logs="$work/all.log"
: >"$all_logs"

uuid=0f0e0d0c-0b0a-4909-8807-060504030201
uuid2=1a2b3c4d-5e6f-4a0b-8c1d-2e3f4a5b6c7d
name="brain-$uuid-r1"
name2="brain-$uuid-r12"
other="brain-$uuid2-r1"
snap="$(printf 'ab%.0s' $(seq 1 32))"
snap2="$(printf 'cd%.0s' $(seq 1 32))"

# A fresh case: $c (cwd of the run), $spool (0700), $index; the stub log is $c/stub.log.
new_case() {
  c="$(mktemp -d "$work/case.XXXXXX")"
  spool="$c/spool"
  index="$c/index"
  mkdir "$spool" "$index"
  chmod 0700 "$spool"
  : >"$c/stub.log"
}

# run [args...]: one pass (--once) in $c, with the stub first on PATH; sets $rc, log in $c/log.
run() {
  rc=0
  (cd "$c" && env PATH="$work/bin:$PATH" STUB_LOG="$c/stub.log" STUB_RC="${STUB_RC:-0}" STUB_CANARY="$canary" \
    ZOEKT_INDEXER_ALIVE="$c/alive" "$shell" "$indexer" "$@") >"$c/log" 2>&1 || rc=$?
  cat "$c/log" >>"$all_logs"
}
calls() { grep -c '^call$' "$c/stub.log" || true; }
has_log() { grep -qF -- "$1" "$c/log"; }

# --- 5.1 a valid .tar request -----------------------------------------------------------------
new_case
printf 'synthetic archive\n' >"$spool/$name.$snap.tar"
run --once "$spool" "$index"
expected="call
arg:-incremental=false
arg:-disable_ctags
arg:-name
arg:$name
arg:-branch
arg:$snap
arg:-commit
arg:$snap
arg:-index
arg:$index
arg:$spool/$name.$snap.tar"
if [ "$rc" -eq 0 ] && [ "$(cat "$c/stub.log")" = "$expected" ] && [ ! -e "$spool/$name.$snap.tar" ] &&
  has_log "indexed $name.$snap.tar" && [ -f "$c/alive" ]; then
  ok "5.1 a valid .tar request is indexed once with exactly the decision 3 arguments, then deleted"
else
  fail "5.1 a valid .tar request (rc=$rc, calls=$(calls))"
fi

# --- 5.2 the indexer fails --------------------------------------------------------------------
new_case
printf 'synthetic archive\n' >"$spool/$name.$snap.tar"
STUB_RC=3 run --once "$spool" "$index"
if [ "$rc" -eq 0 ] && [ "$(calls)" -eq 1 ] && [ ! -e "$spool/$name.$snap.tar" ] && has_log "index_failed $name.$snap.tar"; then
  ok "5.2 a failed index still deletes the request and logs index_failed"
else
  fail "5.2 a failed index (rc=$rc, calls=$(calls))"
fi

# --- 5.3 a .delete request --------------------------------------------------------------------
shards() { # shards <dir>: synthetic shards of the name, of <name>2 and of another source
  : >"$1/${name}_v16.00000.zoekt"
  : >"$1/${name}_v16.00000.zoekt.meta"
  : >"$1/${name}_v16.00001.zoekt"
  : >"$1/${name2}_v16.00000.zoekt"
  : >"$1/${name2}_v16.00000.zoekt.meta"
  : >"$1/${other}_v16.00000.zoekt"
}
new_case
shards "$index"
: >"$spool/$name.delete"
run --once "$spool" "$index"
if [ "$rc" -eq 0 ] && [ "$(calls)" -eq 0 ] && [ ! -e "$index/${name}_v16.00000.zoekt" ] &&
  [ ! -e "$index/${name}_v16.00000.zoekt.meta" ] && [ ! -e "$index/${name}_v16.00001.zoekt" ] &&
  [ -e "$index/${name2}_v16.00000.zoekt" ] && [ -e "$index/${name2}_v16.00000.zoekt.meta" ] &&
  [ -e "$index/${other}_v16.00000.zoekt" ] && [ ! -e "$spool/$name.delete" ] && has_log "removed $name.delete"; then
  ok "5.3 a .delete removes the name's shards and .meta, keeps <name>2 and another source, deletes the request"
else
  fail "5.3 a .delete request (rc=$rc)"
fi

new_case
mkdir "$c/real-index"
shards "$c/real-index"
rmdir "$index"
ln -s "$c/real-index" "$index"
: >"$spool/$name.delete"
run --once "$spool" "$index"
if [ "$rc" -eq 1 ] && [ "$(find "$c/real-index" -type f | wc -l)" -eq 6 ]; then
  ok "5.3 with INDEX a symbolic link the script exits 1 and the target's files are untouched"
else
  fail "5.3 INDEX a symbolic link (rc=$rc, files left $(find "$c/real-index" -type f | wc -l))"
fi

# --- 5.4 several requests for one name --------------------------------------------------------
new_case
shards "$index"
printf 'synthetic archive\n' >"$spool/$name.$snap.tar"
: >"$spool/$name.delete"
touch -d @1700000000 "$spool/$name.$snap.tar"
touch -d @1700000100 "$spool/$name.delete"
run --once "$spool" "$index"
if [ "$rc" -eq 0 ] && [ "$(calls)" -eq 0 ] && [ ! -e "$index/${name}_v16.00000.zoekt" ] &&
  [ -z "$(ls -A "$spool")" ] && has_log "removed $name.delete"; then
  ok "5.4 a .tar older than a .delete: only the removal happens, both files are gone"
else
  fail "5.4 .tar older than .delete (rc=$rc, calls=$(calls))"
fi

new_case
shards "$index"
printf 'synthetic archive\n' >"$spool/$name.$snap.tar"
: >"$spool/$name.delete"
touch -d @1700000100 "$spool/$name.$snap.tar"
touch -d @1700000000 "$spool/$name.delete"
run --once "$spool" "$index"
if [ "$rc" -eq 0 ] && [ "$(calls)" -eq 1 ] && grep -qx "arg:$spool/$name.$snap.tar" "$c/stub.log" &&
  [ -e "$index/${name}_v16.00000.zoekt" ] && [ -z "$(ls -A "$spool")" ]; then
  ok "5.4 a .delete older than a .tar: the archive is indexed, no shard removed, both files gone"
else
  fail "5.4 .delete older than .tar (rc=$rc, calls=$(calls))"
fi

new_case
shards "$index"
printf 'synthetic archive\n' >"$spool/$name.$snap.tar"
: >"$spool/$name.delete"
touch -d @1700000000 "$spool/$name.$snap.tar" "$spool/$name.delete"
run --once "$spool" "$index"
if [ "$rc" -eq 0 ] && [ "$(calls)" -eq 0 ] && [ ! -e "$index/${name}_v16.00000.zoekt" ] && [ -z "$(ls -A "$spool")" ]; then
  ok "5.4 on equal modification times the .delete wins"
else
  fail "5.4 equal times (rc=$rc, calls=$(calls))"
fi

new_case
printf 'synthetic archive\n' >"$spool/$name.$snap.tar"
printf 'synthetic archive\n' >"$spool/$name.$snap2.tar"
printf 'synthetic archive\n' >"$spool/$other.$snap.tar"
touch -d @1700000000 "$spool/$name.$snap.tar" "$spool/$name.$snap2.tar"
run --once "$spool" "$index"
if [ "$rc" -eq 0 ] && [ "$(calls)" -eq 2 ] && grep -qx "arg:$spool/$name.$snap2.tar" "$c/stub.log" &&
  ! grep -qx "arg:$spool/$name.$snap.tar" "$c/stub.log" && grep -qx "arg:$spool/$other.$snap.tar" "$c/stub.log" &&
  [ -z "$(ls -A "$spool")" ]; then
  ok "5.4 two .tar files on equal times: the greater name wins; another repository is indexed too"
else
  fail "5.4 two .tar files (rc=$rc, calls=$(calls))"
fi

# --- 5.5 deleted unprocessed, the stub never called -------------------------------------------
# unprocessed <check name> <entry name>: the entry (already created in $spool) is gone afterwards,
# nothing was indexed or removed, and the run succeeded.
unprocessed() {
  local what="$1" entry="$2"
  shards "$index"
  run --once "$spool" "$index"
  if [ "$rc" -eq 0 ] && [ "$(calls)" -eq 0 ] && [ ! -e "$spool/$entry" ] && [ ! -L "$spool/$entry" ] &&
    [ "$(find "$index" -type f | wc -l)" -eq 6 ] && [ -z "$(ls -A "$spool")" ]; then
    ok "5.5 deleted unprocessed: $what"
  else
    fail "5.5 $what (rc=$rc, calls=$(calls))"
  fi
}

new_case
printf 'outside the spool\n' >"$c/outside"
ln -s "$c/outside" "$spool/$name.$snap.tar"
unprocessed "a symbolic link named like a valid request" "$name.$snap.tar"
if [ "$(cat "$c/outside" 2>/dev/null)" = "outside the spool" ]; then ok "5.5 the link's target is untouched"; else
  fail "5.5 the link's target was changed"
fi

new_case
ln -s "$c/nowhere" "$spool/$name.delete"
unprocessed "a dangling symbolic link named like a .delete" "$name.delete"

new_case
mkdir "$spool/$name.$snap.tar"
: >"$spool/$name.$snap.tar/inner"
unprocessed "a directory named like a valid request" "$name.$snap.tar"

new_case
nl_name="$name.$snap.tar"$'\n'
printf 'synthetic archive\n' >"$spool/$nl_name"
unprocessed "a name with a trailing newline" "$nl_name"

new_case
upper="brain-$(printf '%s' "$uuid" | tr 'a-f' 'A-F')-r1.$snap.tar"
printf 'synthetic archive\n' >"$spool/$upper"
unprocessed "an upper-case UUID" "$upper"

new_case
printf 'synthetic archive\n' >"$spool/$name.${snap:1}.tar"
unprocessed "a 63-digit snapshot" "$name.${snap:1}.tar"

new_case
printf 'synthetic archive\n' >"$spool/$name.$snap.tar.gz"
unprocessed "a .tar.gz name" "$name.$snap.tar.gz"

new_case
printf 'synthetic archive\n' >"$spool/$name.$snap .tar"
unprocessed "a name with a space, itself gone afterwards" "$name.$snap .tar"

new_case
subst="$name.\$(touch subst-marker).tar"
printf 'synthetic archive\n' >"$spool/$subst"
unprocessed "a name with \$(...)" "$subst"
if [ ! -e "$c/subst-marker" ] && [ ! -e "$spool/subst-marker" ]; then ok "5.5 no command substitution ran for \$(...)"; else
  fail "5.5 a command substitution ran for \$(...)"
fi

new_case
tick="$name.\`touch tick-marker\`.tar"
printf 'synthetic archive\n' >"$spool/$tick"
unprocessed "a name with a backtick" "$tick"
if [ ! -e "$c/tick-marker" ] && [ ! -e "$spool/tick-marker" ]; then ok "5.5 no command substitution ran for a backtick"; else
  fail "5.5 a command substitution ran for a backtick"
fi

new_case
printf 'synthetic archive\n' >"$spool/--help"
printf 'synthetic archive\n' >"$spool/brain-$uuid-r.$snap.tar"
printf 'synthetic archive\n' >"$spool/brain-$uuid-r123456789012345678901.$snap.tar"
printf 'synthetic archive\n' >"$spool/x$name.$snap.tar"
: >"$spool/$name.delete.tar"
run --once "$spool" "$index"
if [ "$rc" -eq 0 ] && [ "$(calls)" -eq 0 ] && [ -z "$(ls -A "$spool")" ]; then
  ok "5.5 deleted unprocessed: an option-like name, an empty or 21-digit id, a prefix, a .delete.tar"
else
  fail "5.5 other invalid names (rc=$rc, calls=$(calls))"
fi

# --- 5.6 dot files ----------------------------------------------------------------------------
new_case
printf 'partial archive\n' >"$spool/.$name.$snap.tar.tmp"
printf 'synthetic archive\n' >"$spool/.$name.$snap.tar"
: >"$spool/.$name.delete"
mkdir "$spool/.hidden"
shards "$index"
run --once "$spool" "$index"
if [ "$rc" -eq 0 ] && [ "$(calls)" -eq 0 ] && [ -f "$spool/.$name.$snap.tar.tmp" ] && [ -f "$spool/.$name.$snap.tar" ] &&
  [ -f "$spool/.$name.delete" ] && [ -d "$spool/.hidden" ] && [ "$(find "$index" -type f | wc -l)" -eq 6 ]; then
  ok "5.6 dot files are left alone and never processed"
else
  fail "5.6 dot files (rc=$rc, calls=$(calls))"
fi

# --- 6 the spool check fails closed -----------------------------------------------------------
check_message="zoekt-indexer: the spool check failed"
closed() { # closed <what> <spool path>: exit 1, the fixed line, nothing processed, no alive file
  local what="$1" target="$2"
  run --once "$target" "$index"
  if [ "$rc" -eq 1 ] && [ "$(cat "$c/log")" = "$check_message" ] && [ "$(calls)" -eq 0 ] && [ ! -e "$c/alive" ]; then
    ok "6 fails closed: $what"
  else
    fail "6 $what (rc=$rc, calls=$(calls))"
  fi
}
new_case
printf 'synthetic archive\n' >"$spool/$name.$snap.tar"
ln -s "$spool" "$c/spool-link"
closed "the spool is a symbolic link to a directory" "$c/spool-link"
[ -f "$spool/$name.$snap.tar" ] || fail "6 the request behind the link was touched"

new_case
: >"$c/spool-file"
closed "the spool is not a directory" "$c/spool-file"

new_case
printf 'synthetic archive\n' >"$spool/$name.$snap.tar"
chmod 1700 "$spool"
closed "the spool has the sticky bit" "$spool"
[ -f "$spool/$name.$snap.tar" ] || fail "6 a request in a sticky spool was touched"

for mode in 0701 0702 0704 0707 0777; do
  new_case
  printf 'synthetic archive\n' >"$spool/$name.$snap.tar"
  chmod "$mode" "$spool"
  closed "the spool has permission bits for others ($mode)" "$spool"
  [ -f "$spool/$name.$snap.tar" ] || fail "6 a request in a $mode spool was touched"
done

new_case
printf 'synthetic archive\n' >"$spool/$name.$snap.tar"
chmod 0500 "$spool"
closed "the spool is not writable" "$spool"
chmod 0700 "$spool"

new_case
closed "the spool does not exist" "$c/absent"

new_case
chmod 2770 "$spool"
run --once "$spool" "$index"
if [ "$rc" -eq 0 ] && [ -f "$c/alive" ]; then ok "6 a 2770 spool passes the check and the alive file is touched"; else
  fail "6 a 2770 spool (rc=$rc)"
fi

new_case
run --init "$spool"
if [ "$rc" -eq 1 ] && has_log "the spool is not owned by 0:0 with mode 2770"; then
  ok "6 --init on a directory the caller owns (owner not 0) exits 1"
else
  fail "6 --init on the caller's directory (rc=$rc)"
fi
ln -s "$spool" "$c/spool-link"
run --init "$c/spool-link"
if [ "$rc" -eq 1 ] && has_log "the spool is not a directory"; then ok "6 --init on a symbolic link exits 1"; else
  fail "6 --init on a symbolic link (rc=$rc)"
fi

new_case
for args in "" "--once" "--once $spool" "--init" "$spool $index extra" "--bogus $spool $index"; do
  # shellcheck disable=SC2086
  run $args
  [ "$rc" -eq 2 ] || fail "usage error for '$args' gave rc=$rc"
done
ok "usage errors exit 2"

# --- 5.7 the log ------------------------------------------------------------------------------
if grep -qF "$canary" "$all_logs"; then
  fail "5.7 the log holds the stub's output"
else
  ok "5.7 the log never holds the indexer's own output"
fi
leaked=0
for bad in "$upper" "$name.${snap:1}.tar" ".tar.gz" "$snap .tar" 'touch' '`' '--help' "brain-$uuid-r." "x$name" "delete.tar"; do
  if grep -qF -- "$bad" "$all_logs"; then
    fail "5.7 the log holds an invalid name ($bad)"
    leaked=1
  fi
done
[ "$leaked" -eq 0 ] && ok "5.7 the log never holds an invalid name"

if [ "$failures" -ne 0 ]; then
  echo "test-zoekt-indexer: $failures failure(s)" >&2
  exit 1
fi
echo "test-zoekt-indexer: ok ($shell)"
