#!/usr/bin/env bash
# No Docker or city data: exercise the same jq filters used by the rollout.
set -euo pipefail
cd "$(dirname "$0")/../.."
source infra/option-c/suspended-event-audit.sh

project() {
    python3 -I infra/option-c/suspended-event-project.py "$1" -
}
gate() {
    jq -es --arg mode "$1" --argjson start "$2" --argjson observed_head "$3" \
        -f infra/option-c/suspended-event-range.jq
}
check_range() {
    local mode=$1 start=$2 observed_head=$3
    project "$start" | gate "$mode" "$start" "$observed_head"
}
count=0
accept() {
    local label=$1 want=$2 events=$3 got
    shift 3
    if ! got=$(printf '%s' "$events" | "$@") || [[ $got != "$want" ]]; then
        printf 'FAIL %s: expected %s, got %s\n' "$label" "$want" "$got" >&2
        exit 1
    fi
    count=$((count+1))
}
reject() {
    local label=$1 events=$2
    shift 2
    if printf '%s' "$events" | "$@" >/dev/null 2>&1; then
        printf 'FAIL %s: expected refusal\n' "$label" >&2
        exit 1
    fi
    count=$((count+1))
}

anchor='{"seq":10,"type":"historical.type"}'
a='{"seq":11,"type":"controller.started"}'
b='{"seq":12,"type":"storage.binding.not_configured"}'
unknown='{"seq":11,"type":"future.unclassified"}'
later_unknown='{"seq":13,"type":"future.unclassified"}'
worker='{"seq":11,"type":"session.started"}'
# The two redacted startup records from the failed live preflight.
observed='{"seq":12012,"type":"storage.binding.not_configured"}
{"seq":12013,"type":"controller.started"}'

accept projection-redacts-payload "$a" '{"seq":11,"type":"controller.started","payload":"discard me"}' project 10
reject running-rejects-tail-past-observed-head "$a"$'\n'"$b"$'\n'"$later_unknown" check_range running 10 12
accept observed-startup-events 12013 "$observed"$'\n' check_range running 12011 12013
stopped_projected='{"seq":12011,"type":"controller.started"}'
stopped_projected+=$'\n'"$observed"
accept projected-rows-reredact-stopped-range 12013 "$stopped_projected" check_range stopped 12011 12013
accept running-empty-interval 10 '' check_range running 10 10
reject malformed-joined-json-lines "$anchor $a" check_range stopped 10 11
reject malformed-leading-zero "$anchor"$'\n''{"seq":011,"type":"controller.started"}' check_range stopped 10 11
reject malformed-duplicate-type "$anchor"$'\n''{"seq":11,"type":"worker.operation","type":"controller.started"}' check_range stopped 10 11
reject malformed-non-json-constant "$anchor"$'\n''{"seq":11,"type":"controller.started","payload":NaN}' check_range stopped 10 11
reject malformed-blank-line "$anchor"$'\n\n'"$a" check_range stopped 10 11
reject running-unknown-type "$unknown" check_range running 10 11
reject running-worker-event "$worker" check_range running 10 11
reject running-gap "$b" check_range running 10 12
reject running-missing-tail "$a" check_range running 10 12
reject running-duplicate "$a"$'\n'"$a" check_range running 10 11
reject running-reversed-events "$b"$'\n'"$a" check_range running 10 12
reject running-reversed-bounds "$a" check_range running 11 10
reject running-fractional-bound "$a" check_range running 10 11.5
reject malformed-outside-window '{"seq":"9","type":"controller.started"}'$'\n'"$a" check_range running 10 11
reject malformed-before-valid-empty-window '{"seq":"9","type":"controller.started"}' check_range running 10 10
reject fractional-sequence '{"seq":10.5,"type":"controller.started"}'$'\n'"$a" check_range running 10 11
reject sequence-outside-exact-jq-range '{"seq":9007199254740992,"type":"controller.started"}' project 10
reject bounds-outside-exact-jq-range '' gate running 9007199254740992 9007199254740992
reject missing-sequence '{"type":"controller.started"}'$'\n'"$a" check_range running 10 11
reject missing-event-type '{"seq":11}' check_range running 10 11
reject malformed-json "$a"$'\n''{"seq":11' check_range running 10 11
reject malformed-retained-projection '{"seq":"9","type":"controller.started"}'$'\n'"$a" gate running 10 11
reject retained-projection-rewound-below-start "$anchor"$'\n''{"seq":9,"type":"session.started"}'$'\n'"$a" gate stopped 10 11
accept stopped-valid-tail 12 "$anchor"$'\n'"$a"$'\n'"$b" check_range stopped 10 11
accept stopped-empty-interval 10 "$anchor" check_range stopped 10 10
reject stopped-lost-anchor "$a"$'\n'"$b" check_range stopped 10 11
reject stopped-duplicate-anchor "$anchor"$'\n'"$anchor"$'\n'"$a" check_range stopped 10 11
reject stopped-tail-behind-api "$anchor"$'\n'"$a" check_range stopped 10 12
reject stopped-out-of-order-tail "$anchor"$'\n'"$b"$'\n'"$a" check_range stopped 10 11
reject stopped-tail-rewound-below-anchor "$anchor"$'\n'"$a"$'\n''{"seq":9,"type":"session.started"}' check_range stopped 10 11
reject stopped-classifies-through-journal-tail "$anchor"$'\n'"$a"$'\n'"$b"$'\n'"$later_unknown" check_range stopped 10 12

scratch=$(mktemp -d "${TMPDIR:-/tmp}/gc-event-unit.XXXXXXXX")
trap 'rm -f "$scratch/events.jsonl" "$scratch/running.jsonl" "$scratch/event-gates.txt"; rmdir "$scratch"' EXIT
index=$scratch/event-gates.txt
records=$scratch/events.jsonl
running=$scratch/running.jsonl
printf '%s\n' "$anchor" "$a" "$b" > "$records"
printf '%s\n' "$a" > "$running"
reject audit-index-write-failure '' record_suspended_event_range "$scratch" stopped 10 11 "$records"
accept audit-records-stopped-end 12 '' record_suspended_event_range "$index" stopped 10 11 "$records"
reject audit-refuses-missing-complete-row '' audit_suspended_event_ranges "$index" "stopped:$records" "running:$running"
accept audit-records-running-end 11 '' record_suspended_event_range "$index" running 10 11 "$running"
accept audit-replays-original-mode-and-bounds '' '' audit_suspended_event_ranges "$index" "stopped:$records" "running:$running"
reject audit-refuses-unexpected-row '' audit_suspended_event_ranges "$index" "stopped:$records"
reject audit-refuses-wrong-mode '' audit_suspended_event_ranges "$index" "running:$records" "running:$running"
printf '%s\n' "$anchor" '{"seq":11,"type":"worker.operation","type":"controller.started"}' "$b" > "$records"
reject audit-refuses-malformed-retained-record '' audit_suspended_event_ranges "$index" "stopped:$records" "running:$running"
reject range-refuses-malformed-even-at-empty-head '' suspended_event_range running 10 10 "$records"
printf '%s\n' "$a" "$b" > "$records"
reject audit-refuses-missing-stopped-anchor '' audit_suspended_event_ranges "$index" "stopped:$records" "running:$running"
printf '%s\n' "$anchor" "$a" > "$records"
reject audit-refuses-altered-stopped-end '' audit_suspended_event_ranges "$index" "stopped:$records" "running:$running"

printf 'PASS %s suspended-event cases (%s)\n' "$count" "$(jq --version)"
