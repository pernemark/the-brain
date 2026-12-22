#!/usr/bin/env bash
# `docker compose config` of this repository with every profile, the input of the Compose checks
# (M08-12): a service under any profile is rendered, so it is checked. CI and the documented commands
# use this script, and test-compose-config.sh holds it to that. Arguments go to `config`; set
# COMPOSE_FILE to render other files.
#   scripts/dev/compose-config.sh --format json | scripts/dev/check-compose-services.sh
#   scripts/dev/compose-config.sh --images | scripts/dev/check-pinned-images.sh
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
exec docker compose --profile '*' config "$@"
