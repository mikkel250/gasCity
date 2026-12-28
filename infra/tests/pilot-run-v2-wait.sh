#!/usr/bin/env bash
# Regression test for `pilot-run wait` in the batch factory image. Offline, no city and no model:
#   infra/tests/pilot-run-v2-wait.sh IMAGE
# wait looks at the guard between short sleeps. When the workflow closes during such a look, the
# sleep it has just started is stopped at once, sometimes before that child has become `sleep`.
# The child must not run wait's own cleanup: that deleted the watcher's output and failed a
# passed run. The race is a matter of timing, so the case repeats.
set -euo pipefail

if [[ ${1:-} != --inside ]]; then
    [[ $# == 1 ]] || { echo "usage: $0 IMAGE" >&2; exit 2; }
    exec docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges:true --pull never \
        --mount "type=bind,source=$(cd "$(dirname "$0")" && pwd)/$(basename "$0"),target=/test.sh,readonly" \
        --entrypoint bash "$1" /test.sh --inside
fi

scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
run=run-WaitRace1 root=ff-wait1
mkdir -p "$scratch"/{bin,city,tools,tmp} "$scratch/runs/$run/artifacts"
export PILOT_CITY=$scratch/city PILOT_RUNS=$scratch/runs PILOT_TOOLS=$scratch/tools
export TMPDIR=$scratch/tmp PATH=$scratch/bin:$PATH FIXTURE=$scratch ROOT=$root RUN=$run PILOT_WAIT_POLL=5

cp /opt/factory/pilot-workflow/{pilot-batch,batch-stage} "$scratch/tools/"  # They read the run directory.
# Only the wait loop is under test: the completion checks have their own cases in lane-b-batch.
cat > "$scratch/tools/verification.sh" <<'EOF'
profile_path=$PILOT_TOOLS/profile.json
verify_completion() { :; }
verify_green_gate() { :; }
EOF
jq -n --arg guard "$scratch/bin/guard" '{provider: {command: $guard}}' > "$scratch/tools/profile.json"
# A look at the guard takes long enough for the watcher to finish during it.
printf '%s\n' '#!/bin/sh' 'sleep 0.3' 'echo "{\"guard\": \"clear\", \"markers\": []}"' > "$scratch/bin/guard"
cat > "$scratch/bin/gc" <<'EOF'
#!/bin/bash
bead() {
    jq -nc --arg id "$ROOT" --arg run "$RUN" --arg status "$1" \
        '[{id: $id, status: $status, metadata: {"gc.kind": "workflow", "gc.var.run": $run, "gc.outcome": "pass"}}]'
}
case "$1 $2" in
    'bd show') cat "$FIXTURE/bead.json" ;;
    'events --watch') bead closed > "$FIXTURE/bead.json"; echo '{"type": "bead.closed"}' ;;
    *) echo "unexpected gc $*" >&2; exit 1 ;;
esac
EOF
chmod +x "$scratch/bin/guard" "$scratch/bin/gc"
printf '{"run": "%s", "task": "help"}\n' "$run" > "$scratch/runs/$run/manifest.json"
jq -n --arg root "$root" --arg run "$run" \
    --arg hash "$(sha256sum "$scratch/runs/$run/manifest.json" | cut -d ' ' -f 1)" \
    '{workflow_id: $root, events_after: 90, pre_launch: {run: $run, task: "help", manifest_sha256: $hash}}' \
    > "$scratch/runs/$run/dispatch.json"
printf '{"stage": "green", "result": "pass"}\n' > "$scratch/runs/$run/artifacts/green.json"

failed=0
for round in $(seq 40); do
    jq -nc --arg id "$root" --arg run "$run" \
        '[{id: $id, status: "open", metadata: {"gc.kind": "workflow", "gc.var.run": $run}}]' > "$scratch/bead.json"
    status=0
    bash /opt/factory/pilot-workflow/pilot-run wait "$run" --timeout 20s > "$scratch/out" 2> "$scratch/err" || status=$?
    if [[ $status != 0 || $(<"$scratch/out") != "Run $run: pass (workflow $root)" || -s $scratch/err ]]; then
        printf 'FAIL round %s: exit %s\n%s\n%s\n' "$round" "$status" "$(<"$scratch/out")" "$(<"$scratch/err")" >&2
        failed=$((failed + 1))
    fi
    [[ -z $(ls -A "$scratch/tmp") ]] || { echo "FAIL round $round: wait left files behind" >&2; failed=$((failed + 1)); }
done
[[ $failed == 0 ]] || { echo "pilot-run wait: $failed of 40 rounds failed" >&2; exit 1; }
echo "PASS pilot-run wait survives a close during a guard look (40 rounds)"
