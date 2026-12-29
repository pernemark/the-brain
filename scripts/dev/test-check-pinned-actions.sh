#!/usr/bin/env bash
# Tests for check-pinned-actions.sh. Needs nothing but bash.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
check="$here/check-pinned-actions.sh"
sha="$(printf '0123456789%.0s' 1 2 3 4)"
good="      - uses: actions/checkout@$sha  # v4"
failures=0
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

# Each case has a good workflow beside the one under test, so a red result is the line's own.
expect() { # expect pass|fail <line> [<file name>]
  local want="$1" line="$2" name="${3:-second.yml}" got=pass
  rm -rf "$tmp/github"
  mkdir -p "$tmp/github/workflows"
  printf '%s\n' "$good" >"$tmp/github/workflows/first.yml"
  printf '%s\n' "$line" >"$tmp/github/workflows/$name"
  "$check" "$tmp/github" >/dev/null 2>&1 || got=fail
  if [ "$got" != "$want" ]; then
    echo "FAIL: '$line' in $name should $want, got $got" >&2
    failures=$((failures + 1))
  fi
}

expect pass "$good"
expect pass "        uses: actions/setup-python@$sha # v5.6.0"
expect pass "      - uses: owner/repo/sub/dir@$sha  # v1"
expect pass "      - uses: ./.github/actions/local"
expect pass "      # uses: actions/checkout@v4"
expect fail "      - uses: actions/checkout@v4"
expect fail "      - uses: actions/checkout@v4" second.yaml
expect fail "      - uses: actions/checkout@main"
expect fail "      - uses: actions/checkout@${sha:0:7}  # v4"
expect fail "      - uses: actions/checkout@$sha"
expect fail "      - uses: actions/checkout@$sha  # pinned"
expect fail "      - uses: actions/checkout@${sha}0  # v4"
expect fail "      - uses: actions/checkout  # v4"
expect fail "      - uses: docker://alpine:3.20"
expect fail "      - { uses: actions/checkout@v4 }"
expect fail '      - "uses": actions/checkout@v4'
expect fail "      - uses : actions/checkout@v4"
# The explicit key: the value is on a later line.
expect fail $'      - ? uses\n        : actions/checkout@v4'
expect fail $'      - ? uses # the action\n        : actions/checkout@v4'
expect fail $'      - ? "uses"\n        : actions/checkout@v4'
expect fail $'      - ? !!str uses\n        : actions/checkout@v4'
expect fail $'      - ?\n          uses\n        : actions/checkout@v4'
expect fail "      - { ? uses, name: x }"
expect pass "      - run: echo '? user'"

# A nested directory is read; a directory without any `uses:` fails closed, as does a missing one.
mkdir -p "$tmp/github/actions/x"
printf '%s\n' "$good" >"$tmp/github/workflows/second.yml"
printf '    - uses: actions/checkout@v4\n' >"$tmp/github/actions/x/action.yml"
if "$check" "$tmp/github" >/dev/null 2>&1; then
  echo "FAIL: an unpinned composite action passed" >&2
  failures=$((failures + 1))
fi
mkdir "$tmp/empty"
for dir in "$tmp/empty" "$tmp/missing"; do
  if "$check" "$dir" >/dev/null 2>&1; then
    echo "FAIL: $dir passed" >&2
    failures=$((failures + 1))
  fi
done

if [ "$failures" -ne 0 ]; then
  echo "test-check-pinned-actions: $failures failure(s)" >&2
  exit 1
fi
echo "test-check-pinned-actions: ok"
