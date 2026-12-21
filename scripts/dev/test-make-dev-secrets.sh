#!/usr/bin/env bash
# Tests for make-dev-secrets.sh in temporary directories (BRAIN_SECRETS_OUT). Needs only bash.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
script="$here/make-dev-secrets.sh"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
failures=0

fail() {
  echo "FAIL: $*" >&2
  failures=$((failures + 1))
}

mode() { stat -c %a "$1" 2>/dev/null || stat -f %Lp "$1"; }

run() { BRAIN_SECRETS_OUT="$1" "$script"; }

files=(postgres_password s3_access_key s3_secret_key s3_config.json smb_password)

# Fresh run: all five files, mode 0600, directory 0700; a second run changes nothing.
out="$work/fresh/secrets"
mkdir -p "$work/fresh"
run "$out" >/dev/null || fail "fresh run failed"
[ "$(mode "$out")" = 700 ] || fail "directory mode is $(mode "$out"), want 700"
for f in "${files[@]}"; do
  [ -f "$out/$f" ] && [ ! -L "$out/$f" ] || fail "$f is not a regular file"
  [ "$(mode "$out/$f")" = 600 ] || fail "$f mode is $(mode "$out/$f"), want 600"
done
[ "$(find "$out" -mindepth 1 | wc -l)" -eq 5 ] || fail "unexpected extra files after a run"
before="$(cd "$out" && cat "${files[@]}" | sha256sum)"
run "$out" >/dev/null || fail "second run failed"
after="$(cd "$out" && cat "${files[@]}" | sha256sum)"
[ "$before" = "$after" ] || fail "a second run changed the files"

# The Samba stand-in's password (M04-9): 32 random alphanumeric characters, newly random per directory.
case "$(cat "$out/smb_password")" in
  *[!A-Za-z0-9]*) fail "smb_password holds a non-alphanumeric character" ;;
esac
[ "$(wc -c <"$out/smb_password")" -eq 32 ] || fail "smb_password is not 32 characters"
mkdir -p "$work/other"
run "$work/other/secrets" >/dev/null || fail "second fresh run failed"
[ "$(cat "$work/other/secrets/smb_password")" != "$(cat "$out/smb_password")" ] || fail "smb_password is not random"

# A deleted file is recreated; the others are kept.
keep="$(cat "$out/s3_access_key")"
rm "$out/postgres_password"
run "$out" >/dev/null || fail "run after deleting a file failed"
[ -s "$out/postgres_password" ] || fail "deleted file was not recreated"
[ "$(cat "$out/s3_access_key")" = "$keep" ] || fail "an existing file was rotated"

# Symlink cases: exit non-zero, name the path, leave the link and its target as they were.
sentinel="sentinel-content-$$"

case_dir_link() {
  local base="$work/dirlink"
  mkdir -p "$base/real"
  echo "$sentinel" >"$base/real/postgres_password"
  ln -s real "$base/secrets"
  if msg="$(run "$base/secrets" 2>&1)"; then fail "symlinked secrets/ was accepted"; fi
  case "$msg" in *"$base/secrets"*) ;; *) fail "message does not name the symlinked directory: $msg" ;; esac
  [ -L "$base/secrets" ] || fail "the directory link was replaced"
  [ "$(cat "$base/real/postgres_password")" = "$sentinel" ] || fail "target of the directory link changed"
  [ "$(find "$base/real" -mindepth 1 | wc -l)" -eq 1 ] || fail "files were written through the directory link"
}

case_file_link() { # <name> <existing|dangling>
  local name="$1" kind="$2" base="$work/link-$1-$2"
  mkdir -p "$base/secrets" "$base/elsewhere"
  chmod 0700 "$base/secrets"
  local target="$base/elsewhere/target"
  if [ "$kind" = existing ]; then echo "$sentinel" >"$target"; fi
  ln -s "$target" "$base/secrets/$name"
  if msg="$(run "$base/secrets" 2>&1)"; then fail "symlinked $name ($kind) was accepted"; fi
  case "$msg" in *"$base/secrets/$name"*) ;; *) fail "message does not name $name ($kind): $msg" ;; esac
  [ -L "$base/secrets/$name" ] || fail "the link $name ($kind) was replaced"
  if [ "$kind" = existing ]; then
    [ "$(cat "$target")" = "$sentinel" ] || fail "target of $name changed"
  else
    [ ! -e "$target" ] || fail "dangling target of $name was created"
  fi
  # Refused before writing anything: the directory holds only the link.
  [ "$(find "$base/secrets" -mindepth 1 | wc -l)" -eq 1 ] || fail "files were written next to the link $name ($kind)"
}

case_dir_link
for name in "${files[@]}"; do
  case_file_link "$name" existing
  case_file_link "$name" dangling
done

# A directory where a file should be is refused too.
mkdir -p "$work/dirfile/secrets/postgres_password"
chmod 0700 "$work/dirfile/secrets"
if run "$work/dirfile/secrets" >/dev/null 2>&1; then fail "a directory named postgres_password was accepted"; fi

if [ "$failures" -ne 0 ]; then
  echo "test-make-dev-secrets: $failures failure(s)" >&2
  exit 1
fi
echo "test-make-dev-secrets: ok"
