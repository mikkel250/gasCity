#!/usr/bin/env bash
set -euo pipefail
if [[ ${1:-} != --inside ]]; then
    [[ $# == 0 ]] || { echo 'usage: cursor-guard-unit.sh' >&2; exit 2; }
    cd "$(dirname "$0")/../.."
    project=gascity-pilot-rehearsal
    docker compose -p "$project" -f compose.yaml -f infra/compose-bootstrap.yaml build city
    fixtures=$(mktemp -d "${TMPDIR:-/tmp}/cursor-guard-unit.XXXXXXXX")
    trap 'rm -rf -- "$fixtures"' EXIT
    chmod 0755 "$fixtures"
    cat > "$fixtures/gc" <<'MOCK'
#!/bin/bash
printf '%s\n' "$*" >> /tmp/gc-calls
exit "${MOCK_GC_EXIT:-0}"
MOCK
    cat > "$fixtures/cursor-agent" <<'MOCK'
#!/bin/bash
set -euo pipefail
case "${1:-}" in --version|--help) echo fixture; exit 0 ;; esac
jq -nc --args '$ARGS.positional' -- "$@" >> /tmp/cli-calls
case "$(< /tmp/cli-mode)" in
    ok) exit 0 ;;
    fail) exit 1 ;;
    signal) exit 143 ;;
    child-hup) kill -HUP "$$" ;; # actual child signal, not HUP sent to the wrapper
    slow) touch /tmp/cli-started; sleep 2; exit 0 ;;
    drain-ok) kill -HUP "$PPID"; exit 0 ;;
    drain-fail) kill -HUP "$PPID"; exit 1 ;;
    tty) test -t 0 && test -t 1 && test -t 2; exit $? ;;
esac
exit 2
MOCK
    printf '%s\n' '#!/bin/bash' '[[ ${MOCK_JQ_FAIL:-0} == 0 ]] || exit 1' 'exec /usr/bin/jq "$@"' > "$fixtures/jq"
    chmod 0755 "$fixtures/gc" "$fixtures/jq" "$fixtures/cursor-agent"
    docker run --rm --network none --entrypoint bash \
        --security-opt no-new-privileges:true --cap-drop ALL \
        -e GC_GUARD_UNIT_DISPOSABLE=1 \
        --mount "type=bind,source=$PWD/infra/tests/cursor-guard-unit.sh,target=/test.sh,readonly" \
        --mount "type=bind,source=$PWD/infra/experimental/cursor-guard,target=/opt/factory/pilot-workflow/cursor-guard,readonly" \
        --mount "type=bind,source=$fixtures/gc,target=/tmp/mock-bin/gc,readonly" \
        --mount "type=bind,source=$fixtures/jq,target=/tmp/mock-bin/jq,readonly" \
        --mount "type=bind,source=$fixtures/cursor-agent,target=/opt/cursor-agent/cursor-agent,readonly" \
        "$project-city" /test.sh --inside
    exit $?
fi
[[ -f /.dockerenv && ${GC_GUARD_UNIT_DISPOSABLE:-} == 1 ]] || exit 2
# Only this disposable container's CLI and GC PATH are replaced. No live mounts.
export PATH="/tmp/mock-bin:$PATH"
guard=/opt/factory/pilot-workflow/cursor-guard
state=/factory/city/.gc/runtime/cursor-guard
passed=0
expect() {
    local wanted=$1 got=0
    shift
    "$@" > /tmp/assert.out 2>/tmp/assert.err || got=$?
    if [[ $got != "$wanted" ]]; then
        printf 'Expected %s, got %s: %s\n' "$wanted" "$got" "$*" >&2
        cat /tmp/assert.err >&2
        exit 1
    fi
    passed=$((passed + 1))
}
mode() { printf '%s\n' "$1" > /tmp/cli-mode; }
mode ok
expect 0 "$guard" --model composer-2.5 'prompt with spaces' --resume session-id
jq -es '.[0] == ["--model","composer-2.5","prompt with spaces","--resume","session-id"]' /tmp/cli-calls >/dev/null
test ! -e "$state/hold"
mode fail
expect 1 "$guard" --model composer-2.5 prompt
jq -e '.exit_code == 1 and .class == "cli_exit_failure"' "$state/hold/incident.json" >/dev/null
grep -Fx -- '--city /factory/city suspend --json' /tmp/gc-calls >/dev/null
before=$(wc -l < /tmp/cli-calls)
expect 75 "$guard" --model composer-2.5 prompt
expect 75 "$guard" --resume session-id --model composer-2.5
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
expect 1 env MOCK_GC_EXIT=1 "$guard" --model composer-2.5
before=$(wc -l < /tmp/cli-calls)
expect 75 env MOCK_GC_EXIT=1 "$guard" --model composer-2.5
test "$(wc -l < /tmp/cli-calls)" -eq "$before"
id=$(jq -er .id "$state/hold/incident.json")
expect 0 "$guard" clear "$id" --reason test
# A partial hold is fail-closed, not silently repaired or cleared.
mkdir "$state/hold"
expect 75 "$guard" --model composer-2.5
expect 75 "$guard" status
expect 75 "$guard" clear unknown --reason test
test "$(wc -l < /tmp/cli-calls)" -eq "$before"
mv "$state/hold" "$state/partial-evidence"
# Writable existing lock, but no permission to reserve a directory entry.
mode fail
chmod 0500 "$state"
expect 75 "$guard" --model composer-2.5
expect 75 "$guard" --model composer-2.5
test "$(wc -l < /tmp/cli-calls)" -eq "$before"
chmod 0700 "$state"
# Loss of metadata after the CLI exited must not erase the persistent latch.
expect 1 env MOCK_JQ_FAIL=1 "$guard" --model composer-2.5
test -d "$state/hold" && test ! -e "$state/hold/incident.json"
before=$(wc -l < /tmp/cli-calls)
expect 75 "$guard" --model composer-2.5
test "$(wc -l < /tmp/cli-calls)" -eq "$before"
mv "$state/hold" "$state/metadata-failure-evidence"
mode signal
expect 143 "$guard" --model composer-2.5
test ! -e "$state/hold"
# 129 is intentionally not exempt: unlike wrapper HUP with a clean child
# exit, a child killed by HUP requires operator inspection before reuse.
mode child-hup
expect 129 "$guard" --model composer-2.5
id=$(jq -er 'select(.exit_code == 129) | .id' "$state/hold/incident.json")
expect 75 "$guard" --resume fixture
expect 0 "$guard" clear "$id" --reason inspected-child-hup
mode tty
expect 0 script -q -e -c "$guard --model composer-2.5 prompt" /dev/null
mode slow
"$guard" --model composer-2.5 >/tmp/slow.out 2>&1 &
pid=$!
for n in {1..50}; do [[ ! -e /tmp/cli-started ]] || break; sleep 0.1; done
test -e /tmp/cli-started
test -d "$state/inflight"
before=$(wc -l < /tmp/cli-calls)
expect 75 "$guard" --model composer-2.5
test "$(wc -l < /tmp/cli-calls)" -eq "$before"
wait "$pid"
test ! -e "$state/hold" && test ! -e "$state/inflight"
# Terminal teardown can hit the wrapper while the child returns its status.
mode drain-ok
expect 0 "$guard" --model composer-2.5
test ! -e "$state/inflight" && test ! -e "$state/hold" || exit 1
mode drain-fail
expect 1 "$guard" --model composer-2.5
id=$(jq -er '.id | select(length > 0)' "$state/hold/incident.json")
expect 0 "$guard" clear "$id" --reason test
before=$(wc -l < /tmp/cli-calls)
# Simulate an abandoned reservation with no complete incident to acknowledge.
mkdir "$state/inflight"
expect 75 "$guard" --resume fixture
expect 75 "$guard" clear unknown --reason test
test "$(wc -l < /tmp/cli-calls)" -eq "$before" && test -d "$state/inflight"
printf 'Cursor guard unit checks passed (%s exit assertions plus state/argv/TTY/locking checks).\n' "$passed"
