# shellcheck shell=bash
# Source from the repository root. The audit index retains each original
# gate invocation so stopped evidence cannot be rechecked as a running range.
suspended_event_range() (
    local mode=$1 start=$2 head=$3 file=$4 verified
    set -o pipefail
    # Revalidate retained files as physical lines before jq can normalize them.
    verified=$(python3 -I infra/option-c/suspended-event-project.py 0 "$file" |
        jq -es --arg mode "$mode" --argjson start "$start" --argjson observed_head "$head" \
            -f infra/option-c/suspended-event-range.jq) || return 1
    printf '%s\n' "$verified"
)

record_suspended_event_range() {
    local index=$1 mode=$2 start=$3 head=$4 file=$5 last_seq
    last_seq=$(suspended_event_range "$mode" "$start" "$head" "$file") || return 1
    printf '%s\t%s\t%s\t%s\t%s\n' "$mode" "$start" "$head" "$last_seq" "$file" >> "$index" || return 1
    printf '%s\n' "$last_seq"
}

audit_suspended_event_ranges() {
    local index=$1 mode start head last_seq file verified
    shift
    [[ -s $index && $# -gt 0 ]] || return 1
    while IFS=$'\t' read -r mode start head last_seq file || [[ -n $mode ]]; do
        [[ $# -gt 0 && "$mode:$file" == "$1" ]] ||
            { printf 'unexpected retained observation: %s:%s\n' "$mode" "$file" >&2; return 1; }
        [[ $start =~ ^[0-9]+$ && $head =~ ^[0-9]+$ && $last_seq =~ ^[0-9]+$ && -f $file ]] ||
            { printf 'retained journal is incomplete: %s\n' "$file" >&2; return 1; }
        verified=$(suspended_event_range "$mode" "$start" "$head" "$file") && [[ $verified == "$last_seq" ]] ||
            { printf 'retained events rejected: %s\n' "$file" >&2; return 1; }
        shift
    done < "$index" || return 1
    if (($#)); then printf 'missing retained observation: %s\n' "$1" >&2; return 1; fi
}
