#!/usr/bin/env bash
# Exercise the actual red gate on commits, without a city, model or live mounts.
set -euo pipefail
cd "$(dirname "$0")/../.."
project=gascity-pilot-rehearsal
docker compose -p "$project" -f compose.yaml -f infra/compose-bootstrap.yaml build city >/dev/null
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
for mode in append help insert subtest subtestlate unrelated extra wrong; do
    id=run-$mode; run=/factory/pilot-runs/$id; mkdir -p "$run/artifacts"
    task=whitespace; test_name=TestSurroundingWhitespace; marker=PILOT_WHITESPACE_NOT_NORMALIZED
    case "$mode" in
        help) task=help; test_name=TestHelp; marker=PILOT_HELP_FAILED ;;
        wrong) test_name=TestDifferent ;;
    esac
    printf '{"base":"%s","task":"%s"}\n' "$base" "$task" > "$run/manifest.json"
    for tree in tests implementation; do
        git -C "$repo" worktree add -q -b "pilot/$id/$tree" "$run/$tree" "$base"
    done
    cd "$run/tests"
    [[ $mode != insert ]] || sed -i '1i// Inserted before the baseline.' main_test.go
    printf '\nfunc %s(t *testing.T) {\n' "$test_name" >> main_test.go
    [[ $mode != subtest ]] || echo 't.Run("child", func(t *testing.T) {})' >> main_test.go
    printf 't.Fatal("%s (no t.Run events)")\n' "$marker" >> main_test.go
    if [[ $mode == subtestlate ]]; then
        printf 't.\nRun("child", func(t *testing.T) {})\n' >> main_test.go
    fi
    echo '}' >> main_test.go
    case "$mode" in
        append) echo 'func Testhelper() {}' >> main_test.go ;; # Lowercase suffix: not a Go test.
        unrelated) echo 'func TestUnrelated(t *testing.T) { t.Fatal("other failure") }' >> main_test.go ;;
        extra) echo 'func TestExtra(t *testing.T) {}' >> main_test.go ;;
    esac
    git add main_test.go; git commit -qm "$mode"
    rc=0; /opt/factory/pilot-workflow/check red || rc=$?
    expected=fail; expected_rc=1; head=$base
    if [[ $mode == append || $mode == help ]]; then expected=pass; expected_rc=0; head=$(git rev-parse HEAD); fi
    if [[ $rc != "$expected_rc" || $(git -C "$run/implementation" rev-parse HEAD) != "$head" ]] ||
        ! jq -e --arg r "$expected" '.stage=="red" and .result==$r' "$run/artifacts/red.json" >/dev/null; then
        echo "wrong red verdict or handoff: $mode" >&2; errors=$((errors+1))
    fi
    # The gate creates this log empty. go test -json writes to it whenever it runs a package, even one that does not build.
    if [[ $expected == fail && -s $run/artifacts/red-test.jsonl ]]; then
        echo "invalid submission was executed: $mode" >&2; errors=$((errors+1))
    fi
done
((errors == 0))
echo 'Red contract passed: one selected flat test accepted; insertion, subtests, extra and wrong tests rejected.'

# Use real prepare with fake version/config lookups; never launch a workflow.
export PILOT_CITY=/opt/factory/city-template PILOT_REPO=$repo PILOT_RUNS=/tmp/hash-runs
export PILOT_TOOLS=/tmp/hash-tools PATH="/tmp/hash-bin:$PATH"
cp -R /opt/factory/pilot-workflow "$PILOT_TOOLS"
mkdir /tmp/hash-bin
printf '#!/bin/sh\ncase "$*" in version) echo fixture;; "formula show catalog-whitespace") exit 0;; *) exit 88;; esac\n' > /tmp/hash-bin/gc
printf '#!/bin/sh\ntest "$*" = --version && echo fixture\n' > /tmp/hash-bin/cursor-agent
chmod +x /tmp/hash-bin/*
manifest_hash() {
    local id
    id=$(pilot-run prepare) || return
    jq -er '.config_sha256 | select(test("^[0-9a-f]{64}$"))' "$PILOT_RUNS/$id/manifest.json"
}
before=$(manifest_hash)
printf 'Unrelated workflow file\n' > "$PILOT_TOOLS/hash-fixture.txt"
after=$(manifest_hash)
[[ $after == "$before" ]] || { echo 'unrelated workflow file changed the manifest checksum' >&2; exit 1; }
printf '\n// Validator checksum fixture.\n' >> "$PILOT_TOOLS/flat-test.go"
after=$(manifest_hash)
[[ $after != "$before" ]] || { echo 'changing flat-test.go did not change the manifest checksum' >&2; exit 1; }
echo 'Manifest checksum tracks the flatness validator, not the whole workflow directory.'
TEST
