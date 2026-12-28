#!/bin/bash
# Build the batch factory image from one commit of this repository, offline.
#   infra/pilot-profile/v2/build-image.sh TAG [COMMIT]
# It adds whole files from COMMIT (default HEAD) to the pinned Option C image, then checks that
# the image holds exactly those bytes, root-owned and not writable by workers. Prints the image ID.
set -euo pipefail

base=gascity-factory-option-c:composer-pilot-v1
base_id=sha256:fa60fe64f773243d44c02f219bf87d6c025f07d780c441a621a1e84c6e5d38e9
fail() { printf 'build-image: %s\n' "$*" >&2; exit 1; }

[[ $# == 1 || $# == 2 ]] || fail "usage: build-image.sh TAG [COMMIT]"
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
mkdir "$context/source" "$context/factory"
git -C "$root" archive "$commit" -- infra/experimental/cursor-guard infra/worker-guard.sha256 infra/pilot-workflow \
    infra/bead_judge infra/planner infra/start-city.sh pilot/.gitignore "$v2" profiles/composer-pilot-v2.json |
    tar -xf - -C "$context/source"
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
install -m 0644 profiles/composer-pilot-v2.json "$context/factory/profiles/active.json"
[[ $(find infra/bead_judge infra/planner -type f | wc -l) -eq \
   $(find "$context/factory/bead_judge" "$context/factory/planner" -type f | wc -l) ]] ||
    fail "a file of the judging module was not staged"

cp "$v2/Dockerfile" "$context/Dockerfile"
rm -rf "$context/source"
cd "$context"
docker build --quiet --network none --pull=false --build-arg "BASE=$base" \
    --label "io.gascity.source-commit=$commit" -t "$tag" . >/dev/null
layers() { docker image inspect --format '{{join .RootFS.Layers " "}}' "$1"; }
[[ $(layers "$tag") == "$(layers "$base_id") "* && $(layers "$tag" | wc -w) -eq $(($(layers "$base_id" | wc -w) + 1)) ]] ||
    fail "the image is not the pinned image plus one layer"
# The image must hold the staged bytes, root-owned and closed to group and others for writing.
(cd factory && find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum) > installed.sha256
docker run --rm -i --network none --entrypoint sh "$tag" -ec '
    cd /opt/factory
    cat > /tmp/installed.sha256
    sha256sum -c --quiet /tmp/installed.sha256
    cut -c67- /tmp/installed.sha256 | while IFS= read -r file; do
        test "$(stat -c "%u %g" "$file")" = "0 0" && test -z "$(find "$file" -perm /022)" ||
            { echo "not root-owned or writable by others: $file" >&2; exit 1; }
    done
    test ! -e profiles/composer-pilot-v2.json
' < installed.sha256 || fail "the image does not hold the staged files"
docker image inspect --format '{{.Id}}' "$tag"
