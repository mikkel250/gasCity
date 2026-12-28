#!/usr/bin/env bash
# Regression test for the green gate recheck in the batch factory image. Offline, no city and no model:
#   infra/tests/pilot-run-v2-green-recheck.sh IMAGE
# Workers can write a single-bead run's artifacts/green.json. `pilot-run review` and `pilot-run wait`
# must rerun the root-owned green gate on the worktree before they accept it, and must leave the
# original gate evidence as it was. Everything here is the image's own: real prepare, real gates and
# real Git. Only the lookup of the finished workflow is a stand-in.
set -euo pipefail

if [[ ${1:-} != --inside ]]; then
    [[ $# == 1 ]] || { echo "usage: $0 IMAGE" >&2; exit 2; }
    exec docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges:true --pull never \
        --mount "type=bind,source=$(cd "$(dirname "$0")" && pwd)/$(basename "$0"),target=/test.sh,readonly" \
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
run=$(pilot-run prepare --task help "$(git -C "$repo" rev-parse HEAD)" 2> "$scratch/prepare.err") ||
    { cat "$scratch/prepare.err" >&2; exit 1; }
dir=/factory/pilot-runs/$run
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
(cd "$dir/tests" && "$gates/check-red") > "$scratch/red.log" 2>&1 || { cat "$scratch/red.log" >&2; exit 1; }
sed -i '/if len(args) != 1 {/i\	if len(args) == 1 \&\& args[0] == "--help" { fmt.Fprintln(out, "usage: catalog-check CODE"); return 0 }' \
    "$dir/implementation/main.go"
git -C "$dir/implementation" commit -qam implementation
(cd "$dir/implementation" && "$gates/check-green") > "$scratch/green.log" 2>&1 || { cat "$scratch/green.log" >&2; exit 1; }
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

# A program that never ends must not hang review or wait. It ignores TERM and starts a child that does too.
git -C "$dir/implementation" reset -q --hard "$good^"
git -C "$dir/implementation" cat-file blob "$good:main.go" |
    sed -e 's/^import (/&\n\t"os\/exec"\n\t"os\/signal"\n\t"syscall"\n\t"time"/' \
        -e 's/^func main() {/&\n\tsignal.Ignore(syscall.SIGTERM)\n\t_ = exec.Command("sh", "-c", "trap \x27\x27 TERM; echo > \/tmp\/hung-child; exec sleep 987").Start()\n\ttime.Sleep(time.Hour)/' \
        > "$dir/implementation/main.go"
/usr/local/go/bin/gofmt -w "$dir/implementation/main.go"
git -C "$dir/implementation" commit -qam 'never ends'
forge "$(git -C "$dir/implementation" rev-parse HEAD)"
temporary() { find /tmp -mindepth 1 -maxdepth 1 -name 'tmp.*' | LC_ALL=C sort; }
found=$(temporary)
export PILOT_RECHECK_LIMIT=20
for action in review wait; do
    SECONDS=0
    expect 'a program that never ends' "$action" 3 'the green recheck did not finish within 20 seconds' \
        "green gate rejected implementation worktree for $run"
    ((SECONDS >= 20 && SECONDS < 60)) || problem "a program that never ends: $action took ${SECONDS}s; the limit is 20s"
    [[ -e /tmp/hung-child ]] || problem "a program that never ends: $action was stopped before it ran the program"
    rm -f /tmp/hung-child
    left=$(pgrep -af 'sleep 987|catalog-check' || true)
    [[ -z $left ]] || problem "a program that never ends: $action left processes behind: $left"
    [[ $(temporary) == "$found" ]] || problem "a program that never ends: $action left files in /tmp"
done
unset PILOT_RECHECK_LIMIT
git -C "$dir/implementation" reset -q --hard "$good"
cp "$scratch/green.json" "$dir/artifacts/green.json"
accepted 'restored after a program that never ends'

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
echo 'PASS pilot-run reruns the green gate, within a limit, refuses a forged record, and keeps the original evidence'
