#!/usr/bin/env bash
# Uses only exact local images, new labeled volumes, and read-only fake Cursor.
# No live target selection. Failed fixtures are stopped and retained.
set -euo pipefail
[[ $# == 0 || ( $# == 1 && $1 == --operator-checks ) ]] || exit 2
operator_checks=${1-}
cd "$(dirname "$0")/../.."
repo=$(pwd -P)
unset DOCKER_HOST DOCKER_CONTEXT COMPOSE_FILE COMPOSE_ENV_FILES COMPOSE_PROFILES
D=(docker --context desktop-linux)
umask 077
out=$(mktemp -d "${TMPDIR:-/tmp}/gc-profile-cutover.XXXXXXXX")
echo "Suspended profile rehearsal evidence: $out"
stock_seed=sha256:a8deb1e8034fb505bc1137a8bd46a09582e2ab571d8bd45f42086dd1965e88cf
guarded_baseline=sha256:da1706de4ce53edc8fc113b5e0f37d1f6b1551d4055bdcdda08d929cac31acfc
# The original fresh-volume profile is not compatible with legacy wrappers.
# Use the gate-path-only derivative built by infra/pilot-profile/build-gate-paths.sh.
profile_candidate=sha256:fa60fe64f773243d44c02f219bf87d6c025f07d780c441a621a1e84c6e5d38e9
city=/factory/city pilot=/factory/pilot runs=/factory/pilot-runs
wf=/opt/factory/pilot-workflow gate_pack=/opt/factory/pilot-gates
profile=/opt/factory/profiles/composer-pilot-v1.json
state=$city/.gc/runtime/cursor-guard probe=/factory/provider-error-probe
fake_cli=/opt/cursor-agent/cursor-agent fake_pilot=/opt/guard-fixtures/cursor-agent-pilot-fixture
owner_label=io.gascity.suspended-rehearsal
nonce=$(basename "$out" | cut -d. -f2 | tr '[:upper:]' '[:lower:]')
[[ $nonce =~ ^[a-z0-9]{8}$ ]]
phase=preflight cid= admin= project= data= home= log= backup= cursor= observed_head=
fail() { printf '%s: %s\n' "$phase" "$*" >&2; return 1; }
expected_healthcheck() {
    local test='["CMD","curl","-fsS","--max-time","2","-o","/dev/null","http://127.0.0.1:8372/v0/city/first-factory/status"]'
    if [[ $1 == "$profile_candidate" ]]; then
        local command='curl -fsS --max-time 2 -o /dev/null http://127.0.0.1:8372/v0/city/first-factory/status && gc --city /factory/city config explain --provider cursor --json | jq -e '\''.resolved.command=="/opt/factory/pilot-workflow/cursor-guard"'\'''
        test=$(jq -cn --arg cmd "$command" '["CMD-SHELL",$cmd]') || return 1
    fi
    jq -cn --argjson test "$test" '{Test:$test,Interval:5000000000,Timeout:5000000000,Retries:12,StartPeriod:45000000000}'
}
owned_volume() {
    [[ $1 == "$project-data" || $1 == "$project-home" ]] &&
    "${D[@]}" volume inspect "$1" | jq -e --arg p "$project" --arg label "$owner_label" '
        length==1 and .[0].Driver=="local" and .[0].Labels[$label]==$p and (.[0].Options // {})=={}' >/dev/null
}
owned_controller() {
    [[ $1 =~ ^[a-f0-9]{64}$ ]] && [[ $project == gc-sprofile-"$nonce"-* ]] &&
    [[ $("${D[@]}" inspect -f '{{index .Config.Labels "com.docker.compose.project"}}/{{index .Config.Labels "com.docker.compose.service"}}' "$1") == "$project/city" ]]
}
cleanup() {
    local rc=$?; trap - EXIT; set +e
    if [[ -n $admin ]]; then
        # Only the full ID returned by create, with this fixture's label.
        if [[ $admin =~ ^[a-f0-9]{64}$ && $("${D[@]}" inspect -f '{{index .Config.Labels "io.gascity.suspended-rehearsal"}}' "$admin") == "$project" ]]; then
            "${D[@]}" rm -f "$admin" >/dev/null || rc=1
        else rc=1; fi
    fi
    if [[ -n $cid ]]; then
        if owned_controller "$cid"; then
            "${D[@]}" stop --timeout 45 "$cid" >/dev/null || rc=1
            "${D[@]}" logs "$cid" > "$log/$phase.failure.log" 2>&1
        else rc=1; fi
    fi
    if [[ -n $project ]]; then
        printf 'Retained disposable project %s, volumes %s and %s\n' "$project" "$data" "$home" >&2
    fi
    printf 'Suspended profile rehearsal exit %s (%s): %s\n' "$rc" "$phase" "$out"
    exit "$rc"
}
trap cleanup EXIT; trap 'exit 130' INT; trap 'exit 143' TERM
for image in "$stock_seed" "$guarded_baseline" "$profile_candidate"; do
    "${D[@]}" image inspect "$image" | jq -e --arg i "$image" '
        length==1 and .[0].Id==$i and .[0].Os=="linux" and .[0].Architecture=="arm64"' >/dev/null
done
"${D[@]}" image inspect "$guarded_baseline" "$profile_candidate" | jq -e '
    map({id:.Id,config:.Config,layers:.RootFS.Layers}) as [$g,$c] |
    select($g.config==$c.config and $g.layers==$c.layers[:($g.layers|length)]) |
    {guarded:$g.id,candidate:$c.id}' > "$out/images.json"
printf '%s\n' "$stock_seed" > "$out/stock-seed.iid"

fixture() {
    project=gc-sprofile-$nonce-$1; log=$out/$1
    data=$project-data; home=$project-home
    mkdir "$log"
    local name existing
    existing=$("${D[@]}" ps -aq --filter "label=com.docker.compose.project=$project")
    [[ -z $existing ]]
    for name in "$data" "$home"; do
        existing=$("${D[@]}" volume ls -q --filter "name=^${name}$")
        [[ -z $existing ]]
    done
    for name in "$data" "$home"; do
        [[ $("${D[@]}" volume create --driver local --label "$owner_label=$project" "$name") == "$name" ]]
        owned_volume "$name"
    done
    jq -n --arg data "$data" --arg home "$home" --arg r "$repo" --arg cli "$fake_cli" --arg script "$fake_pilot" '
      {services:{city:{network_mode:"none",volumes:[
          {type:"bind",source:($r+"/infra/tests/cursor-agent-error-fixture"),target:$cli,read_only:true,bind:{create_host_path:false}},
          {type:"bind",source:($r+"/infra/tests/cursor-agent-pilot-fixture"),target:$script,read_only:true,bind:{create_host_path:false}}]}},
       volumes:{"city-data":{external:true,name:$data},"city-home":{external:true,name:$home}}}' > "$log/compose-isolation.json"
}
quiescent_volumes() {
    local name users
    for name in "$data" "$home"; do
        owned_volume "$name" || { fail 'volume identity not verified'; return 1; }
        users=$("${D[@]}" ps -q --filter "volume=$name") || { fail 'cannot list volume users'; return 1; }
        [[ -z $users ]] || { fail 'a disposable volume is in use'; return 1; }
    done
}
controller_matches() {
    local expected_id=$1 image=$2 d=$3 h=$4 health
    health=$(expected_healthcheck "$image") || return 1
    owned_controller "$expected_id" &&
    "${D[@]}" inspect "$expected_id" | jq -e --arg i "$image" --arg d "$d" --arg h "$h" --arg r "$repo" --arg cli "$fake_cli" --arg script "$fake_pilot" --argjson health "$health" '
      length==1 and (.[0] | .State.Status=="created" and .Image==$i and .Config.User=="factory" and
      .Config.Healthcheck==$health and
      .Config.Entrypoint==null and .Config.Cmd==["sh","/opt/factory/start-city.sh"] and
      .HostConfig.NetworkMode=="none" and .HostConfig.Init==true and .HostConfig.Privileged==false and
      .HostConfig.CapDrop==["ALL"] and .HostConfig.SecurityOpt==["no-new-privileges:true"] and
      .HostConfig.RestartPolicy.Name=="no" and (.HostConfig.PortBindings // {})=={} and
      ([.Mounts[] | [.Type,(if .Type=="volume" then .Name else .Source|sub("^/host_mnt(?=/)";"") end),.Destination,.RW]]|sort)==
      ([["volume",$d,"/factory",true],["volume",$h,"/home/factory",true],
        ["bind",$r+"/infra/tests/cursor-agent-error-fixture",$cli,false],
        ["bind",$r+"/infra/tests/cursor-agent-pilot-fixture",$script,false]]|sort))'
}
create_controller() {
    local image=$1 files=(-f compose.yaml -f infra/worker-guard-exact/compose.yaml -f "$log/compose-isolation.json")
    [[ -z $cid ]]; quiescent_volumes
    if [[ $image == "$profile_candidate" ]]; then files+=(-f infra/worker-guard-exact/compose-guarded-health.yaml); fi
    local C=("${D[@]}" compose --env-file /dev/null -p "$project" "${files[@]}")
    GC_WORKER_GUARD_IMAGE=$image "${C[@]}" create --no-build --pull never city > "$log/$phase.create" 2>&1
    cid=$(GC_WORKER_GUARD_IMAGE=$image "${C[@]}" ps -aq city)
    cid=$("${D[@]}" inspect -f '{{.Id}}' "$cid")
    controller_matches "$cid" "$image" "$data" "$home" > "$log/$phase.inspected"
    "${D[@]}" inspect --format '{{.Image}} {{.HostConfig.NetworkMode}} {{range .Mounts}}{{.Name}}:{{.Destination}} {{end}}' "$cid" > "$log/$phase.identity"
    "${D[@]}" inspect --format '{{json .Config.Healthcheck}}' "$cid" > "$log/$phase.healthcheck.json"
}
start_controller() {
    controller_matches "$cid" "$1" "$data" "$home" >/dev/null && quiescent_volumes && "${D[@]}" start "$cid" > "$log/$phase.started"
}
stop_controller() {
    owned_controller "$cid" || return 1
    "${D[@]}" stop --timeout 45 "$cid" >/dev/null || return 1
    "${D[@]}" logs "$cid" > "$log/$phase.controller.log" 2>&1 || return 1
    quiescent_volumes || return 1
    "${D[@]}" rm "$cid" >/dev/null || return 1
    cid=
}
finish_fixture() {
    [[ -z $cid && -z $admin ]]; quiescent_volumes
    local name
    for name in "$data" "$home"; do
        owned_volume "$name"
    done
    printf 'Retained disposable volumes %s and %s\n' "$data" "$home" | tee "$log/retained-volumes.txt" >&2
    rm -f -- "$log/seed.private.json" "$backup"
    project= data= home= backup= cursor= observed_head=
}

# A stopped job gets only the data volume. GC can populate its home cache only
# on the ephemeral tmpfs; never mount city-home or let the job start a controller.
job() {
    local image=$1 rw=$2 limit=$3 mount_mode= rc=0 state
    shift 3
    quiescent_volumes || return 125
    [[ -z $admin ]] || return 125
    [[ $rw == true || $rw == false ]] || return 125
    [[ $rw == true ]] || mount_mode=,readonly
    admin=$("${D[@]}" create -i --pull never --network none --read-only --cap-drop ALL \
        --security-opt no-new-privileges:true --log-driver none --label "$owner_label=$project" \
        --tmpfs /tmp:rw,nosuid,nodev,mode=1777,size=64m --env HOME=/tmp/gc-home \
        --mount "type=volume,source=$data,target=/factory,volume-nocopy${mount_mode}" \
        --entrypoint /usr/bin/timeout "$image" -k 2 "$limit" "$@") || return 125
    "${D[@]}" inspect "$admin" | jq -e --arg i "$image" --arg d "$data" --arg w "$rw" --arg p "$project" --arg l "$owner_label" '
      length==1 and (.[0] | .State.Status=="created" and .Image==$i and .Config.Labels[$l]==$p and
      .Config.User=="factory" and .Config.Entrypoint==["/usr/bin/timeout"] and
      .HostConfig.NetworkMode=="none" and .HostConfig.ReadonlyRootfs and .HostConfig.Privileged==false and
      .HostConfig.Tmpfs=={"/tmp":"rw,nosuid,nodev,mode=1777,size=64m"} and
      ([.Mounts[] | select(.Type!="tmpfs")|[.Type,.Name,.Destination,.RW]]==[["volume",$d,"/factory",($w=="true")]]))' >/dev/null || return 125
    quiescent_volumes || return 125
    timeout -k 2 "$((limit + 5))" "${D[@]}" start -ai "$admin" || rc=$?
    state=$(timeout -k 2 15 "${D[@]}" inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$admin") || return 125
    [[ $state == "exited $rc" ]] || return 125
    timeout -k 2 15 "${D[@]}" rm "$admin" >/dev/null || return 125
    admin=
    return "$rc"
}
paused_probe() {
    job "$1" false 40 bash -euo pipefail -c '
        city=/factory/city pilot=/factory/pilot
        [[ -f $city/.gc/factory-bootstrap-complete && ! -e /factory/.city-bootstrap-pending && ! -e /factory/.pilot-bootstrap-pending ]]
        jq -e ".city.suspended==true" "$city/.gc/runtime/suspension-state.json" >/dev/null
        [[ $1 =~ ^[0-9a-f]{40}$ && $2 =~ ^[0-9a-f]{40}$ ]] || { echo "expected pilot refs are invalid" >&2; exit 31; }
        head=$(git -C "$pilot" rev-parse --verify "HEAD^{commit}") && [[ $head == "$1" ]] || { echo "pilot HEAD unreadable or changed" >&2; exit 32; }
        main=$(git -C "$pilot" rev-parse --verify "refs/heads/main^{commit}") && [[ $main == "$2" ]] || { echo "pilot main unreadable or changed" >&2; exit 33; }
        mkdir -m 700 "$HOME"
        rigs=$(gc --city "$city" rig list --json) || { echo "rig list failed" >&2; exit 35; }
        printf "%s\n" "$rigs" | jq -e --arg pilot "$pilot" '\''.rigs | type=="array" and ([.[] | select(.name=="pilot")] | length==1 and .[0].path==$pilot)'\'' >/dev/null ||
            { echo "cannot verify pilot rig" >&2; exit 34; }
        printf "pilot HEAD=%s main=%s\n" "$1" "$2"
    ' _ "$pilot_head" "$pilot_main" </dev/null
}
old_pair() { job "$stock_seed" true 35 python3 -I -c "$(<infra/worker-guard-exact/config-pair.py)" "$1"; }
pair() {
    local image=$1 rw=false action=$2
    shift 2
    case $action in install|recover|rollback) rw=true ;; esac
    job "$image" "$rw" 40 env "$@" python3 -I -c "$(<infra/option-c/config-pair.py)" "$action"
}
expect_exit() {
    local expected=$1 label=$2 rc=0
    shift 2
    "$@" > "$log/$label.out" 2> "$log/$label.err" || rc=$?
    [[ $rc == "$expected" ]] || { fail "$label returned $rc, expected $expected"; return 1; }
}

x() { "${D[@]}" exec "$cid" timeout -k 2 30 "$@"; }
gc_test() { "${D[@]}" exec -w "$city" "$cid" timeout -k 2 45 gc "$@"; }
health() {
    local check deadline=$((SECONDS+145))
    "${D[@]}" exec "$cid" curl -fsS --retry 90 --retry-all-errors --retry-max-time 120 --retry-delay 1 --max-time 2 \
        http://127.0.0.1:8372/v0/city/first-factory/status -o /dev/null -w '%{http_code}\n' > "$log/$phase.http" 2> "$log/$phase.health-retries" || return 1
    grep -Fxq 200 "$log/$phase.http" || return 1
    while ((SECONDS < deadline)); do
        check=$("${D[@]}" inspect --format '{{.State.Status}}/{{.State.Health.Status}}' "$cid") || return 1
        if [[ $check == running/healthy ]]; then printf '%s\n' "$check" > "$log/$phase.health"; return 0; fi
        [[ $check == running/* ]] || return 1
        sleep 2
    done
    fail 'controller did not become healthy'
}
route() { gc_test config explain --provider cursor --json | jq -eS '.resolved'; }
assert_guarded_route() { jq -e --arg guard "$wf/cursor-guard" '.command==$guard' "$1" >/dev/null; }
paused() { x jq -e '.city.suspended==true' "$city/.gc/runtime/suspension-state.json" >/dev/null; }
refs() {
    pilot_head=$(x git -C "$pilot" rev-parse --verify 'HEAD^{commit}')
    pilot_main=$(x git -C "$pilot" rev-parse --verify 'refs/heads/main^{commit}')
}
check_refs() {
    [[ $(x git -C "$pilot" rev-parse --verify 'HEAD^{commit}') == "$pilot_head" ]] &&
    [[ $(x git -C "$pilot" rev-parse --verify 'refs/heads/main^{commit}') == "$pilot_main" ]]
}
session_snapshot() {
    gc_test session list --state all --json | jq -ecS '
        .sessions | select(type=="array" and all(.[]; .closed==true or .state=="closed")) |
        map({id,state,closed,agent,template}) | sort_by(.id)'
}
closed_beads() {
    # Fake seed sessions can leave one failed-start episode after their
    # workflow closes. Retain that exact record in the suspended comparison;
    # only empty health bookkeeping is ignored. No quarantine or other open
    # record is allowed. This fixture allowance is not live quiescence policy.
    jq -ecS '
        def empty_startup: .issue_type=="startup-health-episode" and .status=="open" and
            (.metadata.startup_health_consecutive|tostring)=="0" and .metadata.startup_health_quarantined_until=="";
        def seed_failed_start: .issue_type=="startup-health-episode" and .status=="open" and
            (.metadata.startup_health_consecutive|tostring)=="1" and .metadata.startup_health_quarantined_until=="" and
            .metadata.startup_health_alert_disposition=="" and .metadata.startup_health_kind=="other" and
            (.metadata as $m |
                ($m.startup_health_session_name=="pilot-test-author-1-pool" and
                 ($m.startup_health_last_detail|contains("\"reason\":\"no_work\",\"drain_acknowledged\":true"))) or
                ($m.startup_health_session_name=="pilot-implementer-1-pool" and
                 ($m.startup_health_last_detail|test("^resuming session: session died during startup: session \\\"pilot-implementer-ff-wisp-[a-z0-9]+\\\"$"))));
        select(type=="array" and all(.[]; .status=="closed" or empty_startup or seed_failed_start)) |
        map(select(empty_startup|not)) | sort_by(.id)' "$1"
}
await_idle() {
    local deadline=$((SECONDS+90))
    until session_snapshot > "$log/$phase.drain.sessions" &&
        gc_test bd list --all --limit 0 --json > "$log/$phase.drain.beads" 2> "$log/$phase.drain.beads.stderr" &&
        closed_beads "$log/$phase.drain.beads" >/dev/null; do
        ((SECONDS < deadline)) || { fail 'fixture did not drain'; return 1; }
        sleep 2
    done
}

# Filesystem census is repeated with the volume stopped. This catches a new,
# missing, changed, malformed or ambiguous record before a pairing write; GC
# closure and root identity are checked separately immediately before shutdown.
read -r -d '' inventory_code <<'PY' || true
import hashlib
import json
from pathlib import Path
import re
import stat

root = Path('/factory/pilot-runs')

def require(condition, message):
    if not condition:
        raise ValueError(message)

def entry(p):
    meta = p.lstat()
    require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1, f'not plain evidence: {p.name}')
    return {'sha256': hashlib.sha256(p.read_bytes()).hexdigest(), 'mtime_ns': meta.st_mtime_ns}

require(root.is_dir() and not root.is_symlink(), 'missing or linked run directory')
result, seen = [], set()
for path in sorted(root.iterdir()):
    # launch.lock is the one non-run entry created by pilot-run.
    if path.name == 'launch.lock':
        entry(path)
        continue
    require(re.fullmatch(r'run-[A-Za-z0-9]+', path.name) and path.is_dir() and not path.is_symlink(), 'unsafe run directory')
    files = {}
    manifest_file = path / 'manifest.json'
    files['manifest.json'] = entry(manifest_file)
    manifest = json.loads(manifest_file.read_bytes())
    name, formula = manifest.get('run'), manifest.get('formula')
    require(name == path.name and formula in ('catalog-cli', 'catalog-whitespace'), 'bad manifest identity')
    record = dict(run=name, formula=formula, files=files)
    dispatch_file = path / 'dispatch.json'
    artifacts = path / 'artifacts'
    # Refuse leftover launch staging before classifying prepared or confirmed.
    require(not any((path / marker).exists() or (path / marker).is_symlink()
                    for marker in ('.events-after.tmp', 'dispatch.json.tmp')),
            'incomplete launch record')
    if not dispatch_file.exists() and not dispatch_file.is_symlink():
        require(not any((path / name).exists() or (path / name).is_symlink()
                        for name in ('cook.json', 'events-after')),
                'unconfirmed dispatch')
        require(artifacts.is_dir() and not artifacts.is_symlink() and not any(artifacts.iterdir()),
                'prepared run has missing or unexpected artifacts')
        result.append(dict(record, kind='prepared'))
        continue
    files['dispatch.json'] = entry(dispatch_file)
    dispatch = json.loads(dispatch_file.read_bytes())
    wf = dispatch.get('workflow_id')
    require(isinstance(wf, str) and re.fullmatch(r'[A-Za-z0-9_-]+', wf) and wf not in seen, 'missing or duplicate confirmed root')
    seen.add(wf)
    kind = 'sling'
    if dispatch.get('mode') == 'cook':
        keys = ('ok', 'mode', 'formula', 'root_id', 'id_mapping')
        require(dispatch.get('ok') is True and dispatch.get('formula') == formula and
                dispatch.get('root_id') == wf and dispatch.get('id_mapping', {}).get(formula) == wf, 'bad cook identity')
        kind = 'cook'
        cook = path / 'cook.json'
        files['cook.json'] = entry(cook)
        raw_cook = json.loads(cook.read_bytes())
        require(all(raw_cook.get(k) == dispatch[k] for k in keys), 'cook output disagrees with dispatch')
    else:
        require(dispatch.get('ok') is True and dispatch.get('success') is True and
                dispatch.get('method') == 'formula' and dispatch.get('formula') == formula and
                dispatch.get('bead_id') == wf and 'root_id' not in dispatch and
                not (path / 'cook.json').exists() and not (path / 'cook.json').is_symlink(), 'bad sling identity')
    if (path / 'events-after').exists() or (path / 'events-after').is_symlink():
        files['events-after'] = entry(path / 'events-after')
    require(artifacts.is_dir() and not artifacts.is_symlink(), 'missing or linked artifacts')
    for p in sorted(artifacts.rglob('*')):
        if not p.is_symlink() and p.is_dir():
            continue
        files[str(p.relative_to(path))] = entry(p)
    for gate in ('red.json', 'green.json'):
        require(f'artifacts/{gate}' in files and json.loads((artifacts / gate).read_bytes()).get('result') == 'pass', 'missing passing gate')
    result.append(dict(record, kind=kind, root=wf))
print(json.dumps(result, sort_keys=True))
PY
inventory() { x python3 -I -c "$inventory_code"; }
stopped_inventory() { job "$1" false 30 python3 -I -c "$inventory_code" </dev/null; }
match_roots() {
    jq -ne --slurpfile inventory "$1" --slurpfile beads "$2" '
        [$inventory[0][] | select(.kind!="prepared")] as $runs |
        [$beads[0][] | select(.metadata["gc.kind"]=="workflow")] as $workflows |
        ($runs|length)==($workflows|length) and all($runs[]; . as $r |
          [$workflows[] | select(.id==$r.root)] | length==1 and
          (.[0] | .status=="closed" and .metadata["gc.outcome"]=="pass" and
          .metadata["gc.var.run"]==$r.run and .metadata["gc.formula_name"]==$r.formula))'
}
read -r -d '' guard_files <<'SH' || true
set -euo pipefail
cd /factory
state=city/.gc/runtime/cursor-guard
for f in "$state/hold" "$state/inflight"; do [[ ! -e $f && ! -L $f ]]; done
for f in city/city.toml city/packs.lock city/agents/pilot-{test-author,implementer}/agent.toml \
    city/assets/pilot/check-{red,green} city/.gc/factory-bootstrap-complete \
    city/.gc/runtime/suspension-state.json provider-error-probe/calls.jsonl; do
    if [[ -f $f && ! -L $f ]]; then sha256sum "$f"; else [[ ! -e $f && ! -L $f ]]; echo "absent $f"; fi
done
if [[ -d $state/history && ! -L $state/history ]]; then
    [[ -z $(find "$state/history" -type l -print -quit) ]]
    find "$state/history" -type f -print0 | LC_ALL=C sort -z | xargs -0 -r sha256sum
else
    [[ ! -e $state/history && ! -L $state/history ]]; echo 'absent guard history'
fi
SH
event_checkpoint() {
    cursor=$(gc_test events --seq) && [[ $cursor =~ ^[0-9]+$ ]]
}
# Shared with PILOT_RUNBOOK.md "Check the suspended event range".
source infra/option-c/suspended-event-audit.sh
source infra/tests/suspended-seed-drain.sh
event_project_code=$(<infra/option-c/suspended-event-project.py)
no_worker_activity() {
    local dest=$1 now
    "${D[@]}" top "$cid" -eo pid,comm,args > "$dest.processes" || return 1
    if grep -Eq "$pilot_worker_pattern|$pilot_poll_pattern" "$dest.processes"; then
        fail 'worker process present'; return 1
    fi
    [[ -n $cursor ]] || return 0
    now=$(gc_test events --seq) && [[ $now =~ ^[0-9]+$ ]] && ((now >= cursor)) || return 1
    # GC 1.5.1 only accepts --after for streaming. Read the persisted city
    # journal and require every sequence through the API head instead.
    x python3 -I -c "$event_project_code" "$cursor" "$city/.gc/events.jsonl" > "$dest.events.jsonl" &&
        record_suspended_event_range "$out/event-gates.txt" running "$cursor" "$now" "$dest.events.jsonl" > "$dest.no-work-events" || return 1
    observed_head=$now
    printf '%s\n' "$now" > "$dest.event-head"
}
observe() {
    local dest=$1
    paused && check_refs && x bash -c "$guard_files" > "$dest.guards" &&
    no_worker_activity "$dest" && session_snapshot > "$dest.sessions" &&
    gc_test bd list --all --limit 0 --json > "$dest.beads.raw" 2> "$dest.beads.stderr" &&
    closed_beads "$dest.beads.raw" > "$dest.beads" &&
    inventory > "$dest.runs" && match_roots "$dest.runs" "$dest.beads" > "$dest.roots" &&
    x sha256sum /home/factory/suspended-rehearsal-marker > "$dest.home"
}
unchanged() {
    local k
    for k in guards sessions beads runs roots home; do cmp "$1.$k" "$2.$k" || return 1; done
}
check_stopped_events() {
    local image=$1 dest=$2
    [[ -n $cursor ]] || return 0
    job "$image" false 30 python3 -I -c "$event_project_code" "$cursor" \
        "$city/.gc/events.jsonl" </dev/null > "$dest.events.jsonl" &&
    record_suspended_event_range "$out/event-gates.txt" stopped "$cursor" "${observed_head:-$cursor}" "$dest.events.jsonl" > "$dest.no-work-events"
}
check_stopped() {
    local image=$1 snapshot=$2 dest=$3
    paused_probe "$image" > "$dest.probe" &&
    job "$image" false 30 bash -c "$guard_files" </dev/null > "$dest.guards" &&
    cmp "$snapshot.guards" "$dest.guards" &&
    stopped_inventory "$image" > "$dest.runs" && cmp "$snapshot.runs" "$dest.runs" &&
    check_stopped_events "$image" "$dest"
}
compiled_paths() {
    local base=$1 json=$2 paths=$3
    jq -er '.steps[].metadata | select(.["gc.check_mode"]=="exec") | .["gc.check_path"]' "$json" > "$paths" &&
        diff -u <(printf '%s/assets/pilot/check-red\n%s/assets/pilot/check-green\n' "$base" "$base") "$paths"
}
formula_paths() {
    local base=$1 dest=$2 formula source
    gc_test formula list --json |
        jq -e --arg dir "$base/formulas" '
          .ok and ([.formulas[] | select(.name=="catalog-cli" or .name=="catalog-whitespace")|
            [.name,.source]]|sort)==[["catalog-cli",$dir+"/catalog-cli.formula.toml"],
                                      ["catalog-whitespace",$dir+"/catalog-whitespace.formula.toml"]]' > "$dest.sources" || return 1
    for formula in catalog-cli catalog-whitespace; do
        source="$base/formulas/$formula.formula.toml"
        x sha256sum "$source" > "$dest.$formula.source-sha" &&
        gc_test formula show "$formula" --json > "$dest.$formula.compiled.json" &&
        compiled_paths "$base" "$dest.$formula.compiled.json" "$dest.$formula.paths" || return 1
    done
}
read -r -d '' profile_files <<'SH' || true
        set -euo pipefail
        test "$(id -u)" = 10001
        cd /opt/factory
        for f in profiles/composer-pilot-v1.json pilot-workflow/{pilot-run,check,cursor-guard,verification.sh,validate-profile.py,superpowers-revision} \
            pilot-gates/pack.toml pilot-gates/formulas/catalog-{cli,whitespace}.formula.toml pilot-gates/assets/pilot/check-{red,green} \
            skills/test-driven-development/{SKILL.md,writing-good-tests.md} skills/verification-before-completion/SKILL.md; do
            [[ -f $f && ! -L $f && -r $f && ! -w $f && ! -w ${f%/*} && $(stat -c %u:%g "$f") == 0:0 ]]
            sha256sum "$f"
        done
SH
# Record expected bytes independently of the controller and its writable layer.
"${D[@]}" run --rm --pull never --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges:true --entrypoint bash "$profile_candidate" -c "$profile_files" > "$out/candidate.image-sha"
profile_sha=$(shasum -a 256 profiles/composer-pilot-v1.json | cut -d ' ' -f1)
grep -Fxq "$profile_sha  profiles/composer-pilot-v1.json" "$out/candidate.image-sha"
profile_inputs() {
    local dest=$1
    x bash -c "$profile_files" > "$dest" && cmp "$out/candidate.image-sha" "$dest" &&
    x bash -euc 'cd /factory/city; python3 -I /opt/factory/pilot-workflow/validate-profile.py' > "$dest.validator"
}
candidate_configuration() {
    local label=$1
    health && route > "$log/$label.route" && cmp "$log/guarded-seed.route" "$log/$label.route" &&
    formula_paths "$gate_pack" "$log/$label.formulas" && profile_inputs "$log/$label.protected-sha" &&
    gc_test doctor --check config-valid,config-refs,config-semantics,controller > "$log/$label.doctor"
}
stop_for_reversal() {
    local image=$1 baseline=$2 dest=$3
    local rc=0
    # Always stop even when collection fails. Never restore or restart unless
    # the running comparison and the stopped event/file checks both succeed.
    # 40 is drift after a complete observation. 41 is an incomplete observation
    # and must not satisfy an incident test that expects 40.
    if ! observe "$dest.final"; then
        stop_controller || return 125
        return 41
    fi
    unchanged "$baseline" "$dest.final" || rc=40
    stop_controller || return 125
    [[ $rc == 0 ]] || return "$rc"
    check_stopped "$image" "$baseline" "$dest.stopped"
}

prep() {
    run=$(x pilot-run prepare --task "$1" | tail -1)
    [[ $run =~ ^run-[A-Za-z0-9]+$ ]]
    x sh -ec 'printf "good\n" > "$1/rehearsal-case"' _ "$runs/$run"
}
launch_closed() {
    local mode=$1 deadline=$((SECONDS+190)) root outcome
    x pilot-run launch "$run" > "$log/$phase.launch"
    root=$(x jq -er .workflow_id "$runs/$run/dispatch.json")
    until outcome=$(gc_test bd show "$root" --json | jq -er --arg root "$root" '
        length as $n | .[0] | select($n==1 and .id==$root and .status=="closed") | .metadata["gc.outcome"]'); do
        ((SECONDS < deadline)) || { fail 'workflow did not close'; return 1; }
        sleep 2
    done
    [[ $outcome == pass ]]
    x jq -e --arg mode "$mode" 'if $mode=="cook" then .mode=="cook" and .workflow_id==.root_id else .mode!= "cook" and has("workflow_id") end' \
        "$runs/$run/dispatch.json" > "$log/$phase.dispatch-shape"
    x jq -es 'length==2 and all(.[]; .result=="pass")' "$runs/$run/artifacts/"{red.json,green.json} > "$log/$phase.gates"
}
stock_baseline() {
    phase=stock-seed; create_controller "$stock_seed"; start_controller "$stock_seed"; health
    x sh -ec 'mkdir -p "$1" "$2"; printf "recovery\n" > "$1/mode"; printf "disposable home\n" > "$HOME/suspended-rehearsal-marker"' _ "$probe" "$runs"
    if [[ $1 == legacy ]]; then prep help; launch_closed sling; fi
    gc_test suspend --json > "$log/$phase.suspend"; paused; await_idle
    x chmod 0600 "$city/city.toml"
    refs
    inventory > "$log/stock.runs"
    stop_controller
    paused_probe "$stock_seed" > "$log/$phase.stopped-probe"
    old_pair backup </dev/null > "$log/seed.private.json"
    old_pair install < "$log/seed.private.json" > "$log/$phase.paired"
    old_pair verify-guarded < "$log/seed.private.json" > "$log/$phase.guard-verified"
    normalize_seed_pack
    rm "$log/seed.private.json"
}
normalize_seed_pack() {
    # Fresh gc init writes a different city pack header. Match the reviewed
    # installed shape only after verifying the exact synthetic preimage.
    job "$guarded_baseline" true 30 python3 -I -c '
import hashlib, sys, tomllib
from pathlib import Path
path = Path("/factory/city/pack.toml")
stale = path.read_bytes()
assert hashlib.sha256(stale).hexdigest() == "7edcd168f252b990a05f3dde1fed33a644b57b11927f4d0b1dbeb98057c054e1"
approved = sys.stdin.buffer.read()
expected = tomllib.loads(stale.decode())
expected["pack"]["version"] = ""
assert tomllib.loads(approved.decode()) == expected
path.write_bytes(approved)
' < <(python3 -B -c 'import runpy,sys; sys.stdout.buffer.write(runpy.run_path("infra/option-c/config-pair.py")["GUARDED_PACK"])')
}
guarded_start() {
    create_controller "$guarded_baseline"
    paused_probe "$guarded_baseline" > "$log/$phase.stopped-probe"
    start_controller "$guarded_baseline"; health; paused; check_refs
    route > "$log/$phase.route"; assert_guarded_route "$log/$phase.route"
}

if [[ $operator_checks == --operator-checks ]]; then
    # shellcheck source=infra/tests/suspended-operator-fixture.sh
    source infra/tests/suspended-operator-fixture.sh
    operator_fixture
    exit 0
fi

fixture paused
stock_baseline legacy
phase=guarded-seed
# Refusal controls use only these newly allocated volumes, before the first
# guarded entrypoint. Assert the created container never starts on failure.
create_controller "$guarded_baseline"
if controller_matches "$cid" "$profile_candidate" "$data" "$home" >/dev/null ||
   controller_matches "$cid" "$guarded_baseline" "$home" "$data" >/dev/null; then fail 'accepted wrong image or mounts'; exit 1; fi
job "$guarded_baseline" true 25 mv "$pilot/.git/HEAD" "$pilot/.git/HEAD.refusal" </dev/null
expect_exit 32 unreadable-head paused_probe "$guarded_baseline"
controller_matches "$cid" "$guarded_baseline" "$data" "$home" >/dev/null
job "$guarded_baseline" true 25 mv "$pilot/.git/HEAD.refusal" "$pilot/.git/HEAD" </dev/null
job "$guarded_baseline" true 25 bash -euc '
    cp -p "$1" "$1.refusal"
    grep -q "^\[\[rigs\]\]$" "$1"
    sed -i "/^\[\[rigs\]\]$/,/^\[/ { /^\[\[rigs\]\]$/d; /^\[/!d; }" "$1"
' _ "$city/city.toml" </dev/null
expect_exit 34 missing-rig paused_probe "$guarded_baseline"
controller_matches "$cid" "$guarded_baseline" "$data" "$home" >/dev/null
job "$guarded_baseline" true 25 mv "$city/city.toml.refusal" "$city/city.toml" </dev/null
paused_probe "$guarded_baseline" > "$log/$phase.stopped-probe"
start_controller "$guarded_baseline"; health; paused; check_refs
route > "$log/$phase.route"; assert_guarded_route "$log/$phase.route"
expect_exit 125 running-volume-refusal pair "$guarded_baseline" backup </dev/null
# Fixture-only seed; the subsequent paused upgrade and rollback never resume.
gc_test resume --json > "$log/$phase.resume"
prep quiet; launch_closed cook
prep whitespace  # Prepared only: included in the baseline, never launched.
prepared=$run
gc_test suspend --json > "$log/$phase.suspend"; paused; await_idle; check_refs
x mkdir -p "$state/history"
x sh -ec 'printf "synthetic prior incident\n" > "$1/preserved-fixture.txt"' _ "$state/history"
# Session closure can precede process exit. Give the disposable seed up to
# 30 seconds of polling before requiring a clean pre-stop observation.
wait_for_seed_nudge_drain "$log/seed.drain.processes" 16 "${D[@]}" top "$cid" -eo pid,comm,args
# Start the strict no-activity interval only after stopping the seed and
# verifying suspension and the full seed evidence again after restart.
observe "$log/seed.before-stop"
stop_controller
phase=guarded-recheck
guarded_start
phase=guarded-baseline
event_checkpoint; printf '%s\n' "$cursor" > "$log/base.event-seq"
observe "$log/base"
unchanged "$log/seed.before-stop" "$log/base"
jq -e 'map(.kind)|sort==["cook","prepared","sling"]' "$log/base.runs" > "$log/base.shapes"
jq -e --slurpfile original "$log/stock.runs" 'map(select(.kind=="sling"))==$original[0]' "$log/base.runs" > "$log/base.stock-unchanged"
formula_paths "$city" "$log/base.formulas"
gc_test doctor --check config-valid,config-refs,config-semantics,controller > "$log/base.doctor"
sleep 35  # Establish that the seed episode, if present, is inert while suspended.
stop_for_reversal "$guarded_baseline" "$log/base" "$log/base.after-interval"
backup=$log/guarded.private.json
pair "$guarded_baseline" backup </dev/null > "$backup"
jq 'del(.files[].content)' "$backup" > "$log/guarded.hashes.json"

phase=dispatch-refusals
job "$guarded_baseline" true 25 touch "$runs/$prepared/dispatch.json" </dev/null
expect_exit 1 malformed-dispatch stopped_inventory "$guarded_baseline"
grep -Fq 'JSONDecodeError' "$log/malformed-dispatch.err"
job "$guarded_baseline" true 25 rm "$runs/$prepared/dispatch.json" </dev/null
job "$guarded_baseline" true 25 touch "$runs/$prepared/artifacts/unexpected" </dev/null
expect_exit 1 prepared-artifacts stopped_inventory "$guarded_baseline"
grep -Fq 'unexpected artifacts' "$log/prepared-artifacts.err"
job "$guarded_baseline" true 25 rm "$runs/$prepared/artifacts/unexpected" </dev/null
legacy_sling=$(jq -er '.[]|select(.kind=="sling")|.run' "$log/base.runs")
job "$guarded_baseline" true 25 python3 -I -c '
import json, shutil, sys
from pathlib import Path
p = Path(sys.argv[1])
shutil.copy2(p, p.with_suffix(".refusal"))
record = json.loads(p.read_bytes())
record["ok"] = False
p.write_text(json.dumps(record))
' "$runs/$legacy_sling/dispatch.json" </dev/null
expect_exit 1 inconsistent-sling stopped_inventory "$guarded_baseline"
grep -Fq 'bad sling identity' "$log/inconsistent-sling.err"
job "$guarded_baseline" true 25 mv "$runs/$legacy_sling/dispatch.refusal" "$runs/$legacy_sling/dispatch.json" </dev/null
# Leftover launch staging is incomplete even when dispatch.json is a closed sling.
job "$guarded_baseline" true 25 touch "$runs/$legacy_sling/.events-after.tmp" </dev/null
expect_exit 1 incomplete-launch stopped_inventory "$guarded_baseline"
grep -Fq 'incomplete launch record' "$log/incomplete-launch.err"
job "$guarded_baseline" true 25 rm "$runs/$legacy_sling/.events-after.tmp" </dev/null
stopped_inventory "$guarded_baseline" > "$log/incomplete-launch.restored"
cmp "$log/base.runs" "$log/incomplete-launch.restored"
# Check a well-formed inventory with a wrong root against authoritative state.
jq 'map(if .kind=="sling" then .root="unmatched-root" else . end)' "$log/base.runs" > "$log/unmatched.runs"
expect_exit 1 unmatched-confirmed-root match_roots "$log/unmatched.runs" "$log/base.beads"
check_stopped "$guarded_baseline" "$log/base" "$log/after-dispatch-refusals"
pair "$guarded_baseline" verify-guarded < "$backup" > "$log/after-refusals.pair"

phase=interrupted-install
expect_exit 1 interrupted-install pair "$profile_candidate" install GC_CONFIG_PAIR_FAIL_AFTER=agents/pilot-test-author/prompt.md < "$backup"
grep -Fq 'install interrupted after agents/pilot-test-author/prompt.md' "$log/interrupted-install.err"
expect_exit 1 partial-refusal pair "$profile_candidate" verify-migrated < "$backup"
grep -Fq 'pending migration intent' "$log/partial-refusal.err"
# The import has already landed. The read-only rig lookup needs the image
# that actually contains pilot-gates; neither entrypoint runs here.
check_stopped "$profile_candidate" "$log/base" "$log/interrupted.before-recover"
pair "$guarded_baseline" recover < "$backup" > "$log/interrupted.recovered"
pair "$guarded_baseline" verify-guarded < "$backup" > "$log/interrupted.guarded"

phase=paused-upgrade
check_stopped "$guarded_baseline" "$log/base" "$log/before-install"
pair "$profile_candidate" install < "$backup" > "$log/candidate.install"
create_controller "$profile_candidate"
pair "$profile_candidate" verify-migrated < "$backup" > "$log/candidate.before-start"
check_stopped "$profile_candidate" "$log/base" "$log/candidate.stopped"
start_controller "$profile_candidate"
candidate_configuration candidate
observe "$log/candidate.first"; unchanged "$log/base" "$log/candidate.first"
for legacy in $(jq -r '.[]|select(.kind!="prepared")|.run' "$log/base.runs"); do x pilot-run status "$legacy" > "$log/$legacy.legacy-status"; done
sleep 35
observe "$log/candidate.last"; unchanged "$log/base" "$log/candidate.last"
# Inject a wrong compiled path in the disposable controller's writable layer,
# never in the volume or pinned image. Provenance still resolves to the pack.
owned_controller "$cid"
"${D[@]}" exec -u 0 "$cid" timeout -k 2 15 sed -i 's|/check-red"|/check-green"|' \
    "$gate_pack/formulas/catalog-cli.formula.toml"
expect_exit 1 wrong-candidate-config candidate_configuration bad-candidate
[[ -s $log/bad-candidate.formulas.catalog-cli.paths ]]
[[ $(grep -c -Fx "$gate_pack/assets/pilot/check-green" "$log/bad-candidate.formulas.catalog-cli.paths") == 2 ]]
stop_for_reversal "$profile_candidate" "$log/base" "$log/bad-candidate"

phase=paused-rollback
# No restore on any suspension, queue/session, incident, or worker drift.
# Runtime state must match before shutdown AND stopped evidence must still match.
check_stopped "$profile_candidate" "$log/base" "$log/before-rollback"
pair "$profile_candidate" verify-migrated < "$backup" > "$log/before-rollback.pair"
pair "$guarded_baseline" rollback < "$backup" > "$log/rollback.restore"
create_controller "$guarded_baseline"
pair "$guarded_baseline" verify-guarded < "$backup" > "$log/rollback.before-start"
check_stopped "$guarded_baseline" "$log/base" "$log/rollback.stopped"
start_controller "$guarded_baseline"; health
observe "$log/rollback.first"; unchanged "$log/base" "$log/rollback.first"
route > "$log/rollback.route"; cmp "$log/guarded-seed.route" "$log/rollback.route"
formula_paths "$city" "$log/rollback.formulas"
for formula in catalog-cli catalog-whitespace; do
    for part in paths source-sha; do cmp "$log/base.formulas.$formula.$part" "$log/rollback.formulas.$formula.$part"; done
    expect_exit 1 "$formula.wrong-rollback-path" compiled_paths "$city" \
        "$log/candidate.formulas.$formula.compiled.json" "$log/$formula.wrong-rollback.paths"
done
gc_test doctor --check config-valid,config-refs,config-semantics,controller > "$log/rollback.doctor"
sleep 35
observe "$log/rollback.last"; unchanged "$log/base" "$log/rollback.last"
stop_for_reversal "$guarded_baseline" "$log/base" "$log/rollback.final-check"
check_stopped "$guarded_baseline" "$log/base" "$log/rollback.after-stop"
pair "$guarded_baseline" verify-guarded < "$backup" > "$log/rollback.after-stop.pair"
finish_fixture

fixture fake
# The second fixture is deliberately separate; it is the only place we launch
# a workflow with the migrated profile. Do not reuse the paused-cycle volumes.
stock_baseline empty
phase=fake-guarded
guarded_start
observe "$log/base"
stop_controller
check_stopped "$guarded_baseline" "$log/base" "$log/base.after-stop"
backup=$log/guarded.private.json
pair "$guarded_baseline" backup </dev/null > "$backup"
pair "$profile_candidate" install < "$backup" > "$log/candidate.install"
phase=fake-candidate
create_controller "$profile_candidate"
pair "$profile_candidate" verify-migrated < "$backup" > "$log/candidate.before-start"
check_stopped "$profile_candidate" "$log/base" "$log/candidate.stopped"
start_controller "$profile_candidate"; health
observe "$log/candidate.before-resume"; unchanged "$log/base" "$log/candidate.before-resume"
formula_paths "$gate_pack" "$log/candidate.formulas"
profile_inputs "$log/candidate.protected-sha"
x test ! -e "$probe/calls.jsonl"
gc_test resume --json > "$log/$phase.resume"
prep help; launch_closed cook
x jq -es --arg sha "$profile_sha" --arg main "$pilot_main" --arg run "$run" '
    length==2 and (.[0] as $m | .[1].pre_launch as $s |
      all($m,$s; .run==$run and .profile=="composer-pilot-v1" and .profile_schema_version==1 and
        .profile_sha256==$sha and .provider=="cursor" and .requested_model=="composer-2.5") and
      $s.main==$main and $s.config_sha256==$m.config_sha256 and ($s.config_sha256|test("^[0-9a-f]{64}$")))' \
    "$runs/$run/manifest.json" "$runs/$run/dispatch.json" > "$log/candidate.snapshot"
"${D[@]}" exec "$cid" timeout -k 2 65 pilot-run wait "$run" --timeout 60s > "$log/candidate.wait"
x pilot-run review "$run" > "$log/candidate.review"
x jq -es '
    map(.role)==["pilot-test-author","pilot-implementer"] and
    all(.[]; .mode=="recovery" and (.argv as $a | ($a | index("--model")) as $i |
        $i!=null and $a[$i+1]=="composer-2.5"))' "$probe/calls.jsonl" > "$log/candidate.fake-starts"
gc_test suspend --json > "$log/$phase.suspend"; paused; await_idle; check_refs
# The fake run has already passed. Stop any residual nudge poll or async
# start before testing the rollback veto from a demonstrably idle fixture.
x bash -c "$guard_files" > "$log/fake.before-stop.guards"
inventory > "$log/fake.before-stop.runs"
stop_controller
phase=fake-drift-probe
create_controller "$profile_candidate"
pair "$profile_candidate" verify-migrated < "$backup" > "$log/drift.before-start"
check_stopped "$profile_candidate" "$log/fake.before-stop" "$log/drift.stopped"
start_controller "$profile_candidate"; health
observe "$log/fake.final"
for part in guards runs; do cmp "$log/fake.before-stop.$part" "$log/fake.final.$part"; done
event_checkpoint
# Inject unexpected incident history on the disposable case. The same stop
# decision must refuse restoration even though the migrated files are intact.
x sh -ec 'mkdir -p "$1/history"; printf "unexpected fixture incident\n" > "$1/history/unexpected.txt"' _ "$state"
expect_exit 40 activity-drift stop_for_reversal "$profile_candidate" "$log/fake.final" "$log/drift"
incident=$(printf 'unexpected fixture incident\n' | shasum -a 256 | awk 'NR==1{print $1}')
incident_line="$incident  city/.gc/runtime/cursor-guard/history/unexpected.txt"
grep -Fxq "$incident_line" "$log/drift.final.guards"
if grep -Fxq "$incident_line" "$log/fake.final.guards"; then
    fail 'baseline already contained the injected incident'
    exit 1
fi
for part in sessions beads runs roots home; do
    cmp "$log/fake.final.$part" "$log/drift.final.$part"
done
[[ -z $cid ]]; quiescent_volumes
pair "$profile_candidate" verify-migrated < "$backup" > "$log/drift.not-restored"
finish_fixture
phase=event-audit
# Require every observation in order, not just the rows still in the index.
audit_suspended_event_ranges "$out/event-gates.txt" \
    "running:$out/paused/base.events.jsonl" \
    "running:$out/paused/base.after-interval.final.events.jsonl" \
    "stopped:$out/paused/base.after-interval.stopped.events.jsonl" \
    "stopped:$out/paused/after-dispatch-refusals.events.jsonl" \
    "stopped:$out/paused/interrupted.before-recover.events.jsonl" \
    "stopped:$out/paused/before-install.events.jsonl" \
    "stopped:$out/paused/candidate.stopped.events.jsonl" \
    "running:$out/paused/candidate.first.events.jsonl" \
    "running:$out/paused/candidate.last.events.jsonl" \
    "running:$out/paused/bad-candidate.final.events.jsonl" \
    "stopped:$out/paused/bad-candidate.stopped.events.jsonl" \
    "stopped:$out/paused/before-rollback.events.jsonl" \
    "stopped:$out/paused/rollback.stopped.events.jsonl" \
    "running:$out/paused/rollback.first.events.jsonl" \
    "running:$out/paused/rollback.last.events.jsonl" \
    "running:$out/paused/rollback.final-check.final.events.jsonl" \
    "stopped:$out/paused/rollback.final-check.stopped.events.jsonl" \
    "stopped:$out/paused/rollback.after-stop.events.jsonl" \
    "running:$out/fake/drift.final.events.jsonl"
echo 'PASS: stopped-volume preflight; exact suspended upgrade, recovery and rollback; separate migrated fake workflow.' | tee "$out/result.txt"
