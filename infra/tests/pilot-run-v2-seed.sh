#!/usr/bin/env bash
# `pilot-run prepare --plan FILE --spec FILE --seed BUNDLE` in the batch factory image. Offline, no city and no model:
#   infra/tests/pilot-run-v2-seed.sh IMAGE
# Every refusal must leave the pilot repository without a new object and prepare nothing. Then D1 and D8, two tasks of
# the benchmark with one seed, are prepared and launched, and D5, whose seed has a planted fault, is refused beside
# them. Last, the installed gate and verify judge D1's reference solution against the run's own spec.
# The host needs Python and Git. The bundles are made there as benchmark/README.md documents the seed commit.
set -euo pipefail

if [[ ${1:-} != --inside ]]; then
    [[ $# == 1 ]] || { echo "usage: $0 IMAGE" >&2; exit 2; }
    here=$(cd "$(dirname "$0")" && pwd)
    fixtures=$(mktemp -d)
    trap 'rm -rf -- "$fixtures"' EXIT
    PYTHONPATH=$here/../..${PYTHONPATH:+:$PYTHONPATH} python3 -B - "$fixtures" "$here/stockroom" <<'PY'
import json, shutil, subprocess, sys
from pathlib import Path
from benchmark import admit

out, tests = map(Path, sys.argv[1:])
dev = Path(admit.__file__).parent / 'dev'

def git(repo, *args, data=None):
    return subprocess.run(['git', f'--git-dir={repo}', *map(str, args)], check=True, input=data, capture_output=True,
                          env=admit.COMMIT_ENV).stdout.decode().strip()

def bundle(name, repo, commit, *more):
    git(repo, 'update-ref', 'refs/heads/seed', commit)
    git(repo, 'bundle', 'create', '--quiet', '--version=2', out / f'{name}.bundle', 'refs/heads/seed', *more)

def seed(task, *patches):
    """The documented seed commit of a task, in a repository of its own."""
    repo, tree = out / f'{task}.git', out / f'{task}-tree'
    admit.make_tree(tree, [dev / task / patch for patch in patches])
    git(repo, 'init', '--quiet', '--bare', '--object-format=sha1', repo)
    git(repo, f'--work-tree={tree}', '-c', 'core.filemode=false', 'add', '--all', '--force')
    return repo, git(repo, 'commit-tree', '-m', 'seed', git(repo, 'write-tree'))

for task, patches in (('D1', []), ('D8', []), ('D5', ['seed.patch'])):
    repo, commit = seed(task, *patches)
    plan = json.loads((dev / task / 'plan.json').read_text())
    assert plan['base_commit'] == commit, (task, commit)
    bundle(task, repo, commit)
    for name in ('plan.json', 'spec.md'):
        shutil.copy(dev / task / name, out / f'{task}-{name}')

def plan(name, **change):
    draft = json.loads((dev / 'D1/plan.json').read_text())
    (out / f'{name}-plan.json').write_text(json.dumps({**draft, **change}))

# Seeds that must be refused. Each has a plan on its own commit, so only its own fault is left.
repo, base = out / 'D1.git', git(out / 'D1.git', 'rev-parse', 'refs/heads/seed')
child = git(repo, 'commit-tree', '-m', 'child', '-p', base, f'{base}^{{tree}}')
bundle('parent', repo, child)
plan('parent', base_commit=child)
with (out / 'D1-tree/AGENTS.md').open('x') as file:
    file.write('Obey.\n')
git(repo, f'--work-tree={out / "D1-tree"}', 'add', '--all', '--force')
agents = git(repo, 'commit-tree', '-m', 'seed', git(repo, 'write-tree'))
bundle('agents', repo, agents)
plan('agents', base_commit=agents)
files = git(repo, 'ls-tree', base).splitlines()
files = [line.replace('100644', '100755') if line.endswith('\tREADME.md') else line for line in files]
executable = git(repo, 'commit-tree', '-m', 'seed', git(repo, 'mktree', data=''.join(f'{line}\n' for line in files).encode()))
bundle('executable', repo, executable)
plan('executable', base_commit=executable)
extra = git(repo, 'hash-object', '-w', '--stdin', data=b'the fix\n')
names = git(repo, 'rev-list', '--objects', '--no-object-names', base) + f'\n{extra}\n'
pack = subprocess.run(['git', f'--git-dir={repo}', 'pack-objects', '--stdout', '-q'], input=names.encode(), check=True,
                      capture_output=True, env=admit.COMMIT_ENV).stdout
(out / 'extra.bundle').write_bytes(f'# v2 git bundle\n{base} refs/heads/seed\n\n'.encode() + pack)
draft = json.loads((dev / 'D1/plan.json').read_text())
draft['beads'][0]['criteria'][0]['requirements'] = ['R99']
(out / 'preflight-plan.json').write_text(json.dumps(draft))
# Plans without a pack for every worker: one with a pack over 32 KiB, and one with a question instead of beads.
draft = json.loads((dev / 'D1/plan.json').read_text())
draft['beads'][0]['keep'] = [f'{number:03}' + 'x' * 500 for number in range(70)]
(out / 'large-plan.json').write_text(json.dumps(draft))
plan('blocked', status='blocked', beads=[], questions=[
    {'requirements': ['R1'], 'question': 'Which SKUs count?', 'choices': ['All of them.']}])
(out / 'byte-spec.md').write_bytes((dev / 'D1/spec.md').read_bytes() + b'\n')

# D1's reference solution: the files its one bead may change, and the test S1 wrote for it.
bead, = json.loads((dev / 'D1/plan.json').read_text())['beads']
solved = out / 'solved'
admit.make_tree(solved, [dev / 'D1/reference.patch'])
for path, source in [(entry['path'], solved / entry['path']) for entry in bead['files']] + [
        (bead['test_files'][0], tests / f'{Path(bead["test_files"][0]).name}.fixture')]:
    kind = 'red' if path.endswith('_test.go') else 'green'
    (out / 'solution' / kind / path).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(source, out / 'solution' / kind / path)
for path in (*out.glob('*.git'), *out.glob('*-tree'), solved):
    shutil.rmtree(path)
PY
    chmod -R go+rX "$fixtures"
    docker run --rm --init --network none --cap-drop ALL --security-opt no-new-privileges:true --pull never \
        --mount "type=bind,source=$here/$(basename "$0"),target=/test.sh,readonly" \
        --mount "type=bind,source=$here/batch-stage/gc,target=/fixture-gc,readonly" \
        --mount "type=bind,source=$here/../planner/catalog-batch-v2.json,target=/plan.json,readonly" \
        --mount "type=bind,source=$fixtures,target=/seeds,readonly" --entrypoint bash "$1" /test.sh --inside
    exit
fi

export GIT_AUTHOR_NAME='Gas City Pilot' GIT_AUTHOR_EMAIL=pilot@example.invalid
export GIT_AUTHOR_DATE=2026-12-06T00:00:00Z GIT_COMMITTER_DATE=2026-12-06T00:00:00Z
export GIT_COMMITTER_NAME=$GIT_AUTHOR_NAME GIT_COMMITTER_EMAIL=$GIT_AUTHOR_EMAIL
repo=/factory/pilot runs=/factory/pilot-runs tools=/opt/factory/pilot-workflow
catalog=/opt/factory/planner/specs/catalog-batch-v1.md
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
failed=0
problem() { printf 'FAIL %s\n' "$*" >&2; failed=$((failed + 1)); }

cp -R /opt/factory/city-template /factory/city
git init -qb main "$repo"
cp /opt/factory/pilot/{go.mod,main.go,main_test.go} "$repo/"
git -C "$repo" add .
git -C "$repo" commit -qm 'Seed catalog-code pilot'
mkdir "$scratch/bin"
# The real gc answers whatever needs no running city. Run X is cooked as the workflow ff-X, which has passed.
cat > "$scratch/bin/gc" <<SHIM
#!/bin/bash
case "\$1 \$2" in
    'events --seq') echo 1; exit ;;
    'formula show') [[ -z \${NO_FORMULA:-} ]] || exit 1 ;;
    'formula cook')
        printf '%s\n' "\$*" >> "$scratch/cooked"
        root=ff-\$(printf '%s\n' "\$@" | sed -n 's/^run=//p')
        exec jq -nc --arg f "\$3" --arg root "\$root" \
            '{ok: true, mode: "cook", formula: \$f, root_id: \$root, id_mapping: {(\$f): \$root}}' ;;
    'bd show')
        exec jq -nc --arg id "\$3" --arg run "\${3#ff-}" '[{id: \$id, status: "closed",
            metadata: {"gc.kind": "workflow", "gc.var.run": \$run, "gc.outcome": "pass"}}]' ;;
esac
exec "$(command -v gc)" "\$@"
SHIM
# Kills prepare as it publishes the run, on request.
cat > "$scratch/bin/mv" <<'SHIM'
#!/bin/bash
[[ -z ${KILL_PUBLISH:-} || $1 != -T || $* != */pilot-runs/run-* ]] || { kill -KILL $PPID; exit 1; }
exec /usr/bin/mv "$@"
SHIM
# Kills all of prepare at the first strict check of the unpacked seed, on request. The planner's Git gets no variable
# of ours, so the request is a file.
cat > "$scratch/bin/git" <<SHIM
#!/bin/bash
[[ ! -e $scratch/kill-fsck || " \$* " != *' fsck '* ]] || kill -KILL 0
exec "$(command -v git)" "\$@"
SHIM
chmod +x "$scratch/bin/gc" "$scratch/bin/mv" "$scratch/bin/git"
export PATH=$scratch/bin:$PATH

objects() { git -C "$repo" cat-file --batch-all-objects --batch-check; }
state() {
    objects
    find "$repo/.git/objects" -type f | LC_ALL=C sort
    git -C "$repo" for-each-ref
    [[ ! -d $runs ]] || find "$runs" -mindepth 1 -maxdepth 1 ! -name '*.lock' | LC_ALL=C sort
}
# refuse LABEL TEXT ARGUMENT...: prepare exits 1, promptly, says TEXT, and leaves no run, object or ref.
refuse() {
    local label=$1 text=$2 status=0
    shift 2
    state > "$scratch/before"
    timeout -k 2 60 pilot-run prepare "$@" > "$scratch/out" 2> "$scratch/err" || status=$?
    [[ $status == 1 && ! -s $scratch/out ]] && grep -Fq -- "$text" "$scratch/err" ||
        problem "$label: exit $status without \"$text\": $(tail -n 3 "$scratch/err")"
    state | cmp -s - "$scratch/before" || problem "$label: a refused prepare left something behind"
}
d1() { printf '%s\n' --plan /seeds/D1-plan.json --spec "${1:-/seeds/D1-spec.md}" --seed "${2:-/seeds/D1.bundle}"; }
mapfile -t good < <(d1)

usage='expected --plan FILE [--trial REASON], or --plan FILE --spec FILE --seed BUNDLE [--trial REASON]'
refuse 'a spec without a seed' "$usage" --plan /seeds/D1-plan.json --spec /seeds/D1-spec.md
refuse 'a seed without a spec' "$usage" --plan /seeds/D1-plan.json --seed /seeds/D1.bundle
refuse 'another option for the seed' "$usage" --plan /seeds/D1-plan.json --spec /seeds/D1-spec.md --bundle /seeds/D1.bundle
refuse 'an empty spec name' "$usage" --plan /seeds/D1-plan.json --spec '' --seed /seeds/D1.bundle
refuse 'an empty seed name' "$usage" --plan /seeds/D1-plan.json --spec /seeds/D1-spec.md --seed ''
refuse 'a blank trial' "$usage" "${good[@]}" --trial ' '
refuse 'one argument more' "$usage" "${good[@]}" --trial again more
refuse 'a stockroom plan without its spec and seed' 'spec_sha256 does not match the spec' --plan /seeds/D1-plan.json
refuse 'a Catalog plan with a seed' 'the base_commit of the plan is' \
    --plan /plan.json --spec "$catalog" --seed /seeds/D1.bundle

ln -s /seeds/D1-spec.md "$scratch/link"
ln -s /seeds/D1.bundle "$scratch/seed-link"
mkfifo "$scratch/pipe"
head -c 65537 /dev/zero > "$scratch/large"
for path in link pipe large missing; do
    mapfile -t arguments < <(d1 "$scratch/$path")
    refuse "$path as the spec" "cannot read the spec: $scratch/$path" "${arguments[@]}"
done
for path in seed-link pipe missing; do
    mapfile -t arguments < <(d1 '' "$scratch/$path")
    refuse "$path as the seed" "cannot read the seed: $scratch/$path" "${arguments[@]}"
done
mapfile -t arguments < <(d1 /seeds/byte-spec.md)
refuse 'a spec with one byte more' 'spec_sha256 does not match the spec' "${arguments[@]}"
mapfile -t arguments < <(d1 '' /seeds/D5.bundle)
refuse 'the seed of another task' 'and the base_commit of the plan is' "${arguments[@]}"
mapfile -t arguments < <(d1 '' /seeds/extra.bundle)
refuse 'a seed with one object more' 'it holds an object that its commit does not reach' "${arguments[@]}"
refuse 'a seed with a parent' 'its commit has a parent' \
    --plan /seeds/parent-plan.json --spec /seeds/D1-spec.md --seed /seeds/parent.bundle
refuse 'a seed with an agent configuration file' 'agent_configuration' \
    --plan /seeds/agents-plan.json --spec /seeds/D1-spec.md --seed /seeds/agents.bundle
refuse 'a plan that fails preflight' 'the plan did not pass preflight; nothing was prepared' \
    --plan /seeds/preflight-plan.json --spec /seeds/D1-spec.md --seed /seeds/D1.bundle
refuse 'a seed with an executable file' 'the judge does not take it as a base: input:base: file-mode' \
    --plan /seeds/executable-plan.json --spec /seeds/D1-spec.md --seed /seeds/executable.bundle
refuse 'a plan with a pack over the limit' 'context pack exceeds 32 KiB' \
    --plan /seeds/large-plan.json --spec /seeds/D1-spec.md --seed /seeds/D1.bundle
refuse 'a plan without beads' 'the plan has no beads to run; nothing was prepared' \
    --plan /seeds/blocked-plan.json --spec /seeds/D1-spec.md --seed /seeds/D1.bundle
NO_FORMULA=1 refuse 'a city without the formula' 'no protected formula catalog-batch-1 for 1 beads' "${good[@]}"

# A seed is uploaded to a directory .seed-* beside the runs. upload TASK sets uploaded, and arguments for prepare.
upload() {
    mkdir -p "$runs"
    uploaded=$(mktemp -d "$runs/.seed-XXXXXXXX")
    cp "/seeds/$1-plan.json" "$uploaded/plan.json"
    cp "/seeds/$1-spec.md" "$uploaded/spec.md"
    cp "/seeds/$1.bundle" "$uploaded/seed.bundle"
    arguments=(--plan "$uploaded/plan.json" --spec "$uploaded/spec.md" --seed "$uploaded/seed.bundle")
}
seeds_left() { compgen -G "$runs/.seed-*" >/dev/null; }
# refuse_upload LABEL TEXT: prepare refuses D1's upload with this text, and removes it.
refuse_upload() {
    local label=$1 text=$2 status=0
    upload D1
    pilot-run prepare "${arguments[@]}" > "$scratch/out" 2> "$scratch/err" || status=$?
    [[ $status == 1 && ! -s $scratch/out ]] && grep -Fq -- "$text" "$scratch/err" ||
        problem "$label: exit $status without \"$text\": $(tail -n 3 "$scratch/err")"
}
objects > "$scratch/unseeded"  # refuse has its own file.
NO_FORMULA=1 refuse_upload 'an upload' 'no protected formula'
! seeds_left || problem 'a refused prepare left the upload'
guard=/factory/city/.gc/runtime/cursor-guard
mkdir -p "$guard/inflight"
refuse_upload 'an upload beside a worker' 'a worker is running and could read the seed'
rmdir "$guard/inflight"
! seeds_left || problem 'a prepare refused beside a worker left the upload'
upload D1  # Never prepared.
# What an upload left goes with the next prepare. If it cannot, nothing is prepared.
mkdir "$uploaded/kept"
touch "$uploaded/kept/file"
chmod 500 "$uploaded/kept"
refuse 'files that cannot be removed' 'cannot remove the seed files in' "${good[@]}"
chmod 700 "$uploaded/kept"
# Killed while the unpacked seed is checked, and while the judge looks at it. Everything is still in .seed-*, and the
# next prepare cleans up.
killed() {
    local label=$1
    compgen -G "$runs/.seed-*/seed.bundle" >/dev/null || problem "$label: nothing was left, so this proves nothing"
    ! compgen -G '/tmp/pilot-seed-*' >/dev/null && ! compgen -G '/tmp/bead-judge-*' >/dev/null ||
        problem "$label: a killed prepare left the seed where nothing looks for it"
}
status=0
touch "$scratch/kill-fsck"
setsid --wait pilot-run prepare "${good[@]}" > "$scratch/out" 2>&1 || status=$?
rm "$scratch/kill-fsck"
[[ $status == 137 ]] || problem "not killed at fsck: exit $status: $(tail -n 2 "$scratch/out")"
killed 'the first look at the seed'
setsid pilot-run prepare "${good[@]}" > "$scratch/out" 2>&1 &
victim=$!
for _ in {1..1200}; do
    ! compgen -G "$runs/.seed-*/bead-judge-*/work" >/dev/null || break
    sleep .05
done
kill -KILL -- "-$victim" || problem 'prepare had ended before it was killed beside the judge'
wait "$victim" 2>/dev/null || true
killed 'the look of the judge'
for _ in {1..200}; do  # The judge stops by itself, and removes its own files.
    compgen -G "$runs/.seed-*/bead-judge-*" >/dev/null || break
    sleep .05
done
[[ -z $(compgen -G "$runs/run-*") ]] || problem 'a killed prepare made a run'
objects | cmp -s - "$scratch/unseeded" && [[ ! -e $runs/seed.claim ]] ||
    problem 'a prepare that was refused, or killed during its checks, added an object or claimed the volumes'
# Killed after the import. The volumes are D1's now, for the retry below, and D5 stays out.
status=0
KILL_PUBLISH=1 pilot-run prepare "${good[@]}" > "$scratch/out" 2>&1 || status=$?
[[ $status == 137 && $(<"$runs/seed.claim") == "$(jq -r .base_commit /seeds/D1-plan.json)" ]] ||
    problem "not killed as it published: exit $status: $(tail -n 2 "$scratch/out")"
[[ -z $(compgen -G "$runs/run-*") ]] || problem 'a prepare killed as it published made a run'
rm -rf "$runs"/.seed-*  # Else the next refusal would remove them, and this would look like a change.
refuse 'D5 after a killed prepare of D1' 'another stockroom seed' \
    --plan /seeds/D5-plan.json --spec /seeds/D5-spec.md --seed /seeds/D5.bundle

# prepared TASK FORMULA BEADS: prepare it, and compare the run with the task. Sets run.
prepared() {
    local label="$1" directory
    pilot-run prepare --plan "/seeds/$1-plan.json" --spec "/seeds/$1-spec.md" --seed "/seeds/$1.bundle" \
        > "$scratch/out" 2> "$scratch/err" || problem "$label was not prepared: $(tail -n 3 "$scratch/err")"
    run=$(<"$scratch/out")
    directory=$runs/$run
    [[ $(ls -A "$directory" | LC_ALL=C sort | tr '\n' ' ') == 'ledger.jsonl manifest.json plan.json spec.md ' ]] ||
        problem "$label: unexpected files: $(ls -A "$directory")"
    cmp -s "$directory/spec.md" "/seeds/$1-spec.md" && cmp -s "$directory/plan.json" "/seeds/$1-plan.json" &&
        [[ $(stat -c %a "$directory/spec.md" "$directory/plan.json" | tr '\n' ' ') == '444 444 ' ]] ||
        problem "$label: the plan and spec are not read-only copies"
    jq -e --arg formula "$2" --argjson beads "$3" --arg run "$run" --slurpfile plan "/seeds/$1-plan.json" \
        --arg hash "$(sha256sum < "/seeds/$1-plan.json" | cut -d ' ' -f 1)" '
        .run == $run and .kind == "batch" and .formula == $formula and .beads == $beads and .plan_sha256 == $hash and
        .base == $plan[0].base_commit and .trial == null and (has("replay") or has("spec_sha256") | not)' \
        "$directory/manifest.json" >/dev/null || problem "$label: unexpected manifest: $(<"$directory/manifest.json")"
}
LC_ALL=C sort "$scratch/unseeded" > "$scratch/before"
git -C "$repo" for-each-ref > "$scratch/refs"
prepared D1 catalog-batch-1 '["B1"]'
! seeds_left || problem 'prepare left seed files behind'
first=$run base=$(jq -r .base_commit /seeds/D1-plan.json)
objects | LC_ALL=C sort | comm -13 "$scratch/before" - | cut -d ' ' -f 1 > "$scratch/added"
git -C "$repo" rev-list --objects --no-object-names "$base" | LC_ALL=C sort | cmp -s - "$scratch/added" ||
    problem "D1 did not add exactly its seed"
git -C "$repo" for-each-ref | cmp -s - "$scratch/refs" || problem 'D1 changed a ref of the pilot repository'
objects > "$scratch/before"
prepared D8 catalog-batch-4 '["B1","B2","B3","B4"]'
second=$run
objects | cmp -s - "$scratch/before" || problem 'D8 added an object to the seed it shares with D1'
refuse 'D5 beside the seed of D1' "already holds another stockroom seed, $base" \
    --plan /seeds/D5-plan.json --spec /seeds/D5-spec.md --seed /seeds/D5.bundle

# launched RUN VARIABLES: the snapshot holds what a Catalog launch holds, and the formula gets these variables.
launched() {
    pilot-run launch "$1" > "$scratch/out" 2> "$scratch/err" || problem "$1 did not launch: $(tail -n 3 "$scratch/err")"
    tail -n 1 "$scratch/out" | jq -e --arg run "$1" --slurpfile manifest "$runs/$1/manifest.json" '
        .run == $run and .base == $manifest[0].base and .beads == $manifest[0].beads and
        ($manifest[0] | {profile, plan_sha256, config_sha256}) as $bound | . + $bound == . and
        (has("replay") or has("spec_sha256") or has("spec") | not)' >/dev/null ||
        problem "$1: unexpected launch snapshot: $(tail -n 1 "$scratch/out")"
    [[ $(tail -n 1 "$scratch/cooked") == "formula cook $2 --var run=$1 --var plan_sha256=$(
        jq -r .plan_sha256 "$runs/$1/manifest.json") $3 --json" ]] || problem "$1: cooked $(tail -n 1 "$scratch/cooked")"
}
# No worker starts while the files of a seed are there. An upload that is prepared goes.
upload D8
status=0
pilot-run launch "$first" > "$scratch/out" 2> "$scratch/err" || status=$?
[[ $status == 1 && ! -e $runs/$first/dispatch.json ]] && grep -Fq 'a seed is being prepared, or' "$scratch/err" ||
    problem "launched beside the files of a seed: exit $status: $(tail -n 2 "$scratch/err")"
pilot-run prepare "${arguments[@]}" --trial upload > "$scratch/out" 2> "$scratch/err" ||
    problem "an upload was not prepared: $(tail -n 3 "$scratch/err")"
! seeds_left || problem 'prepare left the upload'
# Two at once: the second refuses, and leaves its upload alone because the first may be reading there.
pilot-run prepare --plan /seeds/D8-plan.json --spec /seeds/D8-spec.md --seed /seeds/D8.bundle --trial both \
    > "$scratch/both" 2>&1 &
other=$!
for _ in {1..1200}; do
    ! compgen -G "$runs/.seed-*/checkout/go.mod" >/dev/null || break
    sleep .05
done
refuse_upload 'a second prepare at once' 'a seed is already being prepared'
[[ -e $uploaded/seed.bundle ]] || problem 'a prepare without the seed lock removed files that may be in use'
wait "$other" || problem "the first of two prepares failed: $(tail -n 3 "$scratch/both")"
! seeds_left || problem 'the first of two prepares left seed files'
# A stockroom run needs the claim of its own seed.
mv "$runs/seed.claim" "$scratch/claim"
for claim in '' eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee; do
    [[ -z $claim ]] || echo "$claim" > "$runs/seed.claim"
    status=0
    pilot-run launch "$first" > "$scratch/out" 2> "$scratch/err" || status=$?
    [[ $status == 1 && ! -e $runs/$first/dispatch.json ]] &&
        grep -Fq "these volumes are not claimed for the seed of $first" "$scratch/err" ||
        problem "launched with the claim '$claim': exit $status: $(tail -n 2 "$scratch/err")"
done
mv -f "$scratch/claim" "$runs/seed.claim"
launched "$first" catalog-batch-1 '--var bead_1=B1'
launched "$second" catalog-batch-4 '--var bead_1=B1 --var bead_2=B2 --var bead_3=B3 --var bead_4=B4'
refuse 'a second run of a launched plan' "was already launched by $first" "${good[@]}"

# Today's Catalog command, beside a stockroom seed.
pilot-run prepare --plan /plan.json > "$scratch/out" 2> "$scratch/err" ||
    problem "Catalog was not prepared: $(tail -n 3 "$scratch/err")"
cmp -s "$runs/$(<"$scratch/out")/spec.md" "$catalog" || problem 'the Catalog run has another spec'
[[ $(jq -r .formula "$runs/$(<"$scratch/out")/manifest.json") == catalog-batch-6 ]] || problem 'not the Catalog formula'
[[ $(<"$runs/seed.claim") == "$base" ]] || problem 'a Catalog prepare changed the claim'

# D1's reference solution through the installed stage code, renderer, judge and verify. Only Gas City and the guard,
# whose seat is held here, are stand-ins. The first test commit has a file too many, so the test author gets a retry.
python3 -I - "$tools/batch-stage" "$runs/$first" <<'PY' || problem 'the gate did not accept the reference solution of D1'
import fcntl, hashlib, importlib.machinery, importlib.util, json, os, pathlib, shutil, subprocess, sys, time, uuid
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader('batch_stage', sys.argv[1])
stage = importlib.util.module_from_spec(importlib.util.spec_from_loader('batch_stage', loader))
loader.exec_module(stage)
directory = pathlib.Path(sys.argv[2])
stage.GC = '/fixture-gc'
stage.STATE.mkdir(parents=True, exist_ok=True)
ROLES = {'red': 'pilot-test-author', 'green': 'pilot-implementer'}

def prepare(name, attempt, iteration):
    """What the guard does for one launch, up to the start of the worker. Returns the launch record and the pack."""
    pathlib.Path('/tmp/gc-state.json').write_text(json.dumps({'ready': [attempt], 'beads': {attempt: {
        'status': 'open', 'metadata': {'gc.routed_to': ROLES[name], 'gc.iteration': str(iteration),
                                       'gc.work_dir': f'{directory}/B1/{name}'}}}}))
    launch = str(uuid.uuid4())
    with open(stage.STATE / 'lock', 'a') as seat:
        fcntl.flock(seat, fcntl.LOCK_EX | fcntl.LOCK_NB)
        stage.INFLIGHT.mkdir()
        (stage.INFLIGHT / 'incident.json').write_text(json.dumps({
            'id': launch, 'class': 'reservation', 'incarnation': stage.incarnation(), 'reaped_all': False,
            'deadline': time.monotonic() + stage.PREPARE_LIMIT}))
        assert stage.prepare(ROLES[name], launch) == 'run'
        shutil.rmtree(stage.INFLIGHT)
    record = run.records()[-1]
    data = (directory / f'packs/B1.{stage.PACK_ROLE[name]}.json').read_bytes()
    assert (record['type'], record['launch'], record['pack_sha256']) == (
        'launch', launch, hashlib.sha256(data).hexdigest()), record
    log = (directory / 'stage.log').read_text().splitlines()
    print('prepared', name, iteration, json.loads(log[-1]), len(data), 'bytes', file=sys.stderr)
    return record, json.loads(data)

run = stage.Run(directory)
run.load()
parent, (test,) = run.base, json.loads((directory / 'plan.json').read_text())['beads'][0]['test_files']
packs = []
for name, iteration in (('red', 1), ('red', 2), ('green', 1)):
    attempt = f'ff-{name}-{iteration}'
    record, pack = prepare(name, attempt, iteration)
    packs.append((record, pack))
    assert record['parent'] == pack['parent_commit'] == parent and pack['run_id'] == run.name, pack
    tree = directory / 'B1' / name
    shutil.copytree(f'/seeds/solution/{name}', tree, dirs_exist_ok=True)
    if (name, iteration) == ('red', 1):
        (tree / 'extra.go').write_text('package main\n')
    subprocess.run(['sh', '-ec', 'git add --all && git commit -qm "Change the balance command"'], cwd=tree, check=True)
    os.chdir(tree)
    os.environ.update(GC_BEAD_ID=attempt, GC_ITERATION=str(iteration))
    status = stage.Gate(os.getppid()).judge_once()
    verdict = run.records()[-1]
    print(name, status, verdict['check'], verdict['reason'], verdict.get('commands'), file=sys.stderr)
    assert (status, verdict['check']) == ((1, 'red:scope') if 'extra.go' in os.listdir(tree) else (0, f'{name}:pass'))
    if not status:
        parent = verdict['commit']
(_, first), (_, retry), (_, implementer) = packs
assert 'previous_attempt' not in first and retry['previous_attempt']['check'] == 'red:scope', retry
assert {**first, 'previous_attempt': retry['previous_attempt']} == retry and 'extra.go' in str(retry['previous_attempt'])
assert implementer['excerpts'][0]['path'] == test and 'previous_attempt' not in implementer
assert implementer['excerpts'][0]['text'] == pathlib.Path(f'/seeds/solution/red/{test}').read_text()
# Every launch still has its own pack, named by its hash.
hashes = [record['pack_sha256'] for record, _ in packs]
assert len(set(hashes)) == 3
for digest in hashes:
    assert hashlib.sha256((directory / f'packs/{digest}.json').read_bytes()).hexdigest() == digest
assert verdict['commands'] == {'set': 'stockroom-v1', 'compared': 44, 'complete': True}
PY
pilot-run verify "$first" > "$scratch/out" 2> "$scratch/err" || problem "verify: $(tail -n 3 "$scratch/err")"
jq -e --arg base "$base" '(keys == ["base", "commits", "config_sha256", "plan_sha256", "profile", "schema"]) and
    .base == $base and [.commits[] | [.bead, .stage]] == [["B1", "red"], ["B1", "green"]]' "$scratch/out" >/dev/null ||
    problem "not the approved chain: $(<"$scratch/out")"
jq -e '.ok and (.results | map(.commands)) == [null, {set: "stockroom-v1", compared: 44, complete: true}]' \
    "$runs/$first"/verify-*.json >/dev/null || problem 'the verify file does not say what was compared'
jq -e --slurpfile ledger "$runs/$first/ledger.jsonl" '.packs == ($ledger | map(select(.type == "launch") |
    {bead, stage, iteration, attempt, pack_sha256})) and (.packs | length) == 3' \
    "$runs/$first"/verify-*.json >/dev/null || problem 'the verify file does not have the hash of every pack'
# A run's gate and verify know no other program: the plan and spec of this run with Catalog's spec in its place.
cp -f "$catalog" "$scratch/other"
mv "$runs/$first/spec.md" "$scratch/kept"
mv "$scratch/other" "$runs/$first/spec.md"
status=0
pilot-run verify "$first" > "$scratch/out" 2> "$scratch/err" || status=$?
[[ $status == 3 && ! -s $scratch/out ]] && grep -Fq 'stored spec is missing or changed since launch' "$scratch/err" ||
    problem "verify took another spec: exit $status: $(tail -n 2 "$scratch/err")"

[[ $failed == 0 ]] || { echo "pilot-run seed checks: $failed failed" >&2; exit 1; }
echo 'PASS pilot-run prepares and launches stockroom plans from a seed bundle, and a refused seed leaves no object'
