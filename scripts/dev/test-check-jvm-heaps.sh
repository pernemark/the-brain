#!/usr/bin/env bash
# Tests for tika/check-jvm-heaps.sh on a fake /proc tree (M04-9). No Docker needed.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
check="$here/tika/check-jvm-heaps.sh"
failures=0
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

# proc <name> <pid>=<arg>\n<arg>... : a fake process tree; each argument is one NUL-terminated word.
fake_proc() { # fake_proc <dir> <pid> <arg>...
  local dir="$1" pid="$2"
  shift 2
  mkdir -p "$dir/$pid"
  printf '%s\0' "$@" >"$dir/$pid/cmdline"
}
expect() { # expect pass|fail <description> <proc-root>
  local want="$1" what="$2" got=pass
  sh "$check" "$3" >/dev/null 2>&1 || got=fail
  if [ "$got" != "$want" ]; then
    echo "FAIL: $what: should $want, got $got" >&2
    failures=$((failures + 1))
  fi
}
new() { rm -rf "$work/p"; mkdir -p "$work/p"; }
server() { fake_proc "$work/p" 1 java -Dx=y -cp 'a:b' org.example.Server -c /etc/tika/tika-config.json; }
child() { fake_proc "$work/p" "$1" /usr/lib/jvm/java-25-openjdk-amd64/bin/java @/nonexistent/jvm-args.txt -Djava.awt.headless=true -Xms64m "${@:2}" org.example.PipesServer; }
checker() { fake_proc "$work/p" 99 sh -c 'tr x y | grep -e -Xmx512m'; } # the searcher's own argv carries the text

new; server; child 30 -Xmx512m
expect pass "one child with -Xmx512m" "$work/p"
new; server; child 30 -Xmx512m; child 31 -Xmx512m
expect pass "two children with -Xmx512m" "$work/p"
new; server; child 30 -Xmx512m; checker
expect pass "a shell whose argv mentions -Xmx512m is not a child" "$work/p"

new; server; child 30 -Xmx2g
expect fail "the child has -Xmx2g" "$work/p"
new; server; child 30 -Xmx7777m
expect fail "the child has -Xmx7777m" "$work/p"
new; server; child 30 -Xmx512m -Xmx2g
expect fail "the child has a second, larger -Xmx" "$work/p"
new; server; child 30
expect fail "the child has no -Xmx" "$work/p"
new; server; child 30 -Xmx512m; child 31 -Xmx1g
expect fail "one of two children is over" "$work/p"
new; server; checker
expect fail "no child at all, only a shell with the text in its argv" "$work/p"
new; server
expect fail "no child at all" "$work/p"
new; server; fake_proc "$work/p" 40 java -Xmx512m -cp x Other
expect fail "a JVM started as bare 'java' (not a path to java) is not a child, so no child" "$work/p"
new
expect fail "an empty proc tree" "$work/p"
# The heap option in an @argfile counts.
new; server; printf -- '-Xmx2g\n' >"$work/argfile"
fake_proc "$work/p" 30 /usr/bin/java "@$work/argfile" -Xmx512m
expect fail "an -Xmx2g in the argfile of the child" "$work/p"

if [ "$failures" -ne 0 ]; then
  echo "test-check-jvm-heaps: $failures failure(s)" >&2
  exit 1
fi
echo "test-check-jvm-heaps: ok"
