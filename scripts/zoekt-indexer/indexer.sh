#!/bin/sh
# The Zoekt archive indexer over the spool directory (M08-10 decision 3; the spool contract is M08-5
# decision 3). It runs in the pinned Zoekt image (busybox sh) as the `zoekt-indexer` Compose service,
# and under dash in scripts/dev/test-zoekt-indexer.sh. POSIX sh only.
#
#   indexer.sh [--once] SPOOL INDEX   # index requests from SPOOL into INDEX; every 2 s, or one pass
#   indexer.sh --init SPOOL           # the `spool-init` service: chmod 2770, then require 0 0 2770
#
# SPOOL and INDEX do not end in `/`, `/.` or `/..`: behind such an ending a link is followed.
#
# One archive cannot stop the others (M08-30): while the tool works, `<index>/.at-work` names the
# request. An indexer that starts and finds it naming an archive that still waits was killed at that
# archive, and drops it. SIGTERM is an ordinary stop: the tool is ended, the mark removed, exit 143.
#
# The worker writes `<name>.<snapshot>.tar` (an archive to index) and `<name>.delete` (remove that
# repository's shards), each as a dot file renamed into place. Everything in the spool is untrusted
# input: a name reaches a command only after it passed the whole-name check below, and only as one
# quoted argument. Anything else is deleted unprocessed. The output of zoekt-archive-index is
# discarded (it can hold archive paths), and only fixed text with a validated name is logged.
#
# Accepted gap: the link and regular-file checks happen before zoekt-archive-index opens the file,
# and the tool does not open it with O_NOFOLLOW. A swap in between needs write access to the spool,
# which only the worker and the indexer have (compose.yaml, scripts/dev/check-compose-services.sh).
set -u
export LC_ALL=C

# The Zoekt repository name of M08-5 decision 3. `_` cannot occur in it, so the shard glob
# `<name>_v*.zoekt` of one repository never matches another's (`...-r1` against `...-r12`).
NAME_RE='brain-[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}-r[0-9]{1,20}'
# The healthcheck file (compose.yaml); the script tests point it into their temporary directory.
ALIVE="${ZOEKT_INDEXER_ALIVE:-/tmp/indexer-alive}"
# The tool's time in seconds for one archive (M08-30 decision 2). ZOEKT_INDEXER_TIMEOUT is for the
# script tests alone, as ZOEKT_INDEXER_ALIVE: no setting of a deployment.
LIMIT="${ZOEKT_INDEXER_TIMEOUT:-1800}"

usage() {
  echo "usage: indexer.sh [--once] SPOOL INDEX | indexer.sh --init SPOOL" >&2
  exit 2
}

# path_ok <path>: a path argument. `LINK/` and `LINK/.` pass `[ -L ]`, so no such ending is taken.
path_ok() {
  case "$1" in "" | -* | */ | */. | */..) return 1 ;; esac
}

say() { printf 'zoekt-indexer: %s\n' "$1"; }

# Delete one spool entry by its full path, never its target: rm removes a link itself.
drop() { rm -rf -- "$1"; }

# spool-init: the spool is a directory owned by 0:0 with mode 2770, or this fails closed.
init_spool() {
  spool="$1"
  path_ok "$spool" || usage
  if [ -L "$spool" ] || [ ! -d "$spool" ]; then
    echo "zoekt-indexer: the spool is not a directory" >&2
    exit 1
  fi
  if ! chmod 2770 "$spool"; then
    echo "zoekt-indexer: could not set the spool mode" >&2
    exit 1
  fi
  if [ "$(stat -c '%u %g %a %F' "$spool" 2>/dev/null)" != "0 0 2770 directory" ]; then
    echo "zoekt-indexer: the spool is not owned by 0:0 with mode 2770" >&2
    exit 1
  fi
  say "spool ready"
  exit 0
}

# The spool check before every pass: a directory, not a link, writable, no sticky bit, nothing for
# others. Owner, group and mode in Compose are spool-init's and CI's to assert.
spool_ok() {
  [ -d "$SPOOL" ] && [ ! -L "$SPOOL" ] && [ -w "$SPOOL" ] && [ ! -k "$SPOOL" ] || return 1
  mode="$(stat -c %a "$SPOOL" 2>/dev/null)" || return 1
  case "$mode" in
    "" | *[!01234567]*) return 1 ;;
    *0) return 0 ;;
    *) return 1 ;;
  esac
}

# valid_request <entry name>: the whole name is a request of M08-5 decision 3.
valid_request() {
  # Any byte outside [a-z0-9.-] (listed, not a range): this also rules out a newline, so grep
  # below sees exactly one line.
  case "$1" in
    "" | *[!abcdefghijklmnopqrstuvwxyz0123456789.-]*) return 1 ;;
  esac
  printf '%s\n' "$1" | grep -Eqx "${NAME_RE}\\.[0-9a-f]{64}\\.tar" && return 0
  printf '%s\n' "$1" | grep -Eqx "${NAME_RE}\\.delete"
}

# base_of <valid request name>: its repository name.
base_of() {
  case "$1" in
    *.delete) printf '%s' "${1%.delete}" ;;
    *) printf '%s' "${1%.*.tar}" ;;
  esac
}

# wins <a> <b>: request a beats request b (both valid, same repository). The newer modification time
# wins; on a tie a .delete beats a .tar, and of two .tar files the greater name wins.
wins() {
  ta="$(stat -c %Y "$SPOOL/$1" 2>/dev/null)" || return 1
  tb="$(stat -c %Y "$SPOOL/$2" 2>/dev/null)" || return 0
  [ "$ta" -gt "$tb" ] && return 0
  [ "$ta" -lt "$tb" ] && return 1
  case "$1/$2" in
    *.delete/*.delete) return 1 ;;
    *.delete/*) return 0 ;;
    */*.delete) return 1 ;;
  esac
  [ "$(printf '%s\n%s\n' "$1" "$2" | sort | tail -n 1)" = "$1" ] && [ "$1" != "$2" ]
}

# The index must be a directory, not a link, before anything in it is renamed or removed.
require_index() {
  if [ -L "$INDEX" ] || [ ! -d "$INDEX" ]; then
    echo "zoekt-indexer: the index is not a directory" >&2
    exit 1
  fi
}

# Before the first pass: a killed indexer can have left the half-made shard of an archive, with its
# text, in the staging directory, and a .delete or an empty spool never leads to it again. Only
# behind the index check: a linked index directory is not cleared behind. A link of the name is
# removed, never followed. rm's messages hold file names, so none is shown.
clear_staging() {
  require_index
  if ! rm -rf -- "$INDEX/.staging" >/dev/null 2>&1; then
    echo "zoekt-indexer: could not clear the staging directory" >&2
    exit 1
  fi
}

# Only a regular file is read as the mark: it is as untrusted as the spool. Whatever it is, it is
# then removed, and its text is logged only as the name of an archive that waits.
recover() {
  marked=""
  if [ -f "$MARK" ] && [ ! -L "$MARK" ]; then marked="$(head -c 200 -- "$MARK" 2>/dev/null)"; fi
  case "$marked" in
    *.tar)
      if valid_request "$marked" && [ -f "$SPOOL/$marked" ] && [ ! -L "$SPOOL/$marked" ]; then
        drop "$SPOOL/$marked"
        say "index_failed $marked status=killed"
      fi
      ;;
  esac
  if ! rm -rf -- "$MARK" >/dev/null 2>&1; then
    echo "zoekt-indexer: could not remove the mark" >&2
    exit 1
  fi
}

# write_mark <valid request name>: a new file renamed into place. Whatever stands at the mark goes
# first, since mv would move the file into a directory of that name.
write_mark() {
  {
    rm -rf -- "$MARK.tmp" && printf '%s\n' "$1" >"$MARK.tmp" && rm -rf -- "$MARK" && mv -f -- "$MARK.tmp" "$MARK"
  } >/dev/null 2>&1
}

# SIGTERM: end the tool, then the mark. The request stays for the next start. A tool that has not
# ended after five turns gets SIGKILL, so that the stop stays within Compose's 10 s. $! is the tool:
# the image's `timeout` becomes the program it runs.
stop() {
  if [ "$working" = true ]; then
    # $! is set as the tool starts, so a signal at any point after that finds it.
    kill "${!:-}" 2>/dev/null
    turns=0
    while kill -0 "${!:-}" 2>/dev/null && [ "$turns" -lt 5 ]; do
      sleep 1
      turns=$((turns + 1))
    done
    kill -KILL "${!:-}" 2>/dev/null
  fi
  rm -rf -- "$MARK" >/dev/null 2>&1
  exit 143
}

# run_tool <name> <snapshot> <archive>: the tool in the background, and the sign of life while it
# runs. This loop is the script itself: a script that hangs gives none, and a tool that has ended
# ends it. A tool that ignores the SIGTERM of its time-out is killed a minute later. One that cannot
# be killed (a volume that hangs) is waited for, but a minute after that time, counted in turns of
# this loop, no sign is given any more, so that the probe finds the indexer dead. Returns the tool's status (M08-30 decision 3).
run_tool() {
  # The branch is the snapshot too, so that a search can name the snapshot (M08-5): shards of an
  # older one, left by an interrupted replacement, are then never read. One shard at a time, of
  # 50 MB at most, bounds the memory (M08-30 decision 1).
  working=true
  timeout -k 60 "$LIMIT" zoekt-archive-index -incremental=false -disable_ctags -parallelism 1 -shard_limit 50000000 \
    -name "$1" -branch "$2" -commit "$2" -index "$STAGING" "$3" >/dev/null 2>&1 &
  turns=0
  while kill -0 "$!" 2>/dev/null; do
    [ "$turns" -ge $((LIMIT + 60)) ] || touch "$ALIVE"
    turns=$((turns + 1))
    sleep 1
  done
  wait "$!"
  ran=$?
  working=false
  return "$ran"
}

# remove_others <name> <kept>: delete every file <name>_v* of the index (shards, also behind a gap in
# their numbers, .meta and .tmp) but those named in <kept>, which is a blank-separated list.
remove_others() {
  left=0
  for file in "$INDEX/$1"_v*; do
    if [ ! -e "$file" ] && [ ! -L "$file" ]; then continue; fi
    case "$2" in *" ${file##*/} "*) continue ;; esac
    rm -f -- "$file" || left=1
  done
  return "$left"
}

# publish <name>: rename the new shards from the staging directory into the index, then delete
# everything else of the name. With no new shard the index stays as it is.
publish() {
  new=" "
  for shard in "$STAGING/$1"_v*.zoekt; do
    if [ -L "$shard" ] || [ ! -f "$shard" ]; then continue; fi
    file="${shard##*/}"
    # mv would move the shard into a directory of that name instead of failing.
    [ ! -d "$INDEX/$file" ] || return 1
    mv -f -- "$shard" "$INDEX/$file" || return 1
    new="$new$file "
  done
  [ "$new" != " " ] || return 1
  remove_others "$1" "$new"
}

# process <valid request name>: index the archive or remove the shards, then delete the request.
process() {
  req="$1"
  path="$SPOOL/$req"
  # Checked again right before use: a regular file, not a link.
  if [ -L "$path" ] || [ ! -f "$path" ]; then
    drop "$path"
    say "discarded $req"
    return
  fi
  base="$(base_of "$req")"
  require_index
  case "$req" in
    *.delete)
      if remove_others "$base" " "; then
        say "removed $req"
      else
        say "index_failed $req status=remove"
      fi
      drop "$path"
      ;;
    *)
      snapshot="${req%.tar}"
      snapshot="${snapshot##*.}"
      # The tool writes into an empty directory of the index, which the web server does not read;
      # a link of that name is removed, never followed.
      STAGING="$INDEX/.staging"
      if ! rm -rf -- "$STAGING" || ! mkdir -- "$STAGING"; then
        drop "$path"
        say "index_failed $req status=staging"
        return
      fi
      if ! write_mark "$req"; then
        rm -rf -- "$STAGING"
        drop "$path"
        say "index_failed $req status=mark"
        return
      fi
      run_tool "$base" "$snapshot" "$path"
      status=$?
      if [ "$status" -eq 0 ] && ! publish "$base"; then status=publish; fi
      rm -rf -- "$STAGING"
      # Only now: whoever waits for the request to go finds the shards in place.
      drop "$path"
      rm -rf -- "$MARK" >/dev/null 2>&1
      if [ "$status" = 0 ]; then
        say "indexed $req"
      else
        say "index_failed $req status=$status"
      fi
      ;;
  esac
}

one_pass() {
  valid=""
  # 1-4: list with a glob (no dot files), delete links, non-regular files and invalid names.
  for path in "$SPOOL"/*; do
    if [ ! -e "$path" ] && [ ! -L "$path" ]; then continue; fi
    entry="${path##*/}"
    if [ -L "$path" ] || [ ! -f "$path" ]; then
      drop "$SPOOL/$entry"
      say "discarded an entry that is not a regular file"
      continue
    fi
    if ! valid_request "$entry"; then
      drop "$SPOOL/$entry"
      say "discarded an invalid name"
      continue
    fi
    valid="$valid$entry
"
  done

  # 5-6: per repository, the winning request is processed and the others are deleted unprocessed.
  # A valid name has no blank, newline or glob character, so splitting on newlines is exact.
  done_bases=" "
  set -f
  old_ifs="$IFS"
  IFS='
'
  for req in $valid; do
    base="$(base_of "$req")"
    case "$done_bases" in *" $base "*) continue ;; esac
    done_bases="$done_bases$base "
    best="$req"
    for other in $valid; do
      [ "$other" = "$best" ] && continue
      [ "$(base_of "$other")" = "$base" ] || continue
      if wins "$other" "$best"; then best="$other"; fi
    done
    for other in $valid; do
      [ "$other" = "$best" ] && continue
      [ "$(base_of "$other")" = "$base" ] || continue
      drop "$SPOOL/$other"
      say "discarded $other"
    done
    IFS="$old_ifs"
    set +f
    process "$best"
    touch "$ALIVE"
    set -f
    IFS='
'
  done
  IFS="$old_ifs"
  set +f
}

once=false
case "${1:-}" in
  --init)
    [ "$#" -eq 2 ] || usage
    init_spool "$2"
    ;;
  --once)
    once=true
    shift
    ;;
esac
[ "$#" -eq 2 ] || usage
SPOOL="$1"
INDEX="$2"
path_ok "$SPOOL" || usage
path_ok "$INDEX" || usage
MARK="$INDEX/.at-work"
working=false

require_spool() {
  if ! spool_ok; then
    echo "zoekt-indexer: the spool check failed" >&2
    exit 1
  fi
}

clear_staging
# Before the mark: behind a linked spool nothing is dropped, and the mark stays.
require_spool
recover
trap stop TERM
while :; do
  require_spool
  one_pass
  touch "$ALIVE"
  [ "$once" = true ] && exit 0
  sleep 2
done
