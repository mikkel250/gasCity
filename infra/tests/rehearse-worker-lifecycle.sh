#!/usr/bin/env bash
# No target parameter: only ever mutate the fresh container returned by docker run.
set -euo pipefail
case "${1:-lifecycle}" in lifecycle|settled|held-wake|rollback-only) mode=${1:-lifecycle} ;; *) exit 2 ;; esac
# GUARD_TEST_CLI selects the worker CLI under the guard: cursor (default) or claude.
cli=${GUARD_TEST_CLI:-cursor}; extra=()
case "$cli" in
    # The session key is the synthetic conversation ID the Cursor fixture reports.
    cursor) model=composer-2.5 session_id=b97ea24e-a430-4039-b1ed-a526eced971c first_use=/factory/pilot/.cursor/hooks.json ;;
    # Gas City generates the key and passes it as --session-id; read it from the first call.
    claude) model=claude-haiku-5-5 session_id='' first_use=/factory/city/.gc/settings.json ;;
    *) echo 'expected GUARD_TEST_CLI=cursor|claude' >&2; exit 2 ;;
esac
cd "$(dirname "$0")/../.."
d=$(mktemp -d "${TMPDIR:-/tmp}/gc-worker-lifecycle.XXXXXXXX"); cid=
printf 'Lifecycle evidence: %s\n' "$d"
cleanup() {
    rc=$?; trap - EXIT; set +e
    if [[ -n $cid ]]; then
        docker logs "$cid" > "$d/container.log" 2>&1
        docker exec -w /factory/city "$cid" timeout 10 gc session list --state all --json > "$d/final-sessions.json"
        docker cp "$cid:/factory/guard-lifecycle" "$d/probe" >/dev/null 2>&1
        docker cp "$cid:/factory/city/.gc/runtime/cursor-guard" "$d/guard" >/dev/null 2>&1
        if [[ $rc == 0 && $mode != rollback-only ]]; then
            jq -es --argjson expected "$expected" 'length == $expected' "$d/probe/calls.jsonl" > "$d/final-count-check.txt" || rc=1
        fi
        docker rm -f "$cid" >/dev/null
    fi
    printf 'Lifecycle exit %s: %s\n' "$rc" "$d"; exit "$rc"
}
trap cleanup EXIT; trap 'exit 130' INT; trap 'exit 143' TERM
image=$(bash infra/tests/cursor-guard/image); echo "$image" > "$d/image.txt"
if [[ $cli == claude ]]; then
    # The same fake under the name Gas City watches for. Marker values, not credentials.
    extra=(--mount "type=bind,source=$PWD/infra/tests/cursor-agent-lifecycle-fixture,target=/opt/claude/claude,readonly"
        -e ANTHROPIC_API_KEY=fixture-marker -e ANTHROPIC_AUTH_TOKEN=fixture-marker -e CLAUDE_CODE_OAUTH_TOKEN=fixture-marker)
fi
cid=$(docker create ${extra[@]+"${extra[@]}"} --pull never --init --network none --cap-drop ALL --security-opt no-new-privileges:true \
    --mount "type=bind,source=$PWD/infra/tests/cursor-guard/test_pane.py,target=/test-pane.py,readonly" \
    --mount "type=bind,source=$PWD/infra/tests/cursor-agent-lifecycle-fixture,target=/opt/cursor-agent/cursor-agent,readonly" \
    --mount "type=bind,source=$PWD/infra/experimental/cursor-guard,target=/opt/test-input/cursor-guard,readonly" "$image")
python3 -I infra/tests/cursor-guard/profile.py --cli "$cli" | docker cp - "$cid:/opt/factory/"
docker start "$cid" >/dev/null
x() { docker exec "$cid" "$@"; }
gc_test() { docker exec -w /factory/city "$cid" timeout -k 2 55 gc "$@"; }
x curl -fsS --retry 90 --retry-all-errors --retry-max-time 120 --retry-delay 1 --max-time 2 \
    http://127.0.0.1:8372/v0/city/first-factory/status -o /dev/null 2>/dev/null
city=/factory/city; p=/opt/factory/pilot-workflow; probe=/factory/guard-lifecycle
# What the guard requires of every launch. No value has a space: the container scripts split the joined list.
route_args=(-f --trust --model "$model")
[[ $cli != claude ]] || route_args=("--disallowedTools=Agent,Task,Workflow,Skill" --effort low --model "$model")
g=$p/$cli-guard; smoke=$city/agents/cursor-smoke/agent.toml
route() { gc_test config explain --provider "${1:-cursor}" --json | jq -ec '.resolved | {command,resume_flag,resume_style,process_names}'; }
identity_files() {
    x bash -euc 'sha256sum "$1" "$2"; stat -c "%u:%g %a %n" "$1" "$2"; readlink /usr/local/bin/cursor-agent; readlink /usr/local/bin/pilot-run' _ "$city/city.toml" "$p/pilot-run"
}
history_hashes() {
    x bash -euc 'if [[ -d $1/history ]]; then cd "$1" && find history -type f -print0 | sort -z | xargs -0 -r sha256sum; fi' _ "$city/.gc/runtime/cursor-guard"
}
# Check target state, suspend, back up installed bytes/metadata, then stage replacements.
gc_test session list --json | jq -e '.sessions | length == 0' >/dev/null
gc_test bd list --all --limit 0 --json | jq -e 'all(.[]; .status=="closed")' >/dev/null
gc_test suspend --json > "$d/pre-suspend.json"
identity_files > "$d/before-files.txt"; route > "$d/before-route.json"
jq -e '.command=="cursor-agent"' "$d/before-route.json" >/dev/null
x mkdir "$probe"; x cp -p "$city/city.toml" "$probe/before.toml"; x cp -p "$smoke" "$probe/before-agent.toml"
docker cp "$cid:$p/pilot-run" "$d/original" >/dev/null
cmp "$d/original" infra/pilot-workflow/pilot-run
cp "$d/original" "$d/candidate"; patch --batch "$d/candidate" < infra/experimental/pilot-run-native-cook.patch
bash -n "$d/candidate"; docker cp "$d/candidate" "$cid:/tmp/cook-candidate" >/dev/null
root() { docker exec -u 0 "$cid" "$@"; }
root bash -euc '
    cd "$1"; test ! -e cursor-guard; test ! -e pilot-run.pre-test
    test "$(readlink -f /usr/local/bin/pilot-run)" = "$1/pilot-run"
    cp -p pilot-run pilot-run.pre-test
    install -m 0755 /tmp/cook-candidate pilot-run.new
    install -m 0755 /opt/test-input/cursor-guard cursor-guard
    if [[ $2 != cursor ]]; then test ! -e "$2-guard"; install -m 0755 /opt/test-input/cursor-guard "$2-guard"; fi
    mv pilot-run.new pilot-run
' _ "$p" "$cli"
x bash -euc '
    cd /factory/city; test "$(grep -c '\''^base = "builtin:cursor"$'\'' city.toml)" = 1
    sed -i '\''/^base = "builtin:cursor"$/a command = "/opt/factory/pilot-workflow/cursor-guard"'\'' city.toml
    test "$(cursor-agent status)" = offline-account:status
' 
if [[ $cli == claude ]]; then
    # Only in this disposable city: a guarded Claude provider with the model and effort
    # pinned (the built-in default is effort = max), and the manual probe agent moved to it.
    x bash -euc '
        printf "\n[providers.claude]\nbase = \"builtin:claude\"\ncommand = \"%s\"\nargs = [\"--disallowedTools=Agent,Task,Workflow,Skill\"]\n[providers.claude.option_defaults]\nmodel = \"%s\"\neffort = \"low\"\n" \
            "$1" "$2" >> /factory/city/city.toml
        test "$(grep -c -e '\''^provider = "cursor"$'\'' -e '\''^model = "composer-2.5"$'\'' "$3")" = 2
        sed -i -e '\''s/^provider = "cursor"$/provider = "claude"/'\'' -e "s/^model = \"composer-2.5\"\$/model = \"$2\"/" "$3"
    ' _ "$g" "$model" "$smoke"
fi
gc_test reload --timeout 45s > "$d/reload.txt"
route "$cli" > "$d/guarded-route.json"; jq -e --arg cmd "$g" '.command==$cmd' "$d/guarded-route.json" >/dev/null

# Check PID + start ticks, not just PID or the tmux/session list. A zombie is not
# executing (record distinctly); a still-live descendant fails the stop test.
# Require a matching start record AND all four identities before signalling.
processes() {
    docker exec -i "$cid" python3 - "$1" "$2" <<'PY'
import json, sys
from pathlib import Path
p=Path('/factory/guard-lifecycle'); n=int(sys.argv[1]); action=sys.argv[2]
calls=[json.loads(l) for l in (p/'calls.jsonl').read_text().splitlines()]
assert len(calls)==n
c=calls[-1]; t=next(t for t in map(json.loads,(p/'tree.jsonl').read_text().splitlines()) if t['call']==c['call'])
assert c['guarded'] and c['tty']
live=[]; states={}
for name,obj in [('wrapper',c['wrapper']),('cli',c['cli']),('child',t['child']),('grandchild',t['grandchild'])]:
    try: fields=Path(f"/proc/{obj['pid']}/stat").read_text().rsplit(')',1)[1].split()
    except FileNotFoundError: fields=None
    states[name]=fields[0] if fields and fields[19]==obj['start'] else 'gone'
    if states[name] not in ('gone','Z','X'): live.append(name)
print(json.dumps(states))
if action=='alive':
    assert len(live)==4 and t['child']['sid']==t['grandchild']['sid']!=c['wrapper']['sid']
else: assert set(states.values())=={'gone'}, states
PY
}
wait_start() {
    local n=$1 until_time=$((SECONDS+130))
    while ! { x test -s "$probe/tree.jsonl" && x jq -es --argjson n "$n" 'length == $n' "$probe/tree.jsonl" >/dev/null &&
        gc_test session list --state all --json | jq -e --arg id "$id" 'any(.sessions[]; .id==$id and .state=="active")' >/dev/null; }; do
        (( SECONDS < until_time )) || { echo 'session did not start as expected' >&2; return 1; }; sleep 1
    done
    processes "$n" alive
    x python3 -I /test-pane.py "$id" "$cli"
}
check_stop() {
    local n=$1 started=$2
    until processes "$n" gone > "$d/stopped-$n.json" 2>/dev/null; do
        (( SECONDS-started < 60 )) || { echo "native stop exceeded 60s: $(<"$d/stopped-$n.json")" >&2; return 1; }; sleep 1
    done
    (( SECONDS-started <= 60 )) || return 1
    printf '%s: %ss\n' "$n" "$((SECONDS-started))" >> "$d/stop-times.txt"
    # A native pane stop is no longer an isolated CLI HUP.
    x test ! -e "$city/.gc/runtime/cursor-guard/inflight"
    x test ! -e "$city/.gc/runtime/cursor-guard/hold"
}
quiesce_session() {
    local number=$1 label=$2 start=$SECONDS
    gc_test suspend --json > "$d/$label-city-suspend.json"
    # City suspension inhibits new starts; it does NOT prove a running/pinned
    # CLI stopped. Request a stop of this exact session and verify its tree.
    if ! processes "$number" gone >/dev/null 2>&1; then
        gc_test session suspend "$id" --json > "$d/$label-session-suspend.json"
    fi
    check_stop "$number" "$start"
}
# A proxy that the worker starts is an ordinary descendant. Compare PID + start
# ticks: the supervisor may start another shared proxy once this one is gone.
worker_proxy_test() {
    x bash -euc '
        guard=$6 probe=$2 state=$3/.gc/runtime/cursor-guard name=$4 case=$5
        start() { awk "{print \$22}" "/proc/$1/stat" 2>/dev/null || true; }
        same() { test "$(start "$(jq -er ".$1.pid" "$probe/$case.json")")" = "$(jq -er ".$1.start" "$probe/$case.json")"; }
        gone() { if same "$1"; then echo "$name: $1 survived" >&2; exit 1; fi; }
        record() { jq -ce --arg case "$case" "select(.case == \$case)" "$probe/proxies.jsonl" > "$probe/$case.json" 2>/dev/null; }
        if [[ $case == exit-0 ]]; then
            rc=0; timeout --preserve-status 45 "$guard" $7 fixture-worker-proxy "$case" || rc=$?
            record; test "$rc" = 124; gone proxy; gone server
            "$guard" status | jq -e ".class == \"worker_wall_time_exceeded\" and .exit_code == 124 and
                .cli_exit_code == 0 and .reaped_all == true and .guard == \"hold\""
            test ! -e "$state/inflight"
        else
            "$guard" $7 fixture-worker-proxy "$case" & pid=$!
            until record; do
                kill -0 "$pid"; (( SECONDS < 40 )) || { kill "$pid"; exit 1; }; sleep .1
            done
            same proxy; test "$(jq -r .guard "$probe/$case.json")" = "$pid"
            test "$(ps -o ppid= -p "$(jq -r .proxy.pid "$probe/$case.json")" | tr -d " ")" = "$pid"
            rc=0; kill -TERM "$pid"; wait "$pid" || rc=$?
            test "$rc" = 143; gone proxy
            # Only the imitator belongs to the seat. The real proxy has the same arguments.
            if [[ $case == imitator ]]; then same shared; else gone server; fi
            test ! -e "$state/inflight"; test ! -e "$state/hold"
        fi
        echo "PASS $name"
    ' _ "$p" "$probe" "$city" "$1" "$2" "$g" "${route_args[*]}" | tee -a "$d/worker-proxy-tests.txt"
}
n=1; expected=2
if [[ $mode == settled ]]; then
    # Cold rig store in this newly created, suspended, network-none city only.
    x bash -euc '
        proxy="^/usr/local/bin/bd db-proxy-child --root /factory/pilot/\.beads/dolt "
        server="^/usr/local/bin/dolt sql-server --config /factory/pilot/\.beads/dolt/config.yaml$"
        pkill -KILL -f "$proxy"
        pkill -KILL -f "$server" || true
        ! pgrep -f "$proxy" || exit 1
        timeout 25 "$1" $4 fixture-cold-proxy
        test "$(pgrep -P 1 -f "$proxy")" = "$(cat "$2/warm-proxy")"
        test ! -e "$3/.gc/runtime/cursor-guard/hold"
        test ! -e "$3/.gc/runtime/cursor-guard/inflight"
    ' _ "$g" "$probe" "$city" "${route_args[*]}"
    worker_proxy_test replacement_proxy_killed_on_stop replacement
    worker_proxy_test detached_proxy_imitator_killed_on_stop imitator
    # Known residual, not desired behavior: a successful CLI still ends in a hold.
    python3 -I infra/tests/cursor-guard/profile.py --cli "$cli" --wall-time 10s | docker cp - "$cid:/opt/factory/"
    worker_proxy_test replacement_proxy_false_hold_after_exit_0 exit-0
    python3 -I infra/tests/cursor-guard/profile.py --cli "$cli" | docker cp - "$cid:/opt/factory/"
    x "$g" status > "$d/false-hold.json"
    x "$g" clear "$(jq -er .id "$d/false-hold.json")" --reason 'false-hold test complete; no work left' > "$d/false-hold-ack.txt"
    x bash -euc '
        rm "$2/warm-proxy"
        timeout 25 "$1" $4 fixture-cold-proxy
        test "$(pgrep -P 1 -f "^/usr/local/bin/bd db-proxy-child --root /factory/pilot/\.beads/dolt ")" = "$(cat "$2/warm-proxy")"
        test ! -e "$3/.gc/runtime/cursor-guard/hold"
        test ! -e "$3/.gc/runtime/cursor-guard/inflight"
        echo "PASS launch_after_clear_warms_shared_proxy"
    ' _ "$g" "$probe" "$city" "${route_args[*]}" | tee -a "$d/worker-proxy-tests.txt"
    # First-use comparison: let native GC materialize its own hook in the
    # scratch workdir. Never invent a hook or warm a real account this way.
    [[ $cli != cursor ]] || x test ! -e "$first_use"
    gc_test resume --json > "$d/calibration-resume.json"
    gc_test session new cursor-smoke --no-attach --alias cold-only --title 'Initialize offline hook' --json > "$d/calibration-new.json"
    id=$(jq -er '.session_id' "$d/calibration-new.json"); wait_start 1
    quiesce_session 1 calibration
    gc_test session close "$id" --json > "$d/calibration-close.json"
    x sha256sum "$first_use" > "$d/settled-hook-before.txt"
    if [[ $cli == cursor ]]; then
        docker cp "$cid:$first_use" "$d/generated-cursor-hooks.json"
        cmp infra/pilot-profile/v2/gc-cursor-hooks.json "$d/generated-cursor-hooks.json"
    fi
    gc_test reload --timeout 45s >> "$d/reload.txt"
    n=2; expected=3
fi
if [[ $mode != rollback-only ]]; then
    gc_test resume --json > "$d/start-resume.json"
    gc_test session new cursor-smoke --no-attach --alias lifecycle-only --title 'Offline stop test' --json > "$d/new.json"
    id=$(jq -er '.session_id' "$d/new.json")
    wait_start "$n"; gc_test session pin "$id" --json > "$d/pin.json"
    if [[ $cli == claude ]]; then
        session_id=$(x jq -ers --arg id "$id" '[.[] | select(.session==$id)][0].argv as $a | $a[($a | index("--session-id")) + 1]' "$probe/calls.jsonl")
    fi
    # Do not signal the guard first: this measures native session stop itself.
    started=$SECONDS; gc_test session suspend "$id" --json > "$d/session-suspend.json"; check_stop "$n" "$started"
    # Runtime death precedes the reconciler's terminal sleep observation.
    deadline=$((SECONDS+65))
    until gc_test session list --state all --json > "$d/asleep.json" &&
        jq -e --arg id "$id" --arg key "$session_id" 'any(.sessions[]; .id==$id and (.state=="asleep" or .state=="suspended") and .session_key==$key)' "$d/asleep.json" >/dev/null; do
        (( SECONDS < deadline )) || { echo 'stopped session never settled to asleep with its key' >&2; exit 1; }; sleep 1
    done
fi
if [[ $mode == held-wake ]]; then
    expected=1
    # Fault injection only in this no-network fixture. A native wake must not
    # bypass the latch even if the operator resumes GC before acknowledging it.
    rc=0; x "$g" "${route_args[@]}" fixture-inject-quota || rc=$?
    test "$rc" = 1; x jq -es 'length == 1' "$probe/injected.jsonl" >/dev/null
    x "$g" status > "$d/injected-incident.json"
    token=$(jq -er --arg cli "$cli" 'select(.exit_code == 1 and .provider == $cli) | .id' "$d/injected-incident.json")
    log="$city/.gc/runtime/cursor-guard/hold/native-suspend.log"; initial=$(x stat -c %s "$log")
    x jq -e '.city.suspended == true' "$city/.gc/runtime/suspension-state.json" >/dev/null
    gc_test session wake "$id" --json > "$d/wake-held.json"
    gc_test resume --json > "$d/premature-resume.json"
    deadline=$((SECONDS+100))
    until [[ $(x stat -c %s "$log") -gt $initial ]] && x jq -e '.city.suspended == true' "$city/.gc/runtime/suspension-state.json" >/dev/null; do
        (( SECONDS < deadline )) || { echo 'no new held-worker denial/native suspension observed' >&2; exit 1; }; sleep 1
    done
    # Require the same incident, a fresh successful native suspend record,
    # exactly one actual managed CLI entry total, and no raw fallback entry.
    x jq -es 'length >= 2 and all(.[]; .ok and .action == "suspend")' "$log" > "$d/held-wake-check.txt"
    x jq -e --arg id "$token" '.id==$id' "$city/.gc/runtime/cursor-guard/hold/incident.json" >/dev/null
    processes 1 gone > "$d/held-wake-processes.json"
    gc_test session close "$id" --json > "$d/session-close.json"
    x "$g" clear "$token" --reason 'held-wake test complete; no work left' > "$d/held-ack.txt"
    x jq -e '.city.suspended == true' "$city/.gc/runtime/suspension-state.json" >/dev/null
elif [[ $mode != rollback-only ]]; then
    gc_test resume --json > "$d/explicit-city-resume.json"
    gc_test session wake "$id" --json > "$d/wake.json"; wait_start "$expected"
    x jq -es --argjson total "$expected" --arg id "$id" --arg model "$model" --arg key "$session_id" 'select(length==$total) | map(select(.session==$id)) | length==2 and all(.[]; .session==$id and .guarded and .tty and
        (.argv | index("--model") as $i | $i!=null and .[$i+1]==$model)) and
        (.[0].argv | index("--resume")==null) and
        (.[1].argv | index("--resume") as $i | $i!=null and .[$i+1]==$key)' "$probe/calls.jsonl" > "$d/resume-argv-check.txt"
    if [[ $cli == claude ]]; then
        # Every start ran under the name Gas City watches for, at the pinned effort, with
        # the API credentials removed and the subscription token kept.
        x jq -es 'all(.[]; .comm == "claude" and .credentials == ["CLAUDE_CODE_OAUTH_TOKEN"] and
            (.argv | index("--effort") as $i | $i!=null and .[$i+1]=="low"))' "$probe/calls.jsonl" > "$d/claude-call-check.txt"
    fi
    # Disable starts before touching the resumed session or reverting its route.
    # Closing an active, pinned session alone raced with another controller start.
    quiesce_session "$expected" final
    gc_test session close "$id" --json > "$d/session-close.json"
fi
# Restore only in this disposable layer, with no open work or active sessions;
# native suspension remains in effect. Never remove incident/history state.
gc_test suspend --json > "$d/rollback-suspend.json"
gc_test session list --json | jq -e '[.sessions[]|select(.closed!=true)]|length==0' >/dev/null
gc_test bd list --all --limit 0 --json | jq -e 'all(.[]; .status=="closed")' >/dev/null
x bash -euc 'test ! -e "$1/hold"; test ! -e "$1/inflight"; test "$(cursor-agent status)" = offline-account:status' _ "$city/.gc/runtime/cursor-guard"
history_hashes > "$d/before-rollback-history.txt"
x cp -p "$probe/before.toml" "$city/city.toml.restore"; x mv "$city/city.toml.restore" "$city/city.toml"
x cp -p "$probe/before-agent.toml" "$smoke.restore"; x mv "$smoke.restore" "$smoke"
gc_test reload --timeout 45s >> "$d/reload.txt"
root bash -euc 'cd "$1"; cp -p pilot-run.pre-test pilot-run.restore; mv pilot-run.restore pilot-run; cmp pilot-run pilot-run.pre-test; cmp cursor-guard /opt/test-input/cursor-guard; rm cursor-guard; stat -c "%u:%g %a %n" pilot-run pilot-run.pre-test' _ "$p" > "$d/restored-stat.txt"
if [[ $cli != cursor ]]; then root bash -euc 'cmp "$1" /opt/test-input/cursor-guard; rm "$1"' _ "$g"; fi
x cmp "$probe/before.toml" "$city/city.toml"; x cmp "$probe/before-agent.toml" "$smoke"; x sha256sum "$p/pilot-run" "$p/pilot-run.pre-test" > "$d/restored-sha256.txt"
identity_files > "$d/after-files.txt"; cmp "$d/before-files.txt" "$d/after-files.txt"
route > "$d/restored-route.json"; cmp "$d/before-route.json" "$d/restored-route.json"
history_hashes > "$d/after-rollback-history.txt"; cmp "$d/before-rollback-history.txt" "$d/after-rollback-history.txt"
x test "$(x readlink -f /usr/local/bin/pilot-run)" = "$p/pilot-run"
x jq -e '.city.suspended == true' "$city/.gc/runtime/suspension-state.json" >/dev/null
gc_test doctor --check config-valid,config-refs,config-semantics,controller > "$d/rollback-doctor.txt"
x bash -ec 'test "$(cursor-agent status)" = offline-account:status; test "$(readlink -f "$(command -v cursor-agent)")" = /opt/cursor-agent/cursor-agent'
if [[ $mode != rollback-only ]]; then
    # Include at least one normal 30s reconciliation interval after rollback.
    sleep 35
    processes "$expected" gone > "$d/after-rollback.json"
    x jq -es --argjson expected "$expected" 'length==$expected' "$probe/calls.jsonl" > "$d/after-rollback-count.txt"
fi
if [[ $mode == settled ]]; then
    x sha256sum "$first_use" > "$d/settled-hook-after.txt"
    cmp "$d/settled-hook-before.txt" "$d/settled-hook-after.txt"
    docker logs "$cid" > "$d/drift-observation.log" 2>&1
    runtime=$(jq -er .session_name "$d/new.json")
    if grep -F "config-drift $runtime:" "$d/drift-observation.log"; then
        echo 'settled session still drifted; stop attribution inconclusive' >&2; exit 1
    fi
fi
printf 'Completed: %s, installed preimage restored, city left suspended.\n' "$mode"
