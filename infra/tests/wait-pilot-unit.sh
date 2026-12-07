#!/usr/bin/env bash
# Host-side fake-API regression tests. No city container or model calls.
set -euo pipefail

cd "$(dirname "$0")/../.."
pilot_run=$PWD/infra/pilot-workflow/pilot-run
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
pass_count=0
fail_count=0

assert_eq() {
    local label=$1 expected=$2 actual=$3
    if [[ $actual == "$expected" ]]; then
        printf 'PASS %s (%s)\n' "$label" "$actual"
        pass_count=$((pass_count + 1))
    else
        printf 'FAIL %s: expected %s, got %s\n' "$label" "$expected" "$actual" >&2
        fail_count=$((fail_count + 1))
    fi
}

assert_no_watch() {
    local actual=no
    if grep -q -- '--watch' "$case_dir/gc-calls.log"; then actual=yes; fi
    assert_eq "$1 skips watch" no "$actual"
}

setup_case() {
    case_dir=$scratch/$1
    mkdir -p "$case_dir"/{bin,city,pilot,pilot-runs,tools,tmp}
    run_id=run-WaitTest1
    root_bead=ff-wait1
    run_dir=$case_dir/pilot-runs/$run_id
    mkdir -p "$run_dir/artifacts"
    printf '{"run":"%s"}\n' "$run_id" >"$run_dir/manifest.json"
    export PILOT_CITY=$case_dir/city PILOT_REPO=$case_dir/pilot
    export PILOT_RUNS=$case_dir/pilot-runs PILOT_TOOLS=$case_dir/tools
    export WAIT_FIXTURE_DIR=$case_dir WAIT_FIXTURE_ROOT=$root_bead WAIT_FIXTURE_RUN=$run_id
    export TMPDIR=$case_dir/tmp
    export PATH=$case_dir/bin:$PATH
    : >"$case_dir/gc-calls.log"
    : >"$case_dir/events.jsonl"
    # exec leaves the actual blocking API process as the watcher's PID.
    printf '#!/bin/bash\nexec python3 "%s/fake-gc.py" "$@"\n' "$case_dir" >"$case_dir/bin/gc"
    chmod +x "$case_dir/bin/gc"
    cat >"$case_dir/fake-gc.py" <<'PY'
import json
import os
from pathlib import Path
import sys
import time

base = Path(os.environ['WAIT_FIXTURE_DIR'])
args = sys.argv[1:]
root = os.environ['WAIT_FIXTURE_ROOT']

def log(message):
    with (base / 'gc-calls.log').open('a') as stream:
        stream.write(message + '\n')

def load(name):
    return json.loads((base / name).read_text())

# Metadata keys in actual payloads contain dots. Resolve path prefixes while
# preserving literal dotted keys (bead.metadata.gc.var.run, for example).
def field(obj, path):
    if not isinstance(obj, dict):
        return None
    if path in obj:
        return obj[path]
    head, sep, tail = path.partition('.')
    return field(obj.get(head), tail) if sep else None

log(' '.join(args))
if args[:2] == ['bd', 'show']:
    if (base / 'bd-fail').exists():
        sys.exit('gc-fixture: bd unavailable')
    print((base / 'bead.json').read_text())
elif args == ['events', '--seq']:
    # Deterministic legacy race: the close is persisted immediately before the
    # head cursor is returned. --after is exclusive, so replay cannot see it.
    if (base / 'close-at-seq').exists():
        (base / 'bead.json').write_text((base / 'closed.json').read_text())
        log('CLOSE_DURING_SEQ 101')
        print(101)
    else:
        print(100)
elif args[:2] == ['events', '--watch']:
    opts = {}
    matches = []
    i = 2
    while i < len(args):
        key, value = args[i:i + 2]
        if key == '--payload-match':
            matches.append(value.split('=', 1))
        else:
            opts[key] = value
        i += 2
    after = int(opts['--after'])
    if after < 0:
        sys.exit('gc-fixture: after must be unsigned')
    if (base / 'events-fail').exists():
        sys.exit('gc-fixture: events unavailable')
    if (base / 'block-watch').exists():
        (base / 'watch.pid').write_text(str(os.getpid()))
        # Real blocking subprocess, not a canned command return; the test
        # signals only pilot-run's PID and checks this process is reaped.
        time.sleep(30)
        sys.exit(0)
    events = [json.loads(line) for line in (base / 'events.jsonl').read_text().splitlines()]
    # Persist all root closures regardless of whether the subscription sees
    # them; the state API is independent of the event filter/replay cursor.
    for event in events:
        if field(event['payload'], 'bead.id') == root:
            (base / 'bead.json').write_text(json.dumps([event['payload']['bead']]))
    for event in events:
        if event['seq'] <= after or event['type'] != opts.get('--type'):
            continue
        if not all(str(field(event['payload'], key)) == value for key, value in matches):
            continue
        log('MATCH %s %s' % (event['seq'], field(event['payload'], 'bead.id')))
        print(json.dumps(event))
        break
    else:
        # As in gc: timeout is exit 0, with no JSON Lines.
        log('WATCH_TIMEOUT')
else:
    sys.exit('gc-fixture: unexpected command ' + repr(args))
PY
    write_bead open
}

write_bead() {
    jq -nc --arg id "$root_bead" --arg run "$run_id" --arg status "$1" --arg outcome "${2:-pass}" \
        '[{id:$id,status:$status,metadata:{"gc.kind":"workflow","gc.var.run":$run,"gc.outcome":$outcome}}]' \
        >"$case_dir/bead.json"
}

write_dispatch() {
    if [[ -n ${1:-} ]]; then
        jq -nc --arg wid "$root_bead" --argjson cursor "$1" \
            '{workflow_id:$wid,events_after:$cursor}' >"$run_dir/dispatch.json"
        printf '%s\n' "$1" >"$run_dir/events-after"
    else
        jq -nc --arg wid "$root_bead" '{workflow_id:$wid}' >"$run_dir/dispatch.json"
    fi
}

write_green_pass() {
    printf '{"stage":"green","result":"pass","commit":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}\n' \
        >"$run_dir/artifacts/green.json"
}

add_event() {
    jq -nc --argjson seq "$1" --arg id "$2" --arg run "$3" --arg outcome "${4:-pass}" \
        '{type:"bead.closed",seq:$seq,payload:{bead:{id:$id,status:"closed",metadata:{"gc.kind":"workflow","gc.outcome":$outcome,"gc.var.run":$run}}}}' \
        >>"$case_dir/events.jsonl"
}

run_wait() {
    set +e
    bash "$pilot_run" wait "$@" >"$case_dir/wait.out" 2>"$case_dir/wait.err"
    status=$?
    set -e
}

# Event wake is only a hint; passing authoritative root and green evidence win.
setup_case positive
write_dispatch 90
write_green_pass
add_event 101 "$root_bead" "$run_id"
run_wait "$run_id" --timeout 2s
assert_eq positive-match 0 "$status"

setup_case already-pass
write_dispatch 90
write_bead closed pass
write_green_pass
run_wait "$run_id" --timeout 2s
assert_eq already-completed-pass 0 "$status"
assert_no_watch already-completed

for outcome in fail cancelled; do
    setup_case "already-$outcome"
    write_dispatch 90
    write_bead closed "$outcome"
    run_wait "$run_id" --timeout 2s
    assert_eq "already-completed-$outcome" 1 "$status"
done

for evidence in missing failed malformed invalid-shape; do
    setup_case "green-$evidence"
    write_dispatch 90
    write_bead closed pass
    case "$evidence" in
        missing) ;;
        failed) printf '{"result":"fail"}\n' >"$run_dir/artifacts/green.json" ;;
        malformed) printf '{not-json' >"$run_dir/artifacts/green.json" ;;
        invalid-shape) printf '[]\n' >"$run_dir/artifacts/green.json" ;;
    esac
    run_wait "$run_id" --timeout 1s
    assert_eq "pass-requires-green-$evidence" 3 "$status"
done

setup_case timeout
write_dispatch 90
run_wait "$run_id" --timeout 1s
assert_eq timeout-open 2 "$status"

# The fake applies every predicate rather than spuriously waking on an event
# the real API would have filtered out.
setup_case unrelated-run
write_dispatch 90
add_event 101 ff-other run-Other999
run_wait "$run_id" --timeout 2s
assert_eq unrelated-run-filtered 2 "$status"

setup_case same-run-other-root
write_dispatch 90
add_event 101 ff-other "$run_id"
run_wait "$run_id" --timeout 2s
assert_eq same-run-other-root-filtered 2 "$status"
assert_eq exact-root-predicate 1 "$(grep -c -- "--payload-match bead.id=$root_bead" "$case_dir/gc-calls.log" || true)"

setup_case replay-race
write_dispatch 90
write_green_pass
add_event 90 "$root_bead" "$run_id" fail
add_event 91 ff-other "$run_id"
add_event 101 "$root_bead" "$run_id"
run_wait "$run_id" --timeout 2s
assert_eq completion-between-read-and-subscription 0 "$status"
assert_eq exclusive-replay-correct-match "MATCH 101 $root_bead" "$(grep '^MATCH ' "$case_dir/gc-calls.log")"

setup_case legacy-complete
write_dispatch
write_bead closed pass
write_green_pass
run_wait "$run_id" --timeout 1s
assert_eq legacy-already-complete 0 "$status"
assert_no_watch legacy-already-complete

setup_case legacy-cursor-race
write_dispatch
write_green_pass
write_bead closed pass
cp "$case_dir/bead.json" "$case_dir/closed.json"
write_bead open
touch "$case_dir/close-at-seq"
add_event 101 "$root_bead" "$run_id"
run_wait "$run_id" --timeout 2s
assert_eq legacy-completion-during-cursor 0 "$status"
assert_no_watch legacy-completion-during-cursor

for broken in missing-dispatch malformed-dispatch missing-workflow-id; do
    setup_case "$broken"
    case "$broken" in
        missing-dispatch) ;;
        malformed-dispatch) printf '{not-json' >"$run_dir/dispatch.json" ;;
        missing-workflow-id) printf '{}\n' >"$run_dir/dispatch.json" ;;
    esac
    run_wait "$run_id" --timeout 1s
    assert_eq "$broken" 3 "$status"
done

for broken in malformed-bead missing-status null-status empty-status number-status boolean-status \
    wrong-id numeric-id child-bead missing-kind wrong-run missing-run invalid-metadata \
    invalid-outcome empty-array null-bead; do
    setup_case "$broken"
    write_dispatch 90
    write_bead closed pass
    write_green_pass
    case "$broken" in
        malformed-bead) printf 'not-json\n' >"$case_dir/bead.json" ;;
        *)
            case "$broken" in
                missing-status) expr='del(.[0].status)' ;;
                null-status) expr='.[0].status = null' ;;
                empty-status) expr='.[0].status = ""' ;;
                number-status) expr='.[0].status = 7' ;;
                boolean-status) expr='.[0].status = false' ;;
                wrong-id) expr='.[0].id = "ff-another"' ;;
                numeric-id) expr='.[0].id = 123' ;;
                child-bead) expr='.[0].metadata["gc.kind"] = "step"' ;;
                missing-kind) expr='del(.[0].metadata["gc.kind"])' ;;
                wrong-run) expr='.[0].metadata["gc.var.run"] = "run-Other999"' ;;
                missing-run) expr='del(.[0].metadata["gc.var.run"])' ;;
                invalid-metadata) expr='.[0].metadata = []' ;;
                invalid-outcome) expr='.[0].metadata["gc.outcome"] = ["pass"]' ;;
                empty-array) expr='[]' ;;
                null-bead) expr='[null]' ;;
            esac
            jq "$expr" "$case_dir/bead.json" >"$case_dir/bead.tmp"
            mv "$case_dir/bead.tmp" "$case_dir/bead.json"
            ;;
    esac
    run_wait "$run_id" --timeout 1s
    assert_eq "$broken" 3 "$status"
    assert_no_watch "$broken"
done

for failure in bd events; do
    setup_case "$failure-failure"
    write_dispatch 90
    touch "$case_dir/$failure-fail"
    run_wait "$run_id" --timeout 1s
    assert_eq "$failure-command-failure" 3 "$status"
    assert_eq "$failure-error-temp-cleanup" 0 "$(find "$case_dir/tmp" -mindepth 1 | wc -l | tr -d ' ')"
done

# Reject zero/negative/malformed durations before an API could turn them into
# an unbounded wait. This harness has a hard deadline even against buggy code.
for duration in 0 0s 0m0s -1s nonsense 1d 0.0s 0.1ns 0.1ns0.1ns; do
    setup_case "timeout-$duration"
    write_dispatch 90
    status=$(python3 - "$pilot_run" "$run_id" "$duration" <<'PY'
import subprocess
import sys
try:
    result = subprocess.run(['bash', sys.argv[1], 'wait', sys.argv[2], '--timeout', sys.argv[3]],
                            capture_output=True, timeout=3)
    print(result.returncode)
except subprocess.TimeoutExpired:
    print('unbounded')
PY
)
    assert_eq "reject-timeout-$duration" 3 "$status"
    assert_no_watch "invalid-timeout-$duration"
done

for duration in 1ns 250ms 1.5s 1m30s; do
    setup_case "timeout-valid-$duration"
    write_dispatch 90
    run_wait "$run_id" --timeout "$duration"
    assert_eq "accept-positive-duration-$duration" 2 "$status"
done

# Cancellation must work when only the waiter PID is signalled (not a process
# group). On red, kill isolated test processes after the deadline; never leak
# a deliberately blocked fixture. Check TERM and INT, watcher reap and tempdir.
for signal in TERM INT; do
    setup_case "signal-$signal"
    write_dispatch 90
    touch "$case_dir/block-watch"
    signal_result=$(python3 - "$pilot_run" "$run_id" "$case_dir" "$signal" <<'PY'
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

base = Path(sys.argv[3])
watcher = None
proc = None

def exists(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False

try:
    with (base / 'wait.out').open('w') as out, (base / 'wait.err').open('w') as err:
        proc = subprocess.Popen(['bash', sys.argv[1], 'wait', sys.argv[2], '--timeout', '20s'],
                                stdout=out, stderr=err)
        deadline = time.monotonic() + 3
        while not (base / 'watch.pid').exists() and time.monotonic() < deadline and proc.poll() is None:
            time.sleep(.02)
        if not (base / 'watch.pid').exists():
            print('watch-not-ready')
        else:
            watcher = int((base / 'watch.pid').read_text())
            start = time.monotonic()
            os.kill(proc.pid, getattr(signal, 'SIG' + sys.argv[4]))
            try:
                code = proc.wait(timeout=2)
                elapsed = time.monotonic() - start
                gone = not exists(watcher)
                clean = not any((base / 'tmp').iterdir())
                interrupted = 'wait interrupted' in (base / 'wait.err').read_text()
                print('ok' if code == 3 and elapsed < 2 and gone and clean and interrupted
                      else 'exit=%s elapsed=%.2f watcher_gone=%s clean=%s interrupted=%s'
                      % (code, elapsed, gone, clean, interrupted))
            except subprocess.TimeoutExpired:
                print('waiter-did-not-exit-within-2s')
finally:
    # Emergency cleanup belongs only to this isolated fixture. Kill the watch
    # first so the old synchronous waiter can reap it before its own teardown.
    if watcher and exists(watcher):
        os.kill(watcher, signal.SIGKILL)
    if proc and proc.poll() is None:
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
PY
)
    assert_eq "waiter-PID-only-$signal-reaps-child-cleans-temp" ok "$signal_result"
done

printf '\n%d passed, %d failed\n' "$pass_count" "$fail_count"
[[ $fail_count -eq 0 ]]
