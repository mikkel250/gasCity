#!/usr/bin/env bash
# Verify ambiguous cook never earns a second dispatch. No controller or model.
set -euo pipefail
cd "$(dirname "$0")/../.."
d=$(mktemp -d); trap 'rm -rf -- "$d"' EXIT
cp infra/pilot-workflow/pilot-run "$d/pilot-run"
patch --batch "$d/pilot-run" < infra/experimental/pilot-run-native-cook.patch
chmod 0755 "$d/pilot-run"
project=gascity-pilot-rehearsal
docker compose -p "$project" -f compose.yaml -f infra/compose-bootstrap.yaml build city >/dev/null
docker run --rm -i --network none --cap-drop ALL --security-opt no-new-privileges:true \
    --mount "type=bind,source=$d/pilot-run,target=/opt/factory/pilot-workflow/pilot-run,readonly" \
    "$project-city" bash -seu <<'TEST'
export PILOT_CITY=/opt/factory/city-template PILOT_REPO=/tmp/repo
mkdir /tmp/mock; export PATH=/tmp/mock:$PATH
printf '#!/bin/bash\n[[ $1 == --version ]] && echo fixture\n' > /tmp/mock/cursor-agent
cat > /tmp/mock/gc <<'GC'
#!/bin/bash
case "$1:${2:-}" in
    version:) echo 1.5.1 ;;
    formula:show) exit 0 ;;
    events:--seq) echo 42 ;;
    formula:cook)
        echo called >> "$PILOT_RUNS/calls"
        good='{"ok":true,"mode":"cook","formula":"catalog-whitespace","root_id":"ff-one","id_mapping":{"catalog-whitespace":"ff-one"}}'
        case "$CASE" in
            ambiguous) echo "$good"; exit 1 ;;
            partial) printf '{"ok":' ;;
            wrong-root) jq '.root_id="ff-other"' <<<"$good" ;;
            multiple) printf '%s\n' "$good" "$good" ;;
            valid) echo "$good" ;;
        esac ;;
    *) exit 88 ;;
esac
GC
chmod +x /tmp/mock/*
git init -q -b main "$PILOT_REPO"
git -C "$PILOT_REPO" -c user.name=Fixture -c user.email=fixture@example.invalid commit -q --allow-empty -m fixture
for CASE in ambiguous partial wrong-root multiple valid; do
    export CASE PILOT_RUNS="/tmp/runs-$CASE"
    id=$(pilot-run prepare)
    dir=$PILOT_RUNS/$id
    if [[ $CASE == valid ]]; then
        pilot-run launch "$id"
        jq -e '.workflow_id == "ff-one" and .events_after == 42' "$dir/dispatch.json" >/dev/null
    else
        if pilot-run launch "$id"; then exit 1; fi
        test -e "$dir/dispatch.json" && test -s "$dir/cook.json" && test ! -e "$dir/events-after" || exit 1
        other=$(pilot-run prepare)
        if pilot-run launch "$other"; then exit 1; fi
        test ! -e "$PILOT_RUNS/$other/dispatch.json"
    fi
    if pilot-run launch "$id"; then exit 1; fi
    test "$(wc -l < "$PILOT_RUNS/calls")" -eq 1
done
printf 'Native cook contract passed (valid, ambiguous, partial, wrong root, multiple records).\n'
TEST
