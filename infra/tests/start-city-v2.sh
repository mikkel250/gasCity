#!/usr/bin/env bash
# How the batch image's start script seeds worker hooks and records the pilot rig. No model:
#   infra/tests/start-city-v2.sh IMAGE
# The pilot must be seeded with its .gitignore, and .beads/config.yaml must be committed and stay
# trackable, or the start is refused. Gas City is a stand-in that registers the rig and exits;
# the installed-* cases of lane-b-batch check the same result on a real city.
set -euo pipefail

if [[ ${1:-} != --inside ]]; then
    [[ $# == 1 ]] || { echo "usage: $0 IMAGE" >&2; exit 2; }
    [[ $(docker image inspect --format '{{json .Config.Cmd}} {{json .Config.Entrypoint}}' "$1") == \
        '["sh","/opt/factory/start-city.sh"] null' ]] || { echo "FAIL the image does not run start-city.sh" >&2; exit 1; }
    for rig in clean ignored blocked; do
        docker run --rm --init --network none --cap-drop ALL --security-opt no-new-privileges:true --pull never \
            --mount "type=bind,source=$(cd "$(dirname "$0")" && pwd)/$(basename "$0"),target=/test.sh,readonly" \
            --entrypoint bash "$1" /test.sh --inside "$rig"
    done
    echo 'PASS start-city.sh seeds and preserves worker hooks and keeps .beads/config.yaml trackable'
    exit
fi

export RIG=$2 pilot=/factory/pilot
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
fail() { printf 'FAIL %s rig: %s\n%s\n' "$RIG" "$*" "$(tail -n 5 "$scratch/log")" >&2; exit 1; }
mkdir "$scratch/bin"
printf '#!/bin/sh\nexit 0\n' > "$scratch/bin/curl"
# `rig add` stages the file itself, as bd init can, so a broken ignore rule would go unnoticed.
cat > "$scratch/bin/gc" <<'EOF'
#!/bin/sh
case "$*" in
    init\ *) mkdir -p /factory/city/.gc ;;
    *'rig list --json') echo '{"rigs": []}' ;;
    *'rig add'*)
        mkdir "$pilot/.beads"
        echo 'synthetic: true' > "$pilot/.beads/config.yaml"
        case $RIG in
            ignored) printf '\n.beads/*\n' >> "$pilot/.gitignore" ;;
            blocked) printf '\n.beads/\n' >> "$pilot/.gitignore" ;;
        esac
        git -C "$pilot" add -f .beads/config.yaml ;;
    'supervisor run') sleep 1 ;;
    register\ *) ;;
    *) echo "unexpected gc $*" >&2; exit 1 ;;
esac
EOF
chmod +x "$scratch/bin/gc" "$scratch/bin/curl"
provider=$(jq -er .provider.name /opt/factory/profiles/active.json)
hooks_seed=/opt/factory/gc-$provider-hooks.json
author=/factory/pilot-seats/test-author/.$provider/hooks.json
implementer=/factory/pilot-seats/implementer/.$provider/hooks.json
if [[ $provider != claude && $RIG == ignored ]]; then
    # An existing volume's hook file must not be overwritten on startup.
    test -s "$hooks_seed"
    { cat "$hooks_seed"; printf '\n'; } > "$scratch/existing-hooks.json"
    mkdir -p "${author%/*}"
    cp "$scratch/existing-hooks.json" "$author"
fi
status=0
PATH=$scratch/bin:$PATH timeout 30 sh /opt/factory/start-city.sh > "$scratch/log" 2>&1 || status=$?

if [[ $RIG == blocked ]]; then
    [[ $status == 1 ]] && grep -Fq 'Cannot verify that .beads/config.yaml is trackable' "$scratch/log" ||
        fail "an untrackable .beads/config.yaml was not refused (exit $status)"
    [[ -e /factory/.pilot-bootstrap-pending ]] || fail 'the refused registration was recorded as finished'
    exit
fi
[[ $status == 0 ]] || fail "start-city.sh exited $status"
if [[ $provider == codex ]]; then
    cmp /opt/factory/gc-codex-config.toml "$HOME/.codex/config.toml" || fail 'missing Codex hook trust'
fi
if [[ $provider != claude ]]; then
    cmp "$hooks_seed" "$implementer" || fail 'implementer hooks were not seeded'
    expected=$hooks_seed
    [[ $RIG != ignored ]] || expected=$scratch/existing-hooks.json
    cmp "$expected" "$author" || fail 'test author hooks were not seeded or preserved'
else
    [[ ! -e /factory/pilot-seats/test-author/.cursor/hooks.json && ! -e /factory/pilot-seats/implementer/.cursor/hooks.json ]] || fail 'worker hooks were seeded for Claude'
fi
[[ ! -e /factory/.pilot-bootstrap-pending ]] || fail 'the registration was left pending'
cd "$pilot"
[[ $(git rev-list --max-parents=0 HEAD) == "$(jq -er .base /opt/factory/pilot-workflow/catalog-v1.json)" ]] ||
    fail 'the seed commit is not the Catalog base'
git ls-files --error-unmatch -- .gitignore .beads/config.yaml > /dev/null 2>&1 || fail 'the rig files are not committed'
[[ -z $(git status --porcelain) ]] || fail 'the pilot checkout is not clean'
seed=/opt/factory/pilot/.gitignore
[[ -s $seed ]] && git show HEAD:.gitignore | cmp -s -n "$(stat -c %s "$seed")" - "$seed" ||
    fail 'the pilot .gitignore was not seeded'
status=0
git check-ignore -q --no-index -- .beads/config.yaml || status=$?
[[ $status == 1 ]] || fail '.beads/config.yaml is ignored'
git check-ignore -q --no-index -- .beads/local-state-probe || fail 'other Beads state is not ignored'
