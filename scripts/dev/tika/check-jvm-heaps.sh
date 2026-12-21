#!/bin/sh
# Check the forked parsing JVMs of a Tika server (M04-9). Runs inside the `tika` container (this
# directory is mounted at /etc/tika), POSIX sh, no tools beyond tr, grep, head and cut:
#   sh /etc/tika/check-jvm-heaps.sh [proc-root]      # default /proc
# A forked JVM is any process but PID 1 (the server) and this script whose first argument is a path
# ending in /java. Each one must carry exactly one -Xmx option (on its command line or in an @argfile
# it names) and it must be -Xmx512m; at least one must exist, or the check fails (fail closed). The
# shell running the check, `sh`, never has such a first argument, so it cannot match itself.
set -u
root="${1:-/proc}"
want="-Xmx512m"
count=0
for p in "$root"/[0-9]*; do
  pid="${p##*/}"
  [ "$pid" = 1 ] && continue
  [ "$pid" = "$$" ] && continue
  [ -r "$p/cmdline" ] || continue
  args="$(tr '\0' '\n' <"$p/cmdline")"
  case "$(printf '%s\n' "$args" | head -n 1)" in
    */java) ;;
    *) continue ;;
  esac
  count=$((count + 1))
  heaps="$(printf '%s\n' "$args" | grep '^-Xmx' || true)"
  for f in $(printf '%s\n' "$args" | grep '^@' | cut -c2-); do
    [ -r "$f" ] && heaps="$heaps
$(grep '^-Xmx' "$f" || true)"
  done
  heaps="$(printf '%s\n' "$heaps" | grep -v '^$' || true)"
  if [ "$heaps" != "$want" ]; then
    echo "check-jvm-heaps: forked JVM $pid: heap options are not exactly $want" >&2
    exit 1
  fi
done
if [ "$count" -lt 1 ]; then
  echo "check-jvm-heaps: no forked parsing JVM found" >&2
  exit 1
fi
echo "check-jvm-heaps: $count forked JVM(s), each with $want"
