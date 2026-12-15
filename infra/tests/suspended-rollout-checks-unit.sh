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
printf '%s\n' 'PASS retained journal rewrite, startup deadline and incomplete doctor refusals'
