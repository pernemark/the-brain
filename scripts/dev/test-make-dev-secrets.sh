#!/usr/bin/env bash
# Tests for make-dev-secrets.sh in temporary directories (BRAIN_SECRETS_OUT). Needs bash and openssl.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
script="$here/make-dev-secrets.sh"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
failures=0

fail() {
  echo "FAIL: $*" >&2
  failures=$((failures + 1))
}

mode() { stat -c %a "$1" 2>/dev/null || stat -f %Lp "$1"; }

# Every run has its own TMPDIR, so what it leaves there is seen.
scratch="$work/tmp"
mkdir "$scratch"
run() { TMPDIR="$scratch" BRAIN_SECRETS_OUT="$1" "$script"; }

private_files=(postgres_password s3_access_key s3_secret_key s3_config.json smb_password operator_token operator_mcp_token caller_tokens)
certificates=(opensearch_ca.pem opensearch_server.pem opensearch_server_key.pem)
readable_files=(opensearch_password "${certificates[@]}")
files=("${private_files[@]}" "${readable_files[@]}")

# Fresh run: exactly these files, eight 0600 (M13-23, M10-19) and four 0444 (M08-17), directory 0700; a second run
# changes nothing.
out="$work/fresh/secrets"
mkdir -p "$work/fresh"
run "$out" >/dev/null || fail "fresh run failed"
[ "$(mode "$out")" = 700 ] || fail "directory mode is $(mode "$out"), want 700"
for f in "${files[@]}"; do
  [ -f "$out/$f" ] && [ ! -L "$out/$f" ] || fail "$f is not a regular file"
  want=600
  case "$f" in opensearch_*) want=444 ;; esac
  [ "$(mode "$out/$f")" = "$want" ] || fail "$f mode is $(mode "$out/$f"), want $want"
done
[ "$(find "$out" -type f -perm 0600 | wc -l)" -eq 8 ] || fail "not eight files are 0600"
[ "$(find "$out" -type f -perm 0444 | wc -l)" -eq 4 ] || fail "not four files are 0444"
[ "$(find "$out" -mindepth 1 | wc -l)" -eq "${#files[@]}" ] || fail "unexpected extra files after a run"
[ -z "$(ls -A "$scratch")" ] || fail "a run left something in the temporary directory"
before="$(cd "$out" && cat "${files[@]}" | sha256sum)"
run "$out" >/dev/null || fail "second run failed"
after="$(cd "$out" && cat "${files[@]}" | sha256sum)"
[ "$before" = "$after" ] || fail "a second run changed the files"

# The OpenSearch files (M08-17).
[[ "$(cat "$out/opensearch_password")" =~ ^[A-Za-z0-9]{32}-Aa1$ ]] || fail "opensearch_password has another shape"

# good_set <directory>: the certificate verifies for the three names and for no other, matches its key,
# and is for a server only; no file of the directory holds the CA's private key.
good_set() {
  local d="$1" ca="$1/opensearch_ca.pem" cert="$1/opensearch_server.pem" file ca_public
  openssl verify -CAfile "$ca" "$cert" >/dev/null 2>&1 || fail "$d: the certificate does not verify"
  openssl verify -purpose sslclient -CAfile "$ca" "$cert" >/dev/null 2>&1 && fail "$d: the certificate is for clients too"
  for name in opensearch localhost; do
    openssl verify -verify_hostname "$name" -CAfile "$ca" "$cert" >/dev/null 2>&1 || fail "$d: not valid for $name"
  done
  openssl verify -verify_ip 127.0.0.1 -CAfile "$ca" "$cert" >/dev/null 2>&1 || fail "$d: not valid for 127.0.0.1"
  for name in example.invalid opensearch.example.invalid opensearch-secure brain; do
    openssl verify -verify_hostname "$name" -CAfile "$ca" "$cert" >/dev/null 2>&1 && fail "$d: valid for $name"
  done
  openssl verify -verify_ip 192.0.2.1 -CAfile "$ca" "$cert" >/dev/null 2>&1 && fail "$d: valid for 192.0.2.1"
  [ "$(openssl x509 -in "$cert" -noout -ext subjectAltName | tail -n 1 | tr -d ' ')" = \
    "DNS:opensearch,DNS:localhost,IPAddress:127.0.0.1" ] || fail "$d: other names in the certificate"
  openssl x509 -in "$cert" -noout -checkend $((364 * 86400)) >/dev/null || fail "$d: the certificate ends within 364 days"
  openssl x509 -in "$cert" -noout -checkend $((366 * 86400)) >/dev/null && fail "$d: the certificate lasts over 366 days"
  [ "$(openssl pkey -in "$d/opensearch_server_key.pem" -pubout)" = "$(openssl x509 -in "$cert" -noout -pubkey)" ] ||
    fail "$d: the key does not match"
  ca_public="$(openssl x509 -in "$ca" -noout -pubkey)"
  while IFS= read -r file; do
    [ "$(openssl pkey -in "$file" -pubout 2>/dev/null </dev/null)" != "$ca_public" ] || fail "$file is the CA's private key"
  done < <(find "$d" -type f)
  [ "$(grep -l 'PRIVATE KEY' -r "$d")" = "$d/opensearch_server_key.pem" ] || fail "$d: another file holds a private key"
  return 0
}
good_set "$out"

# Each broken set is made again as a whole; the password and every other file stay.
others=("${private_files[@]}" opensearch_password)
broken="$work/none"
damaged() { # damaged <name>: a copy of the first run's directory in `broken`
  broken="$work/broken-$1/secrets"
  mkdir -p "$work/broken-$1"
  cp -Rp "$out" "$broken"
}
drop() { rm -f "${broken:?}/${1:?}"; } # drop <file name>: from the broken set
use() { cp -f "$2/$1" "$broken/$1"; } # use <file name> <from>: another file in the broken set
remade() { # remade <description>: `broken` holds the set after the damage; one run must replace it
  local what="$1" before_others after_others name message
  before_others="$(cd "$broken" && cat "${others[@]}" | sha256sum)"
  message="$(run "$broken" 2>&1)" || fail "$what: the run failed"
  case "$message" in
    *"--force-recreate opensearch worker brain"*) ;;
    *) fail "$what: the services to recreate are not named: $message" ;;
  esac
  after_others="$(cd "$broken" && cat "${others[@]}" | sha256sum)"
  [ "$before_others" = "$after_others" ] || fail "$what: another file changed"
  for name in "${certificates[@]}"; do
    [ "$(mode "$broken/$name")" = 444 ] || fail "$what: $name is not 0444"
    if cmp -s "$broken/$name" "$out/$name"; then fail "$what: $name was kept"; fi
  done
  good_set "$broken"
  [ -z "$(ls -A "$scratch")" ] || fail "$what: something is left in the temporary directory"
}
for name in "${certificates[@]}"; do
  damaged "missing-$name"
  drop "$name"
  remade "$name missing"
  damaged "empty-$name"
  cp -f /dev/null "$broken/$name"
  remade "$name empty"
done

# foreign <directory> <days> <names>: a certificate set of a CA of the test, in <directory>.
foreign() {
  mkdir -p "$1"
  printf '%s\n' "subjectAltName=$3" "extendedKeyUsage=serverAuth" >"$1/ext"
  {
    openssl req -x509 -newkey rsa:2048 -nodes -days 365 -subj "/CN=Synthetic other CA" -keyout "$1/ca_key" \
      -out "$1/opensearch_ca.pem"
    openssl req -newkey rsa:2048 -nodes -subj "/CN=opensearch" -keyout "$1/opensearch_server_key.pem" -out "$1/csr"
    openssl x509 -req -days "$2" -in "$1/csr" -CA "$1/opensearch_ca.pem" -CAkey "$1/ca_key" -set_serial 7 \
      -extfile "$1/ext" -out "$1/opensearch_server.pem"
  } 2>/dev/null
}
names="DNS:opensearch,DNS:localhost,IP:127.0.0.1"
foreign "$work/short" 29 "$names"
foreign "$work/fine" 60 "$names"
foreign "$work/names" 60 "DNS:localhost,IP:127.0.0.1"

damaged short
for name in "${certificates[@]}"; do use "$name" "$work/short"; done
remade "a certificate that ends within 30 days"
damaged names
for name in "${certificates[@]}"; do use "$name" "$work/names"; done
remade "a certificate without the name opensearch"
damaged key
use opensearch_server_key.pem "$work/fine"
remade "a key that does not match"
damaged ca
use opensearch_ca.pem "$work/fine"
remade "a CA that did not sign the certificate"
damaged other-ca
use opensearch_server.pem "$work/fine"
use opensearch_server_key.pem "$work/fine"
remade "a certificate and key of another CA"
# The control: the same foreign set, whole and lasting 60 days, is kept.
damaged fine
for name in "${certificates[@]}"; do use "$name" "$work/fine"; done
run "$broken" >/dev/null || fail "the run on a usable set failed"
for name in "${certificates[@]}"; do
  cmp -s "$broken/$name" "$work/fine/$name" || fail "$name of a usable set was replaced"
done

# openssl fails: the script fails, shows nothing openssl wrote, and leaves no part of a new set (an old
# one stays as it was). The stub runs the real openssl until its FAIL_AT-th call that makes something.
real="$(command -v openssl)"
mkdir "$work/bin"
cat >"$work/bin/openssl" <<STUB
#!/usr/bin/env bash
case " \$* " in
  *" req "* | *" -req "*)
    echo x >>"\$COUNT_FILE"
    if [ "\$(wc -l <"\$COUNT_FILE")" -ge "\$FAIL_AT" ]; then
      echo "-----BEGIN PRIVATE KEY----- synthetic-canary"
      echo "-----BEGIN PRIVATE KEY----- synthetic-canary" >&2
      exit 1
    fi
    ;;
esac
exec "$real" "\$@"
STUB
chmod +x "$work/bin/openssl"
for at in 1 2 3; do
  for kind in fresh old; do
    what="openssl failing at call $at ($kind)"
    if [ "$kind" = fresh ]; then
      broken="$work/fail-$at-fresh/secrets"
      mkdir -p "$work/fail-$at-fresh"
    else
      damaged "fail-$at"
      drop opensearch_server_key.pem
    fi
    if message="$(PATH="$work/bin:$PATH" FAIL_AT="$at" COUNT_FILE="$work/count-$at-$kind" run "$broken" 2>&1)"; then
      fail "$what: the script passes"
    fi
    case "$message" in
      *"openssl could not make"*) ;;
      *) fail "$what: another message: $message" ;;
    esac
    case "$message" in *canary* | *"PRIVATE KEY"*) fail "$what: openssl's output is shown" ;; esac
    [ "$(wc -l <"$work/count-$at-$kind")" -eq "$at" ] || fail "$what: openssl did not fail at that call"
    [ -z "$(ls -A "$scratch")" ] || fail "$what: something is left in the temporary directory"
    [ -z "$(find "$broken" -name '.tmp.*')" ] || fail "$what: a temporary file is left"
    [ ! -e "$broken/opensearch_server_key.pem" ] || fail "$what: a key was installed"
    for name in opensearch_ca.pem opensearch_server.pem; do
      if [ "$kind" = fresh ]; then
        [ ! -e "$broken/$name" ] || fail "$what: $name was installed"
      else
        cmp -s "$broken/$name" "$out/$name" || fail "$what: $name changed"
      fi
    done
  done
done

# The Samba stand-in's password (M04-9): 32 random alphanumeric characters, newly random per directory.
case "$(cat "$out/smb_password")" in
  *[!A-Za-z0-9]*) fail "smb_password holds a non-alphanumeric character" ;;
esac
[ "$(wc -c <"$out/smb_password")" -eq 32 ] || fail "smb_password is not 32 characters"
mkdir -p "$work/other"
run "$work/other/secrets" >/dev/null || fail "second fresh run failed"
[ "$(cat "$work/other/secrets/smb_password")" != "$(cat "$out/smb_password")" ] || fail "smb_password is not random"

# The console's operator token (M13-8): a form that the rule of token_form.py accepts (its length and
# its pattern are read from there), random, and new after it was deleted.
rule="$here/../../src/brain/core/token_form.py"
least="$(sed -n 's/^MIN_TOKEN_LENGTH: Final = \([0-9]*\)$/\1/p' "$rule")"
form="$(sed -n 's/^_BEARER_FORM = re.compile(r"\(.*\)")$/\1/p' "$rule")"
[ -n "$least" ] && [ -n "$form" ] || fail "the rule for a token was not found in token_form.py"
token="$(cat "$out/operator_token")"
[ "${#token}" -ge "$least" ] || fail "operator_token is shorter than $least characters"
printf '%s' "$token" | grep -Exq -- "$form" || fail "operator_token has not the form of a bearer token"
[ "$(cat "$work/other/secrets/operator_token")" != "$token" ] || fail "operator_token is not random"
rm "$out/operator_token"
run "$out" >/dev/null || fail "run after deleting operator_token failed"
[ -s "$out/operator_token" ] && [ "$(cat "$out/operator_token")" != "$token" ] || fail "operator_token was not made anew"
[ "$(mode "$out/operator_token")" = 600 ] || fail "the new operator_token is not 0600"

# The operator MCP server's token (M13-23): the script makes the file empty and never fills it, so the
# server stays off until a person writes a token. One that is there stays byte for byte.
mcp="$out/operator_mcp_token"
off="operator_mcp_token is empty: no token for the operator MCP server."
on="operator_mcp_token has content: a token for the operator MCP server"
restart="the old token still works until: docker compose restart console"
[ -f "$mcp" ] && [ ! -s "$mcp" ] || fail "operator_mcp_token is not an empty file after two runs"
said="$(run "$out" 2>&1)" || fail "the run with an empty operator_mcp_token failed"
[ "$(grep -c "operator MCP server" <<<"$said")" -eq 1 ] && grep -qF -- "$off" <<<"$said" || fail "the script does not say in one line that there is no token"
printf 'synthetic-mcp-canary\n\n  x' >"$mcp" # not a form that anything else would leave alone by accident
cp "$mcp" "$work/mcp.before"
chmod 0644 "$mcp"
said="$(run "$out" 2>&1)" || fail "the run with a filled operator_mcp_token failed"
cmp -s "$mcp" "$work/mcp.before" || fail "a filled operator_mcp_token was changed"
[ "$(mode "$mcp")" = 600 ] || fail "a filled operator_mcp_token is $(mode "$mcp"), want 600"
[ "$(grep -c "operator MCP server" <<<"$said")" -eq 1 ] && grep -qF -- "$on" <<<"$said" || fail "the script does not say in one line that there is a token"
[[ "$said" != *canary* ]] || fail "the script prints what operator_mcp_token holds"
rm "$mcp"
said="$(run "$out" 2>&1)" || fail "run after deleting operator_mcp_token failed"
grep -F -- "$off" <<<"$said" | grep -qF -- "$restart" || fail "after a deleted token the script does not say that a running console still takes it"
if grep -qiE "MCP server is off|is refused" <<<"$said"; then fail "the script says more than it knows of a running console"; fi
[ -f "$mcp" ] && [ ! -s "$mcp" ] && [ "$(mode "$mcp")" = 600 ] || fail "a deleted operator_mcp_token is not empty and 0600 again"

# The callers' token digests (M10-19): made empty, never filled, and kept byte for byte.
callers="$out/caller_tokens"
[ -f "$callers" ] && [ ! -s "$callers" ] || fail "caller_tokens is not an empty file"
printf 'synthetic-callers-canary\n\n  x' >"$callers"
cp "$callers" "$work/callers.before"
chmod 0644 "$callers"
said="$(run "$out" 2>&1)" || fail "the run with a filled caller_tokens failed"
cmp -s "$callers" "$work/callers.before" || fail "a filled caller_tokens was changed"
[ "$(mode "$callers")" = 600 ] || fail "a filled caller_tokens is $(mode "$callers"), want 600"
[[ "$said" != *synthetic-callers* ]] || fail "the script prints what caller_tokens holds"

# No value of a file is in what the script prints, on a first run and on a later one.
run "$work/quiet" >"$work/said" 2>&1 || fail "the run for the output failed"
run "$work/quiet" >>"$work/said" 2>&1 || fail "the second run for the output failed"
for name in "${private_files[@]}" opensearch_password; do
  [ -s "$work/quiet/$name" ] || continue
  if grep -qF -f "$work/quiet/$name" "$work/said"; then fail "the script prints the content of $name"; fi
done

# A deleted file is recreated; the others are kept.
keep="$(cat "$out/s3_access_key")"
rm "$out/postgres_password"
run "$out" >/dev/null || fail "run after deleting a file failed"
[ -s "$out/postgres_password" ] || fail "deleted file was not recreated"
[ "$(cat "$out/s3_access_key")" = "$keep" ] || fail "an existing file was rotated"

# Symlink cases: exit non-zero, name the path, leave the link and its target as they were.
sentinel="sentinel-content-$$"

case_dir_link() {
  local base="$work/dirlink"
  mkdir -p "$base/real"
  echo "$sentinel" >"$base/real/postgres_password"
  ln -s real "$base/secrets"
  if msg="$(run "$base/secrets" 2>&1)"; then fail "symlinked secrets/ was accepted"; fi
  case "$msg" in *"$base/secrets"*) ;; *) fail "message does not name the symlinked directory: $msg" ;; esac
  [ -L "$base/secrets" ] || fail "the directory link was replaced"
  [ "$(cat "$base/real/postgres_password")" = "$sentinel" ] || fail "target of the directory link changed"
  [ "$(find "$base/real" -mindepth 1 | wc -l)" -eq 1 ] || fail "files were written through the directory link"
}

case_file_link() { # <name> <existing|dangling>
  local name="$1" kind="$2" base="$work/link-$1-$2"
  mkdir -p "$base/secrets" "$base/elsewhere"
  chmod 0700 "$base/secrets"
  local target="$base/elsewhere/target"
  if [ "$kind" = existing ]; then echo "$sentinel" >"$target"; fi
  ln -s "$target" "$base/secrets/$name"
  if msg="$(run "$base/secrets" 2>&1)"; then fail "symlinked $name ($kind) was accepted"; fi
  case "$msg" in *"$base/secrets/$name"*) ;; *) fail "message does not name $name ($kind): $msg" ;; esac
  [ -L "$base/secrets/$name" ] || fail "the link $name ($kind) was replaced"
  if [ "$kind" = existing ]; then
    [ "$(cat "$target")" = "$sentinel" ] || fail "target of $name changed"
  else
    [ ! -e "$target" ] || fail "dangling target of $name was created"
  fi
  # Refused before writing anything: the directory holds only the link.
  [ "$(find "$base/secrets" -mindepth 1 | wc -l)" -eq 1 ] || fail "files were written next to the link $name ($kind)"
}

case_dir_link
for name in "${files[@]}"; do
  case_file_link "$name" existing
  case_file_link "$name" dangling
done

# A directory where a file should be is refused too, with nothing written.
for name in postgres_password operator_mcp_token caller_tokens; do
  base="$work/dirfile-$name/secrets"
  mkdir -p "$base/$name"
  chmod 0700 "$base"
  if run "$base" >/dev/null 2>&1; then fail "a directory named $name was accepted"; fi
  [ -d "$base/$name" ] && [ "$(find "$base" -mindepth 1 | wc -l)" -eq 1 ] || fail "something changed next to the directory $name"
done

if [ "$failures" -ne 0 ]; then
  echo "test-make-dev-secrets: $failures failure(s)" >&2
  exit 1
fi
echo "test-make-dev-secrets: ok"
