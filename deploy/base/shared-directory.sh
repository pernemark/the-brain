#!/bin/sh
# Makes the directory of a shared volume that a process gets (M12-11 decision 5), in an init
# container of every pod that writes in the volume: the root of a volume belongs to root and keeps
# rights for others, and no pod may change it. Safe to run again and beside itself. It ends with
# exit 1 unless the path is a directory, no link, without sticky bit, with no right for others and
# writable for this pod. POSIX sh: it runs in the image of The Brain and in the Zoekt image.
set -eu
export LC_ALL=C

if [ "$#" -ne 1 ]; then
  echo "usage: shared-directory.sh /absolute/directory" >&2
  exit 2
fi
case "$1" in
  /*) dir="$1" ;;
  *)
    echo "usage: shared-directory.sh /absolute/directory" >&2
    exit 2
    ;;
esac

fail() {
  echo "shared-directory: $1" >&2
  exit 1
}

umask 007
if [ ! -e "$dir" ] && [ ! -L "$dir" ]; then
  # Another pod may make it meanwhile. The checks below judge what is there then.
  mkdir "$dir" 2>/dev/null || true
fi
[ ! -L "$dir" ] || fail "it is a link"
[ -d "$dir" ] || fail "it is not a directory"
[ ! -k "$dir" ] || fail "it has the sticky bit"
mode="$(stat -c %a "$dir")" || fail "its mode cannot be read"
case "$mode" in
  *0) ;;
  *) fail "others have a right on it" ;;
esac
[ -w "$dir" ] || fail "this process cannot write in it"
# Only where the parent gave no setgid bit: the group of new files is then the directory's.
if [ "$mode" = 770 ] && [ -O "$dir" ]; then
  chmod 2770 "$dir" || fail "its mode cannot be set"
fi
