#!/usr/bin/env bash
# Build the gate-path-only derivative from the exact local profile image.
# There are no external inputs, pulls, live targets, mounts or credentials.
set -euo pipefail
[[ $# == 0 ]] || exit 2
cd "$(dirname "$0")"
unset DOCKER_HOST DOCKER_CONTEXT
D=(docker --context desktop-linux)
parent=sha256:ed57dcbbdb38f584dbbe8a4439dbd80c3ff0f2fd63b28315edcbfa977d9e4501
umask 077
out=$(mktemp -d "${TMPDIR:-/tmp}/gc-profile-gate-build.XXXXXXXX")
# Keep a dedicated local tag: removing the last tag can be refused while
# Docker still retains a container based on the exact parent image.
alias=gascity-profile-gate-build:base-ed57dcbbdb38
printf 'Gate-path build evidence: %s\n' "$out" >&2
"${D[@]}" image inspect "$parent" | jq -e --arg i "$parent" '
    length==1 and .[0].Id==$i and .[0].Os=="linux" and .[0].Architecture=="arm64"' >/dev/null
existing=$("${D[@]}" image ls --no-trunc --filter "reference=$alias" --format '{{.ID}}')
case $existing in
    '') "${D[@]}" image tag "$parent" "$alias" ;;
    "$parent") ;;
    *) printf 'Unexpected local image for %s\n' "$alias" >&2; exit 1 ;;
esac
mkdir "$out/context"
cp Dockerfile.gate-paths "$out/context/Dockerfile"
[[ $("${D[@]}" image inspect -f '{{.Id}}' "$alias") == "$parent" ]]
"${D[@]}" build --builder desktop-linux --platform linux/arm64 --network none --pull=false \
    --provenance=false --progress plain --iidfile "$out/candidate.iid" \
    --build-arg "PROFILE_BASE=$alias" "$out/context" > "$out/build.log" 2>&1
candidate=$(<"$out/candidate.iid")
"${D[@]}" image inspect "$parent" "$candidate" | jq -e '
    map({id:.Id,config:.Config,layers:.RootFS.Layers}) as [$p,$c] |
    select($p.config==$c.config and $p.layers==($c.layers[:-1])) |
    {parent:$p.id,candidate:$c.id}' > "$out/images.json"
printf '%s\n' "$candidate"
