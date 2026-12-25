#!/usr/bin/env bash
# End-to-end check of the Git mirror volume on the running dev Compose stack (M08-12 criteria 1 and 2;
# compose-smoke runs it). It talks to the project `docker compose` picks (set COMPOSE_PROJECT_NAME for
# another one) and needs jq on the host. It stops the worker for the last check and starts it again.
#   scripts/dev/smoke-git-mirrors.sh
# The repository it mirrors is SYNTHETIC (brain.testing.fake_git), built and fetched inside the
# `worker` container; nothing reaches a network.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root"

pass() { echo "ok: $*"; }
die() {
  echo "FAIL: $*" >&2
  exit 1
}

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
config="$(docker compose config --format json)"
project="$(jq -r .name <<<"$config")"
volume="${project}_git-mirrors"

# The mirror root as the worker sees it: its own user, group 0, mode 0700 (git-mirrors-init).
uid="$(docker compose exec -T worker id -u)"
found="$(docker compose exec -T worker stat -c '%u %g %a %F' /data/git-mirrors)"
[ "$found" = "$uid 0 700 directory" ] || die "the mirror root in the worker reads '$found'"
pass "the mirror root in the worker is a directory of uid $uid with mode 0700"

# A GitHub-shaped sync through the real store (only the transport is local) creates a mirror there.
docker compose exec -T worker python -c '
import asyncio, os, uuid
from pathlib import Path

from brain.testing.fake_git import local_mirrors, make_repository


async def main():
    mirrors = Path(os.environ["BRAIN_GIT_MIRROR_DIR"])
    assert str(mirrors) == "/data/git-mirrors", mirrors
    remote = Path("/tmp/synthetic-remote.git")
    url = "https://git.example.test/synthetic/repo.git"
    commits = await make_repository(remote, [{b"notes.txt": b"synthetic fixture\n"}])
    source = uuid.uuid4()
    store = local_mirrors(source, mirrors, {url: remote})
    await store.sync("synthetic", url, branches=["main"])
    assert (mirrors / str(source) / "synthetic.git" / "HEAD").is_file()
    assert await store.open("synthetic") is not None
    assert await store.keys() == ("synthetic",)
    await store.remove("synthetic")
    print("mirrored commit", commits[-1])


asyncio.run(main())
' >/dev/null || die "a sync through the real store failed in the worker"
pass "a sync of a synthetic repository through the real store creates a mirror under /data/git-mirrors"

# Only the worker, the console (M13-8) and the request runner (M13-22) have the volume mounted, of all running containers.
mounting="$(docker inspect $(docker ps -q) |
  jq -r --arg v "$volume" '.[] | select(any(.Mounts[]?; .Name == $v)) | .Config.Labels["com.docker.compose.service"]' | sort | paste -sd, -)"
[ "$mounting" = console,request-runner,worker ] || die "the running containers that mount $volume are: ${mounting:-none}"
pass "only the worker, the console and the request runner mount the mirror volume"

# The init's own command, on a test path: a directory is accepted, a link and a file are refused.
command_json="$(jq -c '.services["git-mirrors-init"].command' <<<"$config")"
[ "$(jq -r '.[4]' <<<"$command_json")" = /data/git-mirrors ] || die "the init command is not the expected shape"
# `config` renders a literal $ as $$; the container gets $.
script="$(jq -r '.[2] | gsub("\\$\\$"; "$")' <<<"$command_json")"
image="$(jq -r '.services["git-mirrors-init"].image' <<<"$config")"

# init_on <setup command>: run the setup, then the init script on /tmp/case, as the init service runs.
init_on() {
  docker run --rm --user 0:0 --read-only --tmpfs /tmp --cap-drop ALL --cap-add CHOWN --cap-add FOWNER \
    --security-opt no-new-privileges "$image" \
    /bin/sh -c "$1"'; exec /bin/sh -c "$1" git-mirrors-init /tmp/case 12345' sh "$script"
}
init_on 'mkdir /tmp/case' || die "the init command refuses a plain directory"
pass "the init command accepts a directory"
for case in link file; do
  setup='mkdir /tmp/target; ln -s /tmp/target /tmp/case'
  [ "$case" = link ] || setup='touch /tmp/case'
  status=0
  message="$(init_on "$setup" 2>&1)" || status=$?
  [ "$status" = 1 ] || die "the init command on a $case exits $status, not 1"
  case "$message" in
    *"the mirror root is not a directory"*) ;;
    *) die "the init command on a $case fails for another reason: $message" ;;
  esac
  pass "the init command refuses a $case with exit 1"
done

# In Compose, a failing init keeps the worker from starting: the same command on a file.
jq -c '{services: {"git-mirrors-init": {command: (.services["git-mirrors-init"].command | .[4] = "/etc/passwd")}}}' \
  <<<"$config" >"$work/refuse.yaml"
docker compose rm -sf worker git-mirrors-init >/dev/null
if COMPOSE_FILE="${COMPOSE_FILE:-compose.yaml}:$work/refuse.yaml" docker compose up -d --no-build worker >"$work/up.log" 2>&1; then
  die "the worker started although git-mirrors-init was given a file"
fi
id="$(docker compose ps -aq git-mirrors-init)"
[ -n "$id" ] && [ "$(docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$id")" = "exited 1" ] ||
  die "git-mirrors-init did not exit 1: $(tail -n 5 "$work/up.log")"
id="$(docker compose ps -aq worker)"
if [ -n "$id" ]; then
  [ "$(docker inspect -f '{{.State.Status}}' "$id")" = created ] || die "the worker was started"
fi
pass "git-mirrors-init exits 1 and the worker does not start"

docker compose up -d --no-build --wait --wait-timeout 300 worker >"$work/up.log" 2>&1 ||
  die "the worker does not start again: $(tail -n 5 "$work/up.log")"
pass "the worker starts again with the committed configuration"

echo "smoke-git-mirrors: ok"
