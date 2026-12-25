#!/usr/bin/env bash
# Download container images before they are needed, with three tries (M12-88). A connection that
# breaks in the middle of a download must not make a CI run red. This script can only download: the
# word `pull` stands in it and no caller can name another command, so that nothing else (a start, a
# health check, a test) is ever tried again.
#   scripts/dev/pull-images.sh [OPTION VALUE]... SERVICE...   # images of Compose services that are missing
#   scripts/dev/pull-images.sh --image NAME                   # one image by name, if it is not there
# The options are Compose's -p, --project-name, -f, --file, --profile and --project-directory, each
# followed by its value. An image that is there is not asked for again, so no network is needed then.
# Each try has at most 4 minutes; the tries are 5 and 20 seconds apart, and what one has downloaded
# stays. After the third the script ends with the code of that try, below Docker's own message.
# Nothing is written to standard output (test-services.sh: its caller evaluates it).
set -euo pipefail

usage() {
  echo "pull-images: $1" >&2
  echo "usage: pull-images.sh [-p NAME] [-f FILE] [--profile NAME] [--project-directory DIR] SERVICE... | --image NAME" >&2
  exit 2
}

image=""
options=()
services=()
if [ "${1:-}" = --image ]; then
  [ "$#" -eq 2 ] && [[ "$2" =~ ^[A-Za-z0-9][A-Za-z0-9._/:@-]*$ ]] || usage "--image takes one image name"
  image="$2"
else
  while [ "$#" -gt 0 ]; do
    case "$1" in
      -p | --project-name | -f | --file | --profile | --project-directory)
        [ "$#" -ge 2 ] && [ "${#services[@]}" -eq 0 ] || usage "$1 needs a value and stands before the services"
        options+=("$1" "$2")
        shift 2
        ;;
      *)
        [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] || usage "unknown option or service name: $1"
        services+=("$1")
        shift
        ;;
    esac
  done
  [ "${#services[@]}" -gt 0 ] || usage "name at least one service"
fi

# The one thing that is ever tried again.
download() {
  if [ -n "$image" ]; then
    timeout --kill-after=10 240 docker pull "$image"
  else
    timeout --kill-after=10 240 docker compose ${options[@]+"${options[@]}"} pull --policy missing "${services[@]}"
  fi </dev/null >&2
}

if [ -n "$image" ] && docker image inspect "$image" >/dev/null 2>&1; then
  echo "pull-images: $image is there" >&2
  exit 0
fi

pauses=(5 20)
for try in 1 2 3; do
  code=0
  download || code=$?
  [ "$code" -ne 0 ] || exit 0
  [ "$try" -lt 3 ] || break
  echo "pull-images: try $try of 3 ended with code $code; try $((try + 1)) of 3 in ${pauses[try - 1]} s" >&2
  sleep "${pauses[try - 1]}"
done
exit "$code"
