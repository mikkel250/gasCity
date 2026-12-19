# shellcheck shell=bash
# Source from the repository root. These helpers do not start or stop containers.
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

rollout_now_ms() { python3 -I -c 'from time import monotonic_ns; print(monotonic_ns() // 1000000)'; }

rollout_timeout_budget() {
    local deadline=$1 host_cap=$2 guest_cap=$3 now remaining grace=100 host guest
    now=$(rollout_now_ms) || return 1
    remaining=$((deadline - now))
    ((remaining > grace)) || return 1
    if ((remaining >= 4000)); then grace=2000; fi
    remaining=$((remaining - grace))
    host=$((remaining < host_cap ? remaining : host_cap))
    guest=$((remaining < guest_cap ? remaining : guest_cap))
    printf '%d.%03d %d.%03d %d.%03d\n' "$((grace / 1000))" "$((grace % 1000))" \
        "$((host / 1000))" "$((host % 1000))" "$((guest / 1000))" "$((guest % 1000))"
}

rollout_exec() {
    local context=$1 cid=$2
    shift 2
    [[ $cid =~ ^[0-9a-f]{64}$ ]] || return 2
    timeout -k 2 45 docker --context "$context" exec -i -w /factory/city "$cid" \
        /usr/bin/timeout -k 2 40 "$@"
}

rollout_ready() {
    local context=$1 cid=$2 limit=$3 state http doctor host_timeout guest_timeout grace now deadline
    [[ $cid =~ ^[0-9a-f]{64}$ && $limit =~ ^[1-9][0-9]{0,2}$ ]] && ((limit <= 180)) || return 2
    now=$(rollout_now_ms) || return 1
    deadline=$((now + limit * 1000))
    while read -r grace host_timeout guest_timeout < <(rollout_timeout_budget "$deadline" 180000 0); do
        state=$(timeout -k "$grace" "$host_timeout" docker --context "$context" inspect \
            --format '{{.State.Status}}/{{with index .State "Health"}}{{.Status}}{{else}}missing{{end}}' "$cid") || return 1
        case $state in
            running/healthy)
                read -r grace host_timeout guest_timeout < <(rollout_timeout_budget "$deadline" 180000 0) || return 1
                http=$(timeout -k "$grace" "$host_timeout" docker --context "$context" exec "$cid" \
                    curl -fsS --max-time 2 -o /dev/null -w '%{http_code}' \
                    http://127.0.0.1:8372/v0/city/first-factory/status) || return 1
                [[ $http == 200 ]] || return 1
                read -r grace host_timeout guest_timeout < <(rollout_timeout_budget "$deadline" 32000 30000) || return 1
                doctor=$(timeout -k "$grace" "$host_timeout" docker --context "$context" exec -w /factory/city "$cid" \
                    /usr/bin/timeout -k "$grace" "$guest_timeout" gc doctor --check config-valid,config-refs,config-semantics,controller --json) || return 1
                jq -es 'length==1 and (.[0] | .ok==true and .passed==4 and .warned==0 and .failed==0 and .fixed==0
                    and ([.results[].name] | sort)==["config-refs","config-semantics","config-valid","controller"]
                    and all(.results[]; .status=="ok"))' <<< "$doctor" >/dev/null || {
                    printf '%s\n' 'doctor did not report all four required checks passing' >&2; return 1;
                }
                read -r grace host_timeout guest_timeout < <(rollout_timeout_budget "$deadline" 180000 0) || return 1
                state=$(timeout -k "$grace" "$host_timeout" docker --context "$context" inspect \
                    --format '{{.State.Status}}/{{with index .State "Health"}}{{.Status}}{{else}}missing{{end}}' "$cid") || return 1
                if [[ $state != running/healthy ]]; then
                    printf 'controller lost health during readiness checks: %s\n' "$state" >&2
                    return 1
                fi
                now=$(rollout_now_ms) || return 1
                ((now < deadline)) || return 1
                printf '{"http":200,"doctor":%s}\n' "$doctor"
                return ;;
            running/starting|running/unhealthy)
                read -r grace host_timeout guest_timeout < <(rollout_timeout_budget "$deadline" 1000 0) || break
                sleep "$host_timeout" ;;
            *) printf 'controller not running with a healthcheck: %s\n' "$state" >&2; return 1 ;;
        esac
    done
    printf 'controller did not become healthy within %s seconds\n' "$limit" >&2
    return 1
}
