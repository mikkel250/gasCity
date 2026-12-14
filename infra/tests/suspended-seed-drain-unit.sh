#!/usr/bin/env bash
# No Docker: replay process snapshots at the disposable seed drain boundary.
set -euo pipefail
cd "$(dirname "$0")/../.."
source infra/tests/suspended-seed-drain.sh

snapshot=$(mktemp "${TMPDIR:-/tmp}/gc-seed-drain.XXXXXXXX")
trap 'rm -f -- "$snapshot"' EXIT
poll='65096 gc /usr/local/bin/gc nudge poll --city /factory/city --session pilot-implementer-ff-wisp-gsb ff-wisp-gsb'
sleep() { [[ $* == 2 ]]; }
fake_top() {
    calls=$((calls+1))
    case $scenario in
        lingering) printf '%s\n' "$poll" ;;
        drains) if ((calls == 1)); then printf '%s\n' "$poll"; fi ;;
        clean) printf '%s\n' '2 gc /usr/local/bin/gc start' ;;
        worker) printf '%s\n' "$poll" '24 bash /opt/factory/pilot-workflow/cursor-guard' ;;
        inspection_failed) return 9 ;;
    esac
}
check() {
    local scenario=$1 expected_status=$2 expected_calls=$3 calls=0 status=0
    wait_for_seed_nudge_drain "$snapshot" 3 fake_top 2>/dev/null || status=$?
    if [[ $status != "$expected_status" || $calls != "$expected_calls" ]]; then
        printf 'FAIL %s: status %s, snapshots %s (expected %s, %s)\n' \
            "$scenario" "$status" "$calls" "$expected_status" "$expected_calls" >&2
        exit 1
    fi
}
check drains 0 2
check lingering 1 3
check clean 0 1
check worker 1 1
check inspection_failed 1 1
printf 'PASS 5 suspended seed drain cases\n'
