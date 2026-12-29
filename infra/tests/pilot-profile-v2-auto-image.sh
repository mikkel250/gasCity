#!/usr/bin/env bash
# The Auto batch image: what build-image.sh --auto installs, and that the default build is still the
# Composer image. Offline, no city, no login and no model:
#   infra/tests/pilot-profile-v2-auto-image.sh
# Builds from HEAD and, like build-image.sh, needs the pinned Option C image. The validator's check of
# the image against the real Gas City is in the installed-* cases of lane-b-batch.
set -euo pipefail

[[ $# == 0 ]] || { echo "usage: $0" >&2; exit 2; }
cd "$(git -C "$(dirname -- "$0")" rev-parse --show-toplevel)"
build=infra/pilot-profile/v2/build-image.sh
tag=gascity-auto-image-test-$$
fail() { printf 'FAIL %s\n' "$*" >&2; exit 1; }
cleanup() {
    docker image rm -f "$tag:auto" "$tag:composer" >/dev/null 2>&1 || true
}
trap cleanup EXIT

# inside IMAGE SCRIPT. sh -e ignores a failure in "! command" and in all but the last command of an
# && list, so each check in SCRIPT is one plain command.
inside() {
    docker run --rm --network none --pull never --cap-drop ALL --security-opt no-new-privileges:true \
        --entrypoint sh "$1" -ec "$2"
}

auto=$(bash "$build" --auto "$tag:auto") || fail "the Auto image did not build"
composer=$(bash "$build" "$tag:composer") || fail "the default image did not build"
# shellcheck disable=SC2016
inside "$auto" '
    cd /opt/factory
    test "$(jq -r "[.name, .provider.name, .provider.option_defaults.model, .planner.model] | join(\" \")" \
        profiles/active.json)" = "auto-pilot-v1 cursor auto auto"
    grep -qx "option_defaults = { model = \"auto\" }" city-template/city.toml
    grep -qx "model = \"auto\"" city-template/agents/pilot-test-author/agent.toml
    grep -qx "model = \"auto\"" city-template/agents/pilot-implementer/agent.toml
    grep -qx "model = \"auto\"" city-template/agents/cursor-smoke/agent.toml
    if grep -r composer city-template/city.toml city-template/agents/*/agent.toml; then exit 1; fi
    test ! -e /opt/claude
    test ! -e pilot-workflow/claude-guard
    test -z "${CLAUDE_CODE_EFFORT_LEVEL+set}"
' || fail "the Auto image is not what auto-pilot-v1 needs"
# shellcheck disable=SC2016
inside "$composer" '
    cd /opt/factory
    test "$(jq -r "[.name, .provider.option_defaults.model] | join(\" \")" profiles/active.json)" = \
        "composer-pilot-v2 composer-2.5"
    grep -qx "option_defaults = { model = \"composer-2.5\" }" city-template/city.toml
    grep -qx "model = \"composer-2.5\"" city-template/agents/pilot-test-author/agent.toml
    grep -qx "model = \"composer-2.5\"" city-template/agents/pilot-implementer/agent.toml
    grep -qx "model = \"composer-2.5\"" city-template/agents/cursor-smoke/agent.toml
    if grep -rq "\"auto\"" city-template/city.toml city-template/agents; then exit 1; fi
' || fail "the default image is not the Composer image"
echo "PASS the Auto image holds auto-pilot-v1 and asks for Auto everywhere; the default image is still Composer"
