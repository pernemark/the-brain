#!/usr/bin/env bash
# Create random development secrets under secrets/ (git-ignored) for the dev Compose stack.
#
# Idempotent: a secret file that already exists is kept, so running it again never rotates a
# password under a running stack. To rotate, delete the file (or the whole directory) and run it
# again. Files are mode 0600 and the directory 0700. Nothing secret is printed.
#
# Never writes through a symlink: if the directory or any target file is a symlink (or is not a
# regular file), the script exits non-zero naming the path, before it writes anything. It does not
# replace the link either. New files are written to a private temporary file in the directory and
# renamed into place, so a link that appears later is replaced, not followed.
set -euo pipefail
umask 077

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
dir="${BRAIN_SECRETS_OUT:-$root/secrets}"
names=(postgres_password s3_access_key s3_secret_key s3_config.json smb_password)

refuse() {
  echo "make-dev-secrets: refusing to use $1: $2" >&2
  exit 1
}

# Check everything first, so a refusal leaves the directory exactly as it was.
if [ -L "$dir" ]; then
  refuse "$dir" "it is a symlink"
fi
if [ -e "$dir" ] && [ ! -d "$dir" ]; then
  refuse "$dir" "it is not a directory"
fi
for name in "${names[@]}"; do
  path="$dir/$name"
  if [ -L "$path" ]; then
    refuse "$path" "it is a symlink"
  fi
  if [ -e "$path" ] && [ ! -f "$path" ]; then
    refuse "$path" "it is not a regular file"
  fi
done

mkdir -p "$dir"
chmod 0700 "$dir"

tmp=""
trap '[ -z "$tmp" ] || rm -f "$tmp"' EXIT

# 32 random alphanumeric characters (URL-safe, so they can sit inside a connection URL).
random_secret() {
  local value
  value="$(LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 32 || true)"
  if [ "${#value}" -ne 32 ]; then
    echo "make-dev-secrets: could not read random bytes" >&2
    exit 1
  fi
  printf '%s' "$value"
}

# install_file <name>: the content on stdin becomes "$dir/<name>", mode 0600, through a temporary
# file created exclusively (mktemp) in the same directory and renamed over the name.
# Called at the end of a pipeline, it runs in a subshell: the EXIT trap above cannot see its `tmp`,
# so an interruption between mktemp and mv can leave a `.tmp.*` file behind. That is harmless in the
# 0700 directory (it is private, git-ignored and not read by anything) and the next run does not use it.
install_file() {
  local path="$dir/$1"
  tmp="$(mktemp "$dir/.tmp.XXXXXX")"
  cat >"$tmp"
  chmod 0600 "$tmp"
  mv -f "$tmp" "$path"
  tmp=""
}

# Create "<name>" with a random value unless it exists; always leave it mode 0600.
ensure_secret() {
  local path="$dir/$1"
  if [ ! -s "$path" ]; then
    random_secret | install_file "$1"
  fi
  chmod 0600 "$path"
}

ensure_secret postgres_password
ensure_secret s3_access_key
ensure_secret s3_secret_key
# The password of the one login account of the Samba stand-in (M04-9).
ensure_secret smb_password

# The S3 store reads its identities from one JSON file. It is derived from the two key files, so
# the three always agree; rewritten on every run (same content when the keys are unchanged).
access_key="$(cat "$dir/s3_access_key")"
secret_key="$(cat "$dir/s3_secret_key")"
printf '{"identities":[{"name":"brain-dev","credentials":[{"accessKey":"%s","secretKey":"%s"}],"actions":["Admin","Read","Write","List","Tagging"]}]}\n' \
  "$access_key" "$secret_key" | install_file s3_config.json

echo "dev secrets ready in ${dir#"$root"/} (mode 0600, directory 0700)"
