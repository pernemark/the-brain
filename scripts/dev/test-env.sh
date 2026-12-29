#!/usr/bin/env bash
# Print `export BRAIN_TEST_...=...` lines for the local dev Compose stack (docs/developer-commands.md).
# Values come from secrets/ (scripts/dev/make-dev-secrets.sh). Usage:
#   eval "$(scripts/dev/test-env.sh)" && uv run pytest
# The output contains the dev secrets; use it with eval, never paste it into a log or an issue.
# Also prints the Samba variables (the password only as a FILE path). The two Zoekt variables come
# only from scripts/dev/test-services.sh: the dev stack keeps its index in a named volume. So does
# BRAIN_TEST_TIKA_URL: the stack's Tika is in a closed network and publishes no port (M07-17).
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
dir="${BRAIN_SECRETS_OUT:-$root/secrets}"

read_secret() {
  local path="$dir/$1"
  if [ ! -s "$path" ]; then
    echo "test-env: missing $path; run scripts/dev/make-dev-secrets.sh" >&2
    exit 1
  fi
  # Strip a trailing newline only.
  local value
  value="$(cat "$path")"
  printf '%s' "$value"
}

emit() {
  # printf %q quotes the value so that eval reproduces it exactly.
  printf 'export %s=%q\n' "$1" "$2"
}

# The generated secrets are alphanumeric, so they can sit inside a connection URL unescaped.
postgres_password="$(read_secret postgres_password)"
s3_access_key="$(read_secret s3_access_key)"
s3_secret_key="$(read_secret s3_secret_key)"

emit BRAIN_TEST_DATABASE_URL "postgresql://brain:${postgres_password}@127.0.0.1:5432/brain"
emit BRAIN_TEST_OPENSEARCH_URL "http://127.0.0.1:9200"
emit BRAIN_TEST_S3_ENDPOINT "http://127.0.0.1:8333"
emit BRAIN_TEST_S3_ACCESS_KEY "$s3_access_key"
emit BRAIN_TEST_S3_SECRET_KEY "$s3_secret_key"

# The password of the Samba stand-in stays in its file (the path is printed, never the value).
read_secret smb_password >/dev/null
emit BRAIN_TEST_SMB_HOST "127.0.0.1"
emit BRAIN_TEST_SMB_PORT "${BRAIN_SMB_PORT:-1445}"
emit BRAIN_TEST_SMB_SHARE "brain-test"
emit BRAIN_TEST_SMB_USER "brain_test"
emit BRAIN_TEST_SMB_PASSWORD_FILE "$dir/smb_password"
