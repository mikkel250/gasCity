#!/usr/bin/env bash
# The 15-second limits on the Gas City calls pilot-run makes before it accepts a layout or a profile.
# Offline, no city and no model:
#   infra/tests/pilot-run-v2-gc-limits.sh IMAGE
# A gc that hangs must end in a refusal that prepares nothing. One that is only slow must still pass.
set -euo pipefail

if [[ ${1:-} != --inside ]]; then
    [[ $# == 1 ]] || { echo "usage: $0 IMAGE" >&2; exit 2; }
    exec docker run --rm --init --network none --cap-drop ALL --security-opt no-new-privileges:true --pull never \
        --mount "type=bind,source=$(cd "$(dirname "$0")" && pwd)/$(basename "$0"),target=/test.sh,readonly" \
        --entrypoint bash "$1" /test.sh --inside
fi

export GIT_AUTHOR_NAME=Fixture GIT_AUTHOR_EMAIL=fixture@example.invalid
export GIT_COMMITTER_NAME=$GIT_AUTHOR_NAME GIT_COMMITTER_EMAIL=$GIT_AUTHOR_EMAIL
repo=/factory/pilot
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
failed=0
problem() { printf 'FAIL %s\n' "$*" >&2; failed=$((failed + 1)); }

cp -R /opt/factory/city-template /factory/city
git init -qb main "$repo"
cp /opt/factory/pilot/{go.mod,main.go,main_test.go} "$repo/"
git -C "$repo" add .
git -C "$repo" commit -qm base
base=$(git -C "$repo" rev-parse HEAD)
mkdir "$scratch/bin"
# The hung call ignores TERM, so only a limit that ends in KILL stops it.
cat > "$scratch/bin/gc" <<EOF
#!/bin/bash
if [[ "\$1 \$2" == "\${SLOW_CALL:-}" ]]; then
    trap '' TERM
    [[ \$SLOW_SECONDS != 60 ]] || exec sleep 60
    sleep "\$SLOW_SECONDS"
fi
exec "$(command -v gc)" "\$@"
EOF
chmod +x "$scratch/bin/gc"
export PATH=$scratch/bin:$PATH

for call in 'formula list' 'config show' 'config explain'; do
    SECONDS=0 status=0
    SLOW_CALL=$call SLOW_SECONDS=60 PILOT_RUNS=$scratch/hung timeout -k 2 40 \
        pilot-run prepare --task help "$base" > "$scratch/out" 2> "$scratch/err" || status=$?
    took=$SECONDS
    printf 'hung gc %s: exit %s after %ss: %s\n' "$call" "$status" "$took" "$(tail -n 1 "$scratch/err")"
    [[ $status == 1 && ! -s $scratch/out ]] || problem "hung gc $call: prepare exited $status, not 1"
    ((took >= 14 && took < 35)) || problem "hung gc $call: prepare took ${took}s; the limit is 15s"
    text='profile/config mismatch: gc timed out'
    [[ $call != 'formula list' ]] || text='pilot formulas do not resolve to the protected pack'
    grep -Fq "$text" "$scratch/err" || problem "hung gc $call: prepare did not say: $text"
    [[ ! -e $scratch/hung ]] || problem "hung gc $call: prepare left a run behind"
done

for call in 'formula list' 'config show' 'config explain'; do
    run=$(SLOW_CALL=$call SLOW_SECONDS=3 pilot-run prepare --task help "$base" 2> "$scratch/err") &&
        [[ -f /factory/pilot-runs/$run/manifest.json ]] ||
        problem "slow gc $call: prepare refused a legitimate run: $(tail -n 1 "$scratch/err")"
done

[[ $failed == 0 ]] || { echo "pilot-run gc limits: $failed checks failed" >&2; exit 1; }
echo 'PASS pilot-run gives up on a hung gc after 15 seconds and accepts a slow one'
