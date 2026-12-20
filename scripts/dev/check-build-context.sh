#!/usr/bin/env bash
# Prove that the Docker build context holds only what .dockerignore allows, and no secrets.
# Plants sentinel files (secrets/<random> and .env.<random>; it never touches an existing file),
# builds scripts/dev/context-probe.Dockerfile with the repository's own .dockerignore, exports the
# resulting context to a temporary directory and fails if a sentinel, or any top-level entry
# outside the allow-list, is present. Run from the repository root; removes what it planted.
#
# The probe Dockerfile has no ignore file of its own, so Docker reads the root .dockerignore: the
# same rules as `docker build .`.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root"

allowed=(pyproject.toml uv.lock README.md src migrations)
tag="sentinel-$$-$RANDOM"
planted=()
made_dirs=()
out="$(mktemp -d)"

cleanup() {
  local f d
  for f in ${planted[@]+"${planted[@]}"}; do rm -f "$f"; done
  for d in ${made_dirs[@]+"${made_dirs[@]}"}; do rmdir "$d" 2>/dev/null || true; done
  rm -rf "$out"
}
trap cleanup EXIT

plant() { # plant <path>: create an empty sentinel file, remembering what to remove
  local path="$1" parent
  parent="$(dirname "$path")"
  if [ ! -d "$parent" ]; then
    mkdir -p "$parent"
    made_dirs+=("$parent")
  fi
  : >"$path"
  planted+=("$path")
}

plant "secrets/$tag"
plant ".env.$tag"

docker build --quiet -f scripts/dev/context-probe.Dockerfile --output "type=local,dest=$out" . >/dev/null

bad=0
if [ -n "$(find "$out" \( -name "$tag" -o -name ".env" -o -name ".env.*" \) -print -quit)" ]; then
  echo "check-build-context: a secrets or .env sentinel reached the build context" >&2
  bad=1
fi
for entry in "$out/context"/* "$out/context"/.[!.]*; do
  [ -e "$entry" ] || continue
  name="$(basename "$entry")"
  found=0
  for a in "${allowed[@]}"; do [ "$name" = "$a" ] && found=1; done
  if [ "$found" -eq 0 ]; then
    echo "check-build-context: unexpected top-level entry in the build context: $name" >&2
    bad=1
  fi
done
for a in "${allowed[@]}"; do
  [ -e "$out/context/$a" ] || { echo "check-build-context: $a is missing from the build context" >&2; bad=1; }
done

[ "$bad" -eq 0 ] || exit 1
echo "check-build-context: ok (context holds only: ${allowed[*]})"
