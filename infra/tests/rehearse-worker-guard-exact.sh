#!/usr/bin/env bash
# No live target selection: a fresh Compose project, these images, newly
# allocated volumes, read-only fake Cursor and network mode none only.
set -euo pipefail
[[ $# == 0 ]] || exit 2
cd "$(dirname "$0")/../.."
umask 077
d=$(mktemp -d "${TMPDIR:-/tmp}/gc-exact-rehearsal.XXXXXXXX")
echo "Exact rehearsal evidence: $d"
p=infra/worker-guard-exact; city=/factory/city
wf=/opt/factory/pilot-workflow; guard=$wf/cursor-guard
prompt=/opt/factory/city-template/agents/pilot-test-author/prompt.md
cli=/opt/cursor-agent/cursor-agent
state=$city/.gc/runtime/cursor-guard; probe=/factory/provider-error-probe
# Use this already archived, synthetic incident as the preservation sentinel.
incident_dir=docs/evidence/2026-12-07-cursor-guard/recovery-1/guard/history/9bd950db-c186-40a4-9af2-77b8e28d600b
phase=build; cid=; admin=; data=; home=; project=; stopped=
cleanup() {
    local rc=$?; trap - EXIT; set +e
    if [[ -n $cid ]]; then
        docker logs "$cid" > "$d/$phase.log" 2>&1
        docker rm -f "$cid" >/dev/null || rc=1
    fi
    [[ -z $stopped || $stopped == "$cid" ]] || docker rm -f "$stopped" >/dev/null || rc=1
    [[ -z $admin ]] || docker rm -f "$admin" >/dev/null || rc=1
    if [[ -n $data || -n $home ]]; then
        printf 'Retained rehearsal volumes: data=%s home=%s (see docs/OPERATOR_POLICY.md#back-up-retained-rehearsal-volumes before deletion)\n' "$data" "$home" >&2
    fi
    echo "Exact rehearsal exit $rc ($phase): $d"; exit "$rc"
}
trap cleanup EXIT; trap 'exit 130' INT; trap 'exit 143' TERM
images=$(bash "$p/build-images.sh")
printf '%s\n' "$images" > "$d/images-dir"
# base, rollback and candidate are read indirectly below via ${!kind}.
# shellcheck disable=SC2034
base=$(<"$images/base.iid"); rollback=$(<"$images/rollback.iid"); candidate=$(<"$images/candidate.iid")
options=(--init --network none --cap-drop ALL --security-opt no-new-privileges:true)
# Static readout: no controller/CLI entrypoint and no volumes or credentials.
for kind in base rollback candidate; do
    docker run --rm "${options[@]}" --entrypoint /bin/bash "${!kind}" -euc '
        for f; do if [[ -e $f ]]; then sha256sum "$f"; stat -c "%u:%g %a %n" "$f"; else echo "absent $f"; fi; done
        readlink /usr/local/bin/cursor-agent; readlink /usr/local/bin/pilot-run
    ' _ "$wf/pilot-run" "$guard" "$wf/check" "$prompt" "$cli" > "$d/$kind.files"
done
grep -Eq '^bc6b286c0ce9[[:xdigit:]]{52} ' "$d/base.files"
awk 'NR>3' "$d/base.files" > "$d/base.unchanged"
for kind in rollback candidate; do
    offset=3; [[ $kind == rollback ]] || offset=4
    awk -v n="$offset" 'NR>n' "$d/$kind.files" | diff -u "$d/base.unchanged" -
    grep -Fx "0:0 755 $wf/pilot-run" "$d/$kind.files"
done
read -r pre _ < "$images/preimage.sha256"
grep -Fx "$pre  $wf/pilot-run" "$d/rollback.files"
grep -Fx "absent $guard" "$d/rollback.files"
grep -Fx "85bcbb6cad2683803f46dbc28bc9e399a7185672ed8c2ebd41f6739474c308a7  $wf/pilot-run" "$d/candidate.files"
grep -Fx "b497495c57557de839e24fc51cbde14d7b381d296ac9ed448641ec818b7a8571  $guard" "$d/candidate.files"
grep -Fx "0:0 755 $guard" "$d/candidate.files"
grep -Fx "20de1a309fd662edc34b9c8559463bfd95efabe5c3d902bc9e95664fc8e3654d  $wf/check" "$d/base.files"
grep -Fx "0174d0fa52a9812af54c3fa8e4e5efb304f9e3d21643710ba4990b7c58a43905  $prompt" "$d/base.files"
grep -Fx "2ccc9a8e167797641448b5e5c936f006ba137a2555f117f38c5eb76a5238a233  $cli" "$d/base.files"
data=$(docker volume create); home=$(docker volume create)
project="gc-exact-${data:0:20}"
# Third file overrides isolation only. The two-file rollout configuration is
# used unchanged otherwise, including create (not up), init and healthcheck.
jq -n --arg data "$data" --arg home "$home" --arg cli "$cli" --arg repo "$PWD" '
    {services:{city:{network_mode:"none",volumes:[
        {type:"bind",source:($repo+"/infra/tests/cursor-agent-error-fixture"),target:$cli,read_only:true,bind:{create_host_path:false}},
        {type:"bind",source:($repo+"/infra/tests/cursor-agent-pilot-fixture"),target:"/opt/guard-fixtures/cursor-agent-pilot-fixture",read_only:true,bind:{create_host_path:false}}]}},
     volumes:{"city-data":{external:true,name:$data},"city-home":{external:true,name:$home}}}' > "$d/isolation.json"
compose_fixture() {
    local image=$1; shift
    local files=(-f compose.yaml -f "$p/compose.yaml" -f "$d/isolation.json")
    [[ -n ${GUARDED_HEALTH:-} ]] && files+=(-f "$p/compose-guarded-health.yaml")
    GC_WORKER_GUARD_IMAGE="$image" docker compose -p "$project" "${files[@]}" "$@"
}
# Allow initial copy-up of the image's factory-owned data/home directories, as
# Compose does. These are brand-new volumes; replacements reuse the same pair.
mounts=(--mount "type=volume,source=$data,target=/factory"
        --mount "type=volume,source=$home,target=/home/factory"
        --mount "type=bind,source=$PWD/infra/tests/cursor-agent-error-fixture,target=$cli,readonly"
        --mount "type=bind,source=$PWD/infra/tests/cursor-agent-pilot-fixture,target=/opt/guard-fixtures/cursor-agent-pilot-fixture,readonly")
validate() {
    docker inspect "$1" | jq -e --arg data "$data" --arg home "$home" --arg cli "$cli" --arg image "$2" \
        --arg repo "$PWD" '.[0] | .Image==$image and .HostConfig.NetworkMode=="none" and (.Mounts | length)==4 and
          ([.Mounts[] | select(.Type=="volume") | [.Name,.Destination,.RW]] | sort)==
              ([[$data,"/factory",true],[$home,"/home/factory",true]] | sort) and
          ([.Mounts[] | select(.Type=="bind") | [(.Source|sub("^/host_mnt(?=/)";"")),.Destination,.RW]] | sort)==
              ([[$repo+"/infra/tests/cursor-agent-error-fixture",$cli,false],
                [$repo+"/infra/tests/cursor-agent-pilot-fixture","/opt/guard-fixtures/cursor-agent-pilot-fixture",false]] | sort)' >/dev/null
}
require_pair_quiescent() {
    local action=$1
    case "$action" in
        verify-*)
            if [[ -n $cid ]]; then
                [[ $(docker inspect --format '{{.State.Status}}' "$cid") == created ]] || return 1
            fi
            return 0
            ;;
    esac
    if [[ -n $cid ]]; then
        local running
        running=$(docker inspect --format '{{.State.Running}}' "$cid" 2>/dev/null || echo true)
        [[ "$running" == "false" ]] || {
            echo 'controller is still running' >&2
            return 1
        }
    fi
    local users
    users=$(docker ps -q --filter "volume=$data") || {
        echo 'cannot confirm data volume is unused' >&2
        return 1
    }
    [[ -z $users ]] || {
        echo 'volume is still in use by a running container' >&2
        return 1
    }
}

config_job() {
    # Allow verification after `compose create`, but never on a running controller.
    local image=$1 action=$2
    require_pair_quiescent "$action" || return 1
    admin=$(docker create -i "${options[@]}" "${mounts[@]}" --log-driver none --entrypoint /usr/bin/timeout "$image" \
        -k 2 20 python3 -c "$(<"$p/config-pair.py")" "$action") || return 1
    validate "$admin" "$image" || return 1
    local rc=0
    docker start -ai "$admin" || rc=$?
    docker rm "$admin" >/dev/null || return 1
    admin=
    return "$rc"
}
start_city() {
    phase=$1; local image=$2 verification=${3:-}
    compose_fixture "$image" create --no-build --pull never --force-recreate city > "$d/$phase.create" 2>&1
    stopped=
    cid=$(compose_fixture "$image" ps -aq city)
    validate "$cid" "$image"
    docker inspect "$cid" | jq -e --arg project "$project" '.[0] |
        .State.Status=="created" and .Config.Labels["com.docker.compose.project"]==$project and
        .Config.Entrypoint==null and .Config.Cmd==["sh","/opt/factory/start-city.sh"] and
        .Config.User=="factory" and .HostConfig.Init==true' > "$d/$phase.pre-start"
    docker inspect --format '{{.Image}} {{.HostConfig.NetworkMode}} {{range .Mounts}}{{.Name}}:{{.Destination}} {{end}}' "$cid" > "$d/$phase.identity"
    if [[ -n $verification ]]; then
        config_job "$image" "$verification" < "$d/preimage.private.json" > "$d/$phase.before-start"
    fi
    compose_fixture "$image" start city > "$d/$phase.start" 2>&1
    if [[ ${EXPECT_HEALTH:-healthy} == unhealthy ]]; then
        local deadline=$((SECONDS+120)) status=
        while ((SECONDS < deadline)); do
            status=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$cid")
            [[ $status == unhealthy ]] && printf '%s\n' "$status" > "$d/$phase.health" && return 0
            sleep 5
        done
        printf 'expected unhealthy container, saw %s\n' "${status:-unknown}" >&2
        return 1
    fi
    docker exec "$cid" curl -fsS --retry 90 --retry-all-errors --retry-max-time 120 --retry-delay 1 --max-time 2 \
        http://127.0.0.1:8372/v0/city/first-factory/status -o /dev/null -w '%{http_code}\n' > "$d/$phase.health" 2> "$d/$phase.health-retries"
    grep -Fxq 200 "$d/$phase.health"
    if [[ -n ${GUARDED_HEALTH:-} ]]; then
        local deadline=$((SECONDS+180)) status=
        while (( SECONDS < deadline )); do
            status=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$cid")
            [[ $status == healthy ]] && printf '%s\n' "$status" > "$d/$phase.docker-health" && return 0
            sleep 5
        done
        printf 'expected healthy guarded container, saw %s\n' "${status:-unknown}" >&2
        return 1
    fi
}
stop_city() {
    docker stop --timeout 45 "$cid" >/dev/null
    docker logs "$cid" > "$d/$phase.log" 2>&1
    stopped=$cid; cid=
}
x() { docker exec "$cid" timeout -k 2 20 "$@"; }
gc_test() { docker exec -w "$city" "$cid" timeout -k 2 45 gc "$@"; }
paused() { x jq -e '.city.suspended==true' "$city/.gc/runtime/suspension-state.json" >/dev/null; }
idle() {
    gc_test session list --state all --json | jq -ec '.sessions | select(all(.[]; .closed==true or .state=="closed")) | map({id,state})' > "$d/$phase.sessions.json" &&
    gc_test bd list --all --limit 0 --json 2> "$d/$phase.bd-stderr" | jq -ec '
        [.[] | select(.status!="closed") | {id,issue_type,status,metadata}] |
        select(all(.[]; .issue_type=="startup-health-episode" and .status=="open" and
            .metadata.startup_health_consecutive==0 and .metadata.startup_health_quarantined_until==""))' > "$d/$phase.non-work.json"
}
route() { gc_test config explain --provider cursor --json | jq -eS '.resolved'; }
history() { x bash -euo pipefail -c 'cd "$1"; find history -type f -print0 | sort -z | xargs -0 -r sha256sum' _ "$state"; }
completed() {
    x pilot-run status "$run" > "$d/$phase.status"
    x pilot-run wait "$run" --timeout 10s > "$d/$phase.wait"
    closed_pass > "$d/$phase.closed-pass"
    x jq -es 'length==2 and all(.[]; .result=="pass")' "/factory/pilot-runs/$run/artifacts/red.json" "/factory/pilot-runs/$run/artifacts/green.json" > "$d/$phase.gates"
}
closed_pass() {
    gc_test bd show "$root" --json 2> "$d/$phase.root-stderr" |
        jq -e --arg id "$root" '.[0] | (.id==$id and .status=="closed" and .metadata["gc.outcome"]=="pass")'
}
check_suspended() {
    paused; idle; completed
    x test ! -e "$state/hold"; x test ! -e "$state/inflight"
    history > "$d/$phase.history"; cmp "$d/preimage.history" "$d/$phase.history"
    x grep -Fx 'disposable home' /home/factory/exact-rehearsal-marker > "$d/$phase.home-check"
    for op in status models login; do x cursor-agent "$op"; done > "$d/$phase.accounts"
    diff -u <(printf 'offline-account:status\noffline-account:models\noffline-account:login\n') "$d/$phase.accounts"
    gc_test doctor --check config-valid,config-refs,config-semantics,controller > "$d/$phase.doctor"
    sleep 35  # at least one normal reconcile interval
    paused; idle
    x sha256sum "$probe/calls.jsonl" > "$d/$phase.calls.sha256"
    cmp "$d/preimage.calls.sha256" "$d/$phase.calls.sha256"
    x jq -es 'length==2' "$probe/calls.jsonl" > "$d/$phase.call-count"
}

# Seed one completed run on brand-new storage. There is no resume/dispatch release
# after suspension, and no provider-error matrix or model call in this rehearsal.
start_city preimage "$rollback"; idle
x mkdir "$probe"; x sh -ec 'printf "recovery\n" > "$1/mode"' _ "$probe"
run=$(x pilot-run prepare --task help)
x sh -ec 'printf "good\n" > "/factory/pilot-runs/$1/rehearsal-case"' _ "$run"
x pilot-run launch "$run" > "$d/preimage.launch"
root=$(x jq -er '.workflow_id' "/factory/pilot-runs/$run/dispatch.json")
printf '%s %s\n' "$run" "$root" > "$d/run.txt"
until_time=$((SECONDS+180)); until closed_pass >/dev/null; do (( SECONDS < until_time )); sleep 2; done
completed
# Stop intake before proceeding; allow closed session records to settle.
gc_test suspend --json > "$d/suspend.json"; paused
until_time=$((SECONDS+65)); until idle; do (( SECONDS < until_time )); sleep 1; done
x jq -es 'length==2' "$probe/calls.jsonl" > "$d/preimage.call-count"
x sha256sum "$probe/calls.jsonl" > "$d/preimage.calls.sha256"
# Fresh bootstrap uses 0644; the existing live config is 0600. Match its
# metadata in this fixture before taking the exact backup (never chmod live).
phase=pair-while-running
if config_job "$rollback" backup </dev/null >"$d/running.pair.out" 2>"$d/running.pair.err"; then exit 1; fi
grep -F 'controller is still running' "$d/running.pair.err"
x chmod 0600 "$city/city.toml"
x sh -ec 'mkdir -p "$1/history"; printf "disposable home\n" > "$HOME/exact-rehearsal-marker"' _ "$state"
tar --no-xattrs -C "$(dirname "$incident_dir")" -cf - "$(basename "$incident_dir")" |
    docker exec -i "$cid" tar -xf - -C "$state/history"
history > "$d/preimage.history"; test -s "$d/preimage.history"
route > "$d/preimage.route"; jq -e '.command=="cursor-agent"' "$d/preimage.route" >/dev/null
phase='running-controller'
if config_job "$rollback" backup </dev/null > "$d/running.backup.json"; then exit 1; fi
GUARDED_HEALTH=1 EXPECT_HEALTH=unhealthy start_city unpaired-candidate "$candidate"
stop_city
GUARDED_HEALTH='' EXPECT_HEALTH=healthy

phase=volume-lookup-refusal
# Refuse before creating an admin container if Docker cannot list volume users.
if (
    docker() {
        if [[ $1 == ps ]]; then return 42; fi
        printf 'unexpected Docker command during lookup failure: %s\n' "$1" >&2
        return 1
    }
    config_job "$rollback" backup
) </dev/null >"$d/volume-lookup.out" 2>"$d/volume-lookup.err"; then exit 1; fi
diff -u <(printf '%s\n' 'cannot confirm data volume is unused') "$d/volume-lookup.err"

phase=metadata-refusal
docker run --rm "${options[@]}" "${mounts[@]}" --entrypoint /bin/chmod "$rollback" 644 "$city/city.toml"
if config_job "$rollback" backup </dev/null >"$d/badmeta.out" 2>"$d/badmeta.err"; then exit 1; fi
grep -F 'unexpected config metadata' "$d/badmeta.err"
docker run --rm "${options[@]}" "${mounts[@]}" --entrypoint /bin/chmod "$rollback" 600 "$city/city.toml"

phase=pair-candidate
config_job "$rollback" backup </dev/null > "$d/preimage.private.json"
# Wrong sequencing (attempting rollback on stock config) must fail closed.
if config_job "$rollback" rollback < "$d/preimage.private.json" > "$d/wrong-order.out" 2> "$d/wrong-order.refusal"; then exit 1; fi
grep -F 'config bytes differ from expected preimage' "$d/wrong-order.refusal"
config_job "$rollback" install < "$d/preimage.private.json" > "$d/candidate.install"
GUARDED_HEALTH=1 start_city candidate "$candidate" verify-guarded
GUARDED_HEALTH=
route > "$d/candidate.route"
jq -S --arg guard "$guard" '.command=$guard' "$d/preimage.route" | diff -u - "$d/candidate.route"
check_suspended
stop_city

phase=pair-rollback
config_job "$rollback" rollback < "$d/preimage.private.json" > "$d/rollback.restore"
start_city rolled-back "$rollback" verify-stock
route > "$d/rolled-back.route"; cmp "$d/preimage.route" "$d/rolled-back.route"
check_suspended
stop_city
config_job "$rollback" verify-stock < "$d/preimage.private.json" > "$d/rollback.after-stop"
cmp "$d/rolled-back.before-start" "$d/rollback.after-stop"
rm "$d/preimage.private.json"  # disposable config bytes, not required for evidence
printf 'PASS: exact candidate and rollback; %s / %s unchanged; 0 new fake worker starts while suspended.\n' "$run" "$root" | tee "$d/result.txt"
