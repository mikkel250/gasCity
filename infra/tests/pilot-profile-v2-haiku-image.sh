#!/usr/bin/env bash
# The Haiku batch image: what the build installs, what it refuses, and that the default build is
# still the Composer image. Offline, no city, no login and no model:
#   infra/tests/pilot-profile-v2-haiku-image.sh CLAUDE_IMAGE
# CLAUDE_IMAGE is a local image with the pinned CLI at /opt/claude/claude (the factory-claude target
# of infra/Dockerfile). Builds from HEAD and, like build-image.sh, needs the pinned Option C image.
set -euo pipefail

[[ $# == 1 ]] || { echo "usage: $0 CLAUDE_IMAGE" >&2; exit 2; }
claude_image=$1
cd "$(git -C "$(dirname -- "$0")" rev-parse --show-toplevel)"
build=infra/pilot-profile/v2/build-image.sh
base=gascity-factory-option-c:composer-pilot-v1
tag=gascity-haiku-image-test-$$
version=$(sed -n 's/^claude_version=\([0-9.]*\)$/\1/p' infra/install-tools.sh)
fail() { printf 'FAIL %s\n' "$*" >&2; exit 1; }
cleanup() {
    docker image rm -f "$tag:haiku" "$tag:composer" "$tag:refused" "$tag:other-cli" >/dev/null 2>&1 || true
}
trap cleanup EXIT

# inside IMAGE SCRIPT [ARG]. sh -e ignores a failure in "! command" and in all but the last command
# of an && list, so each check in SCRIPT is one plain command.
inside() {
    docker run --rm --network none --pull never --cap-drop ALL --security-opt no-new-privileges:true \
        --entrypoint sh "$1" -ec "$2" _ "${3:-}"
}

# Controls: both images build, and each holds its own profile only.
haiku=$(bash "$build" --haiku "$claude_image" "$tag:haiku") || fail "the Haiku image did not build"
composer=$(bash "$build" "$tag:composer") || fail "the default image did not build"
# shellcheck disable=SC2016
inside "$haiku" '
    cd /opt/factory
    test "$(jq -r "[.name, .provider.name, .provider.command] | join(\" \")" profiles/active.json)" = \
        "haiku-pilot-v1 claude /opt/factory/pilot-workflow/claude-guard"
    grep -qxF "args = [\"--disallowedTools=Agent,Task,Workflow,Skill\"]" city-template/city.toml
    cmp -s pilot-workflow/claude-guard pilot-workflow/cursor-guard
    test "$CLAUDE_CODE_EFFORT_LEVEL" = low
    test "$DISABLE_AUTOUPDATER" = 1
    test "$(id -u)" = 10001
    grep -qx "\.claude/" /opt/factory/pilot/.gitignore
    grep -qx "\[providers.claude\]" city-template/city.toml
    grep -qx "provider = \"claude\"" city-template/agents/pilot-test-author/agent.toml
    grep -qx "provider = \"claude\"" city-template/agents/pilot-implementer/agent.toml
    # The pinned CLI runs as the factory user, through the guard name the profile gives it and no other.
    # The guard compares the path it was started by, so it must be the full one here.
    test "$(/opt/factory/pilot-workflow/claude-guard --version)" = "$1 (Claude Code)"
    if refusal=$(/opt/factory/pilot-workflow/cursor-guard --version 2>&1); then exit 1; fi
    test "$refusal" = "cursor-guard: profile launches claude through another command"
' "$version" || fail "the Haiku image is not what haiku-pilot-v1 needs"
# shellcheck disable=SC2016
inside "$composer" '
    cd /opt/factory
    test "$(jq -r "[.name, .provider.name, .provider.command] | join(\" \")" profiles/active.json)" = \
        "composer-pilot-v2 cursor /opt/factory/pilot-workflow/cursor-guard"
    test ! -e /opt/claude
    test ! -e pilot-workflow/claude-guard
    test -z "${CLAUDE_CODE_EFFORT_LEVEL+set}"
    if grep -rq claude city-template/city.toml city-template/agents pilot/.gitignore; then exit 1; fi
    /opt/factory/pilot-workflow/cursor-guard --version >/dev/null
' || fail "the default image is not the Composer image"

bash infra/tests/go-in-worker-shells.sh "$haiku" "$composer" || fail "a worker shell has no go or gofmt"

# refused REASON SOURCE_IMAGE: the build fails for that reason and tags nothing.
refused() {
    local out
    if out=$(bash "$build" --haiku "$2" "$tag:refused" 2>&1); then
        fail "an image was built from $2"
    fi
    [[ $out == *"$1"* ]] || fail "$2 was refused for another reason: $out"
    ! docker image inspect "$tag:refused" >/dev/null 2>&1 || fail "the refused build from $2 left an image"
}
refused 'has no /opt/claude/claude' "$base"
docker build --quiet --network none --pull=false -t "$tag:other-cli" - >/dev/null <<DOCKERFILE
FROM $base AS source
FROM scratch
COPY --from=source /usr/bin/true /opt/claude/claude
DOCKERFILE
refused 'is not the pinned Claude Code' "$tag:other-cli"
refused 'no local image' "$tag:absent"
refused '--haiku needs a CLAUDE_IMAGE' ''
echo "PASS the Haiku image holds haiku-pilot-v1 and Claude Code $version; the default image is still Composer; four sources refused"
