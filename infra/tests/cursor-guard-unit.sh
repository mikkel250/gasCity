#!/usr/bin/env bash
set -euo pipefail
# Once per worker CLI. GUARD_TEST_CLI limits the run to one of: cursor, claude.
if [[ ${1:-} != --inside ]]; then
    [[ $# == 0 ]] || { echo 'usage: cursor-guard-unit.sh' >&2; exit 2; }
    cd "$(dirname "$0")/../.."
    image=$(bash infra/tests/cursor-guard/image)
    fixtures=$(mktemp -d "${TMPDIR:-/tmp}/cursor-guard-unit.XXXXXXXX")
    cid=
    trap 'if [[ -n $cid ]]; then docker rm -f "$cid" >/dev/null; fi; rm -rf -- "$fixtures"' EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    chmod 0755 "$fixtures"
    cat > "$fixtures/gc" <<'MOCK'
#!/bin/bash
printf '%s\n' "$*" >> /tmp/gc-calls
exit "${MOCK_GC_EXIT:-0}"
MOCK
    cat > "$fixtures/cli" <<'MOCK'
#!/bin/bash
set -euo pipefail
case "${1:-}" in --version|--help) echo fixture; exit 0 ;; esac
if [[ ! -e /tmp/cli-calls ]]; then
    read -ra route <<< "$GC_GUARD_UNIT_ROUTE"
    [[ ${*:1:${#route[@]}} == "$GC_GUARD_UNIT_ROUTE" ]]
    shift "${#route[@]}"
    [[ $# == 3 && $1 == 'prompt with spaces' && $2 == --resume && $3 == session-id ]]
fi
# The name Gas City would see, and credential variable names (never values). Builtins only:
# a fork here delays the drain cases' hangup past the guard's first poll.
read -r seen < "/proc/$$/comm"
for name in ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDE_CODE_OAUTH_TOKEN; do
    [[ ! -v $name ]] || seen+=" $name"
done
printf '%s\n' "$seen" >> /tmp/cli-calls
case "$(< /tmp/cli-mode)" in
    ok) exit 0 ;;
    fail) exit 1 ;;
    signal) exit 143 ;;
    child-hup) kill -HUP "$$" ;; # actual child signal, not HUP sent to the wrapper
    slow) touch /tmp/cli-started; sleep 3; exit 0 ;;
    metadata-failure) chmod 0500 /factory/city/.gc/runtime/cursor-guard/inflight; exit 1 ;;
    drain-ok) kill -HUP "$PPID"; exit 0 ;;
    drain-fail) kill -HUP "$PPID"; exit 1 ;;
    tty) test -t 0 && test -t 1 && test -t 2; exit $? ;;
esac
exit 2
MOCK
    chmod 0755 "$fixtures/gc" "$fixtures/cli"
    for cli in ${GUARD_TEST_CLI:-cursor claude}; do
        case $cli in
            cursor) target=/opt/cursor-agent/cursor-agent route='-f --trust --model composer-2.5' ;;
            claude) target=/opt/claude/claude
                route='--disallowedTools=Agent,Task,Workflow,Skill --effort low --model claude-haiku-5-5' ;;
            *) echo 'expected cursor|claude' >&2; exit 2 ;;
        esac
        # Marker values, not credentials: they show which names reach each worker.
        cid=$(docker create --init --pull never --network none --entrypoint bash \
            --security-opt no-new-privileges:true --cap-drop ALL \
            -e GC_GUARD_UNIT_DISPOSABLE=1 -e GC_GUARD_UNIT_ROUTE="$route" \
            -e ANTHROPIC_API_KEY=fixture-marker -e ANTHROPIC_AUTH_TOKEN=fixture-marker \
            -e CLAUDE_CODE_OAUTH_TOKEN=fixture-marker \
            --mount "type=bind,source=$PWD/infra/tests/cursor-guard-unit.sh,target=/test.sh,readonly" \
            --mount "type=bind,source=$PWD/infra/experimental/cursor-guard,target=/opt/factory/pilot-workflow/$cli-guard,readonly" \
            --mount "type=bind,source=$fixtures/gc,target=/usr/local/bin/gc,readonly" \
            --mount "type=bind,source=$fixtures/cli,target=$target,readonly" \
            "$image" /test.sh --inside "$cli")
        python3 -I infra/tests/cursor-guard/profile.py --cli "$cli" | docker cp - "$cid:/opt/factory/"
        docker start -a "$cid"
        docker rm -f "$cid" >/dev/null
        cid=
    done
    exit 0
fi
[[ -f /.dockerenv && ${GC_GUARD_UNIT_DISPOSABLE:-} == 1 && $# == 2 ]] || exit 2
# Only this disposable container's CLI and GC are replaced. No live mounts.
cli=$2
guard=/opt/factory/pilot-workflow/$cli-guard
state=/factory/city/.gc/runtime/cursor-guard
# Only the Claude worker loses the API credentials; its subscription login stays.
case $cli in
    cursor) worker='cursor-agent ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDE_CODE_OAUTH_TOKEN' ;;
    claude) worker='claude CLAUDE_CODE_OAUTH_TOKEN' ;;
esac
# The profile's args and model, and for Claude its effort: the guard launches nothing without them.
read -ra route <<< "$GC_GUARD_UNIT_ROUTE"
passed=0
expect() {
    local wanted=$1 got=0
    shift
    "$@" > /tmp/assert.out 2>/tmp/assert.err || got=$?
    if [[ $got != "$wanted" ]]; then
        printf 'Expected %s, got %s at assertion %s\n' "$wanted" "$got" "$passed" >&2
        cat /tmp/assert.err >&2
        exit 1
    fi
    passed=$((passed + 1))
}
# refused MESSAGE ARG...: a launch the guard refuses for exactly this reason, not for its arguments.
refused() {
    local message=$1
    shift
    expect 75 "$guard" "$@"
    grep -Fxq "cursor-guard: $message" /tmp/assert.err || { cat /tmp/assert.err >&2; exit 1; }
}
mode() { printf '%s\n' "$1" > /tmp/cli-mode; }
mode ok
expect 0 "$guard" "${route[@]}" 'prompt with spaces' --resume session-id
test "$(wc -l < /tmp/cli-calls)" -eq 1
test "$(< /tmp/cli-calls)" = "$worker"
test ! -e "$state/hold"
mode fail
expect 1 "$guard" "${route[@]}" prompt
jq -e --arg cli "$cli" '.exit_code == 1 and .class == "cli_exit_failure" and .provider == $cli and .cli == $cli' \
    "$state/hold/incident.json" >/dev/null
grep -Fx -- '--city /factory/city suspend --json' /tmp/gc-calls >/dev/null
before=$(wc -l < /tmp/cli-calls)
expect 75 "$guard" "${route[@]}" prompt
refused 'route held; inspect cursor-guard status' "${route[@]}" --resume session-id
expect 0 "$guard" --version
expect 0 "$guard" status
test "$(wc -l < /tmp/cli-calls)" -eq "$before"
id=$(jq -er .id "$state/hold/incident.json")
expect 75 "$guard" clear wrong-id --reason test
expect 75 env MOCK_GC_EXIT=1 "$guard" clear "$id" --reason test
test -d "$state/hold"
expect 0 "$guard" clear "$id" --reason 'fixture recovery'
test ! -e "$state/hold"
jq -e '.city_left_suspended == true and .reason == "fixture recovery"' "$state/history/$id/recovery.json" >/dev/null
# Even when native GC suspension fails, the marker blocks the real CLI.
expect 1 env MOCK_GC_EXIT=1 "$guard" "${route[@]}"
before=$(wc -l < /tmp/cli-calls)
expect 75 env MOCK_GC_EXIT=1 "$guard" "${route[@]}"
test "$(wc -l < /tmp/cli-calls)" -eq "$before"
id=$(jq -er .id "$state/hold/incident.json")
expect 0 "$guard" clear "$id" --reason test
# A partial hold is fail-closed, not silently repaired or cleared.
mkdir "$state/hold"
expect 75 "$guard" "${route[@]}"
expect 75 "$guard" status
expect 75 "$guard" clear unknown --reason test
test "$(wc -l < /tmp/cli-calls)" -eq "$before"
mv "$state/hold" "$state/partial-evidence"
# Writable existing lock, but no permission to reserve a directory entry.
mode fail
chmod 0500 "$state"
expect 75 "$guard" "${route[@]}"
expect 75 "$guard" "${route[@]}"
test "$(wc -l < /tmp/cli-calls)" -eq "$before"
chmod 0700 "$state"
# Loss of metadata after the CLI exited must not erase the persistent latch.
mode metadata-failure
expect 1 "$guard" "${route[@]}"
# The fsynced reservation is still usable even without incident enrichment.
jq -e '.reaped_all == false and (.id | length > 0)' "$state/hold/incident.json" >/dev/null
before=$(wc -l < /tmp/cli-calls)
expect 75 "$guard" "${route[@]}"
test "$(wc -l < /tmp/cli-calls)" -eq "$before"
mv "$state/hold" "$state/metadata-failure-evidence"
mode signal
expect 143 "$guard" "${route[@]}"
test ! -e "$state/hold"
# 129 is intentionally not exempt: unlike wrapper HUP with a clean child
# exit, a child killed by HUP requires operator inspection before reuse.
mode child-hup
expect 129 "$guard" "${route[@]}"
id=$(jq -er 'select(.exit_code == 129) | .id' "$state/hold/incident.json")
refused 'route held; inspect cursor-guard status' "${route[@]}" --resume fixture
expect 0 "$guard" clear "$id" --reason inspected-child-hup
mode tty
expect 0 script -q -e -c "$guard ${route[*]} prompt" /dev/null
mode slow
"$guard" "${route[@]}" >/tmp/slow.out 2>&1 &
pid=$!
for _ in {1..50}; do [[ ! -e /tmp/cli-started ]] || break; sleep 0.1; done
test -e /tmp/cli-started
test -d "$state/inflight"
before=$(wc -l < /tmp/cli-calls)
expect 75 "$guard" "${route[@]}"
test "$(wc -l < /tmp/cli-calls)" -eq "$before"
grep -Fq 'another guarded invocation or recovery is active' /tmp/assert.err
wait "$pid"
test ! -e "$state/hold" && test ! -e "$state/inflight"
# Terminal teardown can hit the wrapper while the child returns its status.
mode drain-ok
expect 143 "$guard" "${route[@]}"
test ! -e "$state/inflight" && test ! -e "$state/hold" || exit 1
mode drain-fail
expect 1 "$guard" "${route[@]}"
jq -e '.action == "suspend" and .ok' "$state/hold/native-suspend.log" >/dev/null
id=$(jq -er '.id | select(length > 0)' "$state/hold/incident.json")
expect 0 "$guard" clear "$id" --reason test
before=$(wc -l < /tmp/cli-calls)
# The legacy Bash marker has no containment proof, even after restart.
mkdir "$state/hold"
printf '%s\n' '{"id":"old","class":"cli_exit_failure","provider":"cursor","exit_code":1}' > "$state/hold/incident.json"
expect 75 "$guard" clear old --reason test
grep -Fq 'no valid container incarnation' /tmp/assert.err
test -f "$state/hold/incident.json"
mv "$state/hold" "$state/legacy-evidence"
# Simulate an abandoned reservation with no complete incident to acknowledge.
mkdir "$state/inflight"
refused 'abandoned reservation' "${route[@]}" --resume fixture
expect 75 "$guard" clear unknown --reason test
test "$(wc -l < /tmp/cli-calls)" -eq "$before" && test -d "$state/inflight"
test "$(sort -u /tmp/cli-calls)" = "$worker"
printf 'Guard unit checks passed for %s (%s exit assertions plus state/argv/TTY/locking checks).\n' "$cli" "$passed"
