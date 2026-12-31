#!/usr/bin/env bash
# Regression test for the green gate recheck in the batch factory image. Offline, no city and no model:
#   infra/tests/pilot-run-v2-green-recheck.sh IMAGE
# Workers can write a single-bead run's artifacts/green.json. `pilot-run review` and `pilot-run wait`
# must rerun the root-owned green gate on the worktree before they accept it, and must leave the
# original gate evidence as it was. No process of the rerun may survive it. Everything here is the image's own: real prepare, real gates and
# real Git. Only the lookup of the finished workflow is a stand-in.
set -euo pipefail

if [[ ${1:-} != --inside ]]; then
    [[ $# == 1 ]] || { echo "usage: $0 IMAGE" >&2; exit 2; }
    exec docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges:true --pull never \
        --mount "type=bind,source=$(cd "$(dirname "$0")" && pwd)/$(basename "$0"),target=/test.sh,readonly" \
        --mount "type=bind,source=$(cd "$(dirname "$0")" && pwd)/batch-stage/git,target=/usr/local/bin/git,readonly" \
        --entrypoint bash "$1" /test.sh --inside
fi

export GIT_AUTHOR_NAME=Fixture GIT_AUTHOR_EMAIL=fixture@example.invalid
export GIT_COMMITTER_NAME=$GIT_AUTHOR_NAME GIT_COMMITTER_EMAIL=$GIT_AUTHOR_EMAIL
gates=/opt/factory/pilot-gates/assets/pilot repo=/factory/pilot root=ff-recheck1
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
failed=0
problem() { printf 'FAIL %s\n' "$*" >&2; failed=$((failed + 1)); }

# A finished single-bead run: prepared by pilot-run, both gates passed, launch snapshot recorded.
cp -R /opt/factory/city-template /factory/city
git init -qb main "$repo"
cp /opt/factory/pilot/{go.mod,main.go,main_test.go} "$repo/"
git -C "$repo" add .
git -C "$repo" commit -qm base
real_gc=$(command -v gc)
mkdir "$scratch/bin"
cat > "$scratch/bin/gc" <<EOF
#!/bin/bash
if [[ "\$1 \$2 \$3" == "bd show $root" ]]; then exec cat "$scratch/workflow.json"; fi
exec "$real_gc" "\$@"
EOF
chmod +x "$scratch/bin/gc"
export PATH=$scratch/bin:$PATH

# Workers can write the shared repository's config and attributes. A command they name there must not run in
# pilot-run's own Git (`check` and its rerun are the single-bead gate, which this does not cover).
marks=$scratch/marks
mark() { printf '#!/bin/sh\ntouch "%s-%s"\ncat\n' "$marks" "$1" > "$scratch/bin/$1"; chmod +x "$scratch/bin/$1"; }
ran() { compgen -G "$marks-*" >/dev/null; }
for command in smudge external command textconv; do mark "$command"; done
git -C "$repo" config filter.worker.smudge "$scratch/bin/smudge"
printf '*.go filter=worker diff=worker\n' > "$repo/.git/info/attributes"
git -C "$repo" worktree add -q --detach "$scratch/control" && git -C "$repo" worktree remove --force "$scratch/control"
ran && rm -f "$marks"-* || problem 'the control ran no configured filter'
run=$(pilot-run prepare --task help "$(git -C "$repo" rev-parse HEAD)" 2> "$scratch/prepare.err") ||
    { cat "$scratch/prepare.err" >&2; exit 1; }
dir=/factory/pilot-runs/$run
! ran || problem 'prepare ran a filter from the repository config'
git -C "$repo" config --remove-section filter.worker

# A live worker of another run adds the filter just after each listing of the config (see batch-stage/git).
cp "$repo/.git/config" /tmp/config-listed
printf '[filter "worker"]\n\tsmudge = %s\n' "$scratch/bin/smudge" | cat /tmp/config-listed - > /tmp/config-used
pilot-batch() { python3 -I /opt/factory/pilot-workflow/pilot-batch "$@"; }
pilot-batch git -C "$repo" archive HEAD >/dev/null
ran && rm -f "$marks"-* || problem 'the control ran no filter that was added after the listing'
raced=$(pilot-run prepare --task help "$(git -C "$repo" rev-parse HEAD)" 2> "$scratch/prepare.err") ||
    problem "prepare failed beside a worker that changes the config: $(tail -n 1 "$scratch/prepare.err")"
! ran || problem 'prepare ran a filter that a worker added after the listing'
cp /tmp/config-listed "$repo/.git/config"
rm -f /tmp/config-listed /tmp/config-used "$marks"-*
for tree in tests implementation; do
    [[ -z $(git -C "/factory/pilot-runs/$raced/$tree" status --porcelain --untracked-files=all) &&
        $(git -C "/factory/pilot-runs/$raced/$tree" symbolic-ref --short HEAD) == "pilot/$raced/$tree" ]] ||
        problem "prepare left no clean $tree worktree on its own branch"
done
jq --arg root "$root" --arg hash "$(sha256sum "$dir/manifest.json" | cut -d ' ' -f 1)" \
    '{workflow_id: $root, events_after: 0, pre_launch: (. + {main: .base, manifest_sha256: $hash})}' \
    "$dir/manifest.json" > "$dir/dispatch.json"
workflow() {
    jq -n --arg id "$root" --arg run "$run" --arg outcome "$1" '[{id: $id, status: "closed",
        metadata: {"gc.kind": "workflow", "gc.var.run": $run, "gc.outcome": $outcome}}]' > "$scratch/workflow.json"
}
workflow pass

cat >> "$dir/tests/main_test.go" <<'EOF'

func TestHelp(t *testing.T) {
	var out, errOut bytes.Buffer
	if status := run([]string{"--help"}, &out, &errOut); status != 0 || out.String() != "usage: catalog-check CODE\n" || errOut.Len() != 0 {
		t.Fatalf("PILOT_HELP_FAILED: got (%d, %q, %q)", status, &out, &errOut)
	}
}
EOF
git -C "$dir/tests" commit -qam test
# A killed gate leaves its scratch directory. The next gate removes it once no gate can still be using it, and nothing
# else: not a file, a link, a longer or shorter name, or the directory that it searches.
tmp=/tmp/gascity-pilot-check-tmpdir01
mkdir -p "$tmp"/{gascity-pilot-check-{killed01,running1,logs,killed01-logs},pilot-check-killed01}
touch "$tmp/gascity-pilot-check-file0001"
ln -s "$tmp/gascity-pilot-check-logs" "$tmp/gascity-pilot-check-link0001"
touch -h -d '2 hours ago' "$tmp"/{gascity-pilot-check-{killed01,logs,killed01-logs,file0001,link0001},pilot-check-killed01} "$tmp"
entries() { find "$tmp" -mindepth 1 -maxdepth 1 ! -name "${1:-}" -printf '%f\n' | sort; }
kept=$(entries gascity-pilot-check-killed01)
export TMPDIR=$tmp
(cd "$dir/tests" && "$gates/check-red") > "$scratch/red.log" 2>&1 || { cat "$scratch/red.log" >&2; exit 1; }
sed -i '/if len(args) != 1 {/i\	if len(args) == 1 \&\& args[0] == "--help" { fmt.Fprintln(out, "usage: catalog-check CODE"); return 0 }' \
    "$dir/implementation/main.go"
git -C "$dir/implementation" commit -qam implementation
(cd "$dir/implementation" && "$gates/check-green") > "$scratch/green.log" 2>&1 || { cat "$scratch/green.log" >&2; exit 1; }
unset TMPDIR
[[ $(entries) == "$kept" ]] || problem "the gates left or removed the wrong scratch directories: $(entries)"
rm -rf "$tmp"
[[ ! -e ~/.cache/go-build ]] || problem 'a gate used the build cache that workers can write'
good=$(git -C "$dir/implementation" rev-parse HEAD)
evidence() { (cd "$dir/artifacts" && find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum); }

# expect LABEL ACTION STATUS TEXT...: the command exits so, every TEXT is in its output, and the
# gate evidence it found is untouched.
expect() {
    local label=$1 action=$2 expected=$3 status=0 before text
    local -a options=()
    shift 3
    [[ $action != wait ]] || options=(--timeout 5s)
    before=$(evidence)
    pilot-run "$action" "$run" "${options[@]}" > "$scratch/out" 2> "$scratch/err" || status=$?
    [[ $status == "$expected" ]] || problem "$label: $action exited $status, not $expected"
    for text in "$@"; do
        grep -Fq -- "$text" "$scratch/out" "$scratch/err" || problem "$label: $action did not say: $text"
    done
    if [[ $expected != 0 ]] && grep -Eq '^Verified commit|: pass \(workflow' "$scratch/out"; then
        problem "$label: $action accepted the run"
    fi
    [[ $(evidence) == "$before" ]] || problem "$label: $action changed the original gate evidence"
    printf '%s: %s exit %s: %s\n' "$label" "$action" "$status" "$(grep '^pilot' "$scratch/err" | tail -n 1)"
}
accepted() {
    expect "$1" review 0 "Verified commit: $good"
    expect "$1" wait 0 "Run $run: pass"
}

accepted 'good run'
rechecks=("$dir"/green-recheck-*/green.json)
[[ ${#rechecks[@]} == 2 && -f ${rechecks[0]} ]] &&
    jq -es --arg commit "$good" 'all(.[]; .result == "pass" and .commit == $commit)' "${rechecks[@]}" >/dev/null ||
    problem 'good run: review and wait did not each record a passing rerun of their own'

# A rerun that gives no verdict says so, and why. It does not blame the commit.
export GOTMPDIR=/nonexistent
for action in review wait; do
    expect 'Go fails in the rerun' "$action" 3 \
        "green recheck of $run: no verdict, because the approved base fails too: Go test suite failed"
    ! grep -q 'green gate rejected' "$scratch/out" "$scratch/err" || problem "Go fails in the rerun: $action blamed the commit"
done
unset GOTMPDIR
grep -q /nonexistent "$dir"/green-recheck-*/green-base.log || problem 'the rerun kept no output of the approved base'
accepted 'Go works again'

# The diff that review prints is Git's own, whatever diff command the repository names.
git -C "$repo" config diff.external "$scratch/bin/external"
git -C "$repo" config diff.worker.command "$scratch/bin/command"
git -C "$repo" config diff.worker.textconv "$scratch/bin/textconv"
git -C "$repo" diff "$good~2" "$good" -- >/dev/null
ran && rm -f "$marks"-* || problem 'the control ran no configured diff command'
expect 'planted diff commands' review 0 '+	if len(args) == 1 && args[0] == "--help"'
! ran || problem 'review ran a diff command from the repository config'
rm "$repo/.git/info/attributes"
git -C "$repo" config --unset diff.external
git -C "$repo" config --remove-section diff.worker

# review and wait read main under a time limit. In a partial clone, a missing commit there makes Git fetch it with a
# command that the config names.
cp "$repo/.git/config" "$scratch/config"
git -C "$repo" config core.repositoryFormatVersion 1
git -C "$repo" config extensions.partialClone worker
git -C "$repo" config remote.worker.promisor true
git -C "$repo" config remote.worker.url "$repo"
git -C "$repo" config remote.worker.uploadpack "touch $marks-uploadpack; false"
accepted 'a partial clone that lacks nothing'
main=$(<"$repo/.git/refs/heads/main")
printf '%040d\n' 12 > "$repo/.git/refs/heads/main"
git -C "$repo" show-ref --verify --hash refs/heads/main >/dev/null 2>&1 </dev/null || true
ran && rm -f "$marks"-* || problem 'the control ran no configured fetch command'
for action in review wait; do
    expect 'planted fetch command' "$action" 3 "could not read current refs/heads/main for $run"
    ! ran || problem "$action ran a fetch command from the repository config"
    rm -f "$marks"-*
done
printf '%s\n' "$main" > "$repo/.git/refs/heads/main"
cp "$scratch/config" "$repo/.git/config"
accepted 'the restored repository'

# The original record with another commit in it.
forge() { jq --arg commit "$1" '.commit = $commit' "$scratch/green.json" > "$dir/artifacts/green.json"; }
cp "$dir/artifacts/green.json" "$scratch/green.json"

# The commit is one the gate refuses, and the record says it passed.
printf 'package main\n' > "$dir/implementation/extra.go"
git -C "$dir/implementation" add extra.go
git -C "$dir/implementation" commit -qm unapproved
unapproved=$(git -C "$dir/implementation" rev-parse HEAD)
forge "$unapproved"
for action in review wait; do
    expect 'forged record, refused commit' "$action" 3 'pilot green: expected exactly one commit on' \
        "green gate rejected implementation worktree for $run"
done

# The worktree is good, but the record names a commit the gate did not check.
git -C "$dir/implementation" reset -q --hard "$good"
for action in review wait; do
    expect 'forged record, good worktree' "$action" 3 "green.json commit disagrees with implementation worktree for $run"
done

# A passing rerun does not stand in for a missing or failed original.
jq '.result = "fail"' "$scratch/green.json" > "$dir/artifacts/green.json"
for action in review wait; do
    expect 'failed record' "$action" 3 "no passing green record for $run"
done
rm "$dir/artifacts/green.json"
for action in review wait; do
    expect 'missing record' "$action" 3 "no passing green record for $run"
done
cp "$scratch/green.json" "$dir/artifacts/green.json"

workflow fail
expect 'failed workflow' review 1 'workflow has not passed'
expect 'failed workflow' wait 1 "Run $run: fail"
workflow pass
accepted 'restored run'

# The gate opens the red record itself. It must be a regular file by then, or a FIFO uses up the whole limit.
red=$dir/artifacts/red.json
mv "$red" "$scratch/red.json"
for kind in missing link FIFO; do
    [[ $kind != link ]] || ln -s "$scratch/red.json" "$red"
    [[ $kind != FIFO ]] || mkfifo "$red"
    for action in review wait; do
        SECONDS=0
        expect "$kind red record" "$action" 3 "no readable red record for $run"
        ((SECONDS < 20)) || problem "$kind red record: $action took ${SECONDS}s"
    done
    rm -f "$red"
done
mv "$scratch/red.json" "$red"
accepted 'restored red record'

# program END: commit an implementation that ignores TERM and starts two children which do too, one of them in a
# session of its own, and then END. The original record names it.
program() {
    git -C "$dir/implementation" reset -q --hard "$good^"
    git -C "$dir/implementation" cat-file blob "$good:main.go" |
        sed -e 's/^import (/&\n\t"os\/exec"\n\t"os\/signal"\n\t"syscall"\n\t"time"/' \
            -e 's/^func main() {/&\n\tsignal.Ignore(syscall.SIGTERM)\n\tfor _, name := range []string{"hung", "detached"} {\n\t\tchild := exec.Command("sh", "-c", "trap \x27\x27 TERM; echo > \/tmp\/"+name+"-child; exec sleep 987")\n\t\tchild.SysProcAttr = \&syscall.SysProcAttr{Setsid: name == "detached"}\n\t\t_ = child.Start()\n\t}\n\t'"$1"'/' \
            > "$dir/implementation/main.go"
    /usr/local/go/bin/gofmt -w "$dir/implementation/main.go"
    git -C "$dir/implementation" commit -qam "$1"
    bad=$(git -C "$dir/implementation" rev-parse HEAD)
    forge "$bad"
}
running() { pgrep -af 'sleep 987|catalog-check' || true; }
children() { [[ -e /tmp/hung-child && -e /tmp/detached-child ]]; }

# A program that never ends must not hang review or wait.
program 'time.Sleep(time.Hour)'
# The scratch directory of the recheck, which holds the gate's own.
recheck_scratch() { find /tmp -mindepth 1 -maxdepth 1 -name 'pilot-recheck-*'; }
export PILOT_RECHECK_LIMIT=40 # The gate first compiles with an empty cache.
for action in review wait; do
    SECONDS=0
    expect 'a program that never ends' "$action" 3 'the green recheck gave no answer: check did not finish within 40 seconds' \
        "green gate rejected implementation worktree for $run"
    ((SECONDS >= 40 && SECONDS < 80)) || problem "a program that never ends: $action took ${SECONDS}s; the limit is 40s"
    children || problem "a program that never ends: $action was stopped before it ran the program"
    rm -f /tmp/{hung,detached}-child
    left=$(running)
    [[ -z $left ]] || problem "a program that never ends: $action left processes behind: $left"
    [[ -z $(recheck_scratch) ]] || problem "a program that never ends: $action left $(recheck_scratch)"
done
unset PILOT_RECHECK_LIMIT

# Nor do they outlive a review or wait that is stopped, or killed outright.
for action in review wait; do
    for signal in TERM KILL; do
        label="$action stopped by $signal"
        options=()
        [[ $action != wait ]] || options=(--timeout 5s)
        pilot-run "$action" "$run" "${options[@]}" > "$scratch/out" 2> "$scratch/err" &
        stopped=$!
        SECONDS=0
        until children || ((SECONDS > 60)); do sleep .1; done
        children && [[ -n $(running) ]] || problem "$label: the program never ran"
        [[ -n $(recheck_scratch) ]] || problem "$label: no scratch directory under the name this test looks for"
        kill -"$signal" "$stopped"
        status=0
        wait "$stopped" 2>/dev/null || status=$?
        [[ $status != 0 && ! -s $scratch/out ]] || problem "$label: exit $status: $(<"$scratch/out")"
        SECONDS=0
        while [[ -n $(running)$(recheck_scratch) ]] && ((SECONDS < 10)); do sleep .1; done
        [[ -z $(running) ]] || problem "$label: left processes behind: $(running)"
        [[ -z $(recheck_scratch) ]] || problem "$label: left $(recheck_scratch)"
        printf '%s: exit %s, nothing left after %ss\n' "$label" "$status" "$SECONDS"
        rm -rf /tmp/pilot-recheck-*
        pkill -KILL -f 'sleep 987|catalog-check' || true
        rm -f /tmp/{hung,detached}-child
    done
done

# Nor one that ends as it should, which the gate accepts.
program '_ = time.Now()'
for action in review wait; do
    text="Verified commit: $bad"
    [[ $action != wait ]] || text="Run $run: pass"
    expect 'a program that leaves children' "$action" 0 "$text"
    children || problem "a program that leaves children: $action never ran it"
    rm -f /tmp/{hung,detached}-child
    left=$(running)
    [[ -z $left ]] || problem "a program that leaves children: $action left processes behind: $left"
    [[ -z $(recheck_scratch) ]] || problem "a program that leaves children: $action left $(recheck_scratch)"
done
git -C "$dir/implementation" reset -q --hard "$good"
cp "$scratch/green.json" "$dir/artifacts/green.json"
accepted 'restored after the programs that leave children'

# The gate's own rule: only green can be rerun into another directory, and only into an existing one.
before=$(evidence)
mkdir "$scratch/records"
status=0
(cd "$dir/tests" && /opt/factory/pilot-workflow/check red "$scratch/records") > /dev/null 2> "$scratch/err" || status=$?
[[ $status == 1 ]] && grep -Fq 'only the green check can be rerun' "$scratch/err" || problem 'a red rerun was not refused'
status=0
(cd "$dir/implementation" && /opt/factory/pilot-workflow/check green "$scratch/absent") > /dev/null 2> "$scratch/err" || status=$?
[[ $status == 1 ]] && grep -Fq 'missing run manifest or artifact directory' "$scratch/err" ||
    problem 'a rerun into a missing directory was not refused'
[[ $(evidence) == "$before" ]] || problem 'a refused rerun changed the original gate evidence'

[[ $failed == 0 ]] || { echo "pilot-run green recheck: $failed checks failed" >&2; exit 1; }
echo 'PASS pilot-run reruns the green gate, within a limit, leaves no process of it, refuses a forged record, and keeps the original evidence'
