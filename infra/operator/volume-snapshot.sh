#!/usr/bin/env bash
# Record a stopped factory's volume preimage. See docs/OPERATOR_POLICY.md.
set -euo pipefail
umask 077

context=${DOCKER_CONTEXT:-desktop-linux}
project=
archive_image=
archive_home=0
skip_archive=0
clone_data_to=
clone_home_to=
backup_dir=
allowed_helpers=()
home_worker_sockets=()
job=
attach_pid=

usage() {
    printf '%s\n' 'usage: volume-snapshot.sh --project NAME [options]' '' \
        '  --context NAME          Docker context (default: desktop-linux)' \
        '  --project NAME          Source Compose project (required, no default)' \
        '  --backup-dir PATH       New output directory (default: ~/.local/state/gascity/backups/<utc-ts>)' \
        '  --archive-image ID      Inspected local GNU tar image, full sha256 ID; required for tar operations' \
        '  --archive-home          Also archive city-home' \
        '  --omit-home-worker-socket PATH  Omit one verified city-home .cursor/projects/PROJECT/worker.sock (repeatable)' \
        '  --skip-archive          Do not retain tar archives' \
        '  --allow-exited-helper ID  Account for an inspected helper with no Compose one-off label (repeatable, full ID)' \
        '  --clone-data-to VOL     Clone data into a new <project>_city-data volume' \
        '  --clone-home-to VOL     Clone home into a new <project>_city-home volume' \
        '  -h, --help              Show help'
}

die() { printf 'volume-snapshot: %s\n' "$*" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
    case "$1" in
        --context|--project|--backup-dir|--archive-image|--clone-data-to|--clone-home-to)
            [[ $# -ge 2 && -n $2 && $2 != --* ]] || die "missing value for $1"
            case "$1" in
                --context) context=$2 ;;
                --project) project=$2 ;;
                --backup-dir) backup_dir=$2 ;;
                --archive-image) archive_image=$2 ;;
                --clone-data-to) clone_data_to=$2 ;;
                --clone-home-to) clone_home_to=$2 ;;
            esac
            shift 2 ;;
        --allow-exited-helper)
            [[ $# -ge 2 && $2 =~ ^[0-9a-f]{64}$ ]] || die '--allow-exited-helper requires a full container ID'
            allowed_helpers+=("$2")
            shift 2 ;;
        --omit-home-worker-socket)
            [[ $# -ge 2 && $2 =~ ^\.cursor/projects/[a-zA-Z0-9_-]+/worker\.sock$ ]] ||
                die '--omit-home-worker-socket requires .cursor/projects/PROJECT/worker.sock relative to city-home'
            for path in "${home_worker_sockets[@]+${home_worker_sockets[@]}}"; do
                [[ $path != "$2" ]] || die 'duplicate --omit-home-worker-socket path'
            done
            home_worker_sockets+=("$2")
            shift 2 ;;
        --archive-home) archive_home=1; shift ;;
        --skip-archive) skip_archive=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) die "unknown argument: $1" ;;
    esac
done

[[ -n $project ]] || die '--project is required: name the source Compose project'
D=(docker --context "$context")
command -v timeout >/dev/null || die 'snapshots require host timeout'
job_control() { timeout -k 2 15 "${D[@]}" "$@"; }
[[ $project =~ ^[a-z0-9][a-z0-9_-]*$ ]] || die "invalid source Compose project: $project"
((!skip_archive || !archive_home)) || die '--skip-archive conflicts with --archive-home'
data_volume="${project}_city-data"
home_volume="${project}_city-home"
claim_label=io.gascity.snapshot.clone
allowed_helpers_json=$(jq -nc --args '$ARGS.positional' "${allowed_helpers[@]+${allowed_helpers[@]}}")
home_worker_sockets_json=$(jq -nc --args '$ARGS.positional' "${home_worker_sockets[@]+${home_worker_sockets[@]}}")
[[ $home_worker_sockets_json == '[]' || $archive_home == 1 || -n $clone_home_to ]] ||
    die '--omit-home-worker-socket requires archiving or cloning city-home'

check_destination() {
    local target=$1 role=$2 names
    [[ $target =~ ^[a-z0-9][a-z0-9_-]*_city-${role}$ &&
        $target != "${project}_city-$role" && $target != "gascity-factory_city-$role" &&
        $target != "gascity-factory-clean-v1_city-$role" && $target != "gascity-factory-auto-v1_city-$role" &&
        $target != "gascity-factory-luna-v1_city-$role" && $target != "gascity-factory-luna-v2_city-$role" &&
        $target != "gascity-factory-auto-v2_city-$role" &&
        $target != "gascity-factory-auto-v3_city-$role" &&
        $target != "gascity-factory-auto-v4_city-$role" &&
        $target != "gascity-factory-auto-v5_city-$role" ]] ||
        die "invalid clone destination: $target (expected a distinct non-live Compose project)"
    names=$(job_control volume ls --format '{{.Name}}') || die 'cannot list volumes to check clone destination'
    [[ $'\n'$names$'\n' != *$'\n'"$target"$'\n'* ]] || die "clone destination $target already exists"
}

if ((!skip_archive)) || [[ -n $clone_data_to || -n $clone_home_to ]]; then
    [[ -n $archive_image ]] || die 'archiving or cloning requires --archive-image'
    [[ $archive_image =~ ^sha256:[0-9a-f]{64}$ ]] || die '--archive-image must be a full local image ID (sha256:...)'
    image_meta=$(job_control image inspect "$archive_image") || die "archive image $archive_image is not available locally"
    jq -e --arg id "$archive_image" 'length == 1 and (.[0] | .Id == $id and ((.Config.Volumes // {}) == {}))' \
        <<<"$image_meta" >/dev/null || die 'archive image ID mismatch or image declares extra volumes'
else
    archive_image=
fi

controller_record() {
    local ids details record writable name source mounted
    ids=$(job_control ps -aq --no-trunc --filter "label=com.docker.compose.project=$project" \
        --filter label=com.docker.compose.service=city) || die 'cannot list Compose service containers'
    [[ -n $ids ]] || die "expected exactly one non-one-shot controller for $project/city"
    # Split newline-separated, validated full IDs for docker inspect (host Bash 3 compatible).
    local candidates=() id
    while IFS= read -r id; do
        [[ $id =~ ^[0-9a-f]{64}$ ]] || die 'invalid container ID from Docker'
        candidates+=("$id")
    done <<<"$ids"
    details=$(job_control container inspect "${candidates[@]}") || die 'cannot inspect Compose service containers'
    record=$(jq -ceS --arg p "$project" --arg d "$data_volume" --arg h "$home_volume" --argjson helpers "$allowed_helpers_json" '
        def oneoff: (.Config.Labels["com.docker.compose.oneoff"] // "") | ascii_downcase;
        def listed: .Id as $id | ($helpers | index($id)) != null;
        def verified_helper:
            listed and .State.Status == "exited" and
            .Config.Labels["com.docker.compose.oneoff"] == null and
            .Config.Labels["com.docker.compose.container-number"] == null and
            .Config.Labels["com.docker.compose.config-hash"] == null and
            (.Mounts | type == "array") and
            all(.Mounts[]; .RW == false or (.RW == true and .Type == "volume" and
                ((.Name | strings | test("^[0-9a-f]{64}$")) // false) and
                ((.Source | strings | startswith("/")) // false)));
        def stopped_state: [.State | .Status, .StartedAt, .FinishedAt] | join(" ");
        def expected_mounts:
            ([.Mounts[] | [.Type, .Name, .Destination]] | sort_by(.[2])) ==
                [["volume", $d, "/factory"], ["volume", $h, "/home/factory"]] and
            (.HostConfig.Tmpfs // {}) == {} and
            all(.HostConfig.Mounts[]?; (.VolumeOptions.Subpath // "") == "");
        if all(.[]; .Config.Labels["com.docker.compose.project"] == $p and
            .Config.Labels["com.docker.compose.service"] == "city" and
            (if listed then verified_helper else (oneoff == "true" or oneoff == "false") end)) and
            ([.[] | select(verified_helper) | .Id] | sort) == ($helpers | sort)
        then . else error("unknown or unverified Compose controller/one-shot labels") end |
        ([.[] | select(verified_helper) | {id: .Id, stopped_state: stopped_state,
            scratch: [.Mounts[] | select(.RW) | [.Name, .Source]]}] | sort_by(.id)) as $verified |
        [.[] | select(oneoff == "false")] |
        if length != 1 then error("expected exactly one non-one-shot controller") else .[0] end |
        if .State.Status != "exited" then error("controller is not stopped")
        elif (expected_mounts | not) then
            error("controller mounts do not match the expected named volumes")
        elif (.Id | test("^[0-9a-f]{64}$") | not) or (.Image | test("^sha256:[0-9a-f]{64}$") | not) then
            error("controller ID or image ID is not a full ID")
        else {id: .Id, image: .Image, stopped_state: stopped_state, verified_exited_helpers: $verified}
        end' <<<"$details") || return $?
    # Allow only distinct, ordinary local scratch volumes on the writable side of a legacy helper.
    # A bind (including a local-driver bind volume) can alias a source under a different name.
    writable=$(jq -r '.verified_exited_helpers[].scratch[] | @tsv' <<<"$record") || return $?
    if [[ -n $writable ]]; then
        while IFS=$'\t' read -r name source; do
            mounted=$(volume_record "$name") || return $?
            jq -e --arg source "$source" --argjson d "$data" --argjson h "$home" '
                def distinct($a; $b): $a != $b and
                    ($a | startswith($b + "/") | not) and ($b | startswith($a + "/") | not);
                .mountpoint == $source and distinct($source; $d.mountpoint) and distinct($source; $h.mountpoint)' \
                <<<"$mounted" >/dev/null || die "cannot prove helper scratch volume is distinct from both source volumes: $name"
        done <<<"$writable"
    fi
    jq -ceS 'del(.verified_exited_helpers[].scratch)' <<<"$record"
}

volume_record() {
    local vol=$1 details
    details=$(job_control volume inspect "$vol") || die "cannot inspect volume $vol"
    # Local named volumes have no .ID on this Engine. Refuse driver-backed or bind-backed aliases.
    jq -ceS --arg v "$vol" 'select(length == 1) | .[0] |
        select(.Name == $v and .Driver == "local" and .Scope == "local" and
            (.Options // {}) == {} and (.CreatedAt | strings | length > 0) and
            (.Mountpoint | strings | startswith("/"))) |
        {name: .Name, driver: .Driver, scope: .Scope, created_at: .CreatedAt,
         mountpoint: .Mountpoint, labels: (.Labels // {})}' <<<"$details" || die "unsupported volume metadata for $vol"
}

no_active_users() {
    local vol=$1 record=$2 ids id mounts mountpoint named_mounts name reported_source mounted
    local active=()
    ids=$(job_control ps -q --no-trunc) || die "cannot verify users of $vol"
    [[ -n $ids ]] || return 0
    while IFS= read -r id; do
        [[ $id =~ ^[0-9a-f]{64}$ ]] || die "cannot verify users of $vol: invalid container ID"
        active+=("$id")
    done <<<"$ids"
    # Match bind sources that overlap the volume tree, not container-side destinations.
    mounts=$(job_control container inspect --format '{"running":{{json .State.Running}},"mounts":{{json .Mounts}}}' \
        "${active[@]}") || die "cannot verify users of $vol"
    mountpoint=$(jq -er '.mountpoint' <<<"$record") || die "cannot verify mountpoint of $vol"
    named_mounts=$(jq -rs --arg v "$vol" --arg src "$mountpoint" --argjson count "${#active[@]}" '
        def overlaps($a; $b):
            $a == $b or $a == "/" or $b == "/" or ($a | startswith($b + "/")) or ($b | startswith($a + "/"));
        def absolute: type == "string" and startswith("/") and (test("[\\t\\r\\n]") | not);
        if length != $count or any(.[]; (.running | type) != "boolean" or (.mounts | type) != "array")
        then error("invalid active container inspect response") else . end |
        [.[] | select(.running) | .mounts[]] |
        if any(.[]; if .Type == "volume" then
            ((.Name | type == "string" and test("^[a-zA-Z0-9][a-zA-Z0-9_.-]*$")) and (.Source | absolute)) | not
        elif .Type == "bind" then (.Source | absolute | not)
        else .Type != "tmpfs" end) then error("unsupported active mount metadata")
        elif any(.[]; (.Type == "volume" and .Name == $v) or (.Type == "bind" and overlaps(.Source; $src)))
        then error("volume " + $v + " has active containers") else . end |
        map(select(.Type == "volume") | [.Name, .Source]) | unique[] | @tsv' <<<"$mounts") ||
        die "cannot verify users of $vol"
    [[ -n $named_mounts ]] || return 0
    # Local driver mount options can hide a bind behind a distinct name and mountpoint.
    while IFS=$'\t' read -r name reported_source; do
        mounted=$(volume_record "$name") || die "cannot establish distinct backing for active volume $name"
        jq -e --arg target "$mountpoint" --arg source "$reported_source" '
            .mountpoint == $source and $source != "/" and $target != "/" and $source != $target and
            ($source | startswith($target + "/") | not) and ($target | startswith($source + "/") | not)' \
            <<<"$mounted" >/dev/null || die "volume $vol has overlapping or unverifiable active mounts ($name)"
    done <<<"$named_mounts"
}

check_source() {
    [[ $(controller_record) == "$controller" ]] || die 'controller changed or could not be reverified'
    [[ $(volume_record "$data_volume") == "$data" && $(volume_record "$home_volume") == "$home" ]] ||
        die 'source volumes changed or could not be reverified'
    no_active_users "$data_volume" "$data"
    no_active_users "$home_volume" "$home"
}

data=$(volume_record "$data_volume")
home=$(volume_record "$home_volume")
controller=$(controller_record)
no_active_users "$data_volume" "$data"
no_active_users "$home_volume" "$home"
if [[ -n $clone_data_to ]]; then check_destination "$clone_data_to" data; fi
if [[ -n $clone_home_to ]]; then check_destination "$clone_home_to" home; fi

if [[ -z $backup_dir ]]; then
    backup_root="$HOME/.local/state/gascity/backups"
    mkdir -p -- "$backup_root"
    backup_dir="$backup_root/$(date -u +%Y%m%dT%H%M%SZ)"
fi
mkdir -- "$backup_dir" || die "cannot create a new backup directory: $backup_dir"
backup_dir=$(cd -- "$backup_dir" && pwd -P)
work=$(mktemp -d "$backup_dir/.incomplete.XXXXXXXX")

cleanup() {
    local rc=$?
    trap - EXIT
    trap '' INT TERM
    if [[ -n $attach_pid ]]; then kill -TERM "$attach_pid" 2>/dev/null || true; fi
    # Never remove a volume on failure; a partial clone is not safe to reuse.
    if [[ $job =~ ^[0-9a-f]{64}$ ]] && ! job_control rm -f "$job" >/dev/null; then
        printf 'volume-snapshot: removal of job %s not verified; inspect it before retrying\n' "$job" >&2
        rc=1
    fi
    if [[ -n $attach_pid ]]; then wait "$attach_pid" 2>/dev/null || true; fi
    if ((rc != 0)); then printf 'volume-snapshot: incomplete evidence retained in %s\n' "$backup_dir" >&2; fi
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Docker create inherits image labels. Clear Compose membership so the source
# recheck never mistakes our own tar job for a container in the source service.
job_options=(--pull never --network none --read-only --no-healthcheck --log-driver none --user 0:0
    --label com.docker.compose.project= --label com.docker.compose.service=
    --security-opt no-new-privileges:true --cap-drop ALL --cap-add DAC_OVERRIDE --workdir / --entrypoint /bin/bash)

check_target() {
    local target=$1 expected=$2
    [[ $(volume_record "$target") == "$expected" ]] || die "clone destination changed: $target"
    no_active_users "$target" "$expected"
}

start_job() {
    local target=$1 expected=${2:-} rc=0 state=
    [[ $job =~ ^[0-9a-f]{64}$ ]] || die 'invalid archive job ID'
    # Created jobs pin their named mounts. Recheck identities and active users before attaching.
    check_source
    if [[ -n $target ]]; then check_target "$target" "$expected"; fi
    # Background attach lets Bash service INT/TERM while waiting for the client.
    timeout -k 2 1800 "${D[@]}" start -a "$job" 2>"$work/job.stderr" &
    attach_pid=$!
    wait "$attach_pid" || rc=$?
    attach_pid=
    if ((rc != 0)) ||
        ! state=$(job_control container inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$job") ||
        [[ $state != 'exited 0' || -s $work/job.stderr ]]; then
        die "archive or clone job failed or emitted warnings (attach exit $rc; see $work/job.stderr)"
    fi
    job_control rm "$job" >/dev/null || die "could not confirm normal removal of job $job"
    job=
}

# Validate literal omissions in the same isolated job that reads the source.
# Never suppress tar diagnostics or add exclusions when copying city-data.
read -r -d '' copy_source <<'BASH' || true
mode=$1
shift
cd /from
omit=()
for path in "$@"; do
    if [[ -L .cursor || -L .cursor/projects || -L ${path%/*} || -L $path || ! -S $path ]]; then
        printf '%s\n' 'Listed city-home worker path is not a plain Unix socket' >&2
        exit 1
    fi
    omit+=("--exclude=./$path")
done
create=(/usr/bin/tar --create --file=- --format=pax --sparse --numeric-owner --acls --xattrs '--xattrs-include=user.*'
    --anchored --no-wildcards "${omit[@]+${omit[@]}}")
case $mode in
    archive) exec "${create[@]}" --gzip . ;;
    clone)
        shopt -s nullglob dotglob
        entries=(/to/*)
        if (( ${#entries[@]} != 0 )); then echo 'clone destination is not empty' >&2; exit 1; fi
        "${create[@]}" . |
            /usr/bin/tar --extract --file=- --directory=/to --numeric-owner --same-owner --same-permissions \
            --acls --xattrs '--xattrs-include=user.*'
        ;;
    *) exit 2 ;;
esac
BASH

archive_volume() {
    local vol=$1 out=$2
    shift 2
    job=$(job_control create "${job_options[@]}" \
        --mount "type=volume,source=$vol,target=/from,volume-nocopy,readonly" "$archive_image" \
        -euo pipefail -c "$copy_source" snapshot archive "$@")
    start_job '' >"$work/$out"
    gzip -t "$work/$out"
}

archive_sha() {
    shasum -a 256 <"$work/$1" | cut -d ' ' -f 1
}

clone_volume() {
    local from=$1 to=$2 role=$3 target_project expected
    shift 3
    check_destination "$to" "$role"
    target_project=${to%_city-$role}
    job_control volume create --driver local --label "$claim_label=${work##*/}" \
        --label "com.docker.compose.project=$target_project" --label "com.docker.compose.volume=city-$role" "$to" >/dev/null
    expected=$(volume_record "$to")
    jq -e --arg k "$claim_label" --arg token "${work##*/}" '.labels[$k] == $token' <<<"$expected" >/dev/null ||
        die "clone destination $to was not created by this invocation"
    job=$(job_control create "${job_options[@]}" --cap-add CHOWN --cap-add FOWNER --cap-add FSETID \
        --mount "type=volume,source=$from,target=/from,volume-nocopy,readonly" \
        --mount "type=volume,source=$to,target=/to,volume-nocopy" "$archive_image" \
        -euo pipefail -c "$copy_source" snapshot clone "$@")
    start_job "$to" "$expected"
    clone_record=$expected
}

started_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)
data_sha=
home_sha=
if ((!skip_archive)); then
    archive_volume "$data_volume" city-data.tar.gz
    data_sha=$(archive_sha city-data.tar.gz)
    if ((archive_home)); then
        archive_volume "$home_volume" city-home.tar.gz "${home_worker_sockets[@]+${home_worker_sockets[@]}}"
        home_sha=$(archive_sha city-home.tar.gz)
    fi
fi
data_clone=null
home_clone=null
if [[ -n $clone_data_to ]]; then
    clone_volume "$data_volume" "$clone_data_to" data
    data_clone=$clone_record
fi
if [[ -n $clone_home_to ]]; then
    clone_volume "$home_volume" "$clone_home_to" home "${home_worker_sockets[@]+${home_worker_sockets[@]}}"
    home_clone=$clone_record
fi
check_source
if [[ -n $clone_data_to ]]; then check_target "$clone_data_to" "$data_clone"; fi
if [[ -n $clone_home_to ]]; then check_target "$clone_home_to" "$home_clone"; fi

jq -n --arg time "$started_at" --arg context "$context" --arg project "$project" \
    --argjson controller "$controller" --argjson data "$data" --argjson home "$home" \
    --arg backup_dir "$backup_dir" --arg archive_image "$archive_image" \
    --arg data_sha "$data_sha" --arg home_sha "$home_sha" \
    --argjson data_clone "$data_clone" --argjson home_clone "$home_clone" --argjson home_sockets "$home_worker_sockets_json" '
    {
        version: 2, kind: "gascity-volume-snapshot", created_at: $time,
        docker_context: $context, compose_project: $project, service: "city",
        controller_container_id: $controller.id, controller_stopped_state: $controller.stopped_state,
        controller_image: $controller.image, volumes: {data: $data, home: $home}, backup_dir: $backup_dir,
        archive_image: (if $archive_image != "" then $archive_image else null end),
        archives: (if $data_sha == "" then {} else {
            data: "city-data.tar.gz", home: (if $home_sha != "" then "city-home.tar.gz" else null end)
        } end),
        archive_sha256: ({data: $data_sha, home: $home_sha} | with_entries(select(.value != "")))
    }
    + (if ($controller.verified_exited_helpers | length) > 0 then
        {verified_exited_helpers: $controller.verified_exited_helpers} else {} end)
    + (if ($home_sockets | length) > 0 then {omitted_home_worker_sockets: $home_sockets} else {} end)
    + (if $data_sha != "" and $home_sha == "" then
        {notes: ["city-home not archived; re-login may be needed after data-only restore"]} else {} end)
    + (if $data_clone != null or $home_clone != null then
        {clone: ({data_to: $data_clone.name, home_to: $home_clone.name} | with_entries(select(.value != null))),
         clone_volumes: ({data: $data_clone, home: $home_clone} | with_entries(select(.value != null)))} else {} end)' \
    >"$work/manifest.json"
if [[ -n $data_sha ]]; then mv -- "$work/city-data.tar.gz" "$backup_dir/"; fi
if [[ -n $home_sha ]]; then mv -- "$work/city-home.tar.gz" "$backup_dir/"; fi
mv -- "$work/manifest.json" "$backup_dir/.manifest.pending"
rm -f -- "$work/job.stderr"
rmdir -- "$work"
mv -- "$backup_dir/.manifest.pending" "$backup_dir/manifest.json"
printf 'volume-snapshot: wrote %s/manifest.json\n' "$backup_dir"
