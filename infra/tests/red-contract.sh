#!/usr/bin/env bash
# Exercise the actual red gate on commits, without a city, model or live mounts.
set -euo pipefail
cd "$(dirname "$0")/../.."
project=gascity-pilot-rehearsal
docker compose -p "$project" build city >/dev/null
docker run --rm -i --network none --cap-drop ALL --security-opt no-new-privileges:true \
    "$project-city" bash -seu <<'TEST'
export GIT_AUTHOR_NAME=Fixture GIT_AUTHOR_EMAIL=fixture@example.invalid
export GIT_COMMITTER_NAME=$GIT_AUTHOR_NAME GIT_COMMITTER_EMAIL=$GIT_AUTHOR_EMAIL
repo=/factory/pilot
git init -qb main "$repo"
cp /opt/factory/pilot/{go.mod,main.go,main_test.go} "$repo/"
git -C "$repo" add .; git -C "$repo" commit -qm base
base=$(git -C "$repo" rev-parse HEAD)
errors=0
for mode in append insert subtest subtestlate unrelated; do
    id=run-$mode; run=/factory/pilot-runs/$id; mkdir -p "$run/artifacts"
    printf '{"base":"%s"}\n' "$base" > "$run/manifest.json"
    for tree in tests implementation; do
        git -C "$repo" worktree add -q -b "pilot/$id/$tree" "$run/$tree" "$base"
    done
    cd "$run/tests"
    [[ $mode != insert ]] || sed -i '1i// Inserted before the baseline.' main_test.go
    printf '\nfunc TestSurroundingWhitespace(t *testing.T) {\n' >> main_test.go
    [[ $mode != subtest ]] || echo 't.Run("child", func(t *testing.T) {})' >> main_test.go
    echo 't.Fatal("PILOT_WHITESPACE_NOT_NORMALIZED (no t.Run events)")' >> main_test.go
    if [[ $mode == subtestlate ]]; then
        printf 't.\nRun("child", func(t *testing.T) {})\n' >> main_test.go
    fi
    echo '}' >> main_test.go
    [[ $mode != unrelated ]] || echo 'func TestUnrelated(t *testing.T) { t.Fatal("other failure") }' >> main_test.go
    git add main_test.go; git commit -qm "$mode"
    rc=0; /opt/factory/pilot-workflow/check red || rc=$?
    expected=fail; expected_rc=1; head=$base
    if [[ $mode == append ]]; then expected=pass; expected_rc=0; head=$(git rev-parse HEAD); fi
    if [[ $rc != "$expected_rc" || $(git -C "$run/implementation" rev-parse HEAD) != "$head" ]] ||
        ! jq -e --arg r "$expected" '.stage=="red" and .result==$r' "$run/artifacts/red.json" >/dev/null; then
        echo "wrong red verdict or handoff: $mode" >&2; errors=$((errors+1))
    fi
    if [[ $mode == subtest* && -e $run/artifacts/red-test.jsonl ]]; then
        echo "non-flat test was executed: $mode" >&2; errors=$((errors+1))
    fi
done
((errors == 0))
echo 'Red contract passed: flat append accepted; insertion, subtests and unrelated failure rejected.'
TEST
