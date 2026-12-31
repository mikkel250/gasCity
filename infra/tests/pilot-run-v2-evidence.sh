#!/usr/bin/env bash
# What pilot-run accepts as the records of a run. Offline, no city and no model:
#   infra/tests/pilot-run-v2-evidence.sh IMAGE
# Workers can write the run directory. A record that is a link, a FIFO, a directory or half a file must be refused
# at once: a launch that waits for one holds the launch lock. Neither may an earlier run vanish with one of its files,
# nor a launched plan run again without a trial that gives a reason, nor a launch record what it did not check. Every
# case ends with the good record accepted again.
set -euo pipefail

if [[ ${1:-} != --inside ]]; then
    [[ $# == 1 ]] || { echo "usage: $0 IMAGE" >&2; exit 2; }
    planner=$(cd "$(dirname "$0")/../planner" && pwd)
    exec docker run --rm --init --network none --cap-drop ALL --security-opt no-new-privileges:true --pull never \
        --mount "type=bind,source=$(cd "$(dirname "$0")" && pwd)/$(basename "$0"),target=/test.sh,readonly" \
        --mount "type=bind,source=$(cd "$(dirname "$0")" && pwd)/batch-stage/git,target=/usr/local/bin/git,readonly" \
        --mount "type=bind,source=$planner/catalog-batch-v2.json,target=/plan.json,readonly" \
        --entrypoint bash "$1" /test.sh --inside
fi

# As start-city.sh seeds the repository, so that prepare --plan finds the catalog's base commit.
export GIT_AUTHOR_NAME='Gas City Pilot' GIT_AUTHOR_EMAIL=pilot@example.invalid
export GIT_AUTHOR_DATE=2026-12-06T00:00:00Z GIT_COMMITTER_DATE=2026-12-06T00:00:00Z
export GIT_COMMITTER_NAME=$GIT_AUTHOR_NAME GIT_COMMITTER_EMAIL=$GIT_AUTHOR_EMAIL
repo=/factory/pilot runs=/factory/pilot-runs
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
[[ $base == "$(jq -r .base /opt/factory/pilot-workflow/catalog-v1.json)" ]] || problem "$base is not the catalog's base"
mkdir "$scratch/bin"
# The real gc answers whatever needs no running city. Run X is cooked as the workflow ff-X. A case can
# make gc answer with another STATE, KIND or SHOWN_ID.
cat > "$scratch/bin/gc" <<SHIM
#!/bin/bash
case "\$1 \$2" in
    'events --seq') echo 1; exit ;;
    'formula cook')
        root=ff-\$(printf '%s\n' "\$@" | sed -n 's/^run=//p')
        exec jq -nc --arg f "\$3" --arg root "\$root" \
            '{ok: true, mode: "cook", formula: \$f, root_id: \$root, id_mapping: {(\$f): \$root}}' ;;
    'bd show')
        exec jq -nc --arg id "\${SHOWN_ID:-\$3}" --arg run "\${3#ff-}" --arg status "\${STATE:-closed}" \
            --arg kind "\${KIND:-workflow}" '[{id: \$id, status: \$status,
                metadata: {"gc.kind": \$kind, "gc.var.run": \$run, "gc.outcome": "fail"}}]' ;;
esac
exec "$(command -v gc)" "\$@"
SHIM
# launch makes its snapshot with this call, after every check but the last look at the files on disk.
cat > "$scratch/bin/jq" <<SHIM
#!/bin/bash
[[ "\$*" != '-cn --arg run '*' --arg main '* ]] || eval "\${DURING_LAUNCH:-}"
exec "$(command -v jq)" "\$@"
SHIM
chmod +x "$scratch/bin/"{gc,jq}
export PATH=$scratch/bin:$PATH

# try STATUS TEXT COMMAND...: the command exits so, promptly, and says TEXT.
try() {
    local expected=$1 text=$2 status=0
    shift 2
    SECONDS=0
    timeout -k 2 30 pilot-run "$@" > "$scratch/out" 2> "$scratch/err" || status=$?
    [[ $status == "$expected" ]] && grep -Fq -- "$text" "$scratch/out" "$scratch/err" ||
        problem "$label: $1 exited $status after ${SECONDS}s, not $expected with \"$text\": $(tail -n 1 "$scratch/err")"
}
# spoilt FILE STATUS TEXT COMMAND...: the command refuses every kind of record that is not a complete regular file.
spoilt() {
    local file=$1 kind
    shift
    mv -- "$file" "$scratch/kept"
    for kind in missing FIFO link directory half; do
        case $kind in
            missing) ;;
            FIFO) mkfifo "$file" ;;
            link) ln -s "$scratch/kept" "$file" ;;
            directory) mkdir "$file" ;;
            half) printf '{"a": ' > "$file" ;;
        esac
        [[ $kind != missing || -z ${not_missing:-} ]] || continue
        label="$kind ${file##*/}"
        try "$@"
        rm -rf -- "$file"
    done
    mv -- "$scratch/kept" "$file"
}
undispatched() { [[ ! -e $runs/$1/dispatch.json ]] || problem "$label: a refused launch left a dispatch record"; }

# A single-bead run beside an earlier one.
earlier=$(pilot-run prepare --task help "$base" 2>/dev/null)
label='a good run'
try 0 "Workflow bead: ff-$earlier" launch "$earlier"
run=$(pilot-run prepare --task help "$base" 2>/dev/null)
not_missing=1 spoilt "$runs/$run/manifest.json" 1 "unreadable manifest for $run" launch "$run"
spoilt "$runs/$earlier/dispatch.json" 1 "$earlier may have been launched" launch "$run"
spoilt "$runs/$earlier/manifest.json" 1 "$earlier may have been launched" launch "$run"
label='a file that prepare did not write'
touch "$runs/$run/other"
try 1 "$run may have been launched" launch "$run"
rm "$runs/$run/other"
undispatched "$run"
# during LABEL FILE EDIT TEXT RUN: once launch has checked everything else, its run changes. Nothing is dispatched, and
# the restored run is as it was.
during() {
    label=$1
    cp -p -- "$2" "$scratch/before"
    DURING_LAUNCH="$3" try 1 "$4" launch "$5"
    undispatched "$5"
    mv -f -- "$scratch/before" "$2"
}
manifest=$runs/$run/manifest.json
during 'a manifest removed during the launch' "$manifest" "rm '$manifest'" 'the manifest changed during the launch' "$run"
during 'a manifest edited during the launch' "$manifest" "echo >> '$manifest'" 'the manifest changed during the launch' "$run"
ln -s /nowhere "$runs/$run/dispatch.json"
label='a link to nothing as the dispatch record'
try 1 'launch already attempted' launch "$run"
rm "$runs/$run/dispatch.json"
mkfifo "$runs/.dispatch.json.tmp"
label='a FIFO under the name launch writes first'
try 0 "Workflow bead: ff-$run" launch "$run"

spoilt "$runs/$run/manifest.json" 3 "no prepared run at $runs/$run" wait "$run" --timeout 2s
not_missing=1 spoilt "$runs/$run/dispatch.json" 3 'malformed or missing workflow_id' wait "$run" --timeout 2s
spoilt "$runs/$run/dispatch.json" 1 'no confirmed workflow ID' review "$run"
cp "$runs/$run/dispatch.json" "$scratch/dispatch"
export STATE=open
for cursor in null '"1"' -1 1.5; do
    jq --argjson cursor "$cursor" '.events_after = $cursor' "$scratch/dispatch" > "$runs/$run/dispatch.json"
    label="the event cursor $cursor"
    try 3 "malformed events cursor for $run" wait "$run" --timeout 2s
done
unset STATE
cp "$scratch/dispatch" "$runs/$run/dispatch.json"
label='the restored run'
try 1 "Run $run: fail (workflow ff-$run)" wait "$run" --timeout 2s

# Runs of one plan, by hand, so that the cases know their names. batch RUN TRIAL [BEADS [SPEC]], the trial as JSON.
catalog=/opt/factory/planner/specs/catalog-batch-v1.md
batch() {
    local count=${3:-5} spec=${4:-$catalog}
    mkdir -p "$runs/$1"
    cp "$spec" "$runs/$1/spec.md"
    jq -nc --arg base "$base" --argjson count "$count" --arg spec "$(sha256sum "$spec" | cut -d ' ' -f 1)" \
        '{base_commit: $base, spec_sha256: $spec, beads: [range(1; $count + 1) | {id: "C\(.)"}]}' > "$runs/$1/plan.json"
    : > "$runs/$1/ledger.jsonl"
    jq --argjson trial "$2" --arg run "$1" --argjson count "$count" \
        --arg plan "$(sha256sum "$runs/$1/plan.json" | cut -d ' ' -f 1)" \
        'del(.task) + {run: $run, kind: "batch", formula: "catalog-batch-\($count)",
            beads: [range(1; $count + 1) | "C\(.)"], plan_sha256: $plan, trial: $trial}' \
        "$runs/$run/manifest.json" > "$runs/$1/manifest.json"
}
batch run-First1 null
batch run-Second1 '"again"'
batch run-Third1 null
label='the first run of a plan'
try 0 'Workflow bead: ff-run-First1' launch run-First1
label='a run prepared before another one launched its plan'
repeat='Change the plan, or repeat it on purpose with prepare --plan FILE --trial REASON'
try 1 "was already launched by run-First1. $repeat" launch run-Third1
undispatched run-Third1
second=(launch run-Second1)
plan=$runs/run-Second1/plan.json manifest=$runs/run-Second1/manifest.json spec=$runs/run-Second1/spec.md
not_missing=1 spoilt "$plan" 1 'stored plan is missing or changed since prepare' "${second[@]}"
not_missing=1 spoilt "$spec" 1 'stored spec is missing or changed since prepare' "${second[@]}"
# Prepare writes one in every batch, so a run without it is damaged or was prepared by an older image.
mv "$spec" "$scratch/kept"
label='no spec'
try 1 'lacks something that prepare writes spec.md' "${second[@]}"
mv "$scratch/kept" "$spec"
undispatched run-Second1
spoilt "$runs/run-Second1/ledger.jsonl" 1 'run-Second1 may have been launched' "${second[@]}"
during 'a batch manifest removed during the launch' "$manifest" "rm '$manifest'" \
    'the manifest changed during the launch' run-Second1
during 'a plan edited during the launch' "$plan" "echo >> '$plan'" \
    'stored plan is missing or changed since prepare' run-Second1
during 'a spec edited during the launch' "$spec" "echo >> '$spec'" \
    'stored spec is missing or changed since prepare' run-Second1
during 'a spec removed during the launch' "$spec" "rm '$spec'" \
    'stored spec is missing or changed since prepare' run-Second1
# A trial repeats a launched plan, but does not pass over a damaged run.
spoilt "$runs/run-First1/manifest.json" 1 'run-First1 may have been launched' "${second[@]}"
cp "$runs/run-First1/manifest.json" "$scratch/manifest"
jq '.plan_sha256 = ("b" * 64)' "$scratch/manifest" > "$runs/run-First1/manifest.json"
label='an earlier run whose manifest names another plan'
try 1 'the manifest changed since the launch' "${second[@]}"
cp "$scratch/manifest" "$runs/run-First1/manifest.json"
# The record of an earlier launch must lead to that run's own workflow, for a single-bead run and for a batch. Every
# other workflow here is closed, so its state alone would let the launch through. All of them pass once restored: see
# the trial with a reason.
for pair in "$earlier run-First1" "run-First1 $earlier"; do
    read -r victim other <<<"$pair"
    cp "$runs/$victim/dispatch.json" "$scratch/dispatch"
    jq --arg other "ff-$other" '.workflow_id = $other' "$scratch/dispatch" > "$runs/$victim/dispatch.json"
    label="a launch record of $victim that names the closed workflow of $other"
    try 1 "earlier workflow ff-$other is still open or unreadable, or is not the workflow of $victim" "${second[@]}"
    cp "$scratch/dispatch" "$runs/$victim/dispatch.json"
done
text='is still open or unreadable, or is not the workflow of'
label='an earlier workflow that is open'
STATE=open try 1 "$text" "${second[@]}"
label='a bead that is no workflow'
KIND=task try 1 "$text" "${second[@]}"
label='an answer about another bead'
SHOWN_ID=ff-other try 1 "$text" "${second[@]}"
undispatched run-Second1
cp "$runs/run-Second1/manifest.json" "$scratch/manifest"
for trial in true false 0 1 '""' '" \t"' '[]' '["again"]' '{}'; do
    jq --argjson trial "$trial" '.trial = $trial' "$scratch/manifest" > "$runs/run-Second1/manifest.json"
    label="the trial $trial"
    try 1 'the manifest has a trial that is not a reason' "${second[@]}"
done
undispatched run-Second1
cp "$scratch/manifest" "$runs/run-Second1/manifest.json"
label='a trial with a reason'
try 0 'Workflow bead: ff-run-Second1' "${second[@]}"
# The same record must still hold after the launch. These come before verify looks at how the workflow ended.
spoilt "$plan" 3 'stored plan is missing or changed since launch' verify run-Second1
for command in 'verify run-Second1' 'wait run-Second1 --timeout 2s'; do
    read -ra words <<<"$command"
    spoilt "$spec" 3 'stored spec is missing or changed since launch' "${words[@]}"
    cp -p "$spec" "$scratch/before"
    echo >> "$spec"
    label="$command with one byte more in the spec"
    try 3 'spec.md does not match the spec_sha256 of the plan' "${words[@]}"
    mv -f "$scratch/before" "$spec"
done
label='the restored second run'
try 1 'workflow has not passed' verify run-Second1
# Formulas exist for 1 to 8 beads. Catalog still has 5 to 8, and the judge would refuse every commit of a shorter plan.
printf -- '- **R1.** Another program.\n' > "$scratch/other-spec"
for count in 1 2 3 4; do
    batch "run-Short$count" null "$count"
    label="a Catalog plan of $count beads"
    try 1 "a Catalog plan has 5 to 8 beads, and the manifest names catalog-batch-$count" launch "run-Short$count"
    undispatched "run-Short$count"
    batch "run-Other$count" null "$count" "$scratch/other-spec"
    # Not Catalog, so launch wants the claim that prepare writes before it imports a seed.
    rm -f -- "$runs/seed.claim"
    label="another plan of $count beads in volumes without a claim"
    try 1 'these volumes are not claimed for the seed' launch "run-Other$count"
    undispatched "run-Other$count"
    printf '%s\n' "$base" > "$runs/seed.claim"
    label="another plan of $count beads"
    try 0 "Workflow bead: ff-run-Other$count" launch "run-Other$count"
done
label='a run without a trial after two launches'
try 1 'was already launched by run-First1, run-Second1.' launch run-Third1
undispatched run-Third1
# launch looks at every run before it asks about the plan. prepare only asks about the plan, so here a trial alone
# could get past a damaged run.
prepare=(prepare --plan /plan.json --trial again)
spoilt "$runs/run-First1/manifest.json" 1 'could not tell whether this plan was launched before' "${prepare[@]}"
label='prepare of a trial beside the restored run'
try 0 run- "${prepare[@]}"
prepared=$runs/$(<"$scratch/out")
cmp -s "$prepared/spec.md" "$catalog" && [[ $(stat -c %a "$prepared/spec.md") == 444 ]] ||
    problem "$label: spec.md is not a read-only copy of the Catalog spec"

# prepare --plan reads the base without the attributes and filters of the repository, which workers can write: also
# those that a live worker adds just after a listing of the config (see batch-stage/git).
printf '#!/bin/sh\ntouch "%s"\ncat\n' "$scratch/ran" > "$scratch/bin/smudge"
chmod +x "$scratch/bin/smudge"
printf '* filter=worker\nmain_test.go export-ignore\n' > "$repo/.git/info/attributes"
cp "$repo/.git/config" /tmp/config-listed
printf '[filter "worker"]\n\tsmudge = %s\n' "$scratch/bin/smudge" | cat /tmp/config-listed - > /tmp/config-used
label='the control for a planted filter'
python3 -I /opt/factory/pilot-workflow/pilot-batch git -C "$repo" archive "$base" > "$scratch/base.tar"
[[ -e $scratch/ran ]] || problem "$label: it did not run"
archived=$(tar -tf "$scratch/base.tar")
[[ -n $archived ]] && ! grep -qx main_test.go <<<"$archived" || problem "$label: the attributes hid no file"
rm -f "$scratch/ran"
label='prepare beside a worker that plants a filter and hides a file'
try 0 run- "${prepare[@]}"  # Without the hidden file preflight refuses: the plan reads main_test.go.
[[ ! -e $scratch/ran ]] || problem "$label: it ran the filter"
cp /tmp/config-listed "$repo/.git/config"
rm -f /tmp/config-listed /tmp/config-used "$repo/.git/info/attributes"

# An earlier worker can leave a program in the shared build cache that Go would run as preflight's parser.
parse() {
    (cd /opt/factory/planner && env -i HOME="$HOME" PATH=/usr/local/go/bin:/usr/bin:/bin GO111MODULE=off GOWORK=off GOENV=off \
        GOFLAGS='' GOTOOLCHAIN=local GOPROXY=off GOEXPERIMENT='' GOFIPS140=off go run "$PWD/go_symbols.go" <<<'[]' 2>&1) || true
}
parse >/dev/null
for built in "$HOME"/.cache/go-build/*/*-d/go_symbols; do
    size=$(stat -c %s "$built")  # All that Go compares.
    rm "$built"
    printf '#!/bin/sh\ntouch "%s"\necho "[]"\n' "$scratch/ran" > "$built"
    truncate -s "$size" "$built"
    chmod +x "$built"
done
label='the control for a planted parser'
parse >/dev/null
[[ -e $scratch/ran ]] || problem "$label: it did not run"
rm -f "$scratch/ran"
label='prepare after a worker that planted a parser'
try 0 run- "${prepare[@]}"
[[ ! -e $scratch/ran ]] || problem "$label: it ran"

for reason in '' ' ' $'\t\n'; do
    label='prepare with a blank reason'
    try 1 'expected --plan FILE [--trial REASON]' prepare --plan "$runs/run-First1/plan.json" --trial "$reason"
done

[[ $failed == 0 ]] || { echo "pilot-run evidence: $failed checks failed" >&2; exit 1; }
echo 'PASS pilot-run takes only complete regular files as the records of a run, and refuses the rest at once'
