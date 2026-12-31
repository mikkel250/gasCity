#!/usr/bin/env bash
# What `pilot-run` itself refuses for a replay in the batch factory image. Offline, no city and no model:
#   infra/tests/pilot-run-v2-replay.sh IMAGE
# The argument checks of `prepare --from-test-commit`, and `launch` on a prepared replay: a replay counts as a launch of
# its plan, blocks no other run before that, and is launched only with the ledger that prepare gave it. The records are
# stand-ins that pilot-batch seeds. Which commits can be replayed is decided by pilot-batch
# (infra/tests/test_pilot_replay.py), and a whole replay runs in `lane-b-batch installed-replay`.
set -euo pipefail

if [[ ${1:-} != --inside ]]; then
    [[ $# == 1 ]] || { echo "usage: $0 IMAGE" >&2; exit 2; }
    planner=$(cd "$(dirname "$0")/../planner" && pwd)
    exec docker run --rm --init --network none --cap-drop ALL --security-opt no-new-privileges:true --pull never \
        --mount "type=bind,source=$(cd "$(dirname "$0")" && pwd)/$(basename "$0"),target=/test.sh,readonly" \
        --mount "type=bind,source=$planner/catalog-batch-v2.json,target=/plan.json,readonly" \
        --entrypoint bash "$1" /test.sh --inside
fi

# As start-city.sh seeds the repository, so that prepare finds the catalog's base commit.
export GIT_AUTHOR_NAME='Gas City Pilot' GIT_AUTHOR_EMAIL=pilot@example.invalid
export GIT_AUTHOR_DATE=2026-12-06T00:00:00Z GIT_COMMITTER_DATE=2026-12-06T00:00:00Z
export GIT_COMMITTER_NAME=$GIT_AUTHOR_NAME GIT_COMMITTER_EMAIL=$GIT_AUTHOR_EMAIL
repo=/factory/pilot runs=/factory/pilot-runs tools=/opt/factory/pilot-workflow
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
failed=0
problem() { printf 'FAIL %s\n' "$*" >&2; failed=$((failed + 1)); }

cp -R /opt/factory/city-template /factory/city
git init -qb main "$repo"
cp /opt/factory/pilot/{go.mod,main.go,main_test.go} "$repo/"
git -C "$repo" add .
git -C "$repo" commit -qm 'Seed catalog-code pilot'
base=$(git -C "$repo" rev-parse HEAD)
[[ $base == "$(jq -r .base "$tools/catalog-v1.json")" ]] || problem "$base is not the catalog's base"
mkdir "$scratch/bin"
# The real gc answers whatever needs no running city. Run X is cooked as the workflow ff-X, which is closed.
cat > "$scratch/bin/gc" <<SHIM
#!/bin/bash
case "\$1 \$2" in
    'events --seq') echo 1; exit ;;
    'formula cook')
        printf '%s\n' "\$*" >> "$scratch/cooked"
        root=ff-\$(printf '%s\n' "\$@" | sed -n 's/^run=//p')
        exec jq -nc --arg f "\$3" --arg root "\$root" \
            '{ok: true, mode: "cook", formula: \$f, root_id: \$root, id_mapping: {(\$f): \$root}}' ;;
    'bd show')
        exec jq -nc --arg id "\$3" --arg run "\${3#ff-}" '[{id: \$id, status: "closed",
            metadata: {"gc.kind": "workflow", "gc.var.run": \$run, "gc.outcome": "fail"}}]' ;;
esac
exec "$(command -v gc)" "\$@"
SHIM
chmod +x "$scratch/bin/gc"
export PATH=$scratch/bin:$PATH

# expect LABEL STATUS LAST_LINE_OF_STDERR COMMAND... A command that succeeds may print gc's warnings there, so give ''.
expect() {
    local label=$1 want=$2 message=$3 status=0
    shift 3
    pilot-run "$@" > "$scratch/out" 2> "$scratch/err" || status=$?
    [[ $status == "$want" && ($want == 0 || $(tail -n 1 "$scratch/err") == "$message") ]] ||
        problem "$label: exit $status, not $want with \"$message\": $(tail -n 2 "$scratch/err")"
}

usage='pilot-run: expected --from-test-commit SHA --trial REASON'
full='pilot-run: name the accepted test commit by its full 40-character ID'
commit=5d5df059e98c7ad140a0fadc5582a0f069611ac6
# Control: a sound request gets as far as the search for the run that accepted the commit.
expect 'a full commit ID and a reason' 1 "pilot-run: cannot replay from $commit; nothing was prepared" \
    prepare --from-test-commit "$commit" --trial 'compare workers'
grep -Fqx "pilot-batch: no run has a passing red verdict for $commit" "$scratch/err" || problem 'the search gave no reason'
expect 'no trial' 1 "$usage" prepare --from-test-commit "$commit"
expect 'no commit' 1 "$usage" prepare --from-test-commit
for reason in '' ' ' $'\t\n'; do
    expect 'a blank reason' 1 "$usage" prepare --from-test-commit "$commit" --trial "$reason"
done
expect 'a trial without a reason' 1 "$usage" prepare --from-test-commit "$commit" --trial
expect 'a plan as well' 1 "$usage" prepare --from-test-commit "$commit" --plan /dev/null
expect 'a run as well' 1 "$usage" prepare --from-test-commit "$commit" --trial reason run-Other001
expect 'an abbreviated commit' 1 "$full" prepare --from-test-commit "${commit:0:12}" --trial reason
expect 'a ref' 1 "$full" prepare --from-test-commit main --trial reason
expect 'an upper-case commit ID' 1 "$full" prepare --from-test-commit "${commit^^}" --trial reason
expect 'a longer ID' 1 "$full" prepare --from-test-commit "${commit}0" --trial reason
[[ -z $(ls -A "$runs") ]] || problem 'a refused prepare left something behind'

# Runs of one plan, by hand, so that the cases know their names. batch RUN FORMULA TRIAL REPLAY, the last two as JSON.
model=$(pilot-run prepare --task help "$base" 2>/dev/null)
batch() {
    mkdir -p "$runs/$1"
    cp /opt/factory/planner/specs/catalog-batch-v1.md "$runs/$1/spec.md"
    jq -nc --arg base "$base" --arg spec "$(sha256sum "$runs/$1/spec.md" | cut -d ' ' -f 1)" \
        '{base_commit: $base, spec_sha256: $spec, beads: [range(1; 6) | {id: "C\(.)"}]}' > "$runs/$1/plan.json"
    : > "$runs/$1/ledger.jsonl"
    jq --arg run "$1" --arg formula "$2" --argjson trial "$3" --argjson replay "$4" \
        --arg plan "$(sha256sum "$runs/$1/plan.json" | cut -d ' ' -f 1)" \
        'del(.task) + {run: $run, kind: "batch", formula: $formula, beads: [range(1; 6) | "C\(.)"], plan_sha256: $plan,
            trial: $trial} + (if $replay == null then {} else {replay: $replay} end)' \
        "$runs/$model/manifest.json" > "$runs/$1/manifest.json"
}
# What `pilot-batch replay` prints for the tests of C2 in run-Source1.
jq -n --arg base "$base" --arg red "$commit" --slurpfile manifest "$runs/$model/manifest.json" '
    ($manifest[0] | {run: "run-Source1", profile, config_sha256}) as $source | ("a" * 40) as $c1 | ("b" * 40) as $start |
    {replay: {source_run: $source.run, bead: "C2", test_commit: $red, $start, source_profile: $source.profile,
        source_config_sha256: $source.config_sha256},
     ledger: [["C1", "red", $base, $c1], ["C1", "green", $c1, $start], ["C2", "red", $start, $red] |
        {bead: .[0], stage: .[1], attempt: "\($source.run)/ff-\(.[0])-\(.[1])", iteration: 1, parent: .[2], $source} as $of |
        .[3] as $commit | {type: "launch", pack_sha256: ("5" * 64)} + $of, {type: "judging", $commit, seed: 7} + $of,
        {type: "verdict", $commit, seed: 7, class: "pass", check: "\($of.stage):pass"} + $of +
        if $of.stage == "green" then {commands: {set: "catalog-v1", compared: 248, complete: true}} else {} end]}
    ' > "$scratch/source.json"
replay=$(jq -c .replay "$scratch/source.json")
batch run-Source1 catalog-batch-5 null null
batch run-Batch01 catalog-batch-5 '"again"' null
batch run-Late001 catalog-batch-5 null null
batch run-Replay1 catalog-replay '"rerun C2"' "$replay"
python3 -I "$tools/pilot-batch" seed "$runs/run-Replay1" < "$scratch/source.json" || problem 'could not seed the replay'
directory=$runs/run-Replay1 manifest=$runs/run-Replay1/manifest.json
cp "$manifest" "$scratch/manifest"
cp "$directory/ledger.jsonl" "$scratch/ledger"

# A prepared replay blocks neither the launch of another run nor prepare.
expect 'a batch beside a prepared replay' 0 '' launch run-Source1
expect 'a plan prepared beside a prepared replay' 0 '' prepare --plan /plan.json --trial again

# with JQ_EDIT LABEL MESSAGE: launch refuses the replay with this change to its manifest.
with() {
    jq "$1" "$scratch/manifest" > "$manifest"
    expect "$2" 1 "pilot-run: $3" launch run-Replay1
    [[ ! -e $directory/dispatch.json ]] || problem "$2: a refused launch left a dispatch record"
    cp "$scratch/manifest" "$manifest"
}
no_bead='the manifest names the replay formula but no bead to replay; prepare a new run'
with '.formula = "catalog-batch-5"' 'a replay under a batch formula' \
    'the manifest of a replay names a batch formula; prepare a new run'
with 'del(.replay)' 'the replay formula without a replay' "$no_bead"
with 'del(.replay.bead)' 'a replay without a bead' "$no_bead"
with '.replay.bead = ["C2"]' 'a replay whose bead is not a name' "$no_bead"
with '.replay.bead = ""' 'a replay with an empty bead' "$no_bead"
damaged='unconfirmed earlier launch or damaged run directory; reconcile it before launching again'
with '.replay.bead = "C3"' 'a replay of another bead than its seeds' "$damaged"
repeat="plan $(jq -r .plan_sha256 "$manifest") was already launched by run-Source1"
again='Change the plan, or repeat it on purpose with prepare --plan FILE --trial REASON'
lost='a replay repeats a launched plan, but the manifest has no trial reason; prepare a new run'
with '.trial = null' 'a replay that lost its trial' "$lost"

# A ledger that the gate accepts but that holds one launch more: a launch that lost its record. It stops every run.
python3 -I - "$tools/batch-stage" "$directory" "$commit" <<'PY'
import importlib.machinery, importlib.util, pathlib, sys
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader('batch_stage', sys.argv[1])
gate = importlib.util.module_from_spec(importlib.util.spec_from_loader('batch_stage', loader))
loader.exec_module(gate)
run = gate.Run(pathlib.Path(sys.argv[2]))
run.load()
run.append('launch', bead='C2', stage='green', attempt='ff-1', iteration=1, parent=sys.argv[3],
           pack_sha256='5' * 64)
PY
rm "$directory/ledger.lock"
for run in run-Replay1 run-Batch01; do
    expect "launch of $run with one more launch in the replay's ledger" 1 "pilot-run: $damaged" launch "$run"
    [[ ! -e $runs/$run/dispatch.json ]] || problem "a refused launch of $run left a dispatch record"
done
expect "prepare with one more launch in the replay's ledger" 1 \
    'pilot-run: could not tell whether this plan was launched before' prepare --plan /plan.json --trial again
: > "$directory/ledger.jsonl"
expect 'a replay without its seeds' 1 "pilot-run: $damaged" launch run-Replay1
cp "$scratch/ledger" "$directory/ledger.jsonl"

# With the source run moved aside no directory shows an earlier launch of the plan. A replay still is a repeat.
mv "$runs/run-Source1" "$scratch/moved"
with '.trial = null' 'a replay with a null trial and no source run' "$lost"
with 'del(.trial)' 'a replay without a trial and no source run' "$lost"
for blank in '""' '"  "'; do
    with ".trial = $blank" 'a replay with a blank trial and no source run' \
        'the manifest has a trial that is not a reason; prepare a new run'
done

# Restored, it launches as one green step of C2, and then counts as a launch of the plan. Its source run is
# still aside: the trial is all that it needs.
expect 'the restored replay' 0 '' launch run-Replay1
mv "$scratch/moved" "$runs/run-Source1"
[[ $(tail -n 1 "$scratch/cooked") == \
    "formula cook catalog-replay --var run=run-Replay1 --var plan_sha256=$(jq -r .plan_sha256 "$manifest") --var bead=C2 --json" ]] ||
    problem "not the replay formula and its bead: $(tail -n 1 "$scratch/cooked")"
[[ $(tail -n 1 "$scratch/out" | jq -c '[.run, .replay]') == "[\"run-Replay1\",$(jq -cS . <<<"$replay")]" ]] ||
    problem "the launch snapshot does not bind the replay: $(tail -n 1 "$scratch/out")"
expect 'a batch without a trial after the replay' 1 \
    "pilot-run: ${repeat/run-Source1/run-Replay1, run-Source1}. $again" launch run-Late001
expect 'a batch with a trial after the replay' 0 '' launch run-Batch01

[[ $failed == 0 ]] || { echo "pilot-run replay checks: $failed failed" >&2; exit 1; }
echo 'PASS pilot-run launches a prepared replay only as prepare made it, and counts it as a launch of its plan'
