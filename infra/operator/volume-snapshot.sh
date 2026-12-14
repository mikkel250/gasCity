#!/usr/bin/env bash
# Record live volume preimage and optional archives before maintenance.
# See docs/OPERATOR_POLICY.md.
set -euo pipefail
umask 077

context=${DOCKER_CONTEXT:-desktop-linux}
project=${COMPOSE_PROJECT:-gascity-factory}
service=city
archive_data=1
archive_home=0
skip_archive=0
clone_data_to=
clone_home_to=
backup_dir=

usage() {
    cat <<'EOF'
usage: volume-snapshot.sh [options]

Options:
  --context NAME          Docker context (default: desktop-linux)
  --project NAME          Compose project for live factory (default: gascity-factory)
  --backup-dir PATH       Output directory (default: ~/.local/state/gascity/backups/<utc-ts>)
  --archive-home          Also archive city-home volume
  --skip-archive          Write manifest.json only
  --clone-data-to VOL     Copy live data volume to new empty volume VOL (live must be stopped)
  --clone-home-to VOL     Copy live home volume to new empty volume VOL
  -h, --help              This help

Requires: docker, jq, curl (for optional health metadata). Live controller should be stopped.
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --context) context=$2; shift 2 ;;
        --project) project=$2; shift 2 ;;
        --backup-dir) backup_dir=$2; shift 2 ;;
        --archive-home) archive_home=1; shift ;;
        --skip-archive) skip_archive=1; shift ;;
        --clone-data-to) clone_data_to=$2; shift 2 ;;
        --clone-home-to) clone_home_to=$2; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) printf 'volume-snapshot: unknown argument: %s\n' "$1" >&2; usage >&2; exit 2 ;;
    esac
done

D=(docker --context "$context")
data_volume="${project}_city-data"
home_volume="${project}_city-home"

if [[ -z $backup_dir ]]; then
    backup_dir="${HOME}/.local/state/gascity/backups/$(date -u +%Y%m%dT%H%M%SZ)"
fi
mkdir -p "$backup_dir"
backup_dir=$(cd "$backup_dir" && pwd -P)

cid=$("${D[@]}" ps -aq --filter "label=com.docker.compose.project=$project" --filter "label=com.docker.compose.service=$service" | head -n1)
state=
image=
if [[ -n $cid ]]; then
    state=$("${D[@]}" inspect -f '{{.State.Status}} {{.State.StartedAt}} {{.State.FinishedAt}}' "$cid")
    image=$("${D[@]}" inspect -f '{{.Image}}' "$cid")
    if [[ ${state%% *} != exited ]]; then
        printf 'volume-snapshot: service %s/%s is not stopped (state=%s); stop before snapshot\n' \
            "$project" "$service" "$state" >&2
        exit 1
    fi
fi

volume_users() {
    local vol=$1 users
    users=$("${D[@]}" ps -q --filter "volume=$vol" || true)
    [[ -z $users ]]
}

for vol in "$data_volume" "$home_volume"; do
  "${D[@]}" volume inspect "$vol" >/dev/null 2>&1 || {
    printf 'volume-snapshot: missing volume %s\n' "$vol" >&2
    exit 1
  }
  volume_users "$vol" || {
    printf 'volume-snapshot: volume %s still has running containers\n' "$vol" >&2
    exit 1
  }
done

data_id=$("${D[@]}" volume inspect -f '{{.ID}}' "$data_volume")
home_id=$("${D[@]}" volume inspect -f '{{.ID}}' "$home_volume")

jq -n \
  --arg time "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --arg context "$context" \
  --arg project "$project" \
  --arg service "$service" \
  --arg cid "${cid:-}" \
  --arg state "${state:-}" \
  --arg image "${image:-}" \
  --arg data_volume "$data_volume" \
  --arg data_id "$data_id" \
  --arg home_volume "$home_volume" \
  --arg home_id "$home_id" \
  --arg backup_dir "$backup_dir" \
  '{
    version: 1,
    kind: "gascity-volume-snapshot",
    created_at: $time,
    docker_context: $context,
    compose_project: $project,
    service: $service,
    controller_container_id: (if ($cid | length) > 0 then $cid else null end),
    controller_stopped_state: (if ($state | length) > 0 then $state else null end),
    controller_image: (if ($image | length) > 0 then $image else null end),
    volumes: {
      data: {name: $data_volume, id: $data_id},
      home: {name: $home_volume, id: $home_id}
    },
    backup_dir: $backup_dir,
    archives: {}
  }' >"$backup_dir/manifest.json"

archive_volume() {
    local vol=$1 out=$2
    "${D[@]}" run --rm \
        -v "${vol}:/data:ro" \
        -v "${backup_dir}:/backup:rw" \
        alpine:3.20 \
        sh -ec 'cd /data && tar czf "/backup/'"$out"'" .'
}

clone_volume() {
    local from=$1 to=$2
    "${D[@]}" volume inspect "$to" >/dev/null 2>&1 || "${D[@]}" volume create "$to" >/dev/null
    volume_users "$to" || {
        printf 'volume-snapshot: target volume %s has running containers\n' "$to" >&2
        exit 1
    }
    "${D[@]}" run --rm \
        -v "${from}:/from:ro" \
        -v "${to}:/to:rw" \
        alpine:3.20 \
        sh -ec 'cd /from && tar cf - . | (cd /to && tar xf -)'
}

if [[ $skip_archive -eq 0 ]]; then
    archive_volume "$data_volume" city-data.tar.gz
    jq '.archives.data = "city-data.tar.gz"' "$backup_dir/manifest.json" >"$backup_dir/manifest.tmp"
    mv "$backup_dir/manifest.tmp" "$backup_dir/manifest.json"
    if [[ $archive_home -eq 1 ]]; then
        archive_volume "$home_volume" city-home.tar.gz
        jq '.archives.home = "city-home.tar.gz"' "$backup_dir/manifest.json" >"$backup_dir/manifest.tmp"
        mv "$backup_dir/manifest.tmp" "$backup_dir/manifest.json"
    else
        jq '.archives.home = null | .notes = ["city-home not archived; re-login may be needed after data-only restore"]' \
            "$backup_dir/manifest.json" >"$backup_dir/manifest.tmp"
        mv "$backup_dir/manifest.tmp" "$backup_dir/manifest.json"
    fi
fi

if [[ -n $clone_data_to ]]; then
    clone_volume "$data_volume" "$clone_data_to"
    jq --arg t "$clone_data_to" '.clone.data_to = $t' "$backup_dir/manifest.json" >"$backup_dir/manifest.tmp"
    mv "$backup_dir/manifest.tmp" "$backup_dir/manifest.json"
fi
if [[ -n $clone_home_to ]]; then
    clone_volume "$home_volume" "$clone_home_to"
    jq --arg t "$clone_home_to" '.clone.home_to = $t' "$backup_dir/manifest.json" >"$backup_dir/manifest.tmp"
    mv "$backup_dir/manifest.tmp" "$backup_dir/manifest.json"
fi

printf 'volume-snapshot: wrote %s/manifest.json\n' "$backup_dir"
if [[ $skip_archive -eq 0 ]]; then
    printf 'volume-snapshot: archives in %s\n' "$backup_dir"
fi