#!/usr/bin/env bash
# Tests for check-pinned-images.sh. Needs nothing but bash.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
check="$here/check-pinned-images.sh"
digest="sha256:$(printf '0123456789abcdef%.0s' 1 2 3 4)"
failures=0

expect() { # expect pass|fail <image>
  local want="$1" ref="$2" got=pass
  printf '%s\n' "$ref" | "$check" >/dev/null 2>&1 || got=fail
  if [ "$got" != "$want" ]; then
    echo "FAIL: '$ref' should $want, got $got" >&2
    failures=$((failures + 1))
  fi
}

expect pass postgres:16.16-bookworm
expect pass opensearchproject/opensearch:3.10.1
expect pass registry.example:5000/team/img:1.2
expect pass "name@$digest"
expect pass "registry.example:5000/team/img@$digest"
expect pass "name:1.2@$digest"
expect fail latest
expect fail postgres
expect fail postgres:latest
expect fail opensearchproject/opensearch
expect fail localhost:5000/img
expect fail registry.example:5000/team/img
expect fail registry.example:5000/team/img:latest
expect fail "name@sha256:abc"
expect fail "name@$digest-extra"
expect fail "img:"

# A mixed list fails as a whole; an empty list fails closed.
if printf 'postgres:16.16-bookworm\nlocalhost:5000/img\n' | "$check" >/dev/null 2>&1; then
  echo "FAIL: a list with one unpinned image passed" >&2
  failures=$((failures + 1))
fi
if printf '' | "$check" >/dev/null 2>&1; then
  echo "FAIL: an empty list passed" >&2
  failures=$((failures + 1))
fi

if [ "$failures" -ne 0 ]; then
  echo "test-check-pinned-images: $failures failure(s)" >&2
  exit 1
fi
echo "test-check-pinned-images: ok"
