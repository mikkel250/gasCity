#!/usr/bin/env bash
# Render only; never start a service or create a volume.
set -euo pipefail
cd "$(dirname "$0")/../.."
unset COMPOSE_PROJECT_NAME COMPOSE_FILE GASCITY_FACTORY_IMAGE
compose=(docker compose --env-file /dev/null -f compose.yaml)
qualified=sha256:fa60fe64f773243d44c02f219bf87d6c025f07d780c441a621a1e84c6e5d38e9

"${compose[@]}" config --format json | jq -e --arg id "$qualified" '
    .name == "gascity-factory-clean-v1" and .services.city.image == $id and
    .services.city.pull_policy == "never" and (.services.city | has("build") | not) and
    .volumes["city-data"].name == "gascity-factory-clean-v1_city-data" and
    .volumes["city-home"].name == "gascity-factory-clean-v1_city-home"
' >/dev/null
[[ $(GASCITY_FACTORY_IMAGE=local-review:fixture "${compose[@]}" config --images) == local-review:fixture ]]

check_stock() {
    local expected=$1
    shift
    "${compose[@]}" -f infra/compose-bootstrap.yaml "$@" config --format json |
        jq -e --arg p "$expected" '
            .name == $p and .services.city.image == ($p + "-city:latest") and
            .services.city.pull_policy == "never" and .services.city.build.dockerfile == "infra/Dockerfile" and
            .volumes["city-data"].name == ($p + "_city-data") and .volumes["city-home"].name == ($p + "_city-home")
        ' >/dev/null
}
check_stock gascity-stock-bootstrap
check_stock gc-compose-defaults-test -p gc-compose-defaults-test
printf 'Compose defaults and stock isolation passed\n'
