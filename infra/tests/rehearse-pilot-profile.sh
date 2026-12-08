#!/usr/bin/env bash
# No target arguments. Build only from the verified local image with no network;
# use Docker-assigned fresh volumes and the read-only fake Cursor fixtures.
set -euo pipefail
[[ $# == 0 ]] || exit 2
cd "$(dirname "$0")/../.."
umask 077
out=$(mktemp -d "${TMPDIR:-/tmp}/gc-pilot-profile.XXXXXXXX")
echo "Profile rehearsal evidence: $out"
base=sha256:da1706de4ce53edc8fc113b5e0f37d1f6b1551d4055bdcdda08d929cac31acfc
tag=gascity-worker-guard-exact:20261208-candidate
city=/factory/city
repo=/factory/pilot
runs=/factory/pilot-runs
profile=/opt/factory/profiles/composer-pilot-v1.json
probe=/factory/provider-error-probe
cid= data= home=
cleanup() {
    local rc=$?; trap - EXIT; set +e
    if [[ -n $cid ]]; then
        docker logs "$cid" > "$out/city.log" 2>&1
        docker rm -f "$cid" >/dev/null || rc=1
    fi
    for volume in "$data" "$home"; do
        [[ -z $volume ]] || docker volume rm "$volume" >/dev/null || rc=1
    done
    echo "Profile rehearsal exit $rc: $out"
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

docker image inspect "$tag" | jq -e --arg base "$base" '.[0] | .Id==$base and .Os=="linux" and .Architecture=="arm64"' >/dev/null
mkdir "$out/context"
cp infra/option-c/{layout.patch,pack.toml,verification.sh} "$out/context/"
cp infra/pilot-profile/{profile.patch,validate-profile.py} profiles/composer-pilot-v1.json "$out/context/"
awk '1' infra/option-c/Dockerfile infra/pilot-profile/Dockerfile.append > "$out/context/Dockerfile"
docker build --network none --pull=false --progress plain --iidfile "$out/image.iid" "$out/context" > "$out/build.log" 2>&1
image=$(<"$out/image.iid")
docker image inspect "$base" "$image" | jq -e '
    map({id:.Id, config:.Config, layers:.RootFS.Layers}) as [$base,$candidate] |
    select($base.config==$candidate.config and $base.layers==$candidate.layers[:($base.layers|length)]) |
    {base:$base.id,candidate:$candidate.id}' > "$out/images.json"

data=$(docker volume create); home=$(docker volume create)
cli=/opt/cursor-agent/cursor-agent
error="$PWD/infra/tests/cursor-agent-error-fixture"
pilot="$PWD/infra/tests/cursor-agent-pilot-fixture"
cid=$(docker create --init --pull never --network none --cap-drop ALL --security-opt no-new-privileges:true \
    --mount "type=volume,source=$data,target=/factory" \
    --mount "type=volume,source=$home,target=/home/factory" \
    --mount "type=bind,source=$error,target=$cli,readonly" \
    --mount "type=bind,source=$pilot,target=/opt/guard-fixtures/cursor-agent-pilot-fixture,readonly" "$image")
docker inspect "$cid" | jq -e --arg image "$image" --arg data "$data" --arg home "$home" \
    --arg cli "$cli" --arg error "$error" --arg pilot "$pilot" '.[0] |
    .Image==$image and .State.Status=="created" and .Config.User=="factory" and
    .HostConfig.NetworkMode=="none" and (.Mounts|length)==4 and
    ([.Mounts[] | select(.Type=="volume") | [.Name,.Destination,.RW]] | sort)==
        ([[$data,"/factory",true],[$home,"/home/factory",true]] | sort) and
    ([.Mounts[] | select(.Type=="bind") | [(.Source|sub("^/host_mnt(?=/)";"")),.Destination,.RW]] | sort)==
        ([[$error,$cli,false],[$pilot,"/opt/guard-fixtures/cursor-agent-pilot-fixture",false]] | sort)' > "$out/isolated.json"
docker start "$cid" >/dev/null
x() { docker exec "$cid" timeout -k 2 45 "$@"; }
gc_test() { x gc --city "$city" "$@"; }
docker exec "$cid" curl -fsS --retry 90 --retry-all-errors --retry-max-time 120 --retry-delay 1 --max-time 2 \
    http://127.0.0.1:8372/v0/city/first-factory/status -o /dev/null -w '%{http_code}\n' > "$out/health" 2> "$out/health-retries"
grep -Fx 200 "$out/health"
x mkdir "$probe"
x sh -ec 'printf "recovery\n" > "$1/mode"' _ "$probe"
expect_refusal() {
    local code=$1 text=$2 log=$3 rc=0; shift 3
    x pilot-run "$@" > "$out/$log.out" 2> "$out/$log.err" || rc=$?
    [[ $rc == "$code" ]] && [[ ! -s $out/$log.out ]] && grep -F "$text" "$out/$log.err"
}
run=$(x pilot-run prepare --task help); dir=$runs/$run
# Check the manifest has a version and the exact on-image profile digest.
profile_sha=$(x sha256sum "$profile" | cut -d ' ' -f 1)
x jq -e --arg sha "$profile_sha" '
    .profile=="composer-pilot-v1" and .profile_schema_version==1 and .profile_sha256==$sha and
    .provider=="cursor" and .requested_model=="composer-2.5"' "$dir/manifest.json" > "$out/manifest.ok"
x sh -euc 'test ! -w "$1"; test ! -w "${1%/*}"; printf "good\n" > "$2/rehearsal-case"' _ "$profile" "$dir"

# Mutate actual role config only in the disposable data volume.
role="$city/agents/pilot-implementer/agent.toml"
x cp "$city/agents/pilot-test-author/agent.toml" "$out/test-author.agent.orig"
x cp "$city/agents/pilot-implementer/agent.toml" "$out/implementer.agent.orig"
x cp "$role" "$role.orig"
x sed -i 's/model = "composer-2.5"/model = "different-model"/' "$role"
expect_refusal 1 'profile/config mismatch: pilot-implementer' mismatch-prepare prepare --task help
[[ $(x find "$runs" -maxdepth 1 -type d -name 'run-*' -print) == "$dir" ]]
expect_refusal 1 'profile/config mismatch: pilot-implementer' mismatch-launch launch "$run"
x mv "$role.orig" "$role"

fast_slug_refusal() {
    local role_model=$1
    docker exec -u 0 "$cid" bash -euc 'jq --arg m "$2" "
        .provider.option_defaults.model=\$m |
        .roles[\"pilot-implementer\"].model=\$m |
        .roles[\"pilot-test-author\"].model=\$m" "$1" >"$1.tmp" && mv "$1.tmp" "$1"' _ "$profile" "$role_model"
    x cp "$out/test-author.agent.orig" "$city/agents/pilot-test-author/agent.toml"
    x cp "$out/implementer.agent.orig" "$city/agents/pilot-implementer/agent.toml"
    x sed -i "s/model = \"composer-2.5\"/model = \"${role_model}\"/" "$city/agents/pilot-test-author/agent.toml"
    x sed -i "s/model = \"composer-2.5\"/model = \"${role_model}\"/" "$city/agents/pilot-implementer/agent.toml"
}
restore_fast_slug() {
    restore_profile
    x cp "$out/test-author.agent.orig" "$city/agents/pilot-test-author/agent.toml"
    x cp "$out/implementer.agent.orig" "$city/agents/pilot-implementer/agent.toml"
}
fast_slug_refusal 'composer-2.5-Fast'
expect_refusal 1 'unsupported model slug' fast-suffix-case prepare --task help
restore_fast_slug
fast_slug_refusal 'composer-2.5-fast '
expect_refusal 1 'unsupported model slug' fast-suffix-space prepare --task help
restore_fast_slug

# Config hashes alone cannot detect edited identity labels in the run records.
x cp "$dir/manifest.json" "$dir/manifest.orig"
x sh -euc 'jq '\''.requested_model += "\n"'\'' "$1/manifest.orig" > "$1/manifest.json"' _ "$dir"
expect_refusal 1 'profile changed since prepare' manifest-label-launch launch "$run"
x mv "$dir/manifest.orig" "$dir/manifest.json"

# Only root in the isolated test container can change the baked profile.
# Append whitespace: the policy still matches, but the exact byte digest must not.
profile_drift() { docker exec -u 0 "$cid" bash -euc 'printf "\n" >> "$1"' _ "$profile"; }
restore_profile() { docker exec -i -u 0 "$cid" bash -euc 'tee "$1" >/dev/null' _ "$profile" < profiles/composer-pilot-v1.json; }
profile_drift
expect_refusal 1 'profile changed since prepare' profile-drift-launch launch "$run"
x test ! -e "$dir/dispatch.json"
x test ! -e "$probe/calls.jsonl"
restore_profile
x pilot-run launch "$run" | tee "$out/launch"
root=$(x jq -er .workflow_id "$dir/dispatch.json")
main=$(x git -C "$repo" show-ref --verify --hash refs/heads/main)
x jq -e --arg sha "$profile_sha" --arg main "$main" --arg run "$run" '
    .pre_launch | .profile=="composer-pilot-v1" and .profile_schema_version==1 and
    .profile_sha256==$sha and .main==$main and .run==$run' "$dir/dispatch.json" > "$out/dispatch.ok"
docker exec "$cid" timeout -k 2 125 pilot-run wait "$run" --timeout 120s | tee "$out/wait"
x pilot-run review "$run" > "$out/review"
x jq -es 'length==2 and all(.[];.result=="pass")' "$dir/artifacts/red.json" "$dir/artifacts/green.json" > "$out/gates.ok"
x sha256sum "$dir/artifacts/"{red.json,green.json} > "$out/gates.sha256"
profile_drift
expect_refusal 3 'profile changed since launch' profile-drift-wait wait "$run" --timeout 10s
expect_refusal 3 'profile changed since launch' profile-drift-review review "$run"
restore_profile
x cp "$dir/dispatch.json" "$dir/dispatch.orig"
x sh -euc 'jq "del(.pre_launch.profile_sha256)" "$1/dispatch.orig" > "$1/dispatch.json"' _ "$dir"
expect_refusal 3 'snapshot is invalid' missing-profile-snapshot wait "$run" --timeout 10s
x mv "$dir/dispatch.orig" "$dir/dispatch.json"
x cp "$dir/manifest.json" "$dir/manifest.orig"
x sh -euc 'jq "del(.profile_schema_version)" "$1/manifest.orig" > "$1/manifest.json"' _ "$dir"
expect_refusal 3 'prepared profile disagrees' missing-manifest-version review "$run"
x mv "$dir/manifest.orig" "$dir/manifest.json"

# Independently prove the existing Option C completion checks still run.
base_commit=$(x jq -er .base "$dir/manifest.json")
[[ $base_commit != "$main" ]]
x git -C "$repo" update-ref refs/heads/main "$base_commit" "$main"
expect_refusal 3 'main changed since launch' main-drift wait "$run" --timeout 10s
x git -C "$repo" update-ref refs/heads/main "$main" "$base_commit"
x cp "$city/pack.toml" "$city/pack.orig"
x sh -euc 'printf "\n# drift\n" >> "$1/pack.toml"' _ "$city"
expect_refusal 3 'configuration changed since launch' config-drift review "$run"
x mv "$city/pack.orig" "$city/pack.toml"
gc_test bd show "$root" --json | jq -e --arg root "$root" '
    length==1 and .[0].id==$root and .[0].status=="closed" and .[0].metadata["gc.outcome"]=="pass"' > "$out/root.ok"
x sha256sum "$dir/artifacts/"{red.json,green.json} | diff -u "$out/gates.sha256" -
x pilot-run review "$run" > "$out/restored.review"
x jq -es '
    length==2 and (map(.role)|sort)==["pilot-implementer","pilot-test-author"] and
    all(.[]; .mode=="recovery" and (.argv as $a | ($a | index("--model")) as $i |
        $i != null and $a[$i + 1] == "composer-2.5"))' "$probe/calls.jsonl" > "$out/fake-calls.ok"
echo 'PASS: baseline accepted; mismatch and profile drift refused; Option C main/config checks preserved; two fake Composer starts.' | tee "$out/result.txt"
