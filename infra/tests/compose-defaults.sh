#!/usr/bin/env bash
# Render only; never start a service or create a volume.
set -euo pipefail
cd "$(dirname "$0")/../.."
unset COMPOSE_PROJECT_NAME COMPOSE_FILE GASCITY_FACTORY_IMAGE CLAUDE_CODE_OAUTH_TOKEN
compose=(docker compose --env-file /dev/null -f compose.yaml)
live=gascity-factory-auto-v3
root=$(pwd -P)
qualified=sha256:31f1bfc9c1b33d39e4044aa972587271b5a40dfc21798cb2a91ca49a458630c6

"${compose[@]}" config --format json | jq -e --arg id "$qualified" '
    .name == "gascity-factory-auto-v3" and .services.city.image == $id and
    .services.city.pull_policy == "never" and (.services.city | has("build") | not) and
    .volumes["city-data"].name == "gascity-factory-auto-v3_city-data" and
    .volumes["city-home"].name == "gascity-factory-auto-v3_city-home"
' >/dev/null
[[ $(GASCITY_FACTORY_IMAGE=local-review:fixture "${compose[@]}" config --images) == local-review:fixture ]]

check_stock() {
    local expected=$1
    shift
    "${compose[@]}" -f infra/compose-bootstrap.yaml "$@" config --format json |
        jq -e --arg p "$expected" --arg root "$root" --arg live "$live" '
            .name == $p and .services.city.image == ($p + "-city:latest") and
            .services.city.pull_policy == "never" and .services.city.build.dockerfile == "infra/Dockerfile" and
            .services.city.build.context == $root and
            .volumes["city-data"].name == ($p + "_city-data") and .volumes["city-home"].name == ($p + "_city-home") and
            ([.volumes[].name] | all(startswith($live + "_") | not))
        ' >/dev/null
}
check_stock gascity-stock-bootstrap
# The supported stock invocation must override even a live project in the caller's environment.
COMPOSE_PROJECT_NAME=$live check_stock gascity-stock-bootstrap -p gascity-stock-bootstrap

# The Claude login: only the Haiku overlay takes it, from the caller, and without one it refuses to render or start.
login=(-f infra/compose-qualified.yaml -f infra/compose-claude-login.yaml config --format json)
CLAUDE_CODE_OAUTH_TOKEN=fake-login GASCITY_FACTORY_IMAGE=local-review:fixture "${compose[@]}" "${login[@]}" |
    jq -e '.services.city.environment == {CLAUDE_CODE_OAUTH_TOKEN: "fake-login"}' >/dev/null
for stack in "" "-f infra/compose-qualified.yaml"; do
    # shellcheck disable=SC2086 # A list of options.
    CLAUDE_CODE_OAUTH_TOKEN=fake-login GASCITY_FACTORY_IMAGE=local-review:fixture "${compose[@]}" $stack \
        config --format json | jq -e '.services.city | .environment == null and .command == null' >/dev/null
done
login_refused() {
    local message
    if message=$(env "$@" GASCITY_FACTORY_IMAGE=local-review:fixture "${compose[@]}" "${login[@]}" 2>&1); then
        echo "the login overlay rendered without a token: $*" >&2; return 1
    fi
    grep -Fq 'required variable CLAUDE_CODE_OAUTH_TOKEN is missing a value' <<<"$message"
}
login_refused -u CLAUDE_CODE_OAUTH_TOKEN
login_refused CLAUDE_CODE_OAUTH_TOKEN=
printf 'Compose defaults, stock isolation and the login overlay passed\n'
