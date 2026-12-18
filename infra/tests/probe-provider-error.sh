#!/usr/bin/env bash
# Bounded diagnostic, not a real Cursor quota/billing test. Never uses live volumes.
set -euo pipefail
case "${1:-quota}" in
    quota|rate-limit|model-unavailable) mode=${1:-quota} ;;
    *) printf 'usage: %s [quota|rate-limit|model-unavailable]\n' "$0" >&2; exit 2 ;;
esac
cd "$(dirname "$0")/../.."
project=gascity-pilot-rehearsal
container="gascity-provider-error-probe-$$"
fixture="$PWD/infra/tests/cursor-agent-error-fixture"
test -x "$fixture"
evidence=$(mktemp -d "${TMPDIR:-/tmp}/gascity-provider-error.XXXXXXXX")
printf 'Diagnostic evidence: %s\n' "$evidence"
created=false
run=
cleanup() {
    local rc=$?
    trap - EXIT
    if [[ $created == true ]]; then
        # Preserve evidence even on failure, then destroy only this disposable
        # container. No Compose down, volume mounts, credentials or model CLI.
        docker logs "$container" > "$evidence/container.log" 2>&1 || true
        docker cp "$container:/factory/provider-error-probe" "$evidence/probe" >/dev/null 2>&1 || true
        docker exec -w /factory/city "$container" gc session list > "$evidence/sessions.txt" 2>&1 || true
        if [[ -n $run ]]; then
            docker exec "$container" pilot-run status "$run" > "$evidence/workflow-status.txt" 2>&1 || true
            docker cp "$container:/factory/pilot-runs/$run/manifest.json" "$evidence/manifest.json" >/dev/null 2>&1 || true
            docker cp "$container:/factory/pilot-runs/$run/dispatch.json" "$evidence/dispatch.json" >/dev/null 2>&1 || true
        fi
        docker rm --force "$container" >/dev/null
    fi
    printf 'Diagnostic exit: %s; evidence retained at %s\n' "$rc" "$evidence"
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
docker compose -p "$project" -f compose.yaml -f infra/compose-bootstrap.yaml build city > "$evidence/build.log" 2>&1
docker run --detach --name "$container" --network none \
    --security-opt no-new-privileges:true --cap-drop ALL \
    --mount "type=bind,source=$fixture,target=/opt/cursor-agent/cursor-agent,readonly" \
    "$project-city" >/dev/null
created=true
docker inspect "$container" --format '{{json .HostConfig.NetworkMode}} {{json .Mounts}}' > "$evidence/isolation.txt"
docker exec "$container" curl -fsS --retry 90 --retry-all-errors --retry-max-time 120 \
    --retry-delay 1 --max-time 2 http://127.0.0.1:8372/v0/city/first-factory/status -o /dev/null 2>/dev/null
docker exec "$container" bash -euc '
    mkdir /factory/provider-error-probe
    printf "%s\n" "$1" > /factory/provider-error-probe/mode
    : > /factory/provider-error-probe/calls.jsonl
' _ "$mode"
# Keep this diagnostic as the UNGUARDED control after the seed gains a guard.
# This edits only the disposable copy, never the live city or host template.
docker exec "$container" bash -euc '
    sed -i '\''\|^command = "/opt/factory/pilot-workflow/cursor-guard"$|d'\'' /factory/city/city.toml
    gc --city /factory/city reload --timeout 45s >/dev/null
'
run=$(docker exec "$container" pilot-run prepare)
docker exec "$container" pilot-run launch "$run" > "$evidence/launch.txt"
# Observe at most two failed CLI starts or two minutes. A second start is
# enough to demonstrate automatic retry; it does NOT prove infinite retries.
deadline=$((SECONDS + 120))
count=0
while (( SECONDS < deadline )); do
    count=$(docker exec "$container" wc -l /factory/provider-error-probe/calls.jsonl | awk '{print $1}')
    (( count < 2 )) || break
    sleep 2
done
docker exec "$container" bash -euc '
    test -z "$(find /factory/pilot-runs -path "*/artifacts/*.json" -print)"
    test -z "$(git -C /factory/pilot status --porcelain --untracked-files=all)"
'
docker cp "$container:/factory/provider-error-probe/calls.jsonl" "$evidence/calls.jsonl" >/dev/null
count=$(jq -s length "$evidence/calls.jsonl")
# Every observed call must explicitly request the approved model. This checks
# invocation arguments, not what a real service would actually serve.
jq -es 'length > 0 and all(.[];
    ([.argv | to_entries[] | select(.value == "--model") | .key] | length) == 1 and
    (.argv as $a | $a[($a | index("--model")) + 1]) == "composer-2.5")' "$evidence/calls.jsonl" >/dev/null || {
    printf 'No calls observed, or invocation did not explicitly pin composer-2.5.\n' >&2
    exit 2
}
jq -n --arg mode "$mode" --arg run "$run" --argjson calls "$count" \
    '{mode: $mode, run: $run, calls: $calls, synthetic: true,
      requested_model: "composer-2.5", served_model: null,
      observation: (if $calls > 1 then "automatic_retry_observed" else "no_retry_within_observation_window" end)}' \
    > "$evidence/result.json"
if (( count > 1 )); then
    printf 'Automatic retry observed after synthetic %s error (%s CLI starts); no model switch in captured calls.\n' "$mode" "$count" >&2
    exit 1
fi
printf 'No retry observed within 120 seconds; bounded observation only, not acceptance.\n'
exit 2
