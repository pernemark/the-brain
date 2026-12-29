#!/usr/bin/env bash
# Fail unless every `uses:` in the YAML files under .github/ (or the directory given) names a local
# path, or an action at a full commit id (40 hex digits) with its version in a comment:
#   uses: owner/repo@<40 hex>  # v1
# A tag or a branch can be moved by whoever controls it, a commit cannot (M01-12). Any other way of
# writing a `uses` key is refused too, and so is finding none (fail closed). No network.
set -euo pipefail

dir="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/.github}"

# A `uses` key, however it is written; a full comment line is not one.
key='(^|[[:space:]{,-])["'\'']?uses["'\'']?[[:space:]]*:'
# The explicit key (`? uses`, its value on a later line), with a tag or an anchor before it or not,
# and a `uses` alone on its line (below a `?` of its own).
explicit='\?[[:space:]]+([!&][^[:space:]]*[[:space:]]+)*["'\'']?uses["'\'']?([[:space:],}]|$)'
alone='^[[:space:]]*(-[[:space:]]+)?([!&][^[:space:]]*[[:space:]]+)*["'\'']?uses["'\'']?[[:space:]]*(#.*)?$'
comment='^[[:space:]]*#'
start='^[[:space:]]*(-[[:space:]]+)?uses: '
local_path="$start"'\./[^[:space:]#]*([[:space:]]+#.*)?$'
pinned="$start"'[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)+@[0-9a-f]{40}[[:space:]]+# v[0-9]+(\.[0-9]+)*$'

files="$(find "$dir" -name '*.yml' -o -name '*.yaml' | sort)"
seen=0
bad=0
while IFS= read -r file; do
  [ -n "$file" ] || continue
  number=0
  while IFS= read -r line || [ -n "$line" ]; do
    number=$((number + 1))
    line="${line%$'\r'}"
    [[ "$line" =~ $comment ]] && continue
    [[ "$line" =~ $key || "$line" =~ $explicit || "$line" =~ $alone ]] || continue
    seen=$((seen + 1))
    if ! [[ "$line" =~ $local_path || "$line" =~ $pinned ]]; then
      echo "unpinned action: $file:$number: $line" >&2
      bad=1
    fi
  done <"$file"
done <<<"$files"

if [ "$seen" -eq 0 ]; then
  echo "check-pinned-actions: no 'uses:' found under $dir" >&2
  exit 1
fi
exit "$bad"
