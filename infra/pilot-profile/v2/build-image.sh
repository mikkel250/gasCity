#!/bin/bash
# Build the batch factory image from one commit of this repository, offline.
#   infra/pilot-profile/v2/build-image.sh TAG [COMMIT]
#   infra/pilot-profile/v2/build-image.sh --auto TAG [COMMIT]
#   infra/pilot-profile/v2/build-image.sh --luna TAG [COMMIT]
#   infra/pilot-profile/v2/build-image.sh --haiku CLAUDE_IMAGE TAG [COMMIT]
#   infra/pilot-profile/v2/build-image.sh --codex CODEX_IMAGE TAG [COMMIT]
# It adds whole files from COMMIT (default HEAD) to the pinned Option C image, and links to go and gofmt
# in /usr/local/bin, then checks that the image holds exactly those bytes and links, root-owned and not
# writable by workers. Prints the image ID.
# The image runs composer-pilot-v2. With --auto it runs auto-pilot-v1 instead: the same files
# and a city that asks Cursor for Auto. With --luna it runs luna-pilot-v1: the Auto city with GPT-6 Luna
# named instead. With --haiku it runs haiku-pilot-v1 instead: the same files,
# the guard under a second name, a city that routes the two workers to Claude, and the Claude
# Code CLI copied from CLAUDE_IMAGE (a local build of the factory-claude target of infra/Dockerfile)
# and checked against the pin in infra/install-tools.sh.
set -euo pipefail

base=gascity-factory-option-c:composer-pilot-v1
base_id=sha256:fa60fe64f773243d44c02f219bf87d6c025f07d780c441a621a1e84c6e5d38e9
# Without /go/bin, the base image's first entry, where workers can write.
fixed_path=/usr/local/go/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
fail() { printf 'build-image: %s\n' "$*" >&2; exit 1; }

profile=composer-pilot-v2 cli_image=''
if [[ ${1:-} == --auto || ${1:-} == --luna ]]; then
    [[ $# == 2 || $# == 3 ]] || fail "usage: build-image.sh $1 TAG [COMMIT]"
    profile=${1#--}-pilot-v1
    shift
elif [[ ${1:-} == --haiku || ${1:-} == --codex ]]; then
    [[ $# == 3 || $# == 4 ]] || fail "usage: build-image.sh ${1} CLI_IMAGE TAG [COMMIT]"
    if [[ $1 == --haiku ]]; then
        [[ -n $2 ]] || fail "--haiku needs a CLAUDE_IMAGE"
        cli=claude label='Claude Code'
    else
        [[ -n $2 ]] || fail "--codex needs a CODEX_IMAGE"
        cli=codex label=Codex
    fi
    flavor=${1#--} profile=${1#--}-pilot-v1 cli_image=$2
    shift 2
fi
[[ $# == 1 || $# == 2 ]] || fail "usage: build-image.sh [--auto | --luna | --haiku CLAUDE_IMAGE | --codex CODEX_IMAGE] TAG [COMMIT]"
# An empty TAG is an empty argument, and one that starts with "-" is a second or unknown option.
[[ -n $1 && $1 != -* && $cli_image != -* ]] ||
    fail "usage: build-image.sh [--auto | --luna | --haiku CLAUDE_IMAGE | --codex CODEX_IMAGE] TAG [COMMIT]"
tag=$1
root=$(git -C "$(dirname -- "${BASH_SOURCE[0]}")" rev-parse --show-toplevel)
commit=$(git -C "$root" rev-parse --verify --end-of-options "${2:-HEAD}^{commit}")
v2=infra/pilot-profile/v2
# Docker builds from a local image only by tag, so the tag must name the pinned image.
[[ $(docker image inspect --format '{{.Id}}' "$base" 2>/dev/null) == "$base_id" ]] ||
    fail "local tag $base is not the pinned image $base_id"

context=$(mktemp -d)
trap 'rm -rf -- "$context"' EXIT
umask 022
mkdir "$context/source" "$context/factory" "$context/bin"
ln -s /usr/local/go/bin/go /usr/local/go/bin/gofmt "$context/bin/"
git -C "$root" archive "$commit" -- infra/experimental/cursor-guard infra/worker-guard.sha256 infra/pilot-workflow \
    infra/bead_judge infra/planner infra/start-city.sh pilot/.gitignore "$v2" "profiles/$profile.json" \
    infra/install-tools.sh | tar -xf - -C "$context/source"
cd "$context/source"
(cd infra/experimental && grep ' cursor-guard$' ../worker-guard.sha256 | sha256sum -c --quiet -) ||
    fail "cursor-guard does not match infra/worker-guard.sha256"
python3 -I "$v2/render-batch-formulas.py" --check || fail "the batch formulas are not what the generator writes"

# put MODE TARGET_DIRECTORY FILE...
put() {
    local mode=$1 target=$context/factory/$2
    shift 2
    install -d -m 0755 "$target"
    install -m "$mode" "$@" "$target/"
}
# The image starts with this script, which copies the pilot's .gitignore; the pinned image predates both.
put 0644 . infra/start-city.sh
# An older source commit may predate the Cursor hook seed.
if [[ -z $cli_image && -f $v2/gc-cursor-hooks.json ]]; then
    put 0644 . "$v2/gc-cursor-hooks.json"
fi
put 0644 pilot pilot/.gitignore
put 0755 pilot-workflow infra/experimental/cursor-guard infra/pilot-workflow/{batch-stage,check} "$v2"/{pilot-run,pilot-batch}
put 0644 pilot-workflow infra/pilot-workflow/flat-test.go "$v2"/{verification.sh,validate-profile.py}
put 0644 bead_judge infra/bead_judge/*
planner=()
while IFS= read -r file; do
    planner+=("$file")
done < <(find infra/planner -maxdepth 1 -type f)
put 0644 planner "${planner[@]}"
put 0644 planner/specs infra/planner/specs/*
put 0644 pilot-gates/formulas "$v2"/formulas/*.formula.toml
put 0755 pilot-gates/assets/pilot "$v2"/assets/pilot/check-batch
for role in pilot-test-author pilot-implementer; do
    put 0644 "city-template/agents/$role" "$v2/agents/$role/prompt.md"
done
# The one active profile. The guard, the validator and pilot-run all read this path.
install -d -m 0755 "$context/factory/profiles"
install -m 0644 "profiles/$profile.json" "$context/factory/profiles/active.json"
dockerfile=Dockerfile added_layers=2
if [[ $profile == auto-pilot-v1 || $profile == luna-pilot-v1 ]]; then
    put 0644 city-template "$v2/auto/city.toml"
    for role in pilot-test-author pilot-implementer cursor-smoke; do
        put 0644 "city-template/agents/$role" "$v2/auto/agents/$role/agent.toml"
    done
fi
# The Luna city is the Auto city with the model named; the image check below covers the rewritten bytes.
if [[ $profile == luna-pilot-v1 ]]; then
    for file in "$context"/factory/city-template/{city.toml,agents/*/agent.toml}; do
        sed -e 's/model = "auto"/model = "gpt-6-luna-medium"/' \
            -e 's/auto-pilot-v1\. Cursor picks the model\./luna-pilot-v1./' -e 's/Cursor Auto/GPT-6 Luna/' \
            "$file" > "$context/rewritten"
        cat "$context/rewritten" > "$file"
    done
    rm "$context/rewritten"
fi
if [[ -n $cli_image ]]; then
    dockerfile=Dockerfile.$flavor added_layers=3
    install -m 0755 infra/experimental/cursor-guard "$context/factory/pilot-workflow/$cli-guard"
    put 0644 city-template "$v2/$flavor/city.toml"
    for role in pilot-test-author pilot-implementer; do
        put 0644 "city-template/agents/$role" "$v2/$flavor/agents/$role/agent.toml"
    done
    arch=$(docker image inspect --format '{{.Architecture}}' "$base_id")
    pin=$(sed -n "/^    $arch)\$/,/^        ;;\$/s/^        ${cli}_sha=\([0-9a-f]\{64\}\)\$/\1/p" infra/install-tools.sh)
    [[ $pin =~ ^[0-9a-f]{64}$ ]] || fail "infra/install-tools.sh pins no $label checksum for $arch"
    install -d -m 0755 "$context/$cli"
    source_container=$(docker create --pull never --network none "$cli_image" true) || fail "no local image $cli_image"
    docker cp --follow-link "$source_container:/opt/$cli/$cli" "$context/$cli/$cli" >/dev/null || copy_failed=1
    docker rm "$source_container" >/dev/null
    [[ -z ${copy_failed:-} ]] || fail "$cli_image has no /opt/$cli/$cli"
    [[ $(sha256sum < "$context/$cli/$cli") == "$pin  -" ]] || fail "/opt/$cli/$cli in $cli_image is not the pinned $label for $arch"
    chmod 0755 "$context/$cli/$cli"
    if [[ $cli == claude ]]; then
        printf '\n\n# Skills Gas City writes for a Claude Code worker\n.claude/\n' >> "$context/factory/pilot/.gitignore"
    else
        added_layers=4
        install -m 0644 infra/planner/codex_exec.py "$context/codex/codex_exec.py"
        printf '\n\n# Skills Gas City writes for a Codex worker\n.agents/\n' >> "$context/factory/pilot/.gitignore"
        install -m 0644 "$v2/codex/hooks.json" "$context/factory/gc-codex-hooks.json"
        install -m 0644 "$v2/codex/config.toml" "$context/factory/gc-codex-config.toml"
        install -m 0644 "$v2/codex/requirements.toml" "$context/requirements.toml"
        # Never run the source image. Read only the verified CLI's own bundled catalog, offline.
        # With another model listed the TUI uses it for titles; code mode also offers MCP tools.
        docker run --rm --network none --pull never --entrypoint /opt/codex/codex \
            -v "$context/codex:/opt/codex:ro" "$base_id" debug models --bundled |
            jq -e '{models:[.models[] | select(.slug == "gpt-6-luna") | .tool_mode="direct" |
                .supports_search_tool=false | .default_service_tier="default" | .service_tiers=[] |
                .additional_speed_tiers=[]]} | select(.models | length == 1)' > "$context/codex/model.json"
        jq -e '.models[] |= (.apply_patch_tool_type=null | .experimental_supported_tools=[])' \
            "$context/codex/model.json" > "$context/codex/planner.json"
    fi
fi
[[ $(find infra/bead_judge infra/planner -type f | wc -l) -eq \
   $(find "$context/factory/bead_judge" "$context/factory/planner" -type f | wc -l) ]] ||
    fail "a file of the judging module was not staged"

# Checked before the build, which moves the tag: an older commit's recipe doesn't add the links or set the PATH.
grep -Fxq 'COPY bin/ /usr/local/bin/' "$v2/$dockerfile" ||
    fail "commit $commit predates the go links; build it with its own build-image.sh"
grep -Fxq "ENV PATH=$fixed_path" "$v2/$dockerfile" ||
    fail "commit $commit predates the fixed PATH; its image would run programs that workers plant in /go/bin"
cp "$v2/$dockerfile" "$context/Dockerfile"
rm -rf "$context/source"
cd "$context"
docker build --quiet --network none --pull=false --build-arg "BASE=$base" \
    --label "io.gascity.source-commit=$commit" -t "$tag" . >/dev/null
layers() { docker image inspect --format '{{join .RootFS.Layers " "}}' "$1"; }
[[ $(layers "$tag") == "$(layers "$base_id") "* &&
   $(layers "$tag" | wc -w) -eq $(($(layers "$base_id" | wc -w) + added_layers)) ]] ||
    fail "the image is not the pinned image plus $added_layers layer(s)"
# The image must hold the staged bytes, root-owned and closed to group and others for writing.
(cd factory && find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum) > installed.sha256
if [[ -n $cli_image ]]; then
    sha256sum "$cli"/* | sed 's|  |  /opt/|' >> installed.sha256
    if [[ $cli == codex ]]; then
        sha256sum requirements.toml | sed 's|  |  /etc/codex/|' >> installed.sha256
    fi
fi
docker run --rm -i --network none --entrypoint sh "$tag" -ec '
    cd /opt/factory
    cat > /tmp/installed.sha256
    sha256sum -c --quiet /tmp/installed.sha256
    cut -c67- /tmp/installed.sha256 | while IFS= read -r file; do
        test "$(stat -c "%u %g" "$file")" = "0 0" && test -z "$(find "$file" -perm /022)" ||
            { echo "not root-owned or writable by others: $file" >&2; exit 1; }
    done
    # /usr/local/bin holds the tools of the pinned image and the two links, and nothing else.
    test "$(LC_ALL=C ls -A /usr/local/bin | tr "\n" " ")" = "bd cursor-agent dolt gc go gofmt pilot-run "
    test "$(stat -c "%u %g %a" /usr/local/bin)" = "0 0 755"
    for tool in go gofmt; do
        test "$(readlink "/usr/local/bin/$tool")" = "/usr/local/go/bin/$tool"
        test "$(stat -c "%u %g" "/usr/local/bin/$tool")" = "0 0"
    done
    test ! -e "profiles/$1.json"
    test "$PATH" = "$2"
    # Only the Haiku image holds the Claude CLI, its guard name and its effort.
    if [ "$1" = haiku-pilot-v1 ]; then
        test "$CLAUDE_CODE_EFFORT_LEVEL" = low && test "$DISABLE_AUTOUPDATER" = 1
    else
        test ! -e /opt/claude && test ! -e pilot-workflow/claude-guard && test -z "${CLAUDE_CODE_EFFORT_LEVEL+set}"
    fi
' _ "$profile" "$fixed_path" < installed.sha256 || fail "the image does not hold the staged files, links and PATH"
docker image inspect --format '{{.Id}}' "$tag"
