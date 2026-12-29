# The commands of the guide for the operator MCP server (docs/developer-commands.md, "Operator MCP
# server"), for the two scripts of the stack that switch it on: smoke-operator-mcp.sh and
# smoke-operator-journey.sh source this file. Sourced, not run.
# shellcheck shell=bash

# --- the commands of the guide --------------------------------------------------------------------

# Each command stands on a line of its own, as in the guide: the test compares the lines.
token_on() {
  openssl rand -hex 32 >secrets/operator_mcp_token
}
token_off() {
  truncate -s 0 secrets/operator_mcp_token
}
identity_add() {
  BRAIN_UID=$(id -u) docker compose run --rm --no-deps operator-mcp-identity
}
identity_show() {
  BRAIN_UID=$(id -u) docker compose run --rm --no-deps operator-mcp-identity python -m brain.operations.operator_identity show operator-mcp
}
identity_disable() {
  BRAIN_UID=$(id -u) docker compose run --rm --no-deps operator-mcp-identity python -m brain.operations.operator_identity disable operator-mcp
}
identity_enable() {
  BRAIN_UID=$(id -u) docker compose run --rm --no-deps operator-mcp-identity python -m brain.operations.operator_identity enable operator-mcp
}
restart() { # after a file was put in the place of the token's
  docker compose restart console
}

# --- end of the commands of the guide -------------------------------------------------------------
