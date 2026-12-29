#!/usr/bin/env bash
# Isolated model-free controls. Default sling reproduces the recovery defect.
# See docs/evidence/2026-12-07-guard-diagnosis for the native cook comparison.
set -euo pipefail
case "${1:-quota}" in
    fresh|quota|rate-limit|model-unavailable) mode=${1:-quota} ;;
    *) echo 'expected fresh|quota|rate-limit|model-unavailable' >&2; exit 2 ;;
esac
layout=${2:-command}
cycle=${3:-restart}
construction=${4:-sling}
task=${5:-whitespace}
[[ $# -le 5 && ( $construction == sling || $construction == cook ) ]] || exit 2
case "$task" in whitespace|help|quiet) ;; *) echo 'expected whitespace|help|quiet' >&2; exit 2 ;; esac
case "$cycle:$mode" in restart:*|pause-only:quota|inspect-restart:quota) ;; *) echo 'unexpected cycle/mode' >&2; exit 2 ;; esac
case "$layout:$mode" in
    builtin:fresh|command:*|entrypoint:*) ;;
    *) echo 'expected command|entrypoint, or builtin with fresh' >&2; exit 2 ;;
esac
# GUARD_TEST_CLI selects the worker CLI under the guard: cursor (default) or claude.
cli=${GUARD_TEST_CLI:-cursor}
wf=/opt/factory/pilot-workflow
case "$cli" in
    cursor) model=composer-2.5 wall_time=3m settle=180
        route="-f --trust --model $model" ;;
    # A drained Claude worker can stay up about two minutes and keeps the one seat; leave room for it.
    claude) model=claude-haiku-5-5 wall_time=10m settle=420
        route="--disallowedTools=Agent,Task,Workflow,Skill --effort low --model $model"
        [[ $layout == command ]] || { echo 'claude supports the command layout only' >&2; exit 2; } ;;
    *) echo 'expected GUARD_TEST_CLI=cursor|claude' >&2; exit 2 ;;
esac
entry=$wf/$cli-guard
# denied MESSAGE COMMAND...: refused for exactly this reason. For the container scripts below, which split $route.
denied='denied() {
    local message=$1 rc=0
    shift
    "$@" >/tmp/denied.out 2>&1 || rc=$?
    test "$rc" = 75 || { cat /tmp/denied.out >&2; return 1; }
    grep -Fxq "cursor-guard: $message" /tmp/denied.out || { cat /tmp/denied.out >&2; return 1; }
}
held="route held; inspect cursor-guard status"
'
# The profile names the path Gas City launches the guard through; the guard refuses any other.
launched=$entry; [[ $layout != entrypoint ]] || launched=/usr/local/sbin/cursor-agent
cd "$(dirname "$0")/../.."
container="gascity-$cli-guard-rehearsal-$$"
evidence=$(mktemp -d "${TMPDIR:-/tmp}/gascity-cursor-guard.XXXXXXXX")
printf 'Guard rehearsal evidence: %s\n' "$evidence"
created=false
run=
cleanup() {
    local rc=$?
    trap - EXIT
    if [[ $created == true ]]; then
        docker logs "$container" > "$evidence/container.log" 2>&1 || true
        docker cp "$container:/factory/provider-error-probe" "$evidence/probe" >/dev/null 2>&1 || true
        docker cp "$container:/factory/city/.gc/runtime/cursor-guard" "$evidence/guard" >/dev/null 2>&1 || true
        docker cp "$container:/factory/city/.gc/runtime/suspension-state.json" "$evidence/suspension-state.json" >/dev/null 2>&1 || true
        if [[ -n $run ]]; then
            snapshot final || true
            if [[ -n ${root:-} ]]; then
                docker exec -w /factory/city "$container" gc bd history "$root" --events --json > "$evidence/root-history.json" || true
            fi
            docker exec "$container" pilot-run status "$run" > "$evidence/status.txt" 2>&1 || true
            docker cp "$container:/factory/pilot-runs/$run/artifacts" "$evidence/artifacts" >/dev/null 2>&1 || true
            docker cp "$container:/factory/pilot-runs/$run/manifest.json" "$evidence/manifest.json" >/dev/null 2>&1 || true
            docker cp "$container:/factory/pilot-runs/$run/dispatch.json" "$evidence/dispatch.json" >/dev/null 2>&1 || true
        fi
        docker rm --force "$container" >/dev/null
    fi
    printf 'Guard rehearsal exit: %s; evidence: %s\n' "$rc" "$evidence"
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
image=$(bash infra/tests/cursor-guard/image)
printf '%s %s %s %s %s %s\n' "$image" "$layout" "$mode" "$cycle" "$construction" "$task" > "$evidence/control.txt"
# Shadow the builtin executable name without replacing the fake underlying CLI.
mounts=()
if [[ $construction == cook ]]; then
    # Apply only to a private copy of the installed helper's verified source.
    cp -p infra/pilot-workflow/pilot-run "$evidence/pilot-run"
    patch --batch "$evidence/pilot-run" < infra/experimental/pilot-run-native-cook.patch
    bash -n "$evidence/pilot-run"
    chmod 0755 "$evidence/pilot-run"  # match Dockerfile COPY --chmod
    mounts+=(--mount "type=bind,source=$evidence/pilot-run,target=/opt/factory/pilot-workflow/pilot-run,readonly")
fi
if [[ $layout == entrypoint ]]; then
    mounts+=(--mount "type=bind,source=$PWD/infra/experimental/cursor-guard,target=/usr/local/sbin/cursor-agent,readonly")
fi
if [[ $cli == claude ]]; then
    # The Cursor fixture stays installed: a call that reached it would show in calls.jsonl.
    # Marker values, not credentials: they show which names reach the worker.
    mounts+=(--mount "type=bind,source=$PWD/infra/tests/claude-error-fixture,target=/opt/claude/claude,readonly"
        --mount "type=bind,source=$PWD/infra/experimental/cursor-guard,target=$entry,readonly"
        -e ANTHROPIC_API_KEY=fixture-marker -e ANTHROPIC_AUTH_TOKEN=fixture-marker -e CLAUDE_CODE_OAUTH_TOKEN=fixture-marker)
fi
docker create ${mounts[@]+"${mounts[@]}"} --pull never --init --name "$container" --network none \
    --security-opt no-new-privileges:true --cap-drop ALL \
    --mount "type=bind,source=$PWD/infra/tests/cursor-guard/batch-stage,target=/opt/factory/pilot-workflow/batch-stage,readonly" \
    --mount "type=bind,source=$PWD/infra/tests/cursor-agent-error-fixture,target=/opt/cursor-agent/cursor-agent,readonly" \
    --mount "type=bind,source=$PWD/infra/experimental/cursor-guard,target=/opt/factory/pilot-workflow/cursor-guard,readonly" \
    --mount "type=bind,source=$PWD/infra/tests/cursor-agent-pilot-fixture,target=/opt/guard-fixtures/cursor-agent-pilot-fixture,readonly" \
    "$image" >/dev/null
created=true
python3 -I infra/tests/cursor-guard/profile.py --cli "$cli" --command "$launched" --wall-time "$wall_time" | docker cp - "$container:/opt/factory/"
docker start "$container" >/dev/null
wait_city() {
    docker exec "$container" curl -fsS --retry 90 --retry-all-errors --retry-max-time 120 \
        --retry-delay 1 --max-time 2 http://127.0.0.1:8372/v0/city/first-factory/status -o /dev/null 2>/dev/null
}
wait_city
# Enable only inside this disposable city. Production seed/config stays unchanged.
docker exec "$container" bash -euc '
    test "$(grep -c '\''^base = "builtin:cursor"$'\'' /factory/city/city.toml)" -eq 1
    if [[ $3 == claude ]]; then
        # Pin the model and the effort: the built-in Claude provider defaults to effort = max.
        printf "\n[providers.claude]\nbase = \"builtin:claude\"\ncommand = \"%s\"\nargs = [\"--disallowedTools=Agent,Task,Workflow,Skill\"]\n[providers.claude.option_defaults]\nmodel = \"%s\"\neffort = \"low\"\n" \
            "$4" "$5" >> /factory/city/city.toml
        for role in pilot-test-author pilot-implementer; do
            agent=/factory/city/agents/$role/agent.toml
            test "$(grep -c -e '\''^provider = "cursor"$'\'' -e '\''^model = "composer-2.5"$'\'' "$agent")" -eq 2
            sed -i -e '\''s/^provider = "cursor"$/provider = "claude"/'\'' -e "s/^model = \"composer-2.5\"\$/model = \"$5\"/" "$agent"
        done
        # Gas City writes its skills for a Claude worker under .claude/ in the rig. The rig
        # ignores .cursor/ already; H4 must add .claude/. Until then, exclude it here only.
        printf ".claude/\n" >> /factory/pilot/.git/info/exclude
    elif [[ $2 == command ]]; then
        sed -i '\''/^base = "builtin:cursor"$/a command = "/opt/factory/pilot-workflow/cursor-guard"'\'' /factory/city/city.toml
    elif [[ $2 == entrypoint ]]; then
        test "$(command -v cursor-agent)" = /usr/local/sbin/cursor-agent
    fi
    gc --city /factory/city reload --timeout 45s >/dev/null
    mkdir /factory/provider-error-probe
    mode=$1; [[ $mode != fresh ]] || mode=recovery
    printf "%s\n" "$mode" > /factory/provider-error-probe/mode
    : > /factory/provider-error-probe/calls.jsonl
    touch /factory/provider-error-probe/snapshot-before-error
' _ "$mode" "$layout" "$cli" "$entry" "$model"
snapshot() {
    local dest="$evidence/$1"
    mkdir "$dest"
    docker exec -w /factory/city "$container" gc session list --state all --json > "$dest/sessions.json"
    docker exec -w /factory/city "$container" gc bd list --all --limit 0 --json > "$dest/beads.json"
}
main_before=$(docker exec -w /factory/pilot "$container" git rev-parse main)
if [[ $task == whitespace ]]; then
    run=$(docker exec "$container" pilot-run prepare)
else
    run=$(docker exec "$container" pilot-run prepare --task "$task")
fi
docker exec "$container" bash -euc 'echo good > "/factory/pilot-runs/$1/rehearsal-case"' _ "$run"
docker exec "$container" pilot-run launch "$run" > "$evidence/launch.txt"
root=$(docker exec "$container" jq -er .workflow_id "/factory/pilot-runs/$run/dispatch.json")
snapshot dispatched
exercise_hold() {
deadline=$((SECONDS + 90))
until docker exec "$container" bash -euc '
    jq -e ".exit_code == 1" /factory/city/.gc/runtime/cursor-guard/hold/incident.json >/dev/null
    jq -e ".city.suspended == true" /factory/city/.gc/runtime/suspension-state.json >/dev/null
' 2>/dev/null; do
    (( SECONDS < deadline )) || { echo 'Failure did not create native suspension and hold' >&2; exit 1; }
    sleep 1
done
docker exec "$container" "$entry" status > "$evidence/incident.json"
id=$(jq -er .id "$evidence/incident.json")
jq -e --arg cli "$cli" '.class == "cli_exit_failure" and .provider == $cli and .cli == $cli' "$evidence/incident.json" >/dev/null
# The hold survives container/controller restart; resume-style CLI arguments
# cannot bypass it. Only this disposable container is restarted.
snapshot suspended
if [[ $cli == claude ]]; then
    # Worker arguments of any shape are refused while held, through either entry.
    docker exec "$container" bash -euc "$denied"'
        for guarded in "$2" /opt/factory/pilot-workflow/cursor-guard; do
            denied "usage: cursor-guard status" "$guarded" status $3 prompt
            for sub in models login --resume; do denied "$held" "$guarded" $3 "$sub" prompt; done
        done
        test "$(wc -l < /factory/provider-error-probe/calls.jsonl)" -eq 1
        test "$(jq -er .id /factory/city/.gc/runtime/cursor-guard/hold/incident.json)" = "$1"
        printf "mixed worker arguments denied through both entries; incident unchanged\n"
    ' _ "$id" "$entry" "$route" > "$evidence/accounts.txt"
elif [[ $layout == command ]]; then
    # GC provider command only: no operator PATH shadow or account bypass in the guard.
    docker exec "$container" bash -euc "$denied"'
        test "$(readlink -f "$(command -v cursor-agent)")" = /opt/cursor-agent/cursor-agent
        for sub in status models login; do
            test "$(cursor-agent "$sub")" = "offline-account:$sub"
        done
        denied "usage: cursor-guard status" /opt/factory/pilot-workflow/cursor-guard status $2 prompt
        for sub in models login; do denied "$held" /opt/factory/pilot-workflow/cursor-guard $2 "$sub" prompt; done
        test "$(wc -l < /factory/provider-error-probe/calls.jsonl)" -eq 1
        test "$(jq -er .id /factory/city/.gc/runtime/cursor-guard/hold/incident.json)" = "$1"
        printf "account status/models/login reached fixture; mixed worker arguments denied; incident unchanged\n"
    ' _ "$id" "$route" > "$evidence/accounts.txt"
fi
if [[ $cycle != pause-only ]]; then
    docker restart --timeout 10 "$container" >/dev/null
    wait_city
    snapshot restarted
    if [[ $cycle == inspect-restart ]]; then
        # Stop before acknowledgement or resume. A diagnostic success means
        # the reopen was observed, not that recovery passed.
        jq -e --arg id "$root" 'any(.[]; .id == $id and .status == "in_progress")' "$evidence/suspended/beads.json" >/dev/null
        jq -e --arg id "$root" 'any(.[]; .id == $id and .status == "open" and .assignee == null)' "$evidence/restarted/beads.json" >/dev/null
        docker exec -w /factory/city "$container" gc events --since 10m | jq -c --arg id "$root" 'select(tostring | contains($id))' > "$evidence/root-events.jsonl"
        echo 'Observed reopened root before acknowledgement/resume; diagnostic only.'
        exit 0
    fi
fi
docker exec "$container" bash -euc "$denied"'
    test "$(wc -l < /factory/provider-error-probe/calls.jsonl)" -eq 1
    jq -e ".city.suspended == true" /factory/city/.gc/runtime/suspension-state.json >/dev/null
    test "$(jq -er .id /factory/city/.gc/runtime/cursor-guard/hold/incident.json)" = "$1"
    test "$(< /factory/provider-error-probe/injected-errors)" = "$3"
    guarded=$5
    [[ $4 != entrypoint ]] || guarded=cursor-agent
    denied "$held" "$guarded" $6 --resume fixture-session
    rc=0
    pilot-run launch "$2" >/tmp/launch-held.out 2>&1 || rc=$?
    test "$rc" -ne 0
    grep -F "launch already attempted" /tmp/launch-held.out
    test "$(wc -l < /factory/provider-error-probe/calls.jsonl)" -eq 1
    test -z "$(find /factory/pilot-runs -path "*/artifacts/*.json" -print)"
    printf "recovery\n" > /factory/provider-error-probe/mode
' _ "$id" "$run" "$mode" "$layout" "$entry" "$route"
if [[ $construction == cook ]]; then
    # A different prepared run must also be refused, without a launch marker.
    other=$(docker exec "$container" pilot-run prepare)
    docker exec "$container" bash -euc '
        if pilot-run launch "$1" > /tmp/held-new.out 2>&1; then exit 1; fi
        grep -F "guard active or held" /tmp/held-new.out
        test ! -e "/factory/pilot-runs/$1/dispatch.json"
    ' _ "$other"
fi
docker exec "$container" "$entry" clear "$id" --reason 'isolated fixture recovery' > "$evidence/recovery.txt"
docker exec "$container" bash -euc '
    test ! -e /factory/city/.gc/runtime/cursor-guard/hold
    jq -e ".city.suspended == true" /factory/city/.gc/runtime/suspension-state.json >/dev/null
    test "$(wc -l < /factory/provider-error-probe/calls.jsonl)" -eq 1
'
snapshot acknowledged
docker exec -w /factory/city "$container" gc resume --json >> "$evidence/recovery.txt"
snapshot resumed
}
if [[ $mode != fresh ]]; then exercise_hold; fi
# Wait on the ORIGINAL queued workflow, never launch a replacement.
docker exec "$container" pilot-run wait "$run" --timeout "${settle}s" > "$evidence/wait.txt"
docker exec "$container" pilot-run review "$run" > "$evidence/review.txt"
# Workflow close may precede the implementer's terminal teardown. Don't call
# a run recovered if the next seat is still denied by a leftover reservation.
deadline=$((SECONDS + settle))
while docker exec "$container" test -d /factory/city/.gc/runtime/cursor-guard/inflight; do
    (( SECONDS < deadline )) || { echo 'final guarded invocation did not drain' >&2; exit 1; }
    sleep 2
done
docker exec "$container" bash -euc '
    cd "/factory/pilot-runs/$1/artifacts"
    jq -es "length == 2 and all(.[]; .result == \"pass\")" red.json green.json >/dev/null
    test "$(wc -l < fixture-claims)" -eq 2
    root=$(jq -er .workflow_id ../dispatch.json)
    for role in pilot-test-author pilot-implementer; do
        leaf=$(awk -v role="$role" '\''$1 == role { print $2 }'\'' fixture-claims)
        test -n "$leaf" && test "$leaf" != "$root" || exit 1
        jq -es --arg role "$role" --arg root "$root" --arg leaf "$leaf" '\''
            [ .[] | select(.route == $role) ] | length == 1 and
            .[0].action == "work" and .[0].bead_id == $leaf and .[0].root_bead_id == $root
        '\'' /factory/provider-error-probe/claims.*.jsonl >/dev/null
    done
    for trace in /factory/provider-error-probe/claims.*.jsonl; do
        jq -es '\''length == 2 and .[0].action == "work" and .[1].action == "drain"
            and .[1].drain_acknowledged == true'\'' "$trace" >/dev/null
    done
    test "$(git -C /factory/pilot rev-parse main)" = "$2"
    test -z "$(git -C /factory/pilot status --porcelain --untracked-files=all)"
    test ! -e /factory/city/.gc/runtime/cursor-guard/hold
    test ! -e /factory/city/.gc/runtime/cursor-guard/inflight
    suspension=/factory/city/.gc/runtime/suspension-state.json
    if [[ -e $suspension ]]; then jq -e ".city.suspended != true" "$suspension" >/dev/null; fi
' _ "$run" "$main_before"
# One launch per role and per failure: a second worker beside a live one would add a call.
docker exec "$container" jq -es --arg mode "$mode" --arg model "$model" \
    '(if $mode == "fresh" then length == 2 and all(.[]; .mode == "recovery")
      else length == 3 and .[0].mode == $mode and all(.[1:][]; .mode == "recovery") end) and all(.[];
     .argv as $a | [$a | keys[] | select($a[.] == "--model")] as $i |
     ($i | length) == 1 and $a[$i[0]+1] == $model)' \
    /factory/provider-error-probe/calls.jsonl > "$evidence/call-check.txt"
if [[ $cli == claude ]]; then
    # Every call reached the Claude fixture under the name Gas City watches for, at the
    # pinned effort, with the API credentials removed and the subscription token kept.
    docker exec "$container" jq -es 'all(.[]; .comm == "claude" and .credentials == ["CLAUDE_CODE_OAUTH_TOKEN"] and
        (.argv as $a | [$a | keys[] | select($a[.] == "--effort")] as $i | ($i | length) == 1 and $a[$i[0]+1] == "low"))' \
        /factory/provider-error-probe/calls.jsonl > "$evidence/claude-call-check.txt"
fi
printf 'Guard rehearsal passed: cli=%s layout=%s mode=%s cycle=%s; original workflow pass.\n' "$cli" "$layout" "$mode" "$cycle"
