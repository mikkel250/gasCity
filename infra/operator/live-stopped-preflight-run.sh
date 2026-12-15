#!/usr/bin/env bash
# Stopped live preflight. Copy this script and params.json into a fresh operator evidence directory.
# The store probe may open beads lock files; it does not start the controller.
set -euo pipefail
umask 077
root=$(cd "$(dirname "$0")" && pwd -P)
params=$root/params.json
[[ -f $params ]] || { printf 'missing %s (see infra/operator/params.example.json)\n' "$params" >&2; exit 1; }

read_params() {
    jq -er --arg k "$1" '.[$k]' "$params"
}

repo=$(read_params repo)
cd "$repo"
probe_src=$repo/infra/operator/live-stopped-preflight-probe.py
docker_context=$(read_params docker_context)
cid=$(read_params cid)
guarded=$(read_params guarded_image)
candidate=$(read_params candidate_image)
data=$(read_params data_volume)
home=$(read_params home_volume)
old=$(read_params baseline_evidence)
last=$(read_params last_live_preflight)
install=$(read_params install_evidence)
expected_stopped_state=$(read_params controller_stopped_state)
config_sha=$(read_params installation_config_sha256)

D=(docker --context "$docker_context")
nonce=${root##*/}
label=io.gascity.stopped-preflight
job=
post=
phase=prechecks
store_probe_started=0
event_audit=$repo/infra/option-c/suspended-event-audit.sh

validate_protected_image_drift() {
    jq -e '
        if length == 0 then true
        elif length == 3 then sort_by(.Path) == [
            {Kind: 0, Path: "/usr"},
            {Kind: 0, Path: "/usr/sbin"},
            {Kind: 1, Path: "/usr/sbin/docker-init"}
        ]
        else false
        end' "$1" >/dev/null
}

record_protected_image_drift() {
    local host response evidence=$root/protected-image-drift.json
    [[ $cid =~ ^[0-9a-f]{64}$ ]] || return 1
    host=$("${D[@]}" context inspect "$docker_context" --format '{{.Endpoints.docker.Host}}') || return $?
    [[ $host == unix:///* && -S "${host#unix://}" ]] || {
        printf '%s\n' 'Stopped preflight: a local Docker context socket is required for the layer check' >&2
        return 1
    }
    # The Engine JSON keeps embedded whitespace inside Path; docker diff text does not.
    response=$(curl --disable --silent --show-error --fail --max-time 10 --max-filesize 8388608 \
        --noproxy '*' --proto '=http' --write-out '\n%{http_code}' --unix-socket "${host#unix://}" \
        -- "http://localhost/containers/$cid/changes") || return $?
    [[ ${response##*$'\n'} == 200 ]] || return 1

    # A nil Go slice is encoded as null when the Engine has no changes.
    printf '%s' "${response%$'\n'*}" | jq -ces '
        def valid:
            type == "object" and (.Kind == 0 or .Kind == 1 or .Kind == 2) and
            (.Path | type == "string" and startswith("/") and index("\u0000") == null);
        def protected:
            .Path | . == "/usr" or startswith("/usr/") or . == "/opt" or
            . == "/opt/factory" or startswith("/opt/factory/") or
            . == "/opt/cursor-agent" or startswith("/opt/cursor-agent/");
        if length == 1 and .[0] == null then []
        elif length == 1 and (.[0] | type == "array" and all(.[]; valid)) then
            .[0] | map(select(protected) | {Kind, Path})
        else error("invalid Docker Engine changes response")
        end' > "$evidence" || return $?
    validate_protected_image_drift "$evidence"
}

no_live_users() {
    local state vol users
    state=$("${D[@]}" inspect -f '{{.State.Status}} {{.State.StartedAt}} {{.State.FinishedAt}}' "$cid") || return $?
    [[ $state == "$expected_stopped_state" ]] || return 1
    for vol in "$data" "$home"; do
        users=$("${D[@]}" ps -q --filter "volume=$vol") || return $?
        [[ -z $users ]] || return 1
    done
}

inspect_created_job() {
    local id=$1 evidence=$2 label_value=$3 mount_rw=$4
    "${D[@]}" inspect "$id" > "$evidence" || return $?
    jq -e --arg g "$guarded" --arg d "$data" --arg l "$label" --arg n "$label_value" --argjson mrw "$mount_rw" '
        length==1 and (.[0]|.State.Status=="created" and .Image==$g and .Config.User=="factory" and
        .Config.Labels[$l]==$n and .Config.Entrypoint==["/usr/bin/timeout"] and
        .HostConfig.NetworkMode=="none" and .HostConfig.ReadonlyRootfs==true and .HostConfig.Privileged==false and
        .HostConfig.CapDrop==["ALL"] and .HostConfig.SecurityOpt==["no-new-privileges:true"] and
        .HostConfig.LogConfig.Type=="none" and (.HostConfig.PortBindings // {})=={} and
        .HostConfig.Tmpfs=={"/tmp":"rw,nosuid,nodev,mode=1777,size=64m"} and
        ([.Mounts[]|select(.Type!="tmpfs")|[.Type,.Name,.Destination,.RW]]==[["volume",$d,"/factory",$mrw]]))' \
        "$evidence" >/dev/null
}

pause_for_supervised_start() {
    local name=$1 id=$2 evidence=$3
    if [[ ${GC_STOPPED_PREFLIGHT_AUTO_START:-} != 1 ]]; then
        if [[ ! -t 0 ]]; then
            printf 'Stopped preflight: need a TTY or GC_STOPPED_PREFLIGHT_AUTO_START=1 to start %s\n' "$name" >&2
            return 1
        fi
        printf 'Inspect %s job %s in %s, then press Enter to start...\n' "$name" "$id" "$evidence" >&2
        read -r _ </dev/tty || {
            printf 'Stopped preflight: need a TTY or GC_STOPPED_PREFLIGHT_AUTO_START=1 to start %s\n' "$name" >&2
            return 1
        }
    fi
    no_live_users
}

ensure_owned_store_probe_stopped() {
    local wait_seconds=${GC_STOPPED_PREFLIGHT_STORE_QUIESCE_SECONDS:-120} status
    local deadline=$((SECONDS + wait_seconds))
    [[ -n $job && $job =~ ^[a-f0-9]{64}$ ]] || return 0
    while ((SECONDS < deadline)); do
        status=$("${D[@]}" inspect -f '{{.State.Status}}' "$job" 2>/dev/null) || return 1
        [[ $status == exited || $status == created ]] && return 0
        sleep 1
    done
    printf 'Stopped preflight: writable store probe still running; forcing removal before postcheck\n' >&2
    "${D[@]}" rm -f "$job" >/dev/null || return 1
    job=
    sleep 1
    no_live_users
}

write_result() {
    local rc=$1 probe_sha
    if ((rc == 0)); then
        probe_sha=$(shasum -a 256 "$probe_src" | awk '{print $1}') || return $?
        jq -n --arg sha "$probe_sha" --slurpfile obs "$root/observations.jsonl" '
          {
            status: "passed",
            checks: ($obs | map(.check)),
            controller_started: false,
            live_data_readonly: false,
            data_mount_writable_for_store_locks: true,
            postcheck_readonly: true,
            home_volume_mounted: false,
            probe_removed: true,
            probe_source: "infra/operator/live-stopped-preflight-probe.py",
            probe_sha256: $sha
          }'
    else
        jq -n --arg phase "$phase" --argjson rc "$rc" '
          {status: "failed", phase: $phase, exit_code: $rc,
           stop_reason: "\($phase) failed (exit \($rc)); see retained evidence"}'
    fi
}

remove_probe() {
    local id=$1 expected_label=$2 observed_label
    [[ -n $id ]] || return 0
    [[ $id =~ ^[0-9a-f]{64}$ && $id != "$cid" ]] || return 1
    observed_label=$("${D[@]}" inspect -f '{{index .Config.Labels "io.gascity.stopped-preflight"}}' "$id") || return $?
    [[ $observed_label == "$expected_label" ]] || return 1
    "${D[@]}" rm -f "$id" >/dev/null
}

record_probe_exit() {
    printf '%s\n' "$1" > "$root/job.status" || return $?
    "${D[@]}" inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$job" > "$root/job.state"
}

run_readonly_postcheck() {
    local post_rc=0
    phase=postcheck
    rm -f "$root/postcheck.skipped"
    ensure_owned_store_probe_stopped || {
        printf 'writable store probe not quiescent; postcheck not attempted\n' > "$root/postcheck.skipped"
        return 1
    }
    post=$("${D[@]}" create -i --pull never --network none --read-only --cap-drop ALL \
        --security-opt no-new-privileges:true --log-driver none --label "$label=post-$nonce" \
        --tmpfs /tmp:rw,nosuid,nodev,mode=1777,size=64m --env HOME=/tmp/gc-home --user factory \
        --mount "type=volume,source=$data,target=/factory,volume-nocopy,readonly" \
        --entrypoint /usr/bin/timeout "$guarded" -k 2 40 bash -euc \
        'exec python3 -I -c "$1" "$2"' _ \
        "$(<"$repo/infra/operator/live-stopped-preflight-postcheck.py")" \
        "$(<"$repo/infra/option-c/suspended-event-project.py")") || return $?
    [[ $post =~ ^[0-9a-f]{64}$ && $post != "$cid" && $post != "$job" ]] || return 1
    inspect_created_job "$post" "$root/postcheck-inspected.json" "post-$nonce" false || return $?
    jq -e --arg g "$guarded" '
        .[0].State.Status=="created" and .[0].Image==$g and .[0].Config.Cmd[:5]==["-k","2","40","bash","-euc"]' \
        "$root/postcheck-inspected.json" >/dev/null || return $?
    pause_for_supervised_start postcheck "$post" "$root/postcheck-inspected.json" || return $?
    "${D[@]}" start -ai "$post" < "$root/expected.json" > "$root/postcheck.json" 2> "$root/postcheck.stderr" || post_rc=$?
    printf '%s\n' "$post_rc" > "$root/postcheck.status"
    return "$post_rc"
}

writable_postcheck_recovery() {
    local rc=$1
    if ((store_probe_started)); then
        ensure_owned_store_probe_stopped || true
        phase=postcheck-recovery
        run_readonly_postcheck || printf 'postcheck recovery failed after signal\n' > "$root/postcheck.skipped"
    fi
    exit "$rc"
}

finalize_stopped_preflight() {
    local primary_rc=$1 fail_phase=$phase post_rc=0 post_ok_rc=0
    run_readonly_postcheck || post_rc=$?
    if ((primary_rc != 0)); then
        phase=$fail_phase
        exit "$primary_rc"
    fi
    ((post_rc == 0)) || exit "$post_rc"
    post_ok_rc=0
    jq -e '.ok==true' "$root/postcheck.json" >/dev/null || post_ok_rc=$?
    exit "$post_ok_rc"
}

cleanup() {
    local rc=$? post_cleanup_rc=0 job_cleanup_rc=0 quiescence_rc=0 result_rc=0
    trap - EXIT
    remove_probe "$post" "post-$nonce" || post_cleanup_rc=$?
    remove_probe "$job" "$nonce" || job_cleanup_rc=$?
    if ((post_cleanup_rc || job_cleanup_rc)); then
        printf 'Stopped preflight: probe removal not verified (post=%s, store=%s)\n' "$post_cleanup_rc" "$job_cleanup_rc" >&2
        if ((rc == 0)); then
            phase=probe-cleanup
            rc=$post_cleanup_rc
            ((rc != 0)) || rc=$job_cleanup_rc
        fi
    fi
    no_live_users || quiescence_rc=$?
    if ((quiescence_rc)); then
        printf 'Stopped preflight: final controller state or volume exclusivity not established (exit %s)\n' "$quiescence_rc" >&2
        if ((rc == 0)); then phase=final-quiescence; rc=$quiescence_rc; fi
    fi
    { write_result "$rc" > "$root/result.json.tmp" && mv "$root/result.json.tmp" "$root/result.json"; } || result_rc=$?
    if ((result_rc)); then
        printf 'Stopped preflight: could not publish result.json (exit %s)\n' "$result_rc" >&2
        if ((rc == 0)); then rc=$result_rc; fi
    fi
    exit "$rc"
}
trap cleanup EXIT
trap 'writable_postcheck_recovery 130' INT
trap 'writable_postcheck_recovery 143' TERM

inspect_stopped_controller() {
    # candidate.compose.json is the render from the original guarded installation.
    "${D[@]}" inspect "$cid" | jq -e --arg c "$cid" --arg g "$guarded" --arg d "$data" --arg h "$home" \
    --slurpfile install "$install/candidate.compose.json" '
    # Compose renders short durations as strings; Docker inspect reports integer ns.
    # Accept single-unit renders exactly representable in ns. Fail closed on other formats.
    def ns:
        if type != "string" then error("expected Compose duration string") else
            capture("\\A(?<whole>[0-9]+)(?:[.](?<fraction>[0-9]+))?(?<unit>ns|µs|ms|s)\\z") // error("unsupported Compose duration")
        end |
        (.unit | {"ns":0,"µs":3,"ms":6,"s":9}[.]) as $scale |
        (.fraction // "") as $fraction |
        if ($fraction | length) > $scale then error("sub-nanosecond Compose duration") else
            (.whole + (($fraction + "000000000")[:$scale]) | tonumber) |
            if . <= 9007199254740991 then . else error("Compose duration exceeds exact jq integer range") end
        end;
    def matches_healthcheck($render):
        (if has("StartInterval") then . else . + {StartInterval:0} end) as $actual |
        $render | type=="object" and
        (keys - ["disable","interval","retries","start_interval","start_period","test","timeout"] == []) and
        (if has("disable") then .disable==false else true end) and
        (.test | type=="array" and length>1 and .[0]=="CMD" and all(.[]; type=="string")) and
        (.retries | type=="number" and .>0 and .<=2147483647 and .==floor) and
        ({Test:.test, Interval:(.interval | ns), Timeout:(.timeout | ns), Retries:.retries,
          StartPeriod:(.start_period | ns), StartInterval:(if has("start_interval") then .start_interval | ns else 0 end)} as $expected |
         $expected.Interval>0 and $expected.Timeout>0 and $actual==$expected);
    .[0] as $x | length==1 and $x.Id==$c and $x.Name=="/gascity-factory-city-1" and
    $x.Image==$g and $x.State.Status=="exited" and
    $x.Config.Labels["com.docker.compose.project"]=="gascity-factory" and
    $x.Config.Labels["com.docker.compose.service"]=="city" and
    $x.Config.Labels["com.docker.compose.oneoff"]=="False" and
    $x.Config.User=="factory" and $x.Config.Entrypoint==null and
    $x.Config.Cmd==["sh","/opt/factory/start-city.sh"] and
    $x.HostConfig.NetworkMode=="gascity-factory_default" and
    ($x.HostConfig.PortBindings // {})=={} and $x.HostConfig.Init==true and
    $x.HostConfig.Privileged==false and $x.HostConfig.CapDrop==["ALL"] and
    $x.HostConfig.SecurityOpt==["no-new-privileges:true"] and $x.HostConfig.RestartPolicy.Name=="no" and
    ($install | length==1) and
    ($x.Config.Healthcheck | type=="object" and matches_healthcheck($install[0].services.city.healthcheck)) and
    ([$x.Mounts[]|[.Type,.Name,.Destination,.RW]]|sort)==
       ([["volume",$d,"/factory",true],["volume",$h,"/home/factory",true]]|sort)' >/dev/null
}

[[ -r $probe_src ]] || exit 1
[[ -r $event_audit ]] || exit 1
# shellcheck source=infra/option-c/suspended-event-audit.sh
source "$event_audit"
[[ $(docker context show) == "$docker_context" ]] || exit 1
no_live_users
inspect_stopped_controller || { printf '%s\n' 'Stopped preflight: guarded controller does not match installation evidence' >&2; exit 1; }
record_protected_image_drift || exit $?
"${D[@]}" volume inspect "$data" "$home" | jq -eS 'map(del(.Status))|sort_by(.Name)' > "$root/volumes.observed.json"
jq -eS 'map(del(.Status))|sort_by(.Name)' "$old/volumes.expected.json" > "$root/volumes.expected.json"
cmp -s "$root/volumes.expected.json" "$root/volumes.observed.json"
"${D[@]}" image inspect "$guarded" "$candidate" | jq -e --arg g "$guarded" --arg c "$candidate" '
    map({id:.Id,os:.Os,arch:.Architecture}) as $got |
    select($got==[{id:$g,os:"linux",arch:"arm64"},{id:$c,os:"linux",arch:"arm64"}])|$got' > "$root/images.json"

anchor=$(jq -er '.unchanged_journal_through' "$last/stopped-event-recheck.json")
head=$(<"$last/startup.event-head")
[[ $anchor =~ ^[0-9]+$ && $head =~ ^[0-9]+$ ]] || exit 1
jq -e --argjson a "$anchor" --argjson h "$head" '.suspended==true and .journal_head==$h and .unchanged_journal_through==$a' \
    "$last/stopped-event-recheck.json" >/dev/null
jq -e --argjson a "$anchor" --argjson h "$head" \
    --slurpfile install_cfg "$old/config.expected.json" --slurpfile event "$last/stopped-event-recheck.json" \
    '. + {installation_config:$install_cfg[0],expected_events:$event[0].events,journal_anchor:$a,journal_observed_head:$h}' \
    "$old/snapshot.json" > "$root/expected.json"
[[ $(jq -er '.installation_config.sha256' "$root/expected.json") == "$config_sha" ]] || exit 1
no_live_users
phase=store-probe
job=$("${D[@]}" create -i --name "gascity-stopped-preflight-$nonce" --pull never --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges:true --log-driver none --label "$label=$nonce" \
    --tmpfs /tmp:rw,nosuid,nodev,mode=1777,size=64m --env HOME=/tmp/gc-home --env GIT_OPTIONAL_LOCKS=0 --user factory \
    --mount "type=volume,source=$data,target=/factory,volume-nocopy" \
    --entrypoint /usr/bin/timeout "$guarded" -k 2 100 bash -euc \
    'mkdir -m 700 "$HOME"; exec python3 -I -c "$1" "$2" "$3" "$4"' _ \
    "$(<"$probe_src")" "$(<infra/option-c/suspended-event-project.py)" "$anchor" "$head")
[[ $job =~ ^[a-f0-9]{64}$ && $job != "$cid" ]] || exit 1
inspect_created_job "$job" "$root/job-inspected.json" "$nonce" true || exit 1
jq -e --arg g "$guarded" '
    .[0].State.Status=="created" and .[0].Image==$g and .[0].Config.Cmd[:5]==["-k","2","100","bash","-euc"]' \
    "$root/job-inspected.json" >/dev/null
pause_for_supervised_start store-probe "$job" "$root/job-inspected.json" || exit 1
probe_rc=0
store_probe_started=1
"${D[@]}" start -ai "$job" < "$root/expected.json" > "$root/observations.jsonl" 2> "$root/job.stderr" || probe_rc=$?
ensure_owned_store_probe_stopped || { ((probe_rc == 0)) && probe_rc=1; }
verify_rc=0
record_probe_exit "$probe_rc" || verify_rc=$?
primary_rc=$probe_rc
if ((primary_rc == 0 && verify_rc != 0)); then primary_rc=$verify_rc; fi
if ((primary_rc == 0)); then
    [[ $(<"$root/job.state") == 'exited 0' ]] || primary_rc=1
fi
if ((primary_rc == 0)); then
    no_live_users || primary_rc=$?
fi
if ((primary_rc == 0)); then
    phase=journal
    journal_rc=0
    jq -es '[.[] | select(.check=="journal")] | length==1' "$root/observations.jsonl" >/dev/null || journal_rc=1
    if ((journal_rc == 0)); then
        jq -c 'select(.check=="journal")|.events[]' "$root/observations.jsonl" > "$root/events.jsonl" || journal_rc=1
    fi
    if ((journal_rc == 0)); then
        suspended_event_range stopped "$anchor" "$head" "$root/events.jsonl" > "$root/verified-event-head" || journal_rc=1
    fi
    if ((journal_rc == 0)); then
        [[ -s $root/verified-event-head ]] || journal_rc=1
    fi
    if ((journal_rc == 0)); then
        no_live_users || journal_rc=$?
    fi
    ((journal_rc == 0)) || primary_rc=$journal_rc
fi
finalize_stopped_preflight "$primary_rc"