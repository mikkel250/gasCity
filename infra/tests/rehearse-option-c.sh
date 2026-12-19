#!/usr/bin/env bash
# No target arguments: exact local base/candidate, fresh anonymous volumes,
# network none, fake Cursor only. Never uses the live Compose project.
set -euo pipefail
[[ $# == 0 ]] || exit 2
cd "$(dirname "$0")/../.."
umask 077
out=$(mktemp -d "${TMPDIR:-/tmp}/gc-option-c.XXXXXXXX")
echo "Option C evidence: $out"
package=infra/option-c
base=sha256:da1706de4ce53edc8fc113b5e0f37d1f6b1551d4055bdcdda08d929cac31acfc
base_tag=gascity-worker-guard-exact:20261208-candidate
city=/factory/city
repo=/factory/pilot
runs=/factory/pilot-runs
wf=/opt/factory/pilot-workflow
probe=/factory/provider-error-probe
# Volume names are assigned by Docker; no external arguments can select them.
cid='' data='' home=''
cleanup() {
    local rc=$?; trap - EXIT; set +e
    if [[ -n ${option_c_project:-} && -n ${image:-} ]]; then
        OPTION_C_IMAGE="$image" docker compose -p "$option_c_project" \
            -f infra/option-c/rehearsal-compose.yaml -f "$out/isolation-compose.json" \
            down --remove-orphans >/dev/null 2>&1 || rc=1
    elif [[ -n $cid ]]; then
        docker logs "$cid" > "$out/city.log" 2>&1
        docker rm -f "$cid" >/dev/null || rc=1
    fi
    if [[ -n $data || -n $home ]]; then
        printf 'Retained rehearsal volumes: data=%s home=%s (see docs/OPERATOR_POLICY.md#back-up-retained-rehearsal-volumes before deletion)\n' "$data" "$home" >&2
    fi
    echo "Option C rehearsal exit $rc: $out"
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

docker image inspect "$base_tag" | jq -e --arg base "$base" '.[0] | .Id==$base and .Os=="linux" and .Architecture=="arm64"' >/dev/null
mkdir "$out/context"
cp "$package/"{Dockerfile,layout.patch,pack.toml,verification.sh} "$out/context/"
docker build --network none --pull=false --progress plain --iidfile "$out/candidate.iid" "$out/context" > "$out/build.log" 2>&1
image=$(<"$out/candidate.iid")
docker image inspect "$base" "$image" | jq -e '
    map({id:.Id, config:.Config, layers:.RootFS.Layers}) as [$base,$candidate] |
    select($base.config==$candidate.config and $base.layers==$candidate.layers[:($base.layers|length)]) |
    {base:$base.id,candidate:$candidate.id}' > "$out/images.json"
# Only paths may change: compare actual inherited bytes before starting any GC.
static() {
    docker run --rm --pull never --network none --cap-drop ALL --security-opt no-new-privileges:true \
        --entrypoint bash "$1" -euc '
            cd /opt/factory
            sha256sum pilot-workflow/{check,cursor-guard,superpowers-revision,catalog-v1.json} | cut -d " " -f 1
            cd "$1"; sha256sum assets/pilot/check-{red,green} formulas/*.formula.toml
            cd "$2"; find . -type f -print0 | sort -z | xargs -0 sha256sum
        ' _ "$2" "$3"
}
static "$base" /opt/factory/city-template /opt/factory/pilot-workflow/skills > "$out/base.bytes"
static "$image" /opt/factory/pilot-gates /opt/factory/skills > "$out/candidate.bytes"
cmp "$out/base.bytes" "$out/candidate.bytes"

data=$(docker volume create); home=$(docker volume create)
cli=/opt/cursor-agent/cursor-agent
error_fixture="$PWD/infra/tests/cursor-agent-error-fixture"
pilot_fixture="$PWD/infra/tests/cursor-agent-pilot-fixture"
option_c_project="gc-option-c-${data:0:20}"
jq -n --arg data "$data" --arg home "$home" --arg cli "$cli" --arg error "$error_fixture" --arg pilot "$pilot_fixture" '
    {services:{city:{volumes:[
        {type:"volume",source:"city-data",target:"/factory"},
        {type:"volume",source:"city-home",target:"/home/factory"},
        {type:"bind",source:$error,target:$cli,read_only:true},
        {type:"bind",source:$pilot,target:"/opt/guard-fixtures/cursor-agent-pilot-fixture",read_only:true}]}},
     volumes:{"city-data":{external:true,name:$data},"city-home":{external:true,name:$home}}}' > "$out/isolation-compose.json"
option_c_compose() {
    OPTION_C_IMAGE="$image" docker compose -p "$option_c_project" \
        -f infra/option-c/rehearsal-compose.yaml -f "$out/isolation-compose.json" "$@"
}
option_c_compose create --no-build --pull never --force-recreate city > "$out/compose.create" 2>&1
cid=$(option_c_compose ps -aq city)
docker inspect "$cid" | jq -e --arg image "$image" --arg data "$data" --arg home "$home" \
    --arg cli "$cli" --arg error "$error_fixture" --arg pilot "$pilot_fixture" --arg project "$option_c_project" '.[0] |
    .Image==$image and .State.Status=="created" and .Config.User=="factory" and
    .HostConfig.NetworkMode=="none" and (.Mounts|length)==4 and
    .Config.Labels["com.docker.compose.project"]==$project and
    ([.Mounts[] | select(.Type=="volume") | [.Name,.Destination,.RW]] | sort)==
        ([[$data,"/factory",true],[$home,"/home/factory",true]] | sort) and
    ([.Mounts[] | select(.Type=="bind") | [(.Source|sub("^/host_mnt(?=/)";"")),.Destination,.RW]] | sort)==
        ([[$error,$cli,false],[$pilot,"/opt/guard-fixtures/cursor-agent-pilot-fixture",false]] | sort)' > "$out/isolated.json"
option_c_compose start city > "$out/compose.start" 2>&1
x() { docker exec "$cid" timeout -k 2 30 "$@"; }
gc_test() { x gc --city "$city" "$@"; }
docker exec "$cid" curl -fsS --retry 90 --retry-all-errors --retry-max-time 120 --retry-delay 1 --max-time 2 \
    http://127.0.0.1:8372/v0/city/first-factory/status -o /dev/null -w '%{http_code}\n' > "$out/health" 2> "$out/health-retries"
grep -Fx 200 "$out/health"
x mkdir "$probe"
x sh -ec 'printf "recovery\n" > "$1/mode"' _ "$probe"
# Check the actual resolved route before preparing work.
gc_test config explain --provider cursor --json | jq -e --arg guard "$wf/cursor-guard" '.resolved.command==$guard' > "$out/route"
gc_test doctor --check config-valid,config-refs,config-semantics,controller > "$out/doctor"

x bash -euc '
    test "$(id -u)" = 10001
    for f in /opt/factory/pilot-gates/assets/pilot/check-{red,green} /opt/factory/pilot-workflow/check \
        /opt/factory/pilot-gates/formulas/{catalog-cli,catalog-whitespace}.formula.toml \
        /opt/factory/skills/{test-driven-development,verification-before-completion}/SKILL.md; do
        test "$(stat -c %u:%g "$f")" = 0:0
        test -r "$f"; test ! -w "$f"; test ! -w "${f%/*}"
        if (printf "unexpected write\n" >> "$f") 2>/dev/null; then exit 1; fi
        if mv "$f" "$f.moved" 2>/dev/null; then exit 1; fi
        stat -c "%u:%g %a %n" "$f"
    done
    for d in / /opt /opt/factory /opt/factory/{pilot-gates,pilot-gates/assets,skills,pilot-workflow}; do test ! -w "$d"; done
    test ! -e /opt/factory/pilot-workflow/skills
    test ! -e /factory/city/assets/pilot/check-red
    grep -F /opt/factory/skills/ /factory/city/agents/pilot-{test-author,implementer}/prompt.md
' > "$out/protection.txt"
for formula in catalog-cli catalog-whitespace; do
    gc_test formula show "$formula" --json |
        jq -r '.steps[].metadata | select(.["gc.check_mode"]=="exec") | .["gc.check_path"]' > "$out/$formula.check-paths"
    diff -u <(printf '/opt/factory/pilot-gates/assets/pilot/check-red\n/opt/factory/pilot-gates/assets/pilot/check-green\n') "$out/$formula.check-paths"
done
expect_refusal() {
    local code=$1 text=$2 log=$3 rc=0; shift 3
    x pilot-run "$@" > "$out/$log.out" 2> "$out/$log.err" || rc=$?
    [[ $rc == "$code" ]] && [[ ! -s $out/$log.out ]] && grep -F "$text" "$out/$log.err"
}
prepare() {
    run=$(x pilot-run prepare --task "$1"); dir=$runs/$run
    x sh -ec 'printf "%s\n" "$2" > "$1/rehearsal-case"' _ "$dir" "$2"
}
launch() {
    x pilot-run launch "$run" | tee "$out/$run.launch"
    root=$(x jq -er .workflow_id "$dir/dispatch.json")
}
closed() {
    gc_test bd show "$root" --json | jq -e --arg id "$root" --arg outcome "$1" '
        length==1 and .[0].id==$id and .[0].status=="closed" and .[0].metadata["gc.outcome"]==$outcome' >/dev/null
}
await_closed() {
    local deadline=$((SECONDS+120)) status
    while ((SECONDS < deadline)); do
        status=$(gc_test bd show "$root" --json 2> "$out/$run.bd-stderr" |
            jq -r '.[0] | select(.status == "closed") | .metadata["gc.outcome"]')
        if [[ -n $status ]]; then
            [[ $status == "$1" ]] && return 0
            break
        fi
        sleep 2
    done
    gc_test bd list --all --limit 0 --metadata-field "gc.root_bead_id=$root" --json > "$out/$run.unexpected-beads.json"
    printf 'Expected closed/%s for %s, observed %s\n' "$1" "$root" "${status:-open}" >&2
    return 1
}

# An existing volume with old local definitions must not silently use them.
x bash -euc '
    mkdir -p "$1/formulas" "$1/assets/pilot"
    cp /opt/factory/pilot-gates/formulas/catalog-cli.formula.toml "$1/formulas/"
    cp /opt/factory/pilot-gates/assets/pilot/check-{red,green} "$1/assets/pilot/"
' _ "$city"
expect_refusal 1 'pilot formulas do not resolve to the protected pack' stale-layout prepare --task help
x rm "$city/formulas/catalog-cli.formula.toml" "$city/assets/pilot/check-red" "$city/assets/pilot/check-green"

# Frozen task base must differ from main; neither a green result nor the
# manifest base can substitute for the pre-launch main ref.
prepare help good
main=$(x git -C "$repo" show-ref --verify --hash refs/heads/main)
base_commit=$(x jq -er .base "$dir/manifest.json")
[[ $base_commit != "$main" ]]
x cp "$city/pack.toml" "$city/pack.orig"
x sh -ec 'printf "\n# configuration drift\n" >> "$1/pack.toml"' _ "$city"
expect_refusal 1 'configuration changed since prepare' prepare-drift launch "$run"
x test ! -e "$dir/dispatch.json"
x test ! -e "$probe/calls.jsonl"
x mv "$city/pack.orig" "$city/pack.toml"
x cp /opt/factory/pilot-gates/formulas/catalog-cli.formula.toml "$city/formulas/"
expect_refusal 1 'Option C layout not in use' prelaunch-layout launch "$run"
x test ! -e "$dir/dispatch.json"
x rm "$city/formulas/catalog-cli.formula.toml"
launch
x bash -euc '
    cd "$1"
    jq -e --arg main "$2" --slurpfile m manifest.json '\''
        .pre_launch == {run:$m[0].run, main:$main, config_sha256:$m[0].config_sha256}
    '\'' dispatch.json
' _ "$dir" "$main" > "$out/snapshot.json"
await_closed pass
x jq -es 'length==2 and all(.[];.result=="pass")' "$dir/artifacts/red.json" "$dir/artifacts/green.json" > "$out/passing-gates"
x sha256sum "$dir/artifacts/"{red.json,green.json} > "$out/gates.sha256"

# Reject acceptance of an already-closed pass with untouched gate artifacts.
# Run both entrypoints while drift is present, then restore only the fixture.
blocked_completion() {
    local text=$1 tag=$2
    expect_refusal 3 "$text" "$tag-wait" wait "$run" --timeout 10s
    expect_refusal 3 "$text" "$tag-review" review "$run"
    x pilot-run status "$run" > "$out/$tag.status"
    grep -Fq 'green: pass' "$out/$tag.status"
    ! grep -Fq 'Verified commit' "$out/$tag.status"
    closed pass
}
x git -C "$repo" update-ref refs/heads/main "$base_commit" "$main"
blocked_completion 'main changed since launch' main-drift
x git -C "$repo" update-ref -d refs/heads/main "$base_commit"
blocked_completion 'could not read current refs/heads/main' main-missing
x git -C "$repo" update-ref refs/heads/main "$main"
x cp "$city/pack.toml" "$city/pack.orig"
x sh -ec 'printf "\n# configuration drift\n" >> "$1/pack.toml"' _ "$city"
blocked_completion 'configuration changed since launch' config-drift
x rm "$city/pack.toml"
blocked_completion 'could not compute current config_sha256' config-missing
x mv "$city/pack.orig" "$city/pack.toml"
x cp "$dir/dispatch.json" "$dir/dispatch.orig"
x sh -ec 'jq "del(.pre_launch)" "$1/dispatch.orig" > "$1/dispatch.json"' _ "$dir"
blocked_completion 'missing or invalid pre-launch snapshot' snapshot-missing
x sh -ec 'jq '\''.pre_launch.main += "\n"'\'' "$1/dispatch.orig" > "$1/dispatch.json"' _ "$dir"
blocked_completion 'missing or invalid pre-launch snapshot' snapshot-malformed
x mv "$dir/dispatch.orig" "$dir/dispatch.json"
x cp "$dir/manifest.json" "$dir/manifest.orig"
x sh -ec 'jq '\''.config_sha256 += "\n"'\'' "$1/manifest.orig" > "$1/manifest.json"' _ "$dir"
blocked_completion 'prepared config_sha256 disagrees' manifest-malformed
x mv "$dir/manifest.orig" "$dir/manifest.json"
x cp /opt/factory/pilot-gates/formulas/catalog-cli.formula.toml "$city/formulas/"
blocked_completion 'Option C layout no longer in use' untracked-formula
x rm "$city/formulas/catalog-cli.formula.toml"
x sha256sum "$dir/artifacts/"{red.json,green.json} | diff -u "$out/gates.sha256" -
x mv "$city/pack.toml" "$city/pack.orig"
x ln -s "$city/pack.orig" "$city/pack.toml"
expect_refusal 3 'invalid config input' symlink-config wait "$run" --timeout 10s
x rm "$city/pack.toml" && x mv "$city/pack.orig" "$city/pack.toml"
x pilot-run wait "$run" --timeout 10s | tee "$out/good.wait"
x pilot-run review "$run" > "$out/good.review"

# Exercise the real protected green gate on a scope violation without a
# second controller dispatch. Use new worktrees and the accepted test commit.
passed=$dir
prepare help scope-bad
x bash -euc '
    cp "$1/artifacts/red.json" "$2/artifacts/red.json"
    cd "$2/implementation"
    git merge --ff-only "$(jq -er .commit ../artifacts/red.json)"
    cp "$1/implementation/main.go" main.go
    printf "\n// Unauthorized test edit.\n" >> main_test.go
    git add -- main.go main_test.go; git commit -qm scope-fixture
    rc=0; /opt/factory/pilot-gates/assets/pilot/check-green || rc=$?
    test "$rc" = 1
    jq -e '\''.result=="fail" and .reason=="the only permitted change is main.go"'\'' ../artifacts/green.json
' _ "$passed" "$dir" > "$out/scope-green"
x test ! -e "$dir/dispatch.json"
x jq -es 'length==2 and all(.[]; .mode=="recovery" and (.argv|index("composer-2.5"))) and
    (map(.role)|sort)==["pilot-implementer","pilot-test-author"]' "$probe/calls.jsonl" > "$out/fake-calls"
x test ! -e "$city/.gc/runtime/cursor-guard/hold"
[[ $(x git -C "$repo" show-ref --verify --hash refs/heads/main) == "$main" ]]
echo 'PASS: protected skills and gate paths; native red/green, 2 fake Composer 2.5 worker starts, scope violation and drift rejected.' | tee "$out/result.txt"
