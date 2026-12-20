#!/usr/bin/env bash
# Fail unless every image reference read from stdin (one per line) is pinned: it has a tag other
# than `latest`, or a `@sha256:<64 hex>` digest. A registry port is not a tag: `host:5000/img` is
# untagged, `host:5000/img:1.2` is tagged. Used by compose-smoke:
#   docker compose config --images | scripts/dev/check-pinned-images.sh
# No input at all fails too (fail closed): an empty list would otherwise pass.
set -euo pipefail

seen=0
bad=0
while IFS= read -r ref || [ -n "$ref" ]; do
  [ -n "$ref" ] || continue
  seen=$((seen + 1))
  # A digest pins the content, whatever the tag part says.
  if [[ "$ref" =~ ^[^@[:space:]]+@sha256:[0-9a-f]{64}$ ]]; then
    continue
  fi
  # Any other "@" is a malformed digest, not a pin.
  if [[ "$ref" == *@* ]]; then
    echo "unpinned image: $ref" >&2
    bad=1
    continue
  fi
  # The tag lives in the last path component only; a ":" before the last "/" is a registry port.
  last="${ref##*/}"
  tag=""
  if [[ "$last" == *:* ]]; then
    tag="${last##*:}"
  fi
  if [ -z "$tag" ] || [ "$tag" = latest ]; then
    echo "unpinned image: $ref" >&2
    bad=1
  fi
done

if [ "$seen" -eq 0 ]; then
  echo "check-pinned-images: no image references on stdin" >&2
  exit 1
fi
exit "$bad"
