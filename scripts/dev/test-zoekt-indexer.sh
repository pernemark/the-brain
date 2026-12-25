#!/usr/bin/env bash
# Tests of scripts/zoekt-indexer/indexer.sh (M08-10 criteria 5 and 6, M08-14 criterion 10, M08-30, M08-31), with a stub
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
# Whatever a failed case left running carries its case directory in its environment (see `left`).
kill_left() {
  local p
  for p in $(grep -lsz "^INDEXER_CASE=$work/" /proc/[0-9]*/environ 2>/dev/null); do
    p="${p#/proc/}"
    kill -KILL "${p%/environ}" 2>/dev/null || true
  done
}
trap 'kill_left; chmod -R u+rwx "$work" 2>/dev/null || true; rm -rf -- "$work"' EXIT
failures=0
fail() {
  echo "FAIL: $*" >&2
  failures=$((failures + 1))
}
ok() { echo "ok: $*"; }

# The stub records each call (one argument per line) and prints a canary path on both streams,
# which the indexer must never log. It writes STUB_SHARDS shards (default 1) into its -index
# directory, then ends with STUB_RC, or is stopped by a signal with STUB_STOP=1 (SIGKILL: STUB_KILL=1).
# With STUB_HOLD set it writes the archive's text into one shard, records its own pid in that file and
# stays (M12-78), for the repository STUB_HOLD_REPO only if that is set; with STUB_DEAF=1 it ignores
# SIGTERM. With STUB_SLOW set it ends only two seconds after a SIGTERM, and then writes that
# file. With STUB_GATE set it writes
# <gate>/<repository>.started and waits for <gate>/<repository>.go. STUB_MARK: it copies the mark there.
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
prev=""
for a in "$@"; do
  case "$prev" in
    -index) out="$a" ;;
    -name) repo="$a" ;;
  esac
  prev="$a"
done
[ -z "${STUB_MARK:-}" ] || cp -- "$out/../.at-work" "$STUB_MARK"
if [ -n "${STUB_GATE:-}" ]; then
  : >"$STUB_GATE/$repo.started"
  while [ ! -e "$STUB_GATE/$repo.go" ]; do sleep 0.5; done
fi
if [ -n "${STUB_HOLD:-}" ] && [ "${STUB_HOLD_REPO:-$repo}" = "$repo" ]; then
  [ "${STUB_DEAF:-}" != 1 ] || trap "" TERM
  if [ -n "${STUB_SLOW:-}" ]; then
    trap 'sleep 2; : >"$STUB_SLOW"; exit 143' TERM
    echo "$$" >"$STUB_HOLD"
    while :; do sleep 1; done
  fi
  cp -- "$a" "$out/${repo}_v16.00000.zoekt"
  echo "$$" >"$STUB_HOLD.tmp"
  mv "$STUB_HOLD.tmp" "$STUB_HOLD"
  exec sleep 300
fi
i=0
while [ "$i" -lt "${STUB_SHARDS:-1}" ]; do
  echo "new shard $i" >"$out/${repo}_v16.0000$i.zoekt"
  : >"$out/${repo}_v16.0000$i.zoekt.123.tmp"
  i=$((i + 1))
done
[ "${STUB_STOP:-}" != 1 ] || kill -TERM $$
[ "${STUB_KILL:-}" != 1 ] || kill -KILL $$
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

# indexer_env <command...>: becomes it, in $c, with the stub first on PATH (SHIMS before the stub).
# The case directory in the environment marks every process that descends from it.
indexer_env() {
  cd "$c" && exec env PATH="${SHIMS:+$SHIMS:}$work/bin:$PATH" INDEXER_CASE="$c" STUB_LOG="$c/stub.log" \
    STUB_RC="${STUB_RC:-0}" STUB_CANARY="$canary" STUB_SHARDS="${STUB_SHARDS:-1}" STUB_STOP="${STUB_STOP:-}" \
    STUB_KILL="${STUB_KILL:-}" STUB_HOLD="${STUB_HOLD:-}" STUB_HOLD_REPO="${STUB_HOLD_REPO:-}" \
    STUB_GATE="${STUB_GATE:-}" STUB_MARK="${STUB_MARK:-}" STUB_DEAF="${STUB_DEAF:-}" STUB_SLOW="${STUB_SLOW:-}" \
    ZOEKT_INDEXER_TIMEOUT="${ZOEKT_INDEXER_TIMEOUT:-}" ZOEKT_INDEXER_GRACE="${ZOEKT_INDEXER_GRACE:-}" ZOEKT_INDEXER_ALIVE="$c/alive" "$@"
}
# The guard of `run`, by its path: a case may put its own `timeout` in front of the script's.
guard="$(command -v timeout)"
# run [args...]: the script to its end; sets $rc, log in $c/log. GUARD only ends a script that would
# never end.
run() {
  rc=0
  (indexer_env "$guard" -s KILL "${GUARD:-120}" "$shell" "$indexer" "$@") >"$c/log" 2>&1 || rc=$?
  cat "$c/log" >>"$all_logs"
}
# start [args...]: the same in the background; its pid is $pid, and `ended` waits for it.
start() {
  (indexer_env "$shell" "$indexer" "$@") >"$c/log" 2>&1 &
  pid=$!
}
# wait_for <what> <command...>: until the command succeeds. The limit only ends a test that would hang.
wait_for() {
  local what="$1" i=0
  shift
  until "$@"; do
    i=$((i + 1))
    if [ "$i" -gt 600 ]; then
      fail "gave up waiting for $what"
      return 1
    fi
    sleep 0.1
  done
}
gone_pid() { ! kill -0 "$1" 2>/dev/null; }
ended() {
  wait_for "the indexer to end" gone_pid "$pid" || kill -KILL "$pid" 2>/dev/null || true
  rc=0
  wait "$pid" 2>/dev/null || rc=$?
  cat "$c/log" >>"$all_logs"
}
# left: the live processes of this case: the script, the tool and whatever either started.
left() { grep -lsxz "INDEXER_CASE=$c" /proc/[0-9]*/environ 2>/dev/null || true; }
none_left() { [ -z "$(left)" ]; }
no_process() { wait_for "no process of $1" none_left || fail "a process of $1 is left"; }
calls() { grep -c '^call$' "$c/stub.log" || true; }
has_log() { grep -qF -- "$1" "$c/log"; }

# --- 5.1 a valid .tar request -----------------------------------------------------------------
new_case
printf 'synthetic archive\n' >"$spool/$name.$snap.tar"
run --once "$spool" "$index"
expected="call
arg:-incremental=false
arg:-disable_ctags
arg:-parallelism
arg:1
arg:-shard_limit
arg:50000000
arg:-name
arg:$name
arg:-branch
arg:$snap
arg:-commit
arg:$snap
arg:-index
arg:$index/.staging
arg:$spool/$name.$snap.tar"
if [ "$rc" -eq 0 ] && [ "$(cat "$c/stub.log")" = "$expected" ] && [ ! -e "$spool/$name.$snap.tar" ] &&
  has_log "indexed $name.$snap.tar" && [ -f "$c/alive" ] && [ -f "$index/${name}_v16.00000.zoekt" ] &&
  [ ! -e "$index/.staging" ]; then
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

# --- M08-14 10: the indexer publishes the shards itself ----------------------------------------
# listing <dir>: every entry of the index with the checksum of each file.
listing() { (cd "$1" && find . | sort && find . -type f -exec cksum {} + | sort); }
gapped() { # gapped <dir>: old shards of the name, one behind a gap, with .meta and .tmp; neighbours
  local f
  for f in "${name}_v16.00000.zoekt" "${name}_v16.00000.zoekt.meta" "${name}_v16.00003.zoekt" \
    "${name}_v16.00003.zoekt.meta" "${name}_v16.00001.zoekt.9.tmp" "${name}_v15.00000.zoekt" \
    "${name2}_v16.00000.zoekt" "${name2}_v16.00000.zoekt.meta" "${other}_v16.00000.zoekt"; do
    echo "old $f" >"$1/$f"
  done
}
entries() { (cd "$1" && find . -mindepth 1 | sed 's|^\./||' | sort | tr '\n' ' '); }
request() { printf 'synthetic archive\n' >"$spool/$name.$snap.tar"; }

new_case
gapped "$index"
request
STUB_SHARDS=2 run --once "$spool" "$index"
wanted="$(printf '%s\n' "${name}_v16.00000.zoekt" "${name}_v16.00001.zoekt" "${name2}_v16.00000.zoekt" \
  "${name2}_v16.00000.zoekt.meta" "${other}_v16.00000.zoekt" | sort | tr '\n' ' ')"
if [ "$rc" -eq 0 ] && [ "$(entries "$index")" = "$wanted" ] &&
  [ "$(cat "$index/${name}_v16.00000.zoekt")" = "new shard 0" ] && has_log "indexed $name.$snap.tar" &&
  [ -z "$(ls -A "$spool")" ]; then
  ok "10 the new shards are in place; old ones, also behind a gap, .meta and .tmp are gone"
else
  fail "10 publishing (rc=$rc, index: $(entries "$index"))"
fi

# untouched <what> <log line>: the index is byte-identical, no .staging is left, the request is gone.
untouched() {
  if [ "$rc" -eq 0 ] && [ "$(calls)" -eq 1 ] && [ "$(listing "$index")" = "$before" ] &&
    [ -z "$(ls -A "$spool")" ] && has_log "$2"; then
    ok "10 the index is byte-identical: $1"
  else
    fail "10 $1 (rc=$rc, index: $(entries "$index"))"
  fi
}
for how in fails stopped nothing; do
  new_case
  gapped "$index"
  request
  before="$(listing "$index")"
  case "$how" in
    fails) STUB_RC=3 run --once "$spool" "$index" ;;
    stopped) STUB_STOP=1 run --once "$spool" "$index" ;;
    nothing) STUB_SHARDS=0 run --once "$spool" "$index" ;;
  esac
  untouched "the tool $how" "index_failed $name.$snap.tar"
done

new_case
gapped "$index"
rm -- "$index/${name}_v16.00000.zoekt"
mkdir "$index/${name}_v16.00000.zoekt"
request
before="$(listing "$index")"
run --once "$spool" "$index"
untouched "a rename that fails ends as index_failed" "index_failed $name.$snap.tar status=publish"

new_case
mkdir "$index/${name}_v16.00007.zoekt"
: >"$index/${name}_v16.00007.zoekt/inner"
request
run --once "$spool" "$index"
if [ "$rc" -eq 0 ] && has_log "index_failed $name.$snap.tar status=publish" && [ ! -e "$index/.staging" ]; then
  ok "10 a deletion that fails ends as index_failed"
else
  fail "10 a failing deletion (rc=$rc)"
fi

new_case
mkdir "$index/.staging"
echo stale >"$index/.staging/${name}_v16.00005.zoekt"
request
run --once "$spool" "$index"
if [ "$rc" -eq 0 ] && [ "$(entries "$index")" = "${name}_v16.00000.zoekt " ] && has_log "indexed $name.$snap.tar"; then
  ok "10 a left-over .staging directory is emptied before use and removed"
else
  fail "10 a left-over .staging (rc=$rc, index: $(entries "$index"))"
fi

new_case
mkdir "$c/elsewhere"
echo outside >"$c/elsewhere/${name}_v16.00005.zoekt"
ln -s "$c/elsewhere" "$index/.staging"
before="$(listing "$c/elsewhere")"
request
run --once "$spool" "$index"
if [ "$rc" -eq 0 ] && [ "$(entries "$index")" = "${name}_v16.00000.zoekt " ] &&
  [ "$(listing "$c/elsewhere")" = "$before" ] && has_log "indexed $name.$snap.tar"; then
  ok "10 a link named .staging is removed, never followed"
else
  fail "10 a .staging link (rc=$rc, index: $(entries "$index"))"
fi

new_case
gapped "$index"
: >"$spool/$name.delete"
run --once "$spool" "$index"
wanted="$(printf '%s\n' "${name2}_v16.00000.zoekt" "${name2}_v16.00000.zoekt.meta" "${other}_v16.00000.zoekt" |
  sort | tr '\n' ' ')"
if [ "$rc" -eq 0 ] && [ "$(entries "$index")" = "$wanted" ] && has_log "removed $name.delete"; then
  ok "10 a .delete removes shards behind a gap, .meta and .tmp"
else
  fail "10 .delete behind a gap (rc=$rc, index: $(entries "$index"))"
fi

# --- M12-78 5: a killed indexer -----------------------------------------------------------------
# killed: an older shard of the name, then an indexer that is killed while the tool writes the shard
# of an archive with a canary (a restart ends both), which stays in .staging.
killed() {
  local pid i=0
  new_case
  echo "old shard" >"$index/${name}_v16.00000.zoekt"
  echo "synthetic KILLED-CANARY" >"$spool/$name.$snap.tar"
  (cd "$c" && exec env PATH="$work/bin:$PATH" STUB_LOG="$c/stub.log" STUB_CANARY="$canary" STUB_HOLD="$c/held" \
    ZOEKT_INDEXER_ALIVE="$c/alive" "$shell" "$indexer" --once "$spool" "$index") >"$c/log" 2>&1 &
  pid=$!
  while [ ! -s "$c/held" ] && [ "$i" -lt 600 ]; do
    sleep 0.1
    i=$((i + 1))
  done
  kill -0 "$pid" 2>/dev/null || fail "M12-78 the indexer had ended before it was killed"
  { # the shell's own note about the killed job goes with stderr
    kill -KILL "$pid" || true
    [ ! -s "$c/held" ] || kill -KILL "$(cat "$c/held")" || true
    wait "$pid" || true
  } 2>/dev/null
  grep -rqF KILLED-CANARY "$index/.staging" || fail "M12-78 the control: no half-made shard was left"
}
holds_canary() { grep -rqF KILLED-CANARY "$index"; }

killed
rm -- "$spool/$name.$snap.tar"
: >"$spool/$name.delete"
run --once "$spool" "$index"
if [ "$rc" -eq 0 ] && [ -z "$(ls -A "$index")" ] && ! holds_canary && has_log "removed $name.delete"; then
  ok "M12-78 after a kill, a .delete leaves neither the shard nor the half-made one"
else
  fail "M12-78 a .delete after a kill (rc=$rc, index: $(entries "$index"))"
fi

killed
rm -- "$spool/$name.$snap.tar"
run --once "$spool" "$index"
if [ "$rc" -eq 0 ] && [ "$(entries "$index")" = "${name}_v16.00000.zoekt " ] && ! holds_canary; then
  ok "M12-78 after a kill, a pass over an empty spool clears the half-made shard"
else
  fail "M12-78 an empty spool after a kill (rc=$rc, index: $(entries "$index"))"
fi

new_case
mkdir "$c/elsewhere"
echo outside >"$c/elsewhere/file"
ln -s "$c/elsewhere" "$index/.staging"
before="$(listing "$c/elsewhere")"
run --once "$spool" "$index"
if [ "$rc" -eq 0 ] && [ -z "$(entries "$index")" ] && [ "$(listing "$c/elsewhere")" = "$before" ]; then
  ok "M12-78 at the start a link named .staging is removed, never followed"
else
  fail "M12-78 a .staging link at the start (rc=$rc, index: $(entries "$index"))"
fi

new_case
mkdir "$index/.staging"
echo stale >"$index/.staging/${name}_v16.00005.zoekt"
chmod 0500 "$index/.staging"
request
run --once "$spool" "$index"
chmod 0700 "$index/.staging"
if [ "$rc" -eq 1 ] && [ "$(cat "$c/log")" = "zoekt-indexer: could not clear the staging directory" ] &&
  [ "$(calls)" -eq 0 ] && [ -f "$spool/$name.$snap.tar" ] && [ ! -e "$c/alive" ]; then
  ok "M12-78 a .staging that cannot be removed ends the script with one line"
else
  fail "M12-78 a .staging that stays (rc=$rc, calls=$(calls))"
fi

new_case
mkdir "$c/real-index" "$c/real-index/.staging"
echo kept >"$c/real-index/.staging/file"
rmdir "$index"
ln -s "$c/real-index" "$index"
before="$(listing "$c/real-index")"
run --once "$spool" "$index"
if [ "$rc" -eq 1 ] && [ "$(listing "$c/real-index")" = "$before" ] && has_log "the index is not a directory"; then
  ok "M12-78 behind a linked index directory nothing is cleared"
else
  fail "M12-78 a linked index with .staging (rc=$rc)"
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
  ok "5.4 a .delete older than a .tar: the archive is indexed and not removed, both files gone"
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

# --- M08-30 3: the sign of life ----------------------------------------------------------------
# older: an alive file from long ago; newer: the script has touched it since.
older() { touch -d @1000 "$c/alive"; }
newer() { [ "$(stat -c %Y "$c/alive" 2>/dev/null || echo 0)" -gt 1000 ]; }
two_requests() { # archives of $name and of $other, which is processed second
  printf 'synthetic archive\n' >"$spool/$name.$snap.tar"
  printf 'synthetic archive\n' >"$spool/$other.$snap.tar"
}

new_case
two_requests
mkdir "$c/gate"
STUB_GATE="$c/gate" start --once "$spool" "$index"
wait_for "the tool to start" test -e "$c/gate/$name.started" || true
beats=0
for _ in 1 2 3; do
  older
  wait_for "a sign of life at work" newer && beats=$((beats + 1))
done
held=false
[ -f "$spool/$name.$snap.tar" ] && kill -0 "$pid" 2>/dev/null && held=true
: >"$c/gate/$name.go"
: >"$c/gate/$other.go"
ended
if [ "$beats" -eq 3 ] && [ "$held" = true ] && [ "$rc" -eq 0 ] && has_log "indexed $other.$snap.tar"; then
  ok "M08-30 3 the sign of life comes again and again while the tool works"
else
  fail "M08-30 3 the sign of life at work (beats=$beats, held=$held, rc=$rc)"
fi
no_process "a finished run"

# Between two requests: the first is a .delete, which starts no tool, so nothing has touched the
# alive file when the second one's staging directory is made, except the request before it.
new_case
: >"$spool/$name.delete"
printf 'synthetic archive\n' >"$spool/$other.$snap.tar"
mkdir "$c/shims"
cat >"$c/shims/mkdir" <<SHIM
#!/bin/sh
case "\$*" in *.staging) [ -f "$c/alive" ] && : >"$c/alive-between" ;; esac
PATH="\${PATH#*:}"
exec mkdir "\$@"
SHIM
chmod 0755 "$c/shims/mkdir"
SHIMS="$c/shims" run --once "$spool" "$index"
if [ "$rc" -eq 0 ] && has_log "removed $name.delete" && has_log "indexed $other.$snap.tar" && [ -e "$c/alive-between" ]; then
  ok "M08-30 3 the sign of life also comes after each request of a pass"
else
  fail "M08-30 3 the sign of life between requests (rc=$rc)"
fi

for how in "3 STUB_RC 3" "137 STUB_KILL 1"; do
  read -r status variable value <<<"$how"
  new_case
  request
  export "$variable=$value"
  run --once "$spool" "$index"
  unset "$variable"
  if [ "$rc" -eq 0 ] && has_log "index_failed $name.$snap.tar status=$status" && [ -z "$(ls -A "$spool")" ] &&
    [ -z "$(entries "$index")" ]; then
    ok "M08-30 3 a tool that ends with $status is logged with that status"
  else
    fail "M08-30 3 status=$status (rc=$rc, log: $(cat "$c/log"))"
  fi
  no_process "a tool that ended with $status"
done

# The time-out: a `timeout` in front of the real one records the script's bounds, and gives the tool
# of $name alone short ones, so that no speed of the machine decides the next request. A tool that
# ignores SIGTERM (deaf) gets 10 s, so that it has said so before the signal comes, and is killed.
for deaf in "" 1; do
# coreutils' timeout ends with 124, the image's with the tool's 143; a killed tool with 137.
bound=1
ended_with="124|143"
what="a tool over its time is stopped"
if [ -n "$deaf" ]; then
  bound=10
  ended_with=137
  what="a tool that ignores the time-out is killed"
fi
new_case
gapped "$index"
two_requests
before="$(cd "$index" && cksum "${name}"_v*)"
mkdir "$c/shims"
cat >"$c/shims/timeout" <<SHIM
#!/bin/sh
echo "\$1 \$2 \$3" >>"$c/bounds"
flag="\$1" grace="\$2" bound="\$3"
shift 3
case "\$*" in *"-name $name "*) grace=1 bound=$bound ;; esac
PATH="\${PATH#*:}"
exec timeout "\$flag" "\$grace" "\$bound" "\$@"
SHIM
chmod 0755 "$c/shims/timeout"
SHIMS="$c/shims" STUB_HOLD="$c/held" STUB_HOLD_REPO="$name" STUB_DEAF="$deaf" run --once "$spool" "$index"
if [ "$rc" -eq 0 ] && grep -qE "index_failed $name\.$snap\.tar status=($ended_with)\$" "$c/log" &&
  has_log "indexed $other.$snap.tar" && [ -z "$(ls -A "$spool")" ] && [ ! -e "$index/.staging" ] &&
  [ ! -e "$index/.at-work" ] && [ "$(cd "$index" && cksum "${name}"_v*)" = "$before" ] &&
  [ "$(cat "$c/bounds")" = "$(printf -- '-k 60 1800\n-k 60 1800')" ]; then
  ok "M08-30 3 $what, its older shards stay, and the next request is done"
else
  fail "M08-30 3 $what (rc=$rc, log: $(cat "$c/log"))"
fi
no_process "a time-out"
done

# A tool that its time-out does not end: the `timeout` in front only runs it. The script's `sleep 1`
# is made short, and its turns are counted: past the bound and its minute (2 + 60 turns) no sign
# comes any more, at whatever speed.
new_case
request
mkdir "$c/shims"
cat >"$c/shims/sleep" <<SHIM
#!/bin/sh
PATH="\${PATH#*:}"
[ "\$1" = 1 ] || exec sleep "\$@"
echo >>"$c/turns"
exec sleep 0.02
SHIM
cat >"$c/shims/timeout" <<SHIM
#!/bin/sh
echo "\$1 \$2 \$3" >>"$c/bounds"
shift 3
exec "\$@"
SHIM
chmod 0755 "$c/shims/sleep" "$c/shims/timeout"
turns_from() { [ "$(wc -l <"$c/turns" 2>/dev/null || echo 0)" -ge "$1" ]; }
SHIMS="$c/shims" ZOEKT_INDEXER_TIMEOUT=2 STUB_HOLD="$c/held" start --once "$spool" "$index"
wait_for "the tool to start" test -s "$c/held" || true
wait_for "the turns past the bound" turns_from 80 || true
signed=false
[ -f "$c/alive" ] && signed=true
older
wait_for "further turns" turns_from 120 || true
silent=false
newer || silent=true
waiting=false
kill -0 "$pid" 2>/dev/null && [ -f "$spool/$name.$snap.tar" ] && waiting=true
kill -KILL "$(cat "$c/held")" 2>/dev/null || true
ended
if [ "$signed" = true ] && [ "$silent" = true ] && [ "$waiting" = true ] && [ "$rc" -eq 0 ] &&
  [ "$(cat "$c/bounds")" = "-k 60 2" ] && has_log "index_failed $name.$snap.tar status=137"; then
  ok "M08-30 3 a tool that cannot be ended gets no further sign of life, and is waited for"
else
  fail "M08-30 3 a tool that cannot be ended (signed=$signed, silent=$silent, waiting=$waiting, rc=$rc, log: $(cat "$c/log"))"
fi
no_process "a tool that was waited for"

# --- M08-31: the turns of the sign of life, and of a stop ---------------------------------------
# turning: the script's `sleep 1` is made short, and each turn is written down: the request at work, and
# whether a sign of life came since the turn before. While <case>/pause is there a turn does not end.
# The `timeout` in front becomes the tool and sets no bound. The stub sleeps 0.5, which is no turn.
turning() {
  : >"$c/turns"
  mkdir "$c/shims"
  cat >"$c/shims/sleep" <<SHIM
#!/bin/sh
PATH="\${PATH#*:}"
[ "\$1" = 1 ] || exec sleep "\$@"
at="\$(cat "$index/.at-work" 2>/dev/null)"
sign=silent
[ "\$(stat -c %Y "$c/alive" 2>/dev/null || echo 0)" -le 1000 ] || sign=signed
touch -d @1000 "$c/alive"
[ ! -e "$c/stopping" ] || sign=stopping
echo "\$at \$sign" >>"$c/turns"
[ ! -e "$c/pause" ] || : >"$c/paused"
while [ -e "$c/pause" ]; do sleep 0.05; done
exec sleep 0.02
SHIM
  printf '#!/bin/sh\nshift 3\nexec "$@"\n' >"$c/shims/timeout"
  chmod 0755 "$c/shims/sleep" "$c/shims/timeout"
}
turns() { grep -cxF -- "$1" "$c/turns" 2>/dev/null || true; }
silent_at() { [ "$(turns "$1 silent")" -ge 3 ]; }

new_case
two_requests
mkdir "$c/gate"
turning
SHIMS="$c/shims" ZOEKT_INDEXER_TIMEOUT=2 ZOEKT_INDEXER_GRACE=3 STUB_GATE="$c/gate" start --once "$spool" "$index"
for repo in "$name" "$other"; do
  wait_for "the turns without a sign" silent_at "$repo.$snap.tar" || true
  : >"$c/gate/$repo.go"
done
ended
if [ "$rc" -eq 0 ] && [ "$(turns "$name.$snap.tar signed")" -eq 5 ] && [ "$(turns "$other.$snap.tar signed")" -eq 5 ]; then
  ok "M08-31 each archive has the sign of life for the tool's time and its grace, and no longer"
else
  fail "M08-31 the turns of the sign of life (rc=$rc, turns: $(sort "$c/turns" | uniq -c | tr '\n' ';'))"
fi
no_process "a run whose tools had more than their time"

new_case
request
turning
SHIMS="$c/shims" STUB_HOLD="$c/held" STUB_DEAF=1 start "$spool" "$index"
wait_for "the tool to start" test -s "$c/held" || true
: >"$c/pause"
wait_for "a turn to stand" test -e "$c/paused" || true
kill -TERM "$pid" 2>/dev/null || true # taken when the turn ends
: >"$c/stopping"
rm -- "$c/pause"
ended
if [ "$rc" -eq 143 ] && [ "$(turns "$name.$snap.tar stopping")" -eq 5 ]; then
  ok "M08-31 a stop gives the tool five turns to end, and then SIGKILL"
else
  fail "M08-31 the turns of a stop (rc=$rc, turns: $(sort "$c/turns" | uniq -c | tr '\n' ';'))"
fi
no_process "a run stopped with a tool that ignores SIGTERM"

# --- M08-31 9: a removal waits for one archive at most ------------------------------------------
tar_of() { printf 'synthetic archive\n' >"$spool/$1.$2.tar"; } # tar_of <repository> <snapshot>
shard_of() { echo "old shard" >"$index/$1_v16.00000.zoekt"; }
has_shard() { [ -e "$index/$1_v16.00000.zoekt" ]; }
order() { grep -E '^zoekt-indexer: (indexed|removed|discarded|index_failed) ' "$c/log" | cut -d' ' -f2- | tr '\n' ';'; }

new_case
tar_of "$name" "$snap"
tar_of "$name2" "$snap"
shard_of "$other"
: >"$spool/$other.delete"
run --once "$spool" "$index"
if [ "$rc" -eq 0 ] && ! has_shard "$other" && [ -z "$(ls -A "$spool")" ] &&
  [ "$(order)" = "removed $other.delete;indexed $name.$snap.tar;indexed $name2.$snap.tar;" ]; then
  ok "M08-31 9 a removal that waits is done before the archives"
else
  fail "M08-31 9 a waiting removal (rc=$rc, order: $(order))"
fi

# Requests that come while the first of three archives is at work: a removal, one of a repository whose
# older archive is on the list of the pass, and a new archive of the first repository, which does
# not go before the others.
new_case
third="brain-$uuid-r2"
for repo in "$name" "$name2" "$other"; do
  tar_of "$repo" "$snap"
  shard_of "$repo"
done
shard_of "$third"
mkdir "$c/gate"
STUB_GATE="$c/gate" start --once "$spool" "$index"
wait_for "the first archive" test -e "$c/gate/$name.started" || true
tar_of "$name" "$snap2"
touch -d @1700000000 "$spool/$name2.$snap.tar"
: >"$spool/$name2.delete"
: >"$spool/$third.delete"
: >"$c/gate/$name.go"
wait_for "the next archive" test -e "$c/gate/$other.started" || true
before_next=false
! has_shard "$third" && ! has_shard "$name2" && [ ! -e "$spool/$third.delete" ] && [ ! -e "$spool/$name2.delete" ] &&
  before_next=true
: >"$c/gate/$other.go"
ended
wanted="indexed $name.$snap.tar;discarded $name2.$snap.tar;removed $name2.delete;removed $third.delete;indexed $other.$snap.tar;"
if [ "$rc" -eq 0 ] && [ "$before_next" = true ] && [ "$(calls)" -eq 2 ] && [ "$(order)" = "$wanted" ] &&
  [ "$(ls -A "$spool")" = "$name.$snap2.tar" ]; then
  ok "M08-31 9 a removal that comes during an archive is done before the next one, and each repository keeps its turn"
else
  fail "M08-31 9 a removal during a pass (rc=$rc, before the next: $before_next, order: $(order))"
fi
no_process "a pass with removals"

# The archive beside a removal: one that is not newer goes and is never given to the tool; before a
# newer one the shards go too, so that none is left when the tool cannot take it.
for beside in older newer; do
  new_case
  shard_of "$name"
  shard_of "$name2"
  tar_of "$name" "$snap"
  tar_of "$name" "$snap2"
  : >"$spool/$name.delete"
  touch -d @1700000000 "$spool/$name.$snap2.tar" "$spool/$name.delete"
  if [ "$beside" = older ]; then
    touch -d @1600000000 "$spool/$name.$snap.tar"
    wanted="discarded $name.$snap.tar;discarded $name.$snap2.tar;removed $name.delete;"
  else
    touch -d @1700000100 "$spool/$name.$snap.tar"
    wanted="discarded $name.$snap2.tar;removed $name.delete;index_failed $name.$snap.tar status=3;"
  fi
  STUB_RC=3 run --once "$spool" "$index"
  if [ "$rc" -eq 0 ] && [ "$(order)" = "$wanted" ] && ! has_shard "$name" && has_shard "$name2" &&
    [ -z "$(ls -A "$spool")" ]; then
    ok "M08-31 9 a .delete is carried out, whatever archive waits beside it: $beside"
  else
    fail "M08-31 9 a .delete beside an archive, $beside (rc=$rc, order: $(order))"
  fi
done

for kind in link directory; do
  new_case
  shard_of "$name"
  echo outside >"$c/outside"
  if [ "$kind" = link ]; then ln -s "$c/outside" "$spool/$name.delete"; else mkdir "$spool/$name.delete"; fi
  run --once "$spool" "$index"
  if [ "$rc" -eq 0 ] && has_shard "$name" && [ -z "$(ls -A "$spool")" ] && [ -z "$(order | grep removed)" ] &&
    [ "$(cat "$c/outside")" = outside ]; then
    ok "M08-31 9 a $kind named like a .delete is thrown away and removes nothing"
  else
    fail "M08-31 9 a $kind named like a .delete (rc=$rc, order: $(order))"
  fi
done

# Names that only end like a request to remove are none of their repository, and are not logged.
new_case
shard_of "$name"
: >"$spool/$name.delete.delete"
: >"$spool/*.delete"
: >"$spool/odd
$name.delete"
: >"$spool/$name-odd.delete"
run --once "$spool" "$index"
if [ "$rc" -eq 0 ] && has_shard "$name" && [ -z "$(ls -A "$spool")" ] && [ "$(calls)" -eq 0 ] &&
  [ "$(grep -cxF 'zoekt-indexer: discarded an invalid name' "$c/log")" -eq 4 ] &&
  ! grep -qE "removed|odd|\\*|$name" "$c/log"; then
  ok "M08-31 9 an odd name that ends in .delete is thrown away and removes nothing"
else
  fail "M08-31 9 odd names that end in .delete (rc=$rc, log: $(tr '\n' ';' <"$c/log"))"
fi

# A purge can write thousands: the sign of life is there when the second is done. The request goes
# last, after every shard and every older archive: an indexer killed in between finds it again.
new_case
shard_of "$name"
shard_of "$other"
: >"$spool/$name.delete"
: >"$spool/$other.delete"
mkdir "$c/shims"
tar_of "$name" "$snap"
touch -d @1700000000 "$spool/$name.$snap.tar"
echo "another shard" >"$index/${name}_v16.00001.zoekt"
cat >"$c/shims/rm" <<SHIM
#!/bin/sh
for gone in "\$@"; do :; done
echo "\${gone##*/}" >>"$c/gone"
case "\$*" in *"/${other}_v"*) [ ! -f "$c/alive" ] || : >"$c/alive-between" ;; esac
PATH="\${PATH#*:}"
exec rm "\$@"
SHIM
chmod 0755 "$c/shims/rm"
SHIMS="$c/shims" run --once "$spool" "$index"
if [ "$rc" -eq 0 ] && [ -e "$c/alive-between" ] &&
  [ "$(order)" = "discarded $name.$snap.tar;removed $name.delete;removed $other.delete;" ]; then
  ok "M08-31 9 the sign of life comes after each removal"
else
  fail "M08-31 9 the sign of life between removals (rc=$rc, order: $(order))"
fi
gone="$(grep '^brain-' "$c/gone" | tr '\n' ';')"
wanted="$name.$snap.tar;${name}_v16.00000.zoekt;${name}_v16.00001.zoekt;$name.delete;"
if [ "$gone" = "$wanted${other}_v16.00000.zoekt;$other.delete;" ]; then
  ok "M08-31 9 a .delete goes after all that it removes"
else
  fail "M08-31 9 what goes before a .delete ($gone)"
fi

new_case
mkdir "$index/${name}_v16.00000.zoekt"
: >"$index/${name}_v16.00000.zoekt/inner"
: >"$spool/$name.delete"
tar_of "$other" "$snap"
run --once "$spool" "$index"
if [ "$rc" -eq 0 ] && [ -z "$(ls -A "$spool")" ] &&
  [ "$(order)" = "index_failed $name.delete status=remove;indexed $other.$snap.tar;" ]; then
  ok "M08-31 9 a removal that fails is dropped and stops nothing"
else
  fail "M08-31 9 a removal that fails (rc=$rc, order: $(order))"
fi

# --- M08-30 5: SIGTERM is a stop, not a kill ---------------------------------------------------
new_case
two_requests
STUB_HOLD="$c/held" start "$spool" "$index"
wait_for "the tool to start" test -s "$c/held" || true
marked="$(cat "$index/.at-work" 2>/dev/null || true)"
[ -n "$(left)" ] || fail "M08-30 the control: no process of a run at work was found"
kill -TERM "$pid" 2>/dev/null || true
ended
if [ "$rc" -eq 143 ] && [ "$marked" = "$name.$snap.tar" ] && [ -f "$spool/$name.$snap.tar" ] &&
  [ -f "$spool/$other.$snap.tar" ] && [ ! -e "$index/.at-work" ]; then
  ok "M08-30 5 SIGTERM at work: exit 143, the requests stay, no mark"
else
  fail "M08-30 5 SIGTERM (rc=$rc, mark at work: $marked)"
fi
no_process "a run stopped by SIGTERM"
run --once "$spool" "$index"
if [ "$rc" -eq 0 ] && has_log "indexed $name.$snap.tar" && has_log "indexed $other.$snap.tar" && ! has_log killed; then
  ok "M08-30 5 the next start indexes what SIGTERM left"
else
  fail "M08-30 5 the start after SIGTERM (rc=$rc)"
fi

# The script ends after the tool, however long that takes to end.
new_case
request
STUB_HOLD="$c/held" STUB_SLOW="$c/tool-ended" start "$spool" "$index"
wait_for "the tool to start" test -s "$c/held" || true
kill -TERM "$pid" 2>/dev/null || true
ended
if [ "$rc" -eq 143 ] && [ -e "$c/tool-ended" ]; then
  ok "M08-30 5 at SIGTERM the script waits for the tool to end"
else
  fail "M08-30 5 SIGTERM with a slow tool (rc=$rc)"
fi
no_process "a run with a slow tool stopped by SIGTERM"

# A tool that ignores SIGTERM. This holds for the image's `timeout`, which becomes the tool: the
# one in front here does the same. (coreutils' stays a process of its own, and SIGKILL would end it
# alone.)
new_case
request
mkdir "$c/shims"
printf '#!/bin/sh\nshift 3\nexec "$@"\n' >"$c/shims/timeout"
chmod 0755 "$c/shims/timeout"
SHIMS="$c/shims" STUB_HOLD="$c/held" STUB_DEAF=1 start "$spool" "$index"
wait_for "the tool to start" test -s "$c/held" || true
kill -TERM "$pid" 2>/dev/null || true
ended
if [ "$rc" -eq 143 ] && [ -f "$spool/$name.$snap.tar" ] && [ ! -e "$index/.at-work" ]; then
  ok "M08-30 5 a tool that ignores SIGTERM is killed at a stop: exit 143, the request stays, no mark"
else
  fail "M08-30 5 SIGTERM with a deaf tool (rc=$rc)"
fi
no_process "a run with a deaf tool stopped by SIGTERM"

# --- M08-30 4: the paths -----------------------------------------------------------------------
new_case
mkdir -p "$c/real/index/.staging" "$c/real/spool" "$c/real/.staging"
echo kept >"$c/real/index/.staging/file"
echo kept >"$c/real/.staging/file"
echo "old shard" >"$c/real/index/${name}_v16.00000.zoekt"
: >"$c/real/spool/$name.delete"
chmod 0700 "$c/real/spool"
ln -s "$c/real/index" "$c/index-link"
ln -s "$c/real/spool" "$c/spool-link"
before="$(listing "$c/real")"
bad=0
tried=0
refused() { # refused <args...>
  GUARD=20 run "$@"
  tried=$((tried + 1))
  if [ "$rc" -ne 2 ] || [ "$(listing "$c/real")" != "$before" ] || [ -e "$c/alive" ]; then
    fail "M08-30 4 '$*' gave rc=$rc"
    bad=1
  fi
}
for end in / // /. /..; do
  for dir in "$c/index-link" "$c/real/index"; do
    refused "$spool" "$dir$end"
    refused --once "$spool" "$dir$end"
  done
  for dir in "$c/spool-link" "$c/real/spool"; do
    refused "$dir$end" "$index"
    refused --once "$dir$end" "$index"
    refused --init "$dir$end"
  done
done
[ "$bad" -ne 0 ] || [ "$tried" -ne 40 ] || ok "M08-30 4 an index or spool path ending in /, /. or /.. is a usage error"

# --- M08-30 5: the mark ------------------------------------------------------------------------
# killed_at_work: an older shard of $name, two archives, and an indexer killed while the tool works
# on the first (a restart ends the script and the tool).
killed_at_work() {
  new_case
  echo "old shard" >"$index/${name}_v16.00000.zoekt"
  two_requests
  touch -d @1700000100 "$spool/$name.$snap.tar"
  STUB_HOLD="$c/held" start --once "$spool" "$index"
  wait_for "the tool to start" test -s "$c/held" || true
  { # the shell's own note about the killed job goes with stderr
    kill -KILL "$pid" || true
    [ ! -s "$c/held" ] || kill -KILL "$(cat "$c/held")" || true
    wait "$pid" || true
  } 2>/dev/null
  no_process "a killed run"
  [ "$(cat "$index/.at-work" 2>/dev/null)" = "$name.$snap.tar" ] || fail "M08-30 5 no mark names the archive at work"
  : >"$c/stub.log"
}
# replace: the worker takes the waiting archive of $name away.
replace() { mv "$spool/$name.$snap.tar" "$c/replaced"; }
# after <what> <calls>: the run succeeded, indexed $other, and left an empty spool and no mark.
after() {
  if [ "$rc" -eq 0 ] && [ "$(calls)" -eq "$2" ] && has_log "indexed $other.$snap.tar" && [ -z "$(ls -A "$spool")" ] &&
    [ ! -e "$index/.at-work" ]; then
    ok "M08-30 5 $1"
  else
    fail "M08-30 5 $1 (rc=$rc, calls=$(calls), log: $(cat "$c/log"))"
  fi
}

killed_at_work
run --once "$spool" "$index"
after "a killed archive is dropped and the next one is indexed" 1
has_log "index_failed $name.$snap.tar status=killed" || fail "M08-30 5 the killed archive was not logged"

killed_at_work
replace
: >"$spool/$name.delete"
run --once "$spool" "$index"
after "the archive replaced by a .delete: the .delete is done" 1
{ has_log "removed $name.delete" && [ ! -e "$index/${name}_v16.00000.zoekt" ] && ! has_log killed; } ||
  fail "M08-30 5 the .delete in the place of the archive"

killed_at_work
replace
printf 'synthetic archive\n' >"$spool/$name.$snap2.tar"
run --once "$spool" "$index"
after "a newer archive in its place is indexed" 2
{ has_log "indexed $name.$snap2.tar" && ! has_log killed; } || fail "M08-30 5 the newer archive"

killed_at_work
: >"$spool/$name.delete"
touch -d @1700000000 "$spool/$name.delete" # older than the archive: without the mark the archive wins
run --once "$spool" "$index"
after "a .delete beside the killed archive is done, and no shard is left" 1
{ has_log "removed $name.delete" && has_log "status=killed" && [ ! -e "$index/${name}_v16.00000.zoekt" ]; } ||
  fail "M08-30 5 the .delete beside the archive"

killed_at_work
printf 'synthetic archive\n' >"$spool/$name.$snap2.tar"
run --once "$spool" "$index"
after "another archive of the repository beside the killed one is indexed" 2
has_log "indexed $name.$snap2.tar" || fail "M08-30 5 the other archive of the repository"

# A mark that names no waiting archive drops nothing and goes, with an empty spool too.
make_mark() { # make_mark <kind>
  case "$1" in
    link) ln -s "$c/elsewhere/names-a-request" "$index/.at-work" ;;
    directory) mkdir "$index/.at-work" && printf '%s\n' "$name.$snap.tar" >"$index/.at-work/inner" ;;
    fifo) mkfifo "$index/.at-work" ;;
    foreign) printf 'foreign-mark-canary.tar\n' >"$index/.at-work" ;;
    outside) printf '../outside.tar\n' >"$index/.at-work" ;;
    gone) printf '%s\n' "$name.$snap2.tar" >"$index/.at-work" ;;
    delete) printf '%s\n' "$name.delete" >"$index/.at-work" ;;
  esac
}
no_mark() { [ ! -e "$index/.at-work" ] && [ ! -L "$index/.at-work" ]; }
for kind in link directory fifo foreign outside gone delete; do
  new_case
  mkdir "$c/elsewhere"
  printf '%s\n' "$name.$snap.tar" >"$c/elsewhere/names-a-request"
  echo "synthetic archive" >"$c/outside.tar"
  make_mark "$kind"
  GUARD=20 run --once "$spool" "$index"
  empty=bad
  [ "$rc" -ne 0 ] || ! no_mark || empty=good
  make_mark "$kind" 2>/dev/null || true
  if [ "$kind" = delete ]; then
    : >"$spool/$name.delete"
    printf 'synthetic archive\n' >"$spool/$other.$snap.tar"
    wanted="removed $name.delete"
  else
    two_requests
    wanted="indexed $name.$snap.tar"
  fi
  GUARD=20 run --once "$spool" "$index"
  if [ "$empty" = good ] && [ "$rc" -eq 0 ] && has_log "$wanted" && has_log "indexed $other.$snap.tar" &&
    ! has_log killed && ! has_log foreign-mark && [ -z "$(ls -A "$spool")" ] && no_mark && [ -f "$c/outside.tar" ] &&
    [ "$(cat "$c/elsewhere/names-a-request")" = "$name.$snap.tar" ]; then
    ok "M08-30 5 a mark that is a $kind drops nothing and goes"
  else
    fail "M08-30 5 a $kind mark (empty spool $empty, rc=$rc, log: $(cat "$c/log"))"
  fi
done

# What appears at the mark's name while the indexer runs does not take the mark in.
new_case
STUB_MARK="$c/seen" start "$spool" "$index"
wait_for "the first pass" test -e "$c/alive" || true
mkdir "$index/.at-work"
# The request is renamed into place, as the worker does.
printf 'synthetic archive\n' >"$spool/.draft"
mv "$spool/.draft" "$spool/$name.$snap.tar"
wait_for "the request to be taken" test ! -e "$spool/$name.$snap.tar" || true
wait_for "the mark to go" test ! -e "$index/.at-work" || true
older
wait_for "a pass after the request" newer || true
kill -TERM "$pid" 2>/dev/null || true
ended
if [ "$rc" -eq 143 ] && [ "$(cat "$c/seen" 2>/dev/null)" = "$name.$snap.tar" ] && has_log "indexed $name.$snap.tar"; then
  ok "M08-30 5 the mark names the request at work, whatever stood at its name"
else
  fail "M08-30 5 the mark at work (rc=$rc, log: $(cat "$c/log"))"
fi
no_process "an idle run stopped by SIGTERM"

new_case
gapped "$index"
mkdir "$index/.at-work.tmp"
: >"$index/.at-work.tmp/inner"
chmod 0500 "$index/.at-work.tmp"
request
before="$(cd "$index" && cksum "${name}"_v*)"
run --once "$spool" "$index"
chmod 0700 "$index/.at-work.tmp"
if [ "$rc" -eq 0 ] && has_log "index_failed $name.$snap.tar status=mark" && [ "$(calls)" -eq 0 ] &&
  [ -z "$(ls -A "$spool")" ] && [ ! -e "$index/.staging" ] && [ "$(cd "$index" && cksum "${name}"_v*)" = "$before" ]; then
  ok "M08-30 5 a mark that cannot be written: status=mark, and the tool does not run"
else
  fail "M08-30 5 an unwritable mark (rc=$rc, calls=$(calls), log: $(cat "$c/log"))"
fi

new_case
printf 'synthetic archive\n' >"$spool/$name.$snap.tar"
ln -s "$spool" "$c/spool-link"
printf '%s\n' "$name.$snap.tar" >"$index/.at-work"
run --once "$c/spool-link" "$index"
if [ "$rc" -eq 1 ] && [ "$(cat "$c/log")" = "$check_message" ] && [ -f "$spool/$name.$snap.tar" ] &&
  [ "$(cat "$index/.at-work")" = "$name.$snap.tar" ]; then
  ok "M08-30 5 behind a linked spool nothing is dropped and the mark stays"
else
  fail "M08-30 5 a linked spool with a mark (rc=$rc, log: $(cat "$c/log"))"
fi

new_case
printf 'synthetic archive\n' >"$spool/$name.$snap.tar"
mkdir "$c/real-index"
printf '%s\n' "$name.$snap.tar" >"$c/real-index/.at-work"
rmdir "$index"
ln -s "$c/real-index" "$index"
run --once "$spool" "$index"
if [ "$rc" -eq 1 ] && has_log "the index is not a directory" && [ -f "$spool/$name.$snap.tar" ] &&
  [ "$(cat "$c/real-index/.at-work")" = "$name.$snap.tar" ]; then
  ok "M08-30 5 behind a linked index no mark is read: the request and the mark stay"
else
  fail "M08-30 5 a linked index with a mark (rc=$rc, log: $(cat "$c/log"))"
fi

new_case
mkdir "$index/.at-work"
: >"$index/.at-work/inner"
chmod 0500 "$index/.at-work"
request
run --once "$spool" "$index"
chmod 0700 "$index/.at-work"
if [ "$rc" -eq 1 ] && [ "$(cat "$c/log")" = "zoekt-indexer: could not remove the mark" ] && [ "$(calls)" -eq 0 ] &&
  [ -f "$spool/$name.$snap.tar" ]; then
  ok "M08-30 5 a mark that cannot be removed ends the script with one line"
else
  fail "M08-30 5 a mark that stays (rc=$rc, log: $(cat "$c/log"))"
fi

if [ "$failures" -ne 0 ]; then
  echo "test-zoekt-indexer: $failures failure(s)" >&2
  exit 1
fi
echo "test-zoekt-indexer: ok ($shell)"
