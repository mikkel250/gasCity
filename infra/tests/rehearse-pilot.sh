#!/usr/bin/env bash
set -euo pipefail

case "${1:-gates}" in
    gates|restart|catalog|isolation) suite=${1:-gates} ;;
    *) printf 'usage: %s [gates|restart|catalog|isolation]\n' "$0" >&2; exit 2 ;;
esac
cd "$(dirname "$0")/../.."
project=gascity-pilot-rehearsal
container="gascity-pilot-rehearsal-$$"
fixture="$PWD/infra/tests/cursor-agent-pilot-fixture"
test -x "$fixture"
docker compose -p "$project" -f compose.yaml -f infra/compose-bootstrap.yaml build city
docker run --detach --name "$container" --network none \
    --security-opt no-new-privileges:true --cap-drop ALL \
    --mount "type=bind,source=$fixture,target=/opt/cursor-agent/cursor-agent,readonly" \
    "$project-city" >/dev/null
trap 'docker rm --force "$container" >/dev/null' EXIT
wait_for_city() {
    docker exec "$container" curl -fsS --retry 90 --retry-all-errors --retry-max-time 120 \
        --retry-delay 1 --max-time 2 http://127.0.0.1:8372/v0/city/first-factory/status -o /dev/null 2>/dev/null ||
        { docker logs --since 2m "$container" >&2; return 1; }
}
wait_for_city
docker exec -w /factory/pilot "$container" sh -ec '
    git ls-files --error-unmatch -- .gitignore .beads/config.yaml >/dev/null
    rc=0; git check-ignore -q --no-index -- .beads/config.yaml || rc=$?
    test "$rc" -eq 1
    git check-ignore -q --no-index -- .beads/local-state-probe
    git merge-base --is-ancestor "$(jq -er .base /opt/factory/pilot-workflow/catalog-v1.json)" HEAD
'
docker exec -w /factory/pilot "$container" go test -count=1 ./...
docker exec "$container" pilot-run install-config >/dev/null

run_case() {
    local mode=$1 expected=$2 run root deadline state
    shift 2
    run=$(docker exec "$container" pilot-run prepare "$@")
    last_run=$run
    # Inspect both worktrees before any role or gate can touch them.
    docker exec "$container" bash -euc '
        dir=/factory/pilot-runs/$1
        base=$(jq -er .base "$dir/manifest.json")
        for role in tests implementation; do
            test "$(git -C "$dir/$role" rev-parse HEAD)" = "$base"
            test -z "$(git -C "$dir/$role" status --porcelain --untracked-files=all)"
        done
    ' _ "$run"
    printf '%s\n' "$mode" | docker exec -i "$container" tee "/factory/pilot-runs/$run/rehearsal-case" >/dev/null
    docker exec "$container" pilot-run launch "$run"
    root=$(docker exec "$container" jq -er .workflow_id "/factory/pilot-runs/$run/dispatch.json")
    if [[ $mode == restart-claimed ]]; then
        deadline=$((SECONDS + 180))
        until docker exec "$container" test -d "/factory/pilot-runs/$run/artifacts/first-claim"; do
            (( SECONDS < deadline )) || { docker exec "$container" pilot-run status "$run"; return 1; }
            sleep 2
        done
        docker restart --timeout 10 "$container" >/dev/null
        wait_for_city
        if docker exec "$container" pilot-run launch "$run"; then
            printf 'restart permitted a duplicate launch: %s\n' "$run" >&2
            return 1
        fi
    fi
    deadline=$((SECONDS + 180))
    state=
    while ((SECONDS < deadline)); do
        state=$(docker exec -w /factory/city "$container" bash -o pipefail -c \
            'gc bd show "$1" --json | jq -r '\''.[0] | select(.status == "closed") | .metadata["gc.outcome"]'\''' _ "$root")
        [[ -z $state ]] || break
        sleep 3
    done
    docker exec "$container" pilot-run status "$run"
    [[ $state == "$expected" ]] || { docker logs --since 3m "$container"; return 1; }
    docker exec "$container" bash -euc '
        cd "/factory/pilot-runs/$1/artifacts"
        case "$2" in
            good)
                jq -es "length == 2 and all(.[]; .result == \"pass\")" red.json green.json >/dev/null
                test "$(wc -l < fixture-claims)" -eq 2
                ;;
            red-bad)
                jq -e ".result == \"fail\"" red.json >/dev/null
                test "$(wc -l < fixture-claims)" -eq 1
                test ! -e green.json
                ;;
            scope-bad|out-of-scope-bad)
                jq -e ".result == \"pass\"" red.json >/dev/null
                jq -e ".result == \"fail\" and .reason == \"the only permitted change is main.go\"" green.json >/dev/null
                test "$(wc -l < fixture-claims)" -eq 2
                red=$(jq -er .commit red.json)
                if [[ $2 == scope-bad ]]; then
                    expected=$(printf "main.go\nmain_test.go")
                else
                    expected=$(printf "main.go\noutside-scope.txt")
                    git -C ../implementation diff --exit-code "$red" HEAD -- main_test.go
                fi
                test "$(git -C ../implementation diff --name-only "$red" HEAD)" = "$expected"
                ;;
            oracle-bad)
                jq -e ".result == \"fail\" and (.reason | contains(\"independent CLI check\"))" green.json >/dev/null
                ;;
            suite-bad)
                jq -e ".result == \"pass\"" red.json >/dev/null
                jq -e ".result == \"fail\" and .reason == \"Go test suite failed\"" green.json >/dev/null
                jq -es "any(.[]; .Action == \"fail\" and .Test == \"TestSurroundingWhitespace\")" green-test.jsonl >/dev/null
                ;;
            restart-claimed)
                jq -es "length == 2 and all(.[]; .result == \"pass\")" red.json green.json >/dev/null
                test "$(sort -u fixture-claims | wc -l)" -eq 2
                ;;
        esac
    ' _ "$run" "$mode"
    if [[ $expected == pass ]]; then
        docker exec "$container" pilot-run review "$run" >/dev/null
    elif docker exec "$container" pilot-run review "$run" >/dev/null 2>&1; then
        printf 'failed run was incorrectly reviewable: %s\n' "$run" >&2
        return 1
    fi
}

if [[ $suite == isolation ]]; then
    main_before=$(docker exec -w /factory/pilot "$container" git rev-parse refs/heads/main)
    run_case scope-bad fail "$main_before"
    failed_tests=$last_run
    run_case out-of-scope-bad fail "$main_before"
    failed_other=$last_run
    # Preserve failed commits and deliberately leave additional dirty/untracked
    # residue. A later prepare must isolate it, not clean or reuse either run.
    docker exec "$container" bash -euc '
        for run in "$@"; do
            dir=/factory/pilot-runs/$run/implementation
            printf "\n// Retained failed-run residue.\n" >> "$dir/main.go"
            printf "%s\n" "$run" > "$dir/failed-run-residue.txt"
        done
    ' _ "$failed_tests" "$failed_other"
    run_case good pass "$main_before"
    passed=$last_run
    docker exec "$container" bash -euc '
        cd /factory/pilot-runs
        base=$1; failed_tests=$2; failed_other=$3; passed=$4
        green=$(jq -er .commit "$passed/artifacts/green.json")
        for run in "$failed_tests" "$failed_other"; do
            failed_commit=$(git -C "$run/implementation" rev-parse HEAD)
            rc=0
            git -C /factory/pilot merge-base --is-ancestor "$failed_commit" "$green" || rc=$?
            test "$rc" -eq 1
            # The later run did not delete or modify the diagnostic residue.
            test "$(<"$run/implementation/failed-run-residue.txt")" = "$run"
            grep -Fx "// Retained failed-run residue." "$run/implementation/main.go"
            test -n "$(git -C "$run/implementation" status --porcelain)"
        done
        for role in tests implementation; do
            test ! -e "$passed/$role/outside-scope.txt"
            test ! -e "$passed/$role/failed-run-residue.txt"
        done
        test "$(git -C /factory/pilot rev-parse refs/heads/main)" = "$base"
        test -z "$(git -C /factory/pilot status --porcelain --untracked-files=all)"
        test "$(git -C /factory/pilot diff --name-only "$base" "$green")" = "$(printf "main.go\nmain_test.go")"
        jq -es --arg base "$base" '"'"'length == 3 and all(.[]; .base == $base) and
            (map(.config_sha256) | unique | length) == 1 and
            (map(.profile) | unique) == ["composer-pilot-v1"]'"'"' \
            "$failed_tests/manifest.json" "$failed_other/manifest.json" "$passed/manifest.json" >/dev/null
        printf "Isolation evidence: test-edit=%s out-of-scope=%s clean-successor=%s base=%s\n" \
            "$failed_tests" "$failed_other" "$passed" "$base"
    ' _ "$main_before" "$failed_tests" "$failed_other" "$passed"
    printf '%s\n' 'Scope and failed-run isolation rehearsal passed (three runs; no model calls).'
    exit 0
elif [[ $suite == catalog ]]; then
    for task in whitespace help quiet; do
        run_case good pass --task "$task"
    done
    docker exec "$container" bash -euc '
        jq -es --arg base "$(jq -er .base /opt/factory/pilot-workflow/catalog-v1.json)" \
            "(map(.task)|sort) == [\"help\",\"quiet\",\"whitespace\"] and all(.[]; .base == \$base) and (map(.config_sha256)|unique|length) == 1" \
            /factory/pilot-runs/run-*/manifest.json >/dev/null
    '
    for task in help quiet; do
        run_case oracle-bad fail --task "$task"
    done
    printf '%s\n' 'Frozen catalog workload passed (three tasks, two held-out failures; no model calls).'
    exit 0
elif [[ $suite == restart ]]; then
    run_case restart-claimed pass
    printf '%s\n' 'Claimed-stage restart rehearsal passed (no second launch or model calls).'
    exit 0
fi
run_case good pass
run_case red-bad fail
run_case scope-bad fail
run_case oracle-bad fail
run_case suite-bad fail
docker exec -w /factory/pilot "$container" git diff --exit-code HEAD
printf '%s\n' 'Pilot rehearsal passed (positive path and four blocked paths; no model calls).'
