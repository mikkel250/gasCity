# Source from the repository root. These checks never change controller state.
# shellcheck source=infra/option-c/suspended-event-audit.sh
source infra/option-c/suspended-event-audit.sh

rollout_match_store() {
    local baseline=$1 current=$2 expected got
    local query='def receipt:
        keys==["check","closed_beads","roots","sessions","sha256"] and
        .check=="full-store" and (.sha256|type=="string" and test("^[0-9a-f]{64}$")) and
        all(.closed_beads,.roots,.sessions; type=="number" and .>=0 and floor==.) and .roots<=.closed_beads;
      if length==1 and (.[0]|receipt) then .[0] else error("invalid full-store comparison") end'
    expected=$(jq -cesS "map(select(.check==\"full-store\")) | $query" "$baseline") || return 1
    got=$(jq -cesS "$query" "$current") || return 1
    [[ $got == "$expected" ]] || { printf '%s\n' 'full store differs from frozen baseline' >&2; return 1; }
}

rollout_event_range() {
    local mode=$1 anchor=$2 head=$3 previous=$4 projection=$5 last lines
    [[ -s $previous ]] || return 1
    last=$(suspended_event_range "$mode" "$anchor" "$head" "$projection") || return 1
    lines=$(wc -l < "$previous" | tr -d '[:space:]') || return 1
    [[ $lines =~ ^[1-9][0-9]*$ ]] || return 1
    cmp -s "$previous" <(head -n "$lines" "$projection") || {
        printf '%s\n' 'retained journal projection changed' >&2; return 1;
    }
    printf '%s\n' "$last"
}

rollout_ready() {
    local context=$1 cid=$2 limit=$3 state http remaining doctor
    [[ $cid =~ ^[0-9a-f]{64}$ && $limit =~ ^[1-9][0-9]{0,2}$ ]] && ((limit <= 180)) || return 2
    local deadline=$((SECONDS + limit))
    while (( (remaining = deadline - SECONDS) > 0 )); do
        state=$(timeout -k 2 "$remaining" docker --context "$context" inspect \
            --format '{{.State.Status}}/{{with index .State "Health"}}{{.Status}}{{else}}missing{{end}}' "$cid") || return 1
        case $state in
            running/healthy)
                remaining=$((deadline - SECONDS))
                ((remaining > 0)) || return 1
                http=$(timeout -k 2 "$remaining" docker --context "$context" exec "$cid" \
                    curl -fsS --max-time 2 -o /dev/null -w '%{http_code}' \
                    http://127.0.0.1:8372/v0/city/first-factory/status) || return 1
                [[ $http == 200 ]] || return 1
                # Bound both the host attach and the command in the container.
                doctor=$(timeout -k 2 32 docker --context "$context" exec -w /factory/city "$cid" \
                    /usr/bin/timeout -k 2 30 gc doctor --check config-valid,config-refs,config-semantics,controller --json) || return 1
                jq -es 'length==1 and (.[0] | .ok==true and .passed==4 and .warned==0 and .failed==0 and .fixed==0
                    and ([.results[].name] | sort)==["config-refs","config-semantics","config-valid","controller"]
                    and all(.results[]; .status=="ok"))' <<< "$doctor" >/dev/null || {
                    printf '%s\n' 'doctor did not report all four required checks passing' >&2; return 1;
                }
                printf '{"http":200,"doctor":%s}\n' "$doctor"
                return 0 ;;
            running/starting|running/unhealthy) sleep 1 ;;
            *) printf 'controller not running with a healthcheck: %s\n' "$state" >&2; return 1 ;;
        esac
    done
    printf 'controller did not become healthy within %s seconds\n' "$limit" >&2
    return 1
}
