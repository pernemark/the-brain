#!/usr/bin/env bash
# Create random development secrets under secrets/ (git-ignored) for the dev Compose stack.
#
# Idempotent: a secret file that already exists is kept, so running it again never rotates a
# password under a running stack. To rotate, delete the file (or the whole directory) and run it
# again; not operator_mcp_token and caller_tokens (below), and a service that runs keeps what it had until it is started again. Files are mode 0600 and the directory 0700. Nothing secret is printed.
#
# Two files stay empty: caller_tokens (M10-19) and operator_mcp_token (M13-23). Without a token the operator MCP server refuses every
# request, and only a person switches it on, by writing one into that file. This script never writes into it.
# DO NOT ROTATE IT BY DELETING IT: a console that runs keeps the deleted file, and the old token works, until
# `docker compose restart console`. Write a new token into the file, or empty it, in place
# (docs/developer-commands.md, "Operator MCP server").
#
# For the stack's OpenSearch (M08-17) it makes, with openssl, a password, a synthetic CA certificate
# and a server certificate with its key. These four files are 0444: the OpenSearch image runs as its
# own user and must read them; the 0700 directory keeps other users of this machine out. The CA's
# private key is made in a private temporary directory outside secrets/, signs this one certificate
# and is removed before the script ends. The three certificate files are one set: a set that is
# complete, verifies against its CA, has the stack's three names, matches its key and lasts 30 days
# more is kept; otherwise all three are made again.
#
# Never writes through a symlink: if the directory or any target file is a symlink (or is not a
# regular file), the script exits non-zero naming the path, before it writes anything. It does not
# replace the link either. New files are written to a private temporary file in the directory and
# renamed into place, so a link that appears later is replaced, not followed.
set -euo pipefail
umask 077

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
dir="${BRAIN_SECRETS_OUT:-$root/secrets}"
names=(postgres_password s3_access_key s3_secret_key s3_config.json smb_password operator_token operator_mcp_token
  caller_tokens opensearch_password opensearch_ca.pem opensearch_server.pem opensearch_server_key.pem)
certificate_days=365
renew_seconds=$((30 * 24 * 3600))

refuse() {
  echo "make-dev-secrets: refusing to use $1: $2" >&2
  exit 1
}

# Check everything first, so a refusal leaves the directory exactly as it was.
if [ -L "$dir" ]; then
  refuse "$dir" "it is a symlink"
fi
if [ -e "$dir" ] && [ ! -d "$dir" ]; then
  refuse "$dir" "it is not a directory"
fi
for name in "${names[@]}"; do
  path="$dir/$name"
  if [ -L "$path" ]; then
    refuse "$path" "it is a symlink"
  fi
  if [ -e "$path" ] && [ ! -f "$path" ]; then
    refuse "$path" "it is not a regular file"
  fi
done

mkdir -p "$dir"
chmod 0700 "$dir"

tmp=""
private="" # holds the CA's private key while the certificates are made
cleanup() {
  [ -z "$tmp" ] || rm -f "$tmp"
  [ -z "$private" ] || rm -rf "$private"
}
trap cleanup EXIT

# 32 random alphanumeric characters (URL-safe, so they can sit inside a connection URL).
random_secret() {
  local value
  value="$(LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 32 || true)"
  if [ "${#value}" -ne 32 ]; then
    echo "make-dev-secrets: could not read random bytes" >&2
    exit 1
  fi
  printf '%s' "$value"
}

# install_file <name> [mode]: the content on stdin becomes "$dir/<name>", mode 0600 unless given, through a temporary
# file created exclusively (mktemp) in the same directory and renamed over the name.
# Called at the end of a pipeline, it runs in a subshell: the EXIT trap above cannot see its `tmp`,
# so an interruption between mktemp and mv can leave a `.tmp.*` file behind. That is harmless in the
# 0700 directory (it is private, git-ignored and not read by anything) and the next run does not use it.
install_file() {
  local path="$dir/$1"
  tmp="$(mktemp "$dir/.tmp.XXXXXX")"
  cat >"$tmp"
  chmod "${2:-0600}" "$tmp"
  mv -f "$tmp" "$path"
  tmp=""
}

# Create "<name>" with a random value unless it exists; always leave it mode 0600.
ensure_secret() {
  local path="$dir/$1"
  if [ ! -s "$path" ]; then
    random_secret | install_file "$1"
  fi
  chmod 0600 "$path"
}

# Create "<name>" empty unless it exists, and never write into one that does, also when it appears just now:
# with `noclobber` the shell makes the file itself or fails. Always leave it mode 0600.
ensure_empty() {
  local path="$dir/$1"
  if [ ! -e "$path" ]; then
    (set -o noclobber && : >"$path")
  fi
  chmod 0600 "$path"
}

# make_certificates: the CA certificate, the server certificate and its key in "$private". Fails, with
# nothing of openssl's output shown, if openssl fails or the result is not a usable set.
make_certificates() {
  cat >"$private/openssl.cnf" <<'CONF'
[req]
distinguished_name = name
prompt = no
[name]
CN = opensearch
[ca]
basicConstraints = critical, CA:TRUE, pathlen:0
keyUsage = critical, keyCertSign
subjectKeyIdentifier = hash
[server]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = DNS:opensearch, DNS:localhost, IP:127.0.0.1
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
CONF
  {
    openssl req -x509 -config "$private/openssl.cnf" -extensions ca -newkey rsa:2048 -nodes -sha256 \
      -days "$certificate_days" -subj "/CN=Synthetic development CA" \
      -keyout "$private/ca_key.pem" -out "$private/opensearch_ca.pem" &&
      openssl req -new -config "$private/openssl.cnf" -newkey rsa:2048 -nodes -sha256 \
        -keyout "$private/opensearch_server_key.pem" -out "$private/server.csr" &&
      openssl x509 -req -sha256 -days "$certificate_days" -in "$private/server.csr" \
        -CA "$private/opensearch_ca.pem" -CAkey "$private/ca_key.pem" \
        -set_serial "0x$(openssl rand -hex 8)" -extfile "$private/openssl.cnf" -extensions server \
        -out "$private/opensearch_server.pem"
  } >/dev/null 2>&1 && usable_set "$private"
}

# usable_set <directory>: its three certificate files are one set that can stay in use.
usable_set() {
  local ca="$1/opensearch_ca.pem" cert="$1/opensearch_server.pem" key="$1/opensearch_server_key.pem"
  local file public names_line
  for file in "$ca" "$cert" "$key"; do
    [ -s "$file" ] || return 1
  done
  openssl x509 -in "$ca" -noout -checkend "$renew_seconds" >/dev/null 2>&1 || return 1
  openssl x509 -in "$cert" -noout -checkend "$renew_seconds" >/dev/null 2>&1 || return 1
  openssl verify -purpose sslserver -CAfile "$ca" "$cert" >/dev/null 2>&1 || return 1
  names_line="$(openssl x509 -in "$cert" -noout -text 2>/dev/null | grep -A1 'Subject Alternative Name' | tail -n 1 | tr -d ' ')"
  [ "$names_line" = "DNS:opensearch,DNS:localhost,IPAddress:127.0.0.1" ] || return 1
  # An unreadable key gives an empty value, which is no match.
  public="$(openssl pkey -in "$key" -pubout 2>/dev/null)" || return 1
  [ -n "$public" ] && [ "$public" = "$(openssl x509 -in "$cert" -noout -pubkey 2>/dev/null)" ]
}

# Keep a usable set; otherwise make the three files again. They are installed only once the whole new
# set is made and checked, so a failure of openssl leaves what was there.
ensure_certificates() {
  local name
  if ! usable_set "$dir"; then
    private="$(mktemp -d "${TMPDIR:-/tmp}/brain-dev-ca.XXXXXX")"
    if ! make_certificates; then
      echo "make-dev-secrets: openssl could not make the OpenSearch certificates" >&2
      exit 1
    fi
    rm -f "${private:?}/ca_key.pem"
    for name in opensearch_ca.pem opensearch_server.pem opensearch_server_key.pem; do
      install_file "$name" 0444 <"$private/$name"
    done
    rm -rf "${private:?}"
    private=""
    echo "made new OpenSearch certificates; a running stack needs:" \
      "docker compose up -d --force-recreate opensearch worker brain"
  fi
  chmod 0444 "$dir/opensearch_ca.pem" "$dir/opensearch_server.pem" "$dir/opensearch_server_key.pem"
}

ensure_secret postgres_password
ensure_secret s3_access_key
ensure_secret s3_secret_key
# The password of the one login account of the Samba stand-in (M04-9).
ensure_secret smb_password
# What signs the operator in to the console (M13-8). After a new one: docker compose restart console.
ensure_secret operator_token
# What an MCP client signs in with at the operator MCP server (M13-23): empty, so nobody can, until a person
# writes a token into it (docs/developer-commands.md, "Operator MCP server").
ensure_empty operator_mcp_token
# Who may call the read API and the MCP server (M10-19): digests of tokens. Empty, so nobody may, until a person
# writes a line into it (docs/developer-commands.md, "Callers of the read API").
ensure_empty caller_tokens

# The S3 store reads its identities from one JSON file. It is derived from the two key files, so
# the three always agree; rewritten on every run (same content when the keys are unchanged).
access_key="$(cat "$dir/s3_access_key")"
secret_key="$(cat "$dir/s3_secret_key")"
printf '{"identities":[{"name":"brain-dev","credentials":[{"accessKey":"%s","secretKey":"%s"}],"actions":["Admin","Read","Write","List","Tagging"]}]}\n' \
  "$access_key" "$secret_key" | install_file s3_config.json

# The password of the user `admin` of the stack's OpenSearch. The fixed ending adds a special character
# to the letters and digits, as OpenSearch's own rule for passwords wants.
if [ ! -s "$dir/opensearch_password" ]; then
  { random_secret && printf '%s' '-Aa1'; } | install_file opensearch_password 0444
fi
chmod 0444 "$dir/opensearch_password"
ensure_certificates

echo "dev secrets ready in ${dir#"$root"/} (mode 0600, the opensearch_* files 0444, directory 0700)"
if [ -s "$dir/operator_mcp_token" ]; then
  echo "operator_mcp_token has content: a token for the operator MCP server"
else
  # What a running console holds is not known here: its mount is still the file that was there at its start.
  echo "operator_mcp_token is empty: no token for the operator MCP server. If it was deleted or replaced while the console ran, the old token still works until: docker compose restart console"
fi
