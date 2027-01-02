#!/usr/bin/env bash
# What config_sha256 covers in the batch factory image. Offline, no city and no model:
#   infra/tests/pilot-run-v2-config-hash.sh IMAGE
# Runs as root in a disposable container, because only root can change the installed files.
set -euo pipefail

if [[ ${1:-} != --inside ]]; then
    [[ $# == 1 ]] || { echo "usage: $0 IMAGE" >&2; exit 2; }
    exec docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges:true --pull never \
        --user 0:0 --mount "type=bind,source=$(cd "$(dirname "$0")" && pwd)/$(basename "$0"),target=/test.sh,readonly" \
        --entrypoint bash "$1" /test.sh --inside
fi

# The city's own files are hashed from the template here; a running city holds copies of them.
city=/opt/factory/city-template tools=/opt/factory/pilot-workflow
# shellcheck source=/dev/null
source "$tools/verification.sh"
fail() { printf 'FAIL %s\n' "$*" >&2; exit 1; }

before=$(config_hash)
[[ $before =~ ^[0-9a-f]{64}$ && $(config_hash) == "$before" ]] || fail "config_hash is not a stable SHA-256"

# What config_hash itself passes to sha256sum, so that no file it lists goes untested.
listed=()
sha256sum() {
    [[ ${1:-} != -- ]] || printf '%s\0' "${@:2}" > /tmp/listed
    command sha256sum "$@"
}
config_hash >/dev/null
unset -f sha256sum
while IFS= read -r -d '' file; do
    [[ $file == /* ]] || file=$city/$file
    listed+=("$file")
done < /tmp/listed
# The formulas are named here, not read from the image: an image that lacks one, or has one more, must fail,
# and so must a hash that lists another set.
formula_dir=/opt/factory/pilot-gates/formulas
formula_files=("$formula_dir"/catalog-{batch-{1..8},cli,replay,whitespace}.formula.toml)
expected=$(printf '%s\n' "${formula_files[@]}" | LC_ALL=C sort)
installed=$(find "$formula_dir" -mindepth 1 | LC_ALL=C sort)
[[ $installed == "$expected" ]] || fail "the image does not hold exactly the eleven formulas: $installed"
hashed=$(printf '%s\n' "${listed[@]}" | sed -n "\\,^$formula_dir/,p" | LC_ALL=C sort)
[[ $hashed == "$expected" ]] || fail "config_hash does not list exactly the eleven formulas: $hashed"
# What it must cover, whatever it lists.
covered=("$tools"/{batch-stage,pilot-run,pilot-batch,verification.sh,cursor-guard,check,flat-test.go,validate-profile.py}
    /opt/factory/profiles/active.json /opt/factory/pilot-gates/assets/pilot/check-batch
    "${formula_files[@]}" "$city"/agents/pilot-{test-author,implementer}/prompt.md)
# Every file of the judging module, whatever it is called.
while IFS= read -r -d '' file; do
    covered+=("$file")
done < <(find /opt/factory/bead_judge /opt/factory/planner -type f -print0)
# The Haiku image launches its workers through the guard's second name; the Cursor images have no such file.
guard=$(jq -er .provider.command /opt/factory/profiles/active.json)
case "$(jq -er .name /opt/factory/profiles/active.json)" in
    composer-pilot-v2|auto-pilot-v1|luna-pilot-v1) [[ $guard == "$tools/cursor-guard" && ! -e $tools/claude-guard ]] || fail "unexpected guard for Cursor" ;;
    codex-pilot-v1)
        [[ $guard == "$tools/codex-guard" ]] || fail "unexpected guard for Codex"
        cmp -s -- "$guard" "$tools/cursor-guard" || fail "codex-guard is not the guard"
        covered+=("$guard") ;;
    haiku-pilot-v1)
        [[ $guard == "$tools/claude-guard" ]] || fail "unexpected guard for Haiku"
        cmp -s -- "$guard" "$tools/cursor-guard" || fail "claude-guard is not the guard"
        covered+=("$guard") ;;
    *) fail "unknown active profile" ;;
esac
# Where the city routes its workers.
covered+=("$city"/city.toml "$city"/agents/pilot-{test-author,implementer}/agent.toml)
[[ ${#covered[@]} -ge 30 ]] ||
    fail "expected the launcher, gates, eleven formulas and the judging module, found ${#covered[@]} files"
for file in "${covered[@]}"; do
    [[ $'\n'$(printf '%s\n' "${listed[@]}")$'\n' == *$'\n'"$file"$'\n'* ]] || fail "config_hash does not list $file"
done
covered=("${listed[@]}")
for file in "${covered[@]}"; do
    cp -p -- "$file" /tmp/kept
    printf '\n' >> "$file"
    changed=$(config_hash) || fail "config_hash failed after a change to $file"
    cat /tmp/kept > "$file"
    [[ $changed != "$before" ]] || fail "config_sha256 does not cover $file"
    [[ $(config_hash) == "$before" ]] || fail "restoring $file did not restore config_sha256"
done

touch /opt/factory/bead_judge/added.py
[[ $(config_hash) != "$before" ]] || fail "a file added to the judging module went unnoticed"
rm /opt/factory/bead_judge/added.py
ln -s judge.py /opt/factory/planner/link.py
! config_hash >/dev/null 2>&1 || fail "a symlink in the judging module was hashed"
rm /opt/factory/planner/link.py
mv "$tools/batch-stage" /tmp/batch-stage
! config_hash >/dev/null 2>&1 || fail "a missing batch-stage was not refused"
mv /tmp/batch-stage "$tools/batch-stage"
mv "$guard" /tmp/guard
! config_hash >/dev/null 2>&1 || fail "a missing guard was not refused"
mv /tmp/guard "$guard"
[[ $(config_hash) == "$before" ]] || fail "restoring the guard did not restore config_sha256"

# Control: the retired v1 profile is a record, not an input.
printf '\n' >> /opt/factory/profiles/composer-pilot-v1.json
[[ $(config_hash) == "$before" ]] || fail "config_sha256 changed with a file that is not an input"
echo "PASS config_sha256 covers ${#covered[@]} files, an added file, and refuses a symlink or a missing input"
