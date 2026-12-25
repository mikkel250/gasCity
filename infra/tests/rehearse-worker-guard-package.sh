#!/usr/bin/env bash
# Builds local, untagged image targets. No Compose, live target, live mounts or real CLI.
set -euo pipefail
[[ $# == 0 ]] || { echo 'This rehearsal takes no target or image arguments.' >&2; exit 2; }
cd "$(dirname "$0")/../.."
umask 077
d=$(mktemp -d "${TMPDIR:-/tmp}/gc-guard-package.XXXXXXXX")
printf 'Package evidence: %s\n' "$d"
cid='' phase='' data='' home=''
remove_city() {
    [[ -n $cid ]] || return 0
    docker logs "$cid" > "$d/$phase.log" 2>&1 || true
    docker rm -f "$cid" >/dev/null || return
    cid=
}
cleanup() {
    local rc=$?; trap - EXIT; set +e
    remove_city || rc=1
    [[ -z $data ]] || printf 'Retained rehearsal data volume for manual cleanup: %s\n' "$data"
    [[ -z $home ]] || printf 'Retained rehearsal home volume for manual cleanup: %s\n' "$home"
    printf 'Package rehearsal exit %s: %s\n' "$rc" "$d"; exit "$rc"
}
trap cleanup EXIT; trap 'exit 130' INT; trap 'exit 143' TERM
# Check the historical patch and reference output that still apply to this package.
reviewed=docs/evidence/2026-12-07-guard-diagnosis/final-pilot-run.txt
awk -v f="$reviewed" '$2==f || $2=="infra/experimental/pilot-run-native-cook.patch"' \
    docs/evidence/2026-12-07-worker-guard/sources.sha256 |
    shasum -a 256 -c > "$d/reviewed-inputs.txt"
for target in factory worker-guard; do
    # The shared base may fetch the pinned build dependencies. Runtime is offline.
    docker build --progress plain --target "$target" --iidfile "$d/$target.iid" -f infra/Dockerfile . > "$d/$target.build.log" 2>&1
    docker image inspect "$(<"$d/$target.iid")" --format '{{.Id}} {{.Os}}/{{.Architecture}} {{json .Config.Cmd}}' > "$d/$target.image.txt"
done
stock=$(<"$d/factory.iid"); candidate=$(<"$d/worker-guard.iid")
p=/opt/factory/pilot-workflow; city=/factory/city; guard="$p/cursor-guard"
state="$city/.gc/runtime/cursor-guard"; probe=/factory/provider-error-probe
expected() { awk -v f="$1" '$2==f {print $1}' infra/worker-guard.sha256; }
# Volumes are allocated by Docker (never selected by user input or a Compose name).
mounts=()
options=(--init --network none --cap-drop ALL --security-opt no-new-privileges:true)
fixture_mounts=(--mount "type=bind,source=$PWD/infra/tests/cursor-agent-pilot-fixture,target=/opt/guard-fixtures/cursor-agent-pilot-fixture,readonly"
    --mount "type=bind,source=$PWD/infra/tests/cursor-guard/batch-stage,target=/opt/factory/pilot-workflow/batch-stage,readonly")
start() {
    phase=$1; local image=$2 fixture=${3:-cursor-agent-error-fixture}
    printf 'Phase: %s\n' "$phase"
    cid=$(docker create "${options[@]}" ${mounts[@]+"${mounts[@]}"} "${fixture_mounts[@]}" \
        --mount "type=bind,source=$PWD/infra/tests/$fixture,target=/opt/cursor-agent/cursor-agent,readonly" "$image")
    docker inspect --format '{{json .Mounts}}' "$cid" | jq -e --arg data "$data" --arg home "$home" '
        all(.[]; if .Type=="volume" then
            (.Name==$data and .Destination=="/factory") or (.Name==$home and .Destination=="/home/factory")
        else .Type=="bind" and (.RW|not) and
            (.Destination=="/opt/cursor-agent/cursor-agent" or .Destination=="/opt/guard-fixtures/cursor-agent-pilot-fixture" or
             .Destination=="/opt/factory/pilot-workflow/batch-stage") end)' > "$d/$phase.mounts-ok"
    test "$(docker inspect --format '{{.HostConfig.NetworkMode}}' "$cid")" = none
    python3 -I infra/tests/cursor-guard/profile.py | docker cp - "$cid:/opt/factory/"
    docker start "$cid" >/dev/null
}
x() { docker exec "$cid" timeout -k 2 20 "$@"; }
gc_test() { docker exec -w "$city" "$cid" timeout -k 2 55 gc "$@"; }
ready() {
    docker exec "$cid" curl -fsS --retry 90 --retry-all-errors --retry-max-time 120 --retry-delay 1 --max-time 2 \
        http://127.0.0.1:8372/v0/city/first-factory/status -o /dev/null -w '%{http_code}\n' > "$d/$phase.health" 2> "$d/$phase.health-retries"
    grep -Fxq 200 "$d/$phase.health"
}
route() { gc_test config explain --provider cursor --json | jq -eS '.resolved'; }
accounts() {
    x bash -ec 'p=$(command -v cursor-agent); test "$p" = /usr/local/bin/cursor-agent
        test "$(readlink -f "$p")" = /opt/cursor-agent/cursor-agent
        for op in status models login; do test "$(cursor-agent "$op")" = "offline-account:$op"; done
        readlink "$p"; readlink /usr/local/bin/pilot-run'
}
packaged() {
    x sha256sum "$p/pilot-run" "$guard" > "$d/$phase.binaries"
    test "$(awk 'NR==1 {print $1}' "$d/$phase.binaries")" = "$(expected pilot-run)"
    test "$(awk 'NR==2 {print $1}' "$d/$phase.binaries")" = "$(expected cursor-guard)"
    x stat -c '%u:%g %a' "$p/pilot-run" "$guard" > "$d/$phase.metadata"
    diff -u <(printf '0:0 755\n0:0 755\n') "$d/$phase.metadata"
    x test "$(x readlink -f /usr/local/bin/pilot-run)" = "$p/pilot-run"
    accounts > "$d/$phase.symlinks"
}
paused() { x jq -e '.city.suspended == true' "$city/.gc/runtime/suspension-state.json" >/dev/null; }
no_work() {
    gc_test session list --state all --json | jq -e 'all(.sessions[]; .closed==true or .state=="closed")' >/dev/null &&
    gc_test bd list --all --limit 0 --json 2> "$d/$phase.bd-stderr" | jq -ec '
        [.[] | select(.status!="closed") | {id, issue_type, status, metadata}] as $open |
        $open | select(all(.[]; .issue_type=="startup-health-episode" and .status=="open" and
            .metadata.startup_health_consecutive==0 and .metadata.startup_health_quarantined_until==""))' > "$d/$phase.non-work.json"
}
retire_city() { docker stop --timeout 45 "$cid" >/dev/null; remove_city; }
stock_files() {
    x sha256sum "$p/pilot-run" "$city/city.toml"
    x stat -c '%u:%g %a %n' "$p/pilot-run" "$city/city.toml"
    x test ! -e "$guard"
    accounts
}
history() {
    x bash -euo pipefail -c 'cd "$1"; find history -type f -print0 | sort -z | xargs -0 -r sha256sum' _ "$state"
}
poll() {
    local until_time=$((SECONDS+$1)); shift
    until "$@"; do
        if (( SECONDS >= until_time )); then printf 'Timed out in %s: %s\n' "$phase" "$*" >&2; return 1; fi
        sleep 1
    done
}
start fresh-seed "$candidate"; ready; packaged
route > "$d/fresh-seed.route.json"
jq -e --arg guard "$guard" '.command==$guard' "$d/fresh-seed.route.json" >/dev/null
no_work; retire_city

data=$(docker volume create); home=$(docker volume create)
mounts=(--mount "type=volume,source=$data,target=/factory" --mount "type=volume,source=$home,target=/home/factory")
# Administrative one-shot, on these volumes only, with no city/CLI entrypoint.
volume_edit() {
    docker run --rm "${options[@]}" "${mounts[@]}" --entrypoint /bin/sh "$stock" -euc "$1" _ "$city/city.toml" "$guard"
}
test_exited() { [[ $(docker inspect --format '{{.State.Status}}' "$cid") == exited ]]; }
expect_refusal() {
    poll 30 test_exited
    [[ $(docker inspect --format '{{.State.ExitCode}}' "$cid") == 1 ]]
    remove_city
    grep -Fq "$1" "$d/$phase.log"
}
volume_edit 'printf "incomplete volume\n" > /factory/.partial-fixture'
start reject-partial "$candidate"
expect_refusal 'found incomplete factory storage'
volume_edit 'test "$(find /factory -mindepth 1 -print)" = /factory/.partial-fixture
    grep -Fx "incomplete volume" /factory/.partial-fixture; rm /factory/.partial-fixture' > "$d/reject-partial.unchanged"

start preimage "$stock"; ready; no_work
# The stock bootstrap persists the resolved ready delay and the registered rig.
x grep -Fx 'ready_delay_ms = 0' "$city/city.toml" > "$d/preimage.local-settings"
x grep -Fx '[[rigs]]' "$city/city.toml" >> "$d/preimage.local-settings"
gc_test suspend --json > "$d/preimage.suspend.json"; paused
x sh -ec 'cp -p "$1" /factory/preimage.toml; printf "disposable home\n" > "$HOME/package-rehearsal-marker"' _ "$city/city.toml"
docker cp "$cid:$city/city.toml" "$d/preimage.toml"
stock_files > "$d/preimage.files"
test "$(awk 'NR==1 {print $1}' "$d/preimage.files")" = "$(expected pilot-run.preimage)"
route > "$d/preimage.route.json"; jq -e '.command=="cursor-agent"' "$d/preimage.route.json" >/dev/null
main=$(x git -C /factory/pilot rev-parse main)
retire_city

start reject-unpaired "$candidate"
expect_refusal 'requires the matching provider command'

# Edit the stopped disposable volume, not the seed. Include the original config backup
# (with its rig/ready delay and metadata) across the image swaps.
volume_edit 'cmp /factory/preimage.toml "$1"; cp -p "$1" "$1.stage"
    sed -i "/^\\[providers\\.cursor\\]$/a command = \"$2\"" "$1.stage"
    mv "$1.stage" "$1"'
start packaged "$candidate"; ready; packaged; paused; no_work
route > "$d/packaged.route.json"
jq --arg guard "$guard" '.command = $guard' "$d/preimage.route.json" > "$d/expected.route.json"
cmp "$d/expected.route.json" "$d/packaged.route.json"
x mkdir "$probe"; x sh -ec 'printf "quota\n" > "$1/mode"' _ "$probe"
run=$(x pilot-run prepare --task help)
x sh -ec 'printf "good\n" > "/factory/pilot-runs/$1/rehearsal-case"' _ "$run"
gc_test resume --json > "$d/fixture.resume.json"
x pilot-run launch "$run" > "$d/launch.txt"
root=$(x jq -er '.workflow_id' "/factory/pilot-runs/$run/dispatch.json")
held() { x test -s "$state/hold/incident.json" && paused; }
poll 100 held
x "$guard" status > "$d/incident.json"
incident=$(jq -er 'select(.exit_code==1 and .provider=="cursor") | .id' "$d/incident.json")
accounts > "$d/held.symlinks"
x bash -euc 'for op in status models login; do
    rc=0; "$1" "$op" --model composer-2.5 prompt || rc=$?; test "$rc" = 75; done
    jq -es "length == 1 and .[0].mode == \"quota\"" "$2/calls.jsonl"' _ "$guard" "$probe" > "$d/held.calls-check" 2>&1
retire_city

# Recreate (not just restart): the executables must come from the image and the
# incident and original run must come from the disposable volumes.
start recreated "$candidate"; ready; packaged; paused
x "$guard" status > "$d/recreated.incident.json"; cmp "$d/incident.json" "$d/recreated.incident.json"
x jq -es 'length == 1' "$probe/calls.jsonl" > "$d/recreated.calls-check"
x "$guard" clear "$incident" --reason 'offline package fixture' > "$d/ack.txt"; paused
x sh -ec 'printf "recovery\n" > "$1/mode"' _ "$probe"
gc_test resume --json > "$d/recovery.resume.json"
docker exec "$cid" timeout -k 2 190 pilot-run wait "$run" --timeout 180s > "$d/wait.txt"
x pilot-run review "$run" > "$d/review.txt"
no_latch() { x test ! -e "$state/inflight" && x test ! -e "$state/hold"; }
poll 180 no_latch
gc_test bd show "$root" --json > "$d/root.json"
jq -e '.[0] | .status=="closed" and .metadata["gc.outcome"]=="pass" and (.metadata["gc.routed_to"] // "")==""' "$d/root.json" >/dev/null
for f in dispatch.json artifacts/red.json artifacts/green.json artifacts/fixture-claims; do
    docker cp "$cid:/factory/pilot-runs/$run/$f" "$d/$(basename "$f")"
done
jq -e --arg root "$root" '.mode=="cook" and .workflow_id==$root and .root_id==$root' "$d/dispatch.json" >/dev/null
jq -es 'length==2 and all(.[]; .result=="pass")' "$d/red.json" "$d/green.json" >/dev/null
awk -v root="$root" '$2!=root { claimed[$1]++ } END {
    if (NR!=2 || claimed["pilot-test-author"]!=1 || claimed["pilot-implementer"]!=1) exit 1
}' "$d/fixture-claims"
x jq -es 'length == 3 and .[0].mode=="quota" and all(.[1:][]; .mode=="recovery") and
    all(.[]; .argv as $a | ($a | index("--model")) as $i | $i != null and $a[$i+1]=="composer-2.5")' \
    "$probe/calls.jsonl" > "$d/workflow.calls-check"
x test "$(x git -C /factory/pilot rev-parse main)" = "$main"
test -z "$(x git -C /factory/pilot status --porcelain --untracked-files=all)"
gc_test suspend --json > "$d/recreated.suspend.json"; paused
poll 65 no_work
retire_city

# A short packaged native-wake control, using the same synthetic conversation
# and the already-reviewed exact-session stop procedure. A new city cannot use
# the recorded real worker session; all starts here are the mounted fake CLI.
start native-wake "$candidate" cursor-agent-lifecycle-fixture; ready; paused; packaged
life=/factory/guard-lifecycle
x mkdir -p "$life"
started_session() {
    x test -f "$life/tree.jsonl" &&
    x jq -es --argjson n "$1" 'length==$n' "$life/tree.jsonl" >/dev/null &&
    gc_test session list --state all --json | jq -e --arg id "$id" 'any(.sessions[]; .id==$id and .state=="active")' >/dev/null
}
sleeping_session() {
    gc_test session list --state all --json > "$d/native-wake.sleeping.json" &&
        jq -e --arg id "$id" 'any(.sessions[]; .id==$id and (.state=="asleep" or .state=="suspended") and .session_key=="b97ea24e-a430-4039-b1ed-a526eced971c")' "$d/native-wake.sleeping.json" >/dev/null
}
# Check PID and start ticks before any acknowledgement or subsequent wake.
tracked_processes_stopped() {
    x python3 -c '
import json, sys
from pathlib import Path
base=Path(sys.argv[1]); n=int(sys.argv[2]); result=[]
for name, keys in [("calls.jsonl", ("wrapper", "cli")), ("tree.jsonl", ("child", "grandchild"))]:
    lines=(base/name).read_text().splitlines()
    assert len(lines)==n
    for line in lines:
        for key in keys:
            obj=json.loads(line)[key]
            try: fields=Path("/proc/{}/stat".format(obj["pid"])).read_text().rsplit(")", 1)[1].split()
            except FileNotFoundError: fields=None
            state=fields[0] if fields and fields[19]==obj["start"] else "gone"
            result.append(dict(process=key, state=state, **obj))
print(json.dumps(result))
sys.exit(any(r["state"] not in ("gone", "Z", "X") for r in result))' "$life" "$1" > "$2"
}
stop_session() {
    local label=$1 count=$2 began=$SECONDS
    gc_test suspend --json > "$d/$label.city-suspend.json"; paused
    gc_test session suspend "$id" --json > "$d/$label.session-suspend.json"
    poll "$((60 - (SECONDS - began)))" tracked_processes_stopped "$count" "$d/$label.stopped.json"
    (( SECONDS - began <= 60 ))
    printf '%s: %ss\n' "$label" "$((SECONDS - began))" >> "$d/native-wake.stop-times"
    poll 65 sleeping_session
    poll 15 x test ! -e "$state/inflight"
    x test ! -e "$state/hold"
    paused; no_latch
}
# First-use hook materialization is separate from the measured session.
for label in initialize measured; do
    gc_test resume --json > "$d/$label.resume.json"
    gc_test session new cursor-smoke --no-attach --alias "$label" --title 'Offline package wake' --json > "$d/$label.new.json"
    id=$(jq -er .session_id "$d/$label.new.json")
    n=1; [[ $label != measured ]] || n=2
    poll 100 started_session "$n"
    stop_session "$label" "$n"
    if [[ $label == initialize ]]; then
        gc_test session close "$id" --json > "$d/$label.close.json"
        gc_test reload --timeout 45s > "$d/$label.reload.txt"
    fi
done
gc_test resume --json > "$d/wake.city-resume.json"
gc_test session wake "$id" --json > "$d/wake.json"
poll 100 started_session 3
x jq -es --arg id "$id" 'length==3 and all(.[]; .guarded and .tty) and
    ([.[] | select(.session==$id)] | length==2 and (.[0].argv | index("--resume")==null) and
     (.[1].argv | index("--resume") as $i | $i != null and .[$i+1]=="b97ea24e-a430-4039-b1ed-a526eced971c"))' \
    "$life/calls.jsonl" > "$d/native-wake.calls-check"
stop_session woken 3
gc_test session close "$id" --json > "$d/woken.close.json"
no_work; no_latch; paused
history > "$d/before-rollback.history"; test -s "$d/before-rollback.history"
retire_city

# Pair the matching volume config with the baseline image BEFORE recreating it.
volume_edit 'cp -p /factory/preimage.toml "$1.restore"; mv "$1.restore" "$1"; cmp /factory/preimage.toml "$1"'
start rolled-back "$stock"; ready; paused; no_work
stock_files > "$d/rolled-back.files"; cmp "$d/preimage.files" "$d/rolled-back.files"
route > "$d/rolled-back.route.json"; cmp "$d/preimage.route.json" "$d/rolled-back.route.json"
docker cp "$cid:$city/city.toml" "$d/rolled-back.toml"; cmp "$d/preimage.toml" "$d/rolled-back.toml"
history > "$d/rolled-back.history"; cmp "$d/before-rollback.history" "$d/rolled-back.history"
x grep -Fx 'disposable home' /home/factory/package-rehearsal-marker > "$d/rolled-back.home-check"
gc_test doctor --check config-valid,config-refs,config-semantics,controller > "$d/rollback-doctor.txt"
x pilot-run status "$run" > "$d/rolled-back.status.txt"
x pilot-run wait "$run" --timeout 10s > "$d/rolled-back.wait.txt"
sleep 35  # include a normal 30s reconcile interval after rollback
paused; no_work
x jq -es 'length == 3' "$probe/calls.jsonl" > "$d/rolled-back.workflow-count"
x jq -es 'length == 3' "$life/calls.jsonl" > "$d/rolled-back.lifecycle-count"
printf 'Original workflow %s (%s) passed; image and volume config rolled back; city remained suspended.\n' "$root" "$run" | tee "$d/result.txt"
