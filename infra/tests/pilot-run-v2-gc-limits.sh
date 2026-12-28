#!/usr/bin/env bash
# The 15-second limits on the Gas City calls pilot-run makes before it accepts a layout or a profile, and before
# wait believes a workflow. The same limit holds for what launch reads under the launch lock. Then a launch that
# Gas City does not confirm.
# Offline, no city and no model:
#   infra/tests/pilot-run-v2-gc-limits.sh IMAGE
# A gc that hangs must end in a refusal that prepares nothing. One that is only slow must still pass.
set -euo pipefail

if [[ ${1:-} != --inside ]]; then
    [[ $# == 1 ]] || { echo "usage: $0 IMAGE" >&2; exit 2; }
    exec docker run --rm --init --network none --cap-drop ALL --security-opt no-new-privileges:true --pull never \
        --mount "type=bind,source=$(cd "$(dirname "$0")" && pwd)/$(basename "$0"),target=/test.sh,readonly" \
        --entrypoint bash "$1" /test.sh --inside
fi

export GIT_AUTHOR_NAME=Fixture GIT_AUTHOR_EMAIL=fixture@example.invalid
export GIT_COMMITTER_NAME=$GIT_AUTHOR_NAME GIT_COMMITTER_EMAIL=$GIT_AUTHOR_EMAIL
repo=/factory/pilot
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
failed=0
problem() { printf 'FAIL %s\n' "$*" >&2; failed=$((failed + 1)); }

cp -R /opt/factory/city-template /factory/city
git init -qb main "$repo"
cp /opt/factory/pilot/{go.mod,main.go,main_test.go} "$repo/"
git -C "$repo" add .
git -C "$repo" commit -qm base
base=$(git -C "$repo" rev-parse HEAD)
mkdir "$scratch/bin"
# The hung call ignores TERM, so only a limit that ends in KILL stops it. The real gc answers whatever
# needs no running city; the rest is workflows that were cooked, ff-RUN each, and have closed without a pass.
cat > "$scratch/bin/gc" <<EOF
#!/bin/bash
if [[ "\$1 \$2" == "\${SLOW_CALL:-}" ]]; then
    trap '' TERM
    [[ \$SLOW_SECONDS != 60 ]] || exec sleep 60
    sleep "\$SLOW_SECONDS"
fi
case "\$1 \$2" in
    'events --seq') echo 1; exit ;;
    'formula cook')
        [[ -z \${COOK_FAILS:-} ]] || { echo 'cook: interrupted' >&2; exit 1; }
        root=ff-\$(printf '%s\n' "\$@" | sed -n 's/^run=//p')
        exec jq -nc --arg f "\$3" --arg root "\$root" \
            '{ok: true, mode: "cook", formula: \$f, root_id: \$root, id_mapping: {(\$f): \$root}}' ;;
    'bd show')
        exec jq -nc --arg root "\$3" '[{id: \$root, status: "closed",
            metadata: {"gc.kind": "workflow", "gc.var.run": (\$root | ltrimstr("ff-")), "gc.outcome": "fail"}}]' ;;
esac
exec "$(command -v gc)" "\$@"
EOF
chmod +x "$scratch/bin/gc"
export PATH=$scratch/bin:$PATH

for call in 'formula list' 'config show' 'config explain'; do
    SECONDS=0 status=0
    SLOW_CALL=$call SLOW_SECONDS=60 PILOT_RUNS=$scratch/hung timeout -k 2 40 \
        pilot-run prepare --task help "$base" > "$scratch/out" 2> "$scratch/err" || status=$?
    took=$SECONDS
    printf 'hung gc %s: exit %s after %ss: %s\n' "$call" "$status" "$took" "$(tail -n 1 "$scratch/err")"
    [[ $status == 1 && ! -s $scratch/out ]] || problem "hung gc $call: prepare exited $status, not 1"
    ((took >= 14 && took < 35)) || problem "hung gc $call: prepare took ${took}s; the limit is 15s"
    text='profile/config mismatch: gc timed out'
    [[ $call != 'formula list' ]] || text='pilot formulas do not resolve to the protected pack'
    grep -Fq "$text" "$scratch/err" || problem "hung gc $call: prepare did not say: $text"
    [[ ! -e $scratch/hung ]] || problem "hung gc $call: prepare left a run behind"
done

for call in 'formula list' 'config show' 'config explain'; do
    run=$(SLOW_CALL=$call SLOW_SECONDS=3 pilot-run prepare --task help "$base" 2> "$scratch/err") &&
        [[ -f /factory/pilot-runs/$run/manifest.json ]] ||
        problem "slow gc $call: prepare refused a legitimate run: $(tail -n 1 "$scratch/err")"
done

# wait reads the workflow before its own --timeout can apply, so only the limit on that read bounds it.
runs=/factory/pilot-runs
pilot-run launch "$run" > "$scratch/out" 2> "$scratch/err" || problem "launch failed: $(<"$scratch/err")"
SECONDS=0 status=0
SLOW_CALL='bd show' SLOW_SECONDS=60 timeout -k 2 40 \
    pilot-run wait "$run" --timeout 2s > "$scratch/out" 2> "$scratch/err" || status=$?
took=$SECONDS
printf 'hung gc bd show: exit %s after %ss: %s\n' "$status" "$took" "$(tail -n 1 "$scratch/err")"
[[ $status == 3 && ! -s $scratch/out ]] || problem "hung gc bd show: wait exited $status, not 3"
((took >= 14 && took < 35)) || problem "hung gc bd show: wait took ${took}s; the limit is 15s"
grep -Fq "could not read workflow bead ff-$run" "$scratch/err" || problem "hung gc bd show: wait did not say so"
status=0
SLOW_CALL='bd show' SLOW_SECONDS=3 pilot-run wait "$run" --timeout 2s > "$scratch/out" 2> "$scratch/err" || status=$?
[[ $status == 1 && $(<"$scratch/out") == "Run $run: fail (workflow ff-$run)" ]] ||
    problem "slow gc bd show: wait exited $status: $(tail -n 1 "$scratch/err")"

# launch asks about earlier workflows and the event cursor while it holds the launch lock.
late=$(pilot-run prepare --task help "$base")
for call in 'bd show' 'events --seq'; do
    SECONDS=0 status=0
    SLOW_CALL=$call SLOW_SECONDS=60 timeout -k 2 50 \
        pilot-run launch "$late" > "$scratch/out" 2> "$scratch/err" || status=$?
    took=$SECONDS
    printf 'hung gc %s at launch: exit %s after %ss: %s\n' "$call" "$status" "$took" "$(tail -n 1 "$scratch/err")"
    [[ $status == 1 && ! -s $scratch/out && ! -e $runs/$late/dispatch.json ]] ||
        problem "hung gc $call: launch exited $status, not 1, or left a dispatch record"
    ((took >= 14 && took < 45)) || problem "hung gc $call: launch took ${took}s; the limit is 15s"
    text="earlier workflow ff-$run is still open or unreadable"
    [[ $call != 'events --seq' ]] || text='could not read events cursor before launch'
    grep -Fq "$text" "$scratch/err" || problem "hung gc $call: launch did not say: $text"
done
for call in 'bd show' 'events --seq'; do
    late=$(pilot-run prepare --task help "$base")
    SLOW_CALL=$call SLOW_SECONDS=3 pilot-run launch "$late" > "$scratch/out" 2> "$scratch/err" ||
        problem "slow gc $call: launch refused a legitimate run: $(tail -n 1 "$scratch/err")"
done

# A cook that does not confirm its workflow may still have made one. The launch record stays without a
# workflow ID, and nothing can be launched until the operator settles it.
unconfirmed=$(pilot-run prepare --task help "$base")
next=$(pilot-run prepare --task help "$base")
refused_launch() {
    local status=0
    pilot-run launch "$1" > "$scratch/out" 2> "$scratch/err" || status=$?
    [[ $status == 1 && ! -s $scratch/out ]] && grep -Fq "$2" "$scratch/err" ||
        problem "launch $1 exited $status without \"$2\": $(tail -n 1 "$scratch/err")"
}
COOK_FAILS=1 refused_launch "$unconfirmed" 'launch did not confirm success'
jq -e --arg run "$unconfirmed" '.pre_launch.run == $run and (has("workflow_id") | not)' \
    "$runs/$unconfirmed/dispatch.json" >/dev/null || problem 'an unconfirmed cook did not keep its launch snapshot'
refused_launch "$unconfirmed" 'launch already attempted'
refused_launch "$next" 'unconfirmed earlier launch'
[[ ! -e $runs/$next/dispatch.json ]] || problem 'a refused launch left a dispatch record'

[[ $failed == 0 ]] || { echo "pilot-run gc limits: $failed checks failed" >&2; exit 1; }
echo 'PASS pilot-run gives up on a hung gc after 15 seconds, accepts a slow one and keeps an unconfirmed launch'
