#!/usr/bin/env bash
# Prove that the Docker build context holds only what .dockerignore allows, and no secrets.
# Plants sentinel files (never over an existing file): secrets/<random>, .env.<random>, .env.local,
# <random>.pem at the top level, src/d-<random>/.env, src/d-<random>/key.pem and
# migrations/secrets/<random>; builds scripts/dev/context-probe.Dockerfile with the repository's own
# .dockerignore, exports the resulting context to a temporary directory and fails if a sentinel, or
# any top-level entry outside the allow-list, is present. Run from the repository root; removes what
# it planted.
#
# The probe Dockerfile must have no ignore file of its own: BuildKit would prefer
# context-probe.Dockerfile.dockerignore to the root .dockerignore and the check would test other
# rules, so the check fails if that file exists.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root"

if [ -e scripts/dev/context-probe.Dockerfile.dockerignore ] || [ -L scripts/dev/context-probe.Dockerfile.dockerignore ]; then
  echo "check-build-context: scripts/dev/context-probe.Dockerfile.dockerignore must not exist (it would replace the root .dockerignore)" >&2
  exit 1
fi

allowed=(pyproject.toml uv.lock README.md src migrations)
tag="sentinel-$$-$RANDOM"
planted=()
made_dirs=()
out="$(mktemp -d)"

cleanup() {
  local f d
  for f in ${planted[@]+"${planted[@]}"}; do rm -f "$f"; done
  # Innermost directories first (they were recorded outermost first).
  for ((i = ${#made_dirs[@]} - 1; i >= 0; i--)); do rmdir "${made_dirs[i]}" 2>/dev/null || true; done
  rm -rf "$out"
}
trap cleanup EXIT

plant() { # plant <path>: create an empty sentinel file, remembering what to remove
  local path="$1" parent part="" IFS=/ dir
  if [ -e "$path" ] || [ -L "$path" ]; then
    return 0 # a real file of yours is never touched; it is still checked for in the context
  fi
  parent="$(dirname "$path")"
  # Create each missing directory level separately, so cleanup removes exactly those.
  for dir in $parent; do
    part="${part:+$part/}$dir"
    if [ ! -d "$part" ]; then
      mkdir "$part"
      made_dirs+=("$part")
    fi
  done
  : >"$path"
  planted+=("$path")
}

plant "secrets/$tag"
plant ".env.$tag"
plant ".env.local"
plant "$tag.pem"
plant "src/d-$tag/.env"
plant "src/d-$tag/key.pem"
plant "migrations/secrets/$tag"

docker build --quiet -f scripts/dev/context-probe.Dockerfile --output "type=local,dest=$out" . >/dev/null

bad=0
leaked="$(find "$out" -type f \( -name "$tag" -o -name ".env" -o -name ".env.*" -o -name "*.pem" \) -print | sed "s|^$out/context/||")"
if [ -n "$leaked" ]; then
  echo "check-build-context: secret-like files reached the build context:" >&2
  printf '%s\n' "$leaked" | sed 's/^/  /' >&2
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
