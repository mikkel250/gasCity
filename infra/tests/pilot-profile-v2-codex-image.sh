#!/usr/bin/env bash
# The Codex batch image: what the build installs, what it refuses, and that the default build is
# still the Composer image. Offline, fake login, no city and no model:
#   infra/tests/pilot-profile-v2-codex-image.sh CODEX_IMAGE
# CODEX_IMAGE is a local image with the pinned CLI at /opt/codex/codex (the factory-codex target
# of infra/Dockerfile). Builds from HEAD and, like build-image.sh, needs the pinned Option C image.
set -euo pipefail

[[ $# == 1 ]] || { echo "usage: $0 CODEX_IMAGE" >&2; exit 2; }
codex_image=$1
cd "$(git -C "$(dirname -- "$0")" rev-parse --show-toplevel)"
build=infra/pilot-profile/v2/build-image.sh
base=gascity-factory-option-c:composer-pilot-v1
tag=gascity-codex-image-test-$$
version=$(sed -n 's/^codex_version=\([0-9.]*\)$/\1/p' infra/install-tools.sh)
fail() { printf 'FAIL %s\n' "$*" >&2; exit 1; }
cleanup() {
    docker image rm -f "$tag:codex" "$tag:composer" "$tag:refused" "$tag:other-cli" >/dev/null 2>&1 || true
}
trap cleanup EXIT

# inside IMAGE SCRIPT [ARG]. sh -e ignores a failure in "! command" and in all but the last command
# of an && list, so each check in SCRIPT is one plain command.
inside() {
    docker run --rm --network none --pull never --cap-drop ALL --security-opt no-new-privileges:true \
        --entrypoint sh "$1" -ec "$2" _ "${3:-}"
}

# Controls: both images build, and each holds its own profile only.
codex=$(bash "$build" --codex "$codex_image" "$tag:codex") || fail "the Codex image did not build"
composer=$(bash "$build" "$tag:composer") || fail "the default image did not build"
# shellcheck disable=SC2016
inside "$codex" '
    cd /opt/factory
    test "$(jq -r "[.name, .provider.name, .provider.command] | join(\" \")" profiles/active.json)" = \
        "codex-pilot-v1 codex /opt/factory/pilot-workflow/codex-guard"
    cmp -s pilot-workflow/codex-guard pilot-workflow/cursor-guard
    test "$(grep -v "^#" /etc/codex/requirements.toml | tr -s "\n" "|")" = "allowed_model_providers = [\"openai\"]|[mcp_servers]|"
    for path in /opt/codex /etc/codex /opt/codex/* /etc/codex/requirements.toml; do
        test "$(stat -c %u "$path")" = 0
        test ! -w "$path"
    done
    for catalog in /opt/codex/model.json /opt/codex/planner.json; do
        jq -e ".models | length == 1 and .[0].slug == \"gpt-6-luna\" and .[0].tool_mode == \"direct\" and
            .[0].service_tiers == [] and .[0].additional_speed_tiers == []" "$catalog" >/dev/null
    done
    cmp -s /opt/codex/codex_exec.py planner/codex_exec.py
    test "$(id -u)" = 10001
    grep -qx "\.agents/" /opt/factory/pilot/.gitignore
    grep -qx "\[providers.codex\]" city-template/city.toml
    grep -qx "provider = \"codex\"" city-template/agents/pilot-test-author/agent.toml
    grep -qx "provider = \"codex\"" city-template/agents/pilot-implementer/agent.toml
    # The pinned CLI runs as the factory user, through the guard name the profile gives it and no other.
    # The guard compares the path it was started by, so it must be the full one here.
    test "$(/opt/factory/pilot-workflow/codex-guard --version)" = "codex-cli $1"
    if refusal=$(/opt/factory/pilot-workflow/cursor-guard --version 2>&1); then exit 1; fi
    test "$refusal" = "cursor-guard: profile launches codex through another command"
' "$version" || fail "the Codex image is not what codex-pilot-v1 needs"
# shellcheck disable=SC2016
inside "$composer" '
    cd /opt/factory
    test "$(jq -r "[.name, .provider.name, .provider.command] | join(\" \")" profiles/active.json)" = \
        "composer-pilot-v2 cursor /opt/factory/pilot-workflow/cursor-guard"
    test ! -e /opt/codex
    test ! -e pilot-workflow/codex-guard
    test ! -e /etc/codex/requirements.toml
    if grep -rq codex city-template/city.toml city-template/agents pilot/.gitignore; then exit 1; fi
    /opt/factory/pilot-workflow/cursor-guard --version >/dev/null
' || fail "the default image is not the Composer image"

python3 -B infra/tests/codex/planner.py "$codex" || fail "the offline planner call failed"
bash infra/tests/go-in-worker-shells.sh "$codex" "$composer" || fail "a worker shell has no go or gofmt"

# refused REASON SOURCE_IMAGE: the build fails for that reason and tags nothing.
refused() {
    local out
    if out=$(bash "$build" --codex "$2" "$tag:refused" 2>&1); then
        fail "an image was built from $2"
    fi
    [[ $out == *"$1"* ]] || fail "$2 was refused for another reason: $out"
    ! docker image inspect "$tag:refused" >/dev/null 2>&1 || fail "the refused build from $2 left an image"
}
refused 'has no /opt/codex/codex' "$base"
docker build --quiet --network none --pull=false -t "$tag:other-cli" - >/dev/null <<DOCKERFILE
FROM $base AS source
FROM scratch
COPY --from=source /usr/bin/true /opt/codex/codex
DOCKERFILE
refused 'is not the pinned Codex' "$tag:other-cli"
refused 'no local image' "$tag:absent"
refused '--codex needs a CODEX_IMAGE' ''
echo "PASS the Codex image holds codex-pilot-v1 and Codex $version; the default image is still Composer; four sources refused"
