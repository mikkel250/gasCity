#!/usr/bin/env bash
# What `pilot-run` itself refuses for a replay in the batch factory image. Offline, no city and no model:
#   infra/tests/pilot-run-v2-replay.sh IMAGE
# Only the argument checks of `prepare --from-test-commit` and the formula checks of `launch` are
# under test, on stand-in manifests. Which commits can be replayed is decided by pilot-batch
# (infra/tests/test_pilot_replay.py), and a whole replay runs in `lane-b-batch installed-replay`.
set -euo pipefail

if [[ ${1:-} != --inside ]]; then
    [[ $# == 1 ]] || { echo "usage: $0 IMAGE" >&2; exit 2; }
    exec docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges:true --pull never \
        --mount "type=bind,source=$(cd "$(dirname "$0")" && pwd)/$(basename "$0"),target=/test.sh,readonly" \
        --entrypoint bash "$1" /test.sh --inside
fi

scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
mkdir -p "$scratch"/{bin,city,repo,runs,tools}
export PILOT_CITY=$scratch/city PILOT_REPO=$scratch/repo PILOT_RUNS=$scratch/runs PILOT_TOOLS=$scratch/tools
export PATH=$scratch/bin:$PATH
commit=5d5df059e98c7ad140a0fadc5582a0f069611ac6
base=2aff2b21b6a5fb9d9b192013db169ab83738b9b6
plan=$(printf '%064d' 7)

# The checks under test come before anything these stand-ins would answer. A call that passes them
# stops at the next step: prepare finds no pilot repository, and launch cannot read the event cursor.
echo "profile_path=$scratch/tools/profile.json" > "$scratch/tools/verification.sh"
jq -n --arg base "$base" '{base: $base}' > "$scratch/tools/catalog-v1.json"
printf '%s\n' '#!/bin/sh' 'echo "gc $*" >> "$PILOT_RUNS/gc.calls"' 'exit 1' > "$scratch/bin/gc"
chmod +x "$scratch/bin/gc"
past_prepare="pilot-run: the pilot repository does not have base $base"
past_launch='pilot-run: could not read events cursor before launch'

failed=0
# expect LABEL STATUS LAST_LINE_OF_STDERR COMMAND...
expect() {
    local label=$1 want=$2 message=$3 status=0 out
    shift 3
    out=$("$@" 2>&1) || status=$?
    if [[ $status != "$want" || ${out##*$'\n'} != "$message" ]]; then
        printf 'FAIL %s: exit %s\n%s\n' "$label" "$status" "$out" >&2
        failed=$((failed + 1))
    fi
}
pilot_run() { bash /opt/factory/pilot-workflow/pilot-run "$@"; }

usage='pilot-run: expected --from-test-commit SHA [--trial REASON]'
full='pilot-run: name the accepted test commit by its full 40-character ID'
expect 'a full commit ID' 1 "$past_prepare" pilot_run prepare --from-test-commit "$commit"
expect 'a full commit ID and a trial reason' 1 "$past_prepare" pilot_run prepare --from-test-commit "$commit" --trial 'compare workers'
expect 'no commit' 1 "$usage" pilot_run prepare --from-test-commit
expect 'an empty trial reason' 1 "$usage" pilot_run prepare --from-test-commit "$commit" --trial ''
expect 'a trial without a reason' 1 "$usage" pilot_run prepare --from-test-commit "$commit" --trial
expect 'a plan as well' 1 "$usage" pilot_run prepare --from-test-commit "$commit" --plan /dev/null
expect 'a run as well' 1 "$usage" pilot_run prepare --from-test-commit "$commit" --trial reason run-Other001
expect 'an abbreviated commit' 1 "$full" pilot_run prepare --from-test-commit "${commit:0:12}"
expect 'a ref' 1 "$full" pilot_run prepare --from-test-commit main
expect 'an upper-case commit ID' 1 "$full" pilot_run prepare --from-test-commit "${commit^^}"
expect 'a longer ID' 1 "$full" pilot_run prepare --from-test-commit "${commit}0"
expect 'an option in place of the commit' 1 "$full" pilot_run prepare --from-test-commit --trial
[[ -z $(ls -A "$scratch/runs") ]] || { echo "FAIL a refused prepare left something behind" >&2; failed=$((failed + 1)); }

# manifest RUN FORMULA BEAD_COUNT REPLAY: a prepared batch manifest, with a replay record unless REPLAY is null.
manifest() {
    mkdir -p "$scratch/runs/$1"
    jq -n --arg run "$1" --arg formula "$2" --argjson count "$3" --argjson replay "$4" --arg base "$base" --arg plan "$plan" \
        '{schema: 1, kind: "batch", run: $run, base: $base, formula: $formula, plan_sha256: $plan,
          beads: [range($count) | "C\(. + 1)"]} + (if $replay == null then {} else {replay: $replay} end)' \
        > "$scratch/runs/$1/manifest.json"
}
replay=$(jq -nc --arg commit "$commit" --arg base "$base" \
    '{source_run: "run-Source01", bead: "C2", test_commit: $commit, start: $base, source_profile: "composer-pilot-v2",
      source_config_sha256: ("c" * 64)}')
manifest run-Batch001 catalog-batch-5 5 null
manifest run-Replay01 catalog-replay 5 "$replay"
manifest run-Mixed001 catalog-batch-5 5 "$replay"
manifest run-NoTests1 catalog-replay 5 null
manifest run-NoBead01 catalog-replay 5 "$(jq -c 'del(.bead)' <<<"$replay")"
manifest run-BadBead1 catalog-replay 5 "$(jq -c '.bead = ["C2"]' <<<"$replay")"
manifest run-Empty001 catalog-replay 5 "$(jq -c '.bead = ""' <<<"$replay")"
no_bead='pilot-run: the manifest names the replay formula but no bead to replay; prepare a new run'
expect 'a batch' 1 "$past_launch" pilot_run launch run-Batch001
expect 'a replay' 1 "$past_launch" pilot_run launch run-Replay01
expect 'a replay under a batch formula' 1 \
    'pilot-run: the manifest of a replay names a batch formula; prepare a new run' pilot_run launch run-Mixed001
expect 'the replay formula without a replay' 1 "$no_bead" pilot_run launch run-NoTests1
expect 'a replay without a bead' 1 "$no_bead" pilot_run launch run-NoBead01
expect 'a replay whose bead is not a name' 1 "$no_bead" pilot_run launch run-BadBead1
expect 'a replay with an empty bead' 1 "$no_bead" pilot_run launch run-Empty001
# Each refusal came before anything was asked of the city or written to the run. The two that
# passed asked for the event cursor, once each.
[[ $(cat "$scratch/runs/gc.calls") == $'gc events --seq\ngc events --seq' ]] ||
    { echo "FAIL a refused launch reached the city: $(cat "$scratch/runs/gc.calls")" >&2; failed=$((failed + 1)); }
for run in "$scratch"/runs/run-*; do
    [[ $(ls -A "$run") == manifest.json ]] || { echo "FAIL launch wrote to ${run##*/}" >&2; failed=$((failed + 1)); }
done

[[ $failed == 0 ]] || { echo "pilot-run replay checks: $failed failed" >&2; exit 1; }
echo "PASS pilot-run refuses a malformed replay request and a manifest whose formula and replay record disagree"
