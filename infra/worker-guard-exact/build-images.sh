#!/usr/bin/env bash
# Build only from the pinned LOCAL prior image; no live container/volume access.
set -euo pipefail
[[ $# == 0 ]] || exit 2
cd "$(dirname "$0")/../.."
umask 077
out=$(mktemp -d "${TMPDIR:-/tmp}/gc-exact-images.XXXXXXXX")
echo "Exact images and build evidence: $out" >&2
p=infra/worker-guard-exact
review=docs/evidence/2026-12-07-worker-guard/sources.sha256
base=sha256:222014217b6aebfa6cbabfb6c4d6f642e8da985cbfa5c007dfad41ca6eec169d
alias=gascity-factory-city:latest
docker image inspect "$alias" | jq -e --arg base "$base" '.[0] | .Id==$base and .Os=="linux" and .Architecture=="arm64"' >/dev/null
# Reconstruct the old launcher from the reviewed rendered bytes, not HEAD's newer
# launcher. Validate both directions of the patch and the independent review pins.
mkdir "$out/context"
cp "$p/Dockerfile" "$out/context/"
# This historical candidate used the Bash guard, not the current provider.
git show c920dbe98441e7d2cdf898ae01e79a81b7ffb27407b70020e8cba05e1db147c9:infra/experimental/cursor-guard > "$out/context/cursor-guard"
awk '$2=="infra/experimental/cursor-guard" {print $1 "  cursor-guard"}' "$review" |
    (cd "$out/context" && shasum -a 256 -c) > "$out/reviewed-inputs.txt"
reviewed=docs/evidence/2026-12-07-guard-diagnosis/final-pilot-run.txt
awk -v f="$reviewed" '$2==f || $2=="infra/experimental/pilot-run-native-cook.patch"' "$review" |
    shasum -a 256 -c >> "$out/reviewed-inputs.txt"
cp "$reviewed" "$out/context/pilot-run"
cp infra/experimental/pilot-run-native-cook.patch "$out/native-cook.patch"
(
    cd "$out/context"
    git apply -p0 --reverse ../native-cook.patch
    cp pilot-run pilot-run.preimage
    git apply -p0 ../native-cook.patch
    bash -n pilot-run; bash -n pilot-run.preimage; bash -n cursor-guard
)
awk '$2=="infra/pilot-workflow/pilot-run" {print $1 "  pilot-run.preimage"}' "$review" > "$out/preimage.sha256"
(cd "$out/context"; shasum -a 256 -c ../preimage.sha256; cmp pilot-run "$OLDPWD/$reviewed") >&2
for target in rollback candidate; do
    docker build --network none --pull=false --target "$target" --progress plain \
        --iidfile "$out/$target.iid" "$out/context" > "$out/$target.build.log" 2>&1
done
printf '%s\n' "$base" > "$out/base.iid"
docker image inspect "$base" "$(<"$out/rollback.iid")" "$(<"$out/candidate.iid")" |
    jq -e '[.[] | {Id, Os, Architecture, Config, layers: .RootFS.Layers}] as [$base,$rollback,$candidate] |
        select($base.Config==$rollback.Config and $rollback.Config==$candidate.Config and
            $base.layers==($rollback.layers[:-1]) and $rollback.layers==($candidate.layers[:-1])) |
        [$base,$rollback,$candidate] | map(del(.Config) + {cmd: .Config.Cmd, user: .Config.User})' > "$out/images.json"
for target in rollback candidate; do
    docker history --no-trunc --format '{{.CreatedBy}}' "$(<"$out/$target.iid")" > "$out/$target.layers.txt"
done
printf '%s\n' "$out"
