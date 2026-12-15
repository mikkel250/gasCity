#!/usr/bin/env bash
# No Docker access: use a fake docker process for the readiness deadline.
set -euo pipefail
cd "$(dirname "$0")/../.."
source infra/operator/suspended-rollout-checks.sh
work=$(mktemp -d "${TMPDIR:-/tmp}/gc-operator-checks.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT

printf '%s\n' '{"seq":10,"type":"controller.started"}' > "$work/previous"
printf '%s\n' '{"seq":10,"type":"controller.started"}' '{"seq":11,"type":"storage.binding.not_configured"}' > "$work/new"
[[ $(rollout_event_range running 10 11 "$work/previous" "$work/new") == 11 ]]
printf '%s\n' '{"seq":10,"type":"storage.binding.not_configured"}' '{"seq":11,"type":"storage.binding.not_configured"}' > "$work/changed"
if rollout_event_range running 10 11 "$work/previous" "$work/changed" > "$work/out" 2> "$work/err"; then
    echo 'accepted a rewritten retained event with an allowed type' >&2; exit 1
fi
grep -Fxq 'retained journal projection changed' "$work/err"

fake_docker='#!/usr/bin/env bash
[[ "$1" == --context && "$2" == fixture && "$3" == inspect ]] || exit 99
printf "%s\n" running/starting'
printf '%s\n' "$fake_docker" > "$work/docker"
chmod +x "$work/docker"
cid=$(printf '%064d' 1)
if PATH="$work:$PATH" rollout_ready fixture "$cid" 1 > "$work/out" 2> "$work/err"; then
    echo 'accepted controller that did not become healthy' >&2; exit 1
fi
grep -Fxq 'controller did not become healthy within 1 seconds' "$work/err"

fake_docker='#!/usr/bin/env bash
[[ "$1" == --context && "$2" == fixture ]] || exit 99
case "$3:$4" in
    inspect:--format) printf "%s\n" running/healthy ;;
    exec:-w) printf "%s\n" '\''{"ok":true,"passed":3,"warned":0,"failed":0,"fixed":0,"results":[{"name":"config-valid","status":"ok"},{"name":"config-refs","status":"ok"},{"name":"controller","status":"ok"}]}'\'' ;;
    exec:*) printf 200 ;;
    *) exit 99 ;;
esac'
printf '%s\n' "$fake_docker" > "$work/docker"
if PATH="$work:$PATH" rollout_ready fixture "$cid" 5 > "$work/out" 2> "$work/err"; then
    echo 'accepted incomplete doctor report with exit 0' >&2; exit 1
fi
grep -Fxq 'doctor did not report all four required checks passing' "$work/err"

# Drive the clock independently of the mocked timeout and Docker processes.
rollout_now_ms() { printf '%s\n' "$(<"$work/clock")"; }
timeout() {
    if [[ $7 == exec && $8 == "$cid" ]]; then printf '%s\n' "$http_end" > "$work/clock"; fi
    if [[ $7 == exec && $8 == -w ]]; then
        if [[ -n ${doctor_end-} ]]; then printf '%s\n' "$doctor_end" > "$work/clock"; fi
        if [[ ${flip_health:-0} == 1 ]]; then touch "$work/unhealthy"; fi
    fi
    printf '%s\n' "$*" >> "$work/calls"
    "${@:4}"
}
printf '%s\n' '#!/usr/bin/env bash' 'case "$3:$4" in
    inspect:--format) if [[ -e ${HEALTH_MARKER:-/dev/null.invalid} ]]; then echo running/unhealthy; else echo running/healthy; fi ;;
    exec:-w) echo '\''{"ok":true,"passed":4,"warned":0,"failed":0,"fixed":0,"results":[{"name":"config-valid","status":"ok"},{"name":"config-refs","status":"ok"},{"name":"config-semantics","status":"ok"},{"name":"controller","status":"ok"}]}'\'' ;;
    exec:*) echo 200 ;;
    *) exit 99 ;;
esac' > "$work/docker"
echo 0 > "$work/clock"
if http_end=1000 PATH="$work:$PATH" rollout_ready fixture "$cid" 1 > "$work/out"; then
    echo 'accepted readiness after the HTTP check exhausted its budget' >&2; exit 1
fi
if grep -Fq 'exec -w' "$work/calls"; then
    echo 'started doctor after the HTTP check exhausted its budget' >&2; exit 1
fi

for http_end in 600 1700; do
    echo 0 > "$work/clock"
    : > "$work/calls"
    PATH="$work:$PATH" rollout_ready fixture "$cid" 2 > "$work/out"
    jq -e '.http == 200 and .doctor.passed == 4' "$work/out" >/dev/null
    awk -v budget_ms="$((2000 - http_end))" '/exec -w/ {
        seen++; if ($3 <= 0 || $14 <= 0 || (($2 + $3) * 1000) > budget_ms + .01 ||
            (($13 + $14) * 1000) > budget_ms + .01) exit 1
    } END { if (seen != 1) exit 1 }' "$work/calls"
done

# Even a valid doctor response must not publish readiness after the deadline.
echo 0 > "$work/clock"
: > "$work/calls"
if http_end=1700 doctor_end=2100 PATH="$work:$PATH" rollout_ready fixture "$cid" 2 > "$work/out"; then
    echo 'accepted a complete doctor report after the deadline' >&2; exit 1
fi
grep -Fq 'exec -w' "$work/calls"
[[ ! -s $work/out ]]

echo 0 > "$work/clock"
if flip_health=1 HEALTH_MARKER="$work/unhealthy" PATH="$work:$PATH" rollout_ready fixture "$cid" 2 > "$work/out"; then
    echo 'accepted a controller that became unhealthy during doctor' >&2; exit 1
fi
[[ ! -s $work/out ]]

# A closed output descriptor makes printf fail on macOS as well as Linux.
echo 0 > "$work/clock"
if PATH="$work:$PATH" rollout_ready fixture "$cid" 2 >&- 2> "$work/err"; then
    echo 'accepted readiness without a writable receipt' >&2; exit 1
fi

# Exercise the host timeout itself against a stalled and TERM-resistant attach.
# The outer timeout is a test guard, not the expected failure path.
unset -f timeout
source infra/operator/suspended-rollout-checks.sh
printf '%s\n' '#!/usr/bin/env bash' 'case "$3:$4" in
    inspect:--format) echo running/healthy ;;
    exec:-w) touch "$DOCTOR_STARTED"; trap '\'''\'' TERM; exec sleep 8 ;;
    exec:*) echo 200 ;;
    *) exit 99 ;;
esac' > "$work/docker"
rc=0
PATH="$work:$PATH" DOCTOR_STARTED="$work/doctor-started" timeout -k 1 4 bash -c '
    source infra/operator/suspended-rollout-checks.sh
    rollout_ready fixture "$1" 2
' _ "$cid" > "$work/out" 2> "$work/err" || rc=$?
[[ $rc == 1 && -f $work/doctor-started && ! -s $work/out ]]
timeout() {
    [[ $* == "-k 2 45 docker --context fixture exec -i -w /factory/city $cid /usr/bin/timeout -k 2 40 gc events --seq" ]] || return 99
    return 124
}
rc=0
rollout_exec fixture "$cid" gc events --seq > "$work/out" || rc=$?
[[ $rc == 124 && ! -s $work/out ]]
printf '%s\n' 'PASS retained journal rewrite, readiness and host probe deadlines, and doctor reports'
