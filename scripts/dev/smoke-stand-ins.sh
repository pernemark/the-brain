#!/usr/bin/env bash
# Behaviour checks of the Samba, Tika and Zoekt stand-ins of the running dev Compose stack (M04-9;
# compose-smoke runs it). Run from anywhere; it talks to the project `docker compose` picks (set
# COMPOSE_PROJECT_NAME for another one). Everything is synthetic. The Samba password is only ever
# read from /run/secrets inside the container; it is never an argument, a variable or output.
#   scripts/dev/smoke-stand-ins.sh [samba|tika|zoekt ...]     # default: all three
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root"

pass() { echo "ok: $*"; }
die() {
  echo "FAIL: $*" >&2
  exit 1
}

# --- Samba -------------------------------------------------------------------------------------
# One script run inside the samba container as root. `auth` makes an authentication file in /tmp
# from the secret (or with a wrong password); every client call reads credentials from a file.
samba_script='
set -u
cfg=/etc/samba-dev/smb.conf
umask 077
mk_auth() { # mk_auth <file> <user> <password-or-@secret>
  if [ "$3" = "@secret" ]; then pw="$(cat /run/secrets/smb_password)"; else pw="$3"; fi
  printf "username=%s\npassword=%s\n" "$2" "$pw" >"$1"; unset pw
}
mk_auth /tmp/auth.good brain_test @secret
mk_auth /tmp/auth.bad brain_test wrong-password-0123456789
cli() { smbclient -s "$cfg" "$@" 2>&1; }
ok() { echo "ok: $*"; }
bad() { echo "FAIL: $*" >&2; exit 1; }
# refused <description> <expected status pattern> <command...>: must fail, with a status of the server.
refused() { d="$1"; pat="$2"; shift 2; out="$("$@" 2>&1)" && bad "$d: was accepted"; \
  printf "%s" "$out" | grep -Eq "$pat" || bad "$d: refused for an unexpected reason"; ok "$d"; }

# The test account lists the share, writes a file and reads it back.
cli -L //localhost -A /tmp/auth.good -m SMB3 | grep -q "brain-test" || bad "login did not list the share"
ok "the test account logs in and lists the share"
token="synthetic-$(tr -dc a-z0-9 </dev/urandom | head -c 12)"
echo "$token" >/tmp/up.txt
cli //localhost/brain-test -A /tmp/auth.good -c "put /tmp/up.txt synthetic.txt" | grep -q "putting file" || bad "write failed"
cli //localhost/brain-test -A /tmp/auth.good -c "get synthetic.txt /tmp/down.txt" >/dev/null
[ "$(cat /tmp/down.txt)" = "$token" ] || bad "file read back differs"
ok "the test account writes a synthetic file and reads it back"

refused "a wrong password is refused" NT_STATUS_LOGON_FAILURE \
  smbclient -s "$cfg" //localhost/brain-test -A /tmp/auth.bad -c ls
refused "an anonymous session is refused" "NT_STATUS_ACCESS_DENIED|NT_STATUS_LOGON_FAILURE" \
  smbclient -s "$cfg" //localhost/brain-test -N -c ls
refused "anonymous listing is refused" "NT_STATUS_ACCESS_DENIED|NT_STATUS_LOGON_FAILURE" \
  smbclient -s "$cfg" -L //localhost -N
refused "a guest session is refused" "NT_STATUS_LOGON_FAILURE|NT_STATUS_ACCESS_DENIED" \
  smbclient -s "$cfg" //localhost/brain-test -U "guest%" -c ls
refused "an account without a password entry cannot log in" "NT_STATUS_LOGON_FAILURE" \
  smbclient -s "$cfg" //localhost/brain-test -U "fs-user-a%wrong-password-0123456789" -c ls
refused "an SMB1 client is refused" "No compatible protocol|NT_STATUS_INVALID_NETWORK_RESPONSE|NT_STATUS_CONNECTION_DISCONNECTED|NT_STATUS_NOT_SUPPORTED" \
  smbclient -s "$cfg" //localhost/brain-test -A /tmp/auth.good -m NT1 --option="client min protocol=NT1" -c ls

# An NT ACL entry for a synthetic group is set and read back unchanged, twice (stored, not computed).
cacls() { smbcacls -s "$cfg" //localhost/brain-test synthetic.txt -A /tmp/auth.good "$@" 2>&1; }
cacls -a "ACL:fs-group-x:ALLOWED/0x0/READ" >/dev/null
cacls | grep -q "^ACL:Unix Group.fs-group-x:ALLOWED/0x0/READ$" || bad "the ACL entry was not read back"
cacls | grep -q "^ACL:Unix Group.fs-group-x:ALLOWED/0x0/READ$" || bad "the ACL entry did not persist"
cacls | grep -q "fs-group-y" && bad "an ACL entry that was never set is present"
ok "an NT ACL entry for a synthetic group is set and read back unchanged"
'

smoke_samba() {
  docker compose exec -T samba sh -c "$samba_script"
}

# --- Tika --------------------------------------------------------------------------------------
# Tika publishes no port and is in a closed network (M07-17): it is asked from the worker, which is
# in that network too.
smoke_tika() {
  local expect
  expect="Apache Tika $(docker compose config --format json | jq -r '.services.tika.image | split(":")[-1]')"
  docker compose exec -T -e "EXPECT=$expect" worker python - <<'PY' || die "Tika does not behave as it must"
import os
import httpx

client = httpx.Client(base_url="http://tika:9998", trust_env=False, timeout=30)
expect = os.environ["EXPECT"]
assert client.get("/version").text == expect, "Tika /version is not the pinned version"
print(f"ok: Tika /version answers {expect} (the pinned version)")
text = client.put(
    "/tika",
    content=b"<html><body><p>synthetic tika check 4242</p></body></html>",
    headers={"Content-Type": "text/html", "Accept": "text/plain"},
)
assert "synthetic tika check 4242" in text.text, "PUT /tika did not return the text"
print("ok: PUT /tika returns the text of a synthetic document")
# Nothing that makes Tika fetch a URL or read a path is on: no /pipes endpoint, no fetch headers.
code = client.put("/pipes", content=b"").status_code
assert code == 404, f"/pipes answers {code}, not 404"
for header, value in (
    ("fileUrl", "file:///etc/hostname"),
    ("fetcherName", "fsf"),
    ("fetchKey", "/etc/hostname"),
):
    code = client.put("/tika", content=b"", headers={header: value, "Accept": "text/plain"}).status_code
    assert code != 200, f"Tika honoured the {header} header"
print("ok: Tika has no /pipes and honours no fetch header")
PY
  # The forked parsing JVM has exactly -Xmx512m (tika/check-jvm-heaps.sh looks only at processes whose
  # first argument is a path to java, fails if there are none, and cannot match its own shell); the
  # server process (PID 1) has the 256 MiB heap from JDK_JAVA_OPTIONS.
  docker compose exec -T tika sh /etc/tika/check-jvm-heaps.sh || die "Tika's forked JVM does not have -Xmx512m"
  docker compose exec -T tika sh -c '
    tr "\0" "\n" </proc/1/environ | grep -qx "JDK_JAVA_OPTIONS=-Xmx256m" || { echo "the server has no -Xmx256m" >&2; exit 1; }
  ' || die "Tika's server heap is not 256 MiB"
  pass "Tika: child JVM -Xmx512m, server JDK_JAVA_OPTIONS -Xmx256m"
}

# --- Zoekt -------------------------------------------------------------------------------------
smoke_zoekt() {
  local port work id absent i result
  port="$(docker compose port zoekt 6070 | head -n 1 | sed 's/.*://')"
  work="$(mktemp -d)"
  # shellcheck disable=SC2064
  trap "rm -rf '$work'" RETURN
  id="zk$(LC_ALL=C tr -dc 'a-z0-9' </dev/urandom | head -c 16 || true)"
  absent="zq$(LC_ALL=C tr -dc 'a-z0-9' </dev/urandom | head -c 16 || true)"
  git init -q "$work/repo"
  printf 'synthetic file with the identifier %s inside\n' "$id" >"$work/repo/notes.txt"
  git -C "$work/repo" add notes.txt
  git -C "$work/repo" -c user.name=synthetic -c user.email=synthetic@example.invalid commit -q -m 'synthetic commit'
  chmod -R a+rX "$work"
  docker compose --profile tools run --rm --no-deps -v "$work/repo:/repos/synthetic:ro" zoekt-index \
    zoekt-git-index -index /data/index /repos/synthetic >/dev/null 2>&1 || die "zoekt-index failed"
  search() { # search <identifier>: the JSON result of the web server's search API
    curl -fsS -m 10 -X POST -H 'Content-Type: application/json' \
      -d "{\"Q\":\"$1\",\"Opts\":{}}" "http://127.0.0.1:$port/api/search"
  }
  # The web server picks up a new shard within a few seconds.
  for i in $(seq 1 30); do
    result="$(search "$id")"
    [ "$(printf '%s' "$result" | jq '.Result.FileCount // 0')" -ge 1 ] && break
    sleep 1
  done
  [ "$(printf '%s' "$result" | jq -r '[.Result.Files[]?.FileName] | join(",")')" = notes.txt ] ||
    die "the search did not find the identifier in notes.txt"
  pass "Zoekt finds a synthetic identifier in its file through the published port"
  result="$(search "$absent")"
  [ "$(printf '%s' "$result" | jq '.Result.FileCount // 0')" -eq 0 ] || die "a search for an absent identifier found something"
  pass "Zoekt finds nothing for an identifier that is not there"
}

targets=("$@")
[ "${#targets[@]}" -gt 0 ] || targets=(samba tika zoekt)
for t in "${targets[@]}"; do
  case "$t" in
    samba) smoke_samba ;;
    tika) smoke_tika ;;
    zoekt) smoke_zoekt ;;
    *)
      echo "usage: smoke-stand-ins.sh [samba|tika|zoekt ...]" >&2
      exit 2
      ;;
  esac
done
