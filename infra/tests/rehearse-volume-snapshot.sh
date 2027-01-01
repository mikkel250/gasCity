#!/usr/bin/env bash
# Disposable Docker rehearsal; does not resolve or mount any live/staging volumes.
set -euo pipefail
umask 077
repo=$(cd "$(dirname "$0")/../.." && pwd -P)
context=${DOCKER_CONTEXT:-desktop-linux}
image=${1:?usage: rehearse-volume-snapshot.sh sha256:FULL_LOCAL_IMAGE_ID}
[[ $image =~ ^sha256:[0-9a-f]{64}$ ]]
engine=$(command -v docker)
D=("$engine" --context "$context")
[[ $("${D[@]}" image inspect --format '{{.Id}}' "$image") == "$image" ]]
root=$(mktemp -d "${TMPDIR:-/tmp}/gc-volume-snapshot.XXXXXXXX")
nonce=$(printf '%s' "${root##*.}" | tr '[:upper:]' '[:lower:]')
project="gc-volume-test-$nonce"
staging="$project-clone"
restored="$project-restore"
recheck="$project-recheck"
data="${project}_city-data"
home="${project}_city-home"
cd "$root"
printf 'Evidence: %s\n' "$root"

jobs=()
archive_seed=
labelled_image=
fixture_label=io.gascity.snapshot.rehearsal
claim_label=io.gascity.snapshot.clone
report_volumes() {
    local label=$1
    "${D[@]}" volume ls --filter "label=$label" --format "Retained volume {{.Name}} ($label)"
}
report_clone_volumes() {
    local backup=$1 claim
    if [[ -f $backup/manifest.json ]]; then
        claim=$(jq -er --arg k "$claim_label" '.clone_volumes.data.labels[$k] | select(startswith(".incomplete."))' \
            "$backup/manifest.json") || return 1
    else
        local incomplete=("$backup"/.incomplete.*)
        [[ -d ${incomplete[0]} ]] || return 0
        [[ ${#incomplete[@]} == 1 ]] || return 1
        claim=${incomplete[0]##*/}
    fi
    report_volumes "$claim_label=$claim"
}
cleanup() {
    local rc=$? id cleanup_rc=0
    trap - EXIT
    for id in "${jobs[@]+${jobs[@]}}"; do
        "${D[@]}" rm -f "$id" >/dev/null || cleanup_rc=1
    done
    report_volumes "$fixture_label=$nonce" || cleanup_rc=1
    report_clone_volumes clone || cleanup_rc=1
    report_clone_volumes recheck || cleanup_rc=1
    if [[ $archive_seed =~ ^[0-9a-f]{64}$ ]]; then
        "${D[@]}" rm "$archive_seed" >/dev/null || cleanup_rc=1
    fi
    if [[ $labelled_image =~ ^sha256:[0-9a-f]{64}$ && $labelled_image != "$image" ]]; then
        if [[ $("${D[@]}" image inspect -f "{{index .Config.Labels \"$fixture_label\"}}" "$labelled_image") == "$nonce" ]]; then
            "${D[@]}" image rm "$labelled_image" >/dev/null || cleanup_rc=1
        else
            printf 'Refusing to remove an image without the rehearsal label: %s\n' "$labelled_image" >&2
            cleanup_rc=1
        fi
    fi
    ((rc == 0)) || exit "$rc"
    exit "$cleanup_rc"
}
trap cleanup EXIT

volume_label_matches() {
    local vol=$1 key=$2 value=$3 details
    details=$("${D[@]}" volume inspect "$vol") || return 1
    jq -e --arg vol "$vol" --arg k "$key" --arg value "$value" \
        'length == 1 and (.[0] | .Name == $vol and .Labels[$k] == $value)' <<<"$details" >/dev/null
}
new_volume() {
    local v=$1 found
    shift
    found=$("${D[@]}" volume ls --filter "name=^${v}$" --format '{{.Name}}')
    [[ -z $found ]]
    "${D[@]}" volume create --label "$fixture_label=$nonce" "$@" "$v" >/dev/null
    volume_label_matches "$v" "$fixture_label" "$nonce"
}
fixture_job() {
    "${D[@]}" run --rm -i --pull never --network none --no-healthcheck --read-only --log-driver none \
        --user 0:0 --mount "type=volume,source=$1,target=/tree,volume-nocopy${2}" \
        --entrypoint "$3" "$image" "${@:4}"
}
controller() {
    local id oneoff_label=$1 home_mount=$2 command=$3
    shift 3
    id=$("${D[@]}" create --pull never --network none --no-healthcheck --log-driver none \
        --label "com.docker.compose.project=$project" --label com.docker.compose.service=city \
        --label "com.docker.compose.oneoff=$oneoff_label" \
        --mount "type=volume,source=$data,target=/factory,volume-nocopy,readonly" \
        --mount "type=volume,source=$home_mount,target=/home/factory,volume-nocopy,readonly" \
        "$@" --entrypoint /bin/bash "$image" -c "$command")
    jobs+=("$id")
    "${D[@]}" start "$id" >/dev/null
    if [[ $command == 'exit 0' ]]; then
        [[ $("${D[@]}" wait "$id") == 0 ]]
    fi
}
snapshot() {
    local name=$1
    shift
    bash "$repo/infra/operator/volume-snapshot.sh" --context "$context" --project "$project" \
        --backup-dir "$root/$name" "$@" >"$root/$name.stdout" 2>"$root/$name.stderr"
}
reject() {
    local name=$1 why=$2
    shift 2
    if snapshot "$name" "$@"; then
        printf 'Unexpected success: %s\n' "$name" >&2
        exit 1
    fi
    grep -F -- "$why" "$root/$name.stderr"
    [[ ! -e $root/$name/manifest.json ]]
}

# No default project, from the option or the environment: a default goes stale when the factory is replaced.
if COMPOSE_PROJECT=$project bash "$repo/infra/operator/volume-snapshot.sh" --context "$context" --skip-archive \
    --backup-dir "$root/no-project" >no-project.stdout 2>no-project.stderr; then
    echo 'Unexpected success: no-project' >&2; exit 1
fi
grep -F -- '--project is required' no-project.stderr
[[ ! -e no-project ]]
new_volume "$data"
new_volume "$home"
controller False "$home" 'exit 0'
cid=${jobs[0]}
controller True "$home" 'exit 0'
oneoff=${jobs[1]}
# Put the newer one-shot first, as on the affected Engine.
[[ $("${D[@]}" ps -aq --no-trunc --filter "label=com.docker.compose.project=$project" | head -n 1) == "$oneoff" ]]
snapshot manifest-only --skip-archive || { grep . manifest-only.stderr >&2; exit 1; }
jq -e --arg cid "$cid" --arg image "$image" --arg d "$data" --arg h "$home" '
    .controller_container_id == $cid and .controller_image == $image and
    .volumes.data.name == $d and .volumes.home.name == $h and
    (.volumes.data.created_at | length > 0) and .volumes.data.driver == "local" and
    .archives == {} and .archive_image == null' manifest-only/manifest.json >/dev/null
reject missing-image 'requires --archive-image'
reject tag 'full local image ID' --archive-image alpine:latest
missing_image=sha256:$(printf '%064d' 0)
reject absent-image 'not available locally' --archive-image "$missing_image"

# Exercise an actual Docker listing failure without disrupting the daemon.
mkdir bin
printf '%s\n' '#!/usr/bin/env bash' \
    'if [[ $3:$4 == ps:-q ]]; then exit 42; fi' \
    'exec "$REAL_DOCKER" "$@"' >bin/docker
chmod +x bin/docker
export REAL_DOCKER=$engine
PATH="$root/bin:$PATH" reject users-query 'cannot verify users' --skip-archive
controller True "$home" 'exec sleep 120'
reject active-volume 'has active containers' --skip-archive
active=${jobs[2]}
"${D[@]}" stop -t 1 "$active" >/dev/null

# A manually labeled helper can share the project/service without Compose's one-off label.
legacy_helper() {
    local slot=$1 mode=$2 activity=$3
    shift 3
    helper=$("${D[@]}" create --pull never --network none --no-healthcheck --log-driver none \
        --label "com.docker.compose.project=$project" --label com.docker.compose.service=city \
        --mount "type=volume,source=$data,target=/factory,volume-nocopy${mode}" "$@" \
        --entrypoint /bin/bash "$image" -c "$activity")
    jobs[$slot]=$helper
    "${D[@]}" start "$helper" >/dev/null
    if [[ $activity == 'exit 0' ]]; then [[ $("${D[@]}" wait "$helper") == 0 ]]; fi
}
remove_legacy_helper() {
    local slot=$1
    "${D[@]}" rm "${jobs[$slot]}" >/dev/null
    unset 'jobs[$slot]'
}
legacy_helper 3 ',readonly' 'exit 0'
first=$helper
helper_scratch=$(printf '%s' "$project-helper" | shasum -a 256 | cut -d ' ' -f 1)
new_volume "$helper_scratch"
legacy_helper 4 ',readonly' 'exit 0' --mount "type=volume,source=$helper_scratch,target=/scratch,volume-nocopy"
second=$helper
reject unaccounted-helper 'controller/one-shot labels' --skip-archive --allow-exited-helper "$first"
snapshot accounted-helper --skip-archive --allow-exited-helper "$first" --allow-exited-helper "$second" || { grep . accounted-helper.stderr >&2; exit 1; }
first_state=$("${D[@]}" inspect -f '{{.State.Status}} {{.State.StartedAt}} {{.State.FinishedAt}}' "$first")
second_state=$("${D[@]}" inspect -f '{{.State.Status}} {{.State.StartedAt}} {{.State.FinishedAt}}' "$second")
jq -e --arg first "$first" --arg second "$second" --arg s1 "$first_state" --arg s2 "$second_state" --arg cid "$cid" '
    .controller_container_id == $cid and ([.verified_exited_helpers[] | [.id, .stopped_state]] | sort) ==
      ([[$first, $s1], [$second, $s2]] | sort)' accounted-helper/manifest.json >/dev/null
reject duplicate-helper 'unknown or unverified' --skip-archive --allow-exited-helper "$first" --allow-exited-helper "$first" --allow-exited-helper "$second"
reject listed-controller 'unknown or unverified' --skip-archive --allow-exited-helper "$cid" --allow-exited-helper "$first" --allow-exited-helper "$second"
remove_legacy_helper 4
reject missing-listed-helper 'unknown or unverified' --skip-archive --allow-exited-helper "$first" --allow-exited-helper "$second"
remove_legacy_helper 3
legacy_helper 3 '' 'exit 0'
reject writable-listed-helper 'unknown or unverified' --skip-archive --allow-exited-helper "$helper"
remove_legacy_helper 3
source_mountpoint=$("${D[@]}" volume inspect -f '{{.Mountpoint}}' "$data")
# Standalone bind users have no Compose labels or named volume mounts.
for role in unrelated data data-parent home; do
    case $role in
        unrelated) vol=$helper_scratch ;;
        data|data-parent) vol=$data ;;
        home) vol=$home ;;
    esac
    mountpoint=$("${D[@]}" volume inspect -f '{{.Mountpoint}}' "$vol")
    if [[ $role == data-parent ]]; then
        [[ $mountpoint == */"$data"/_data ]]  # Only the fixture volume's own parent.
        mountpoint=${mountpoint%/*}
    fi
    jobs[3]=$("${D[@]}" create --pull never --network none --no-healthcheck --log-driver none \
        --mount "type=bind,source=$mountpoint,target=/alias,readonly" \
        --entrypoint /bin/bash "$image" -c 'exec sleep 120')
    "${D[@]}" start "${jobs[3]}" >/dev/null
    if [[ $role == unrelated ]]; then
        snapshot unrelated-bind --skip-archive || { grep . unrelated-bind.stderr >&2; exit 1; }
    else
        reject "active-bind-$role" "volume $vol has active containers" --skip-archive
    fi
    "${D[@]}" stop -t 1 "${jobs[3]}" >/dev/null
    if [[ $role == data ]]; then
        snapshot exited-bind --skip-archive || { grep . exited-bind.stderr >&2; exit 1; }
    fi
    remove_legacy_helper 3
done
legacy_helper 3 ',readonly' 'exit 0' --mount "type=bind,source=$source_mountpoint,target=/alias"
reject writable-bind-helper 'unknown or unverified' --skip-archive --allow-exited-helper "$helper"
remove_legacy_helper 3
helper_alias=$(printf '%s' "$project-helper-alias" | shasum -a 256 | cut -d ' ' -f 1)
new_volume "$helper_alias" --opt type=none --opt o=bind --opt "device=$source_mountpoint"
legacy_helper 3 ',readonly' 'exit 0' --mount "type=volume,source=$helper_alias,target=/alias,volume-nocopy"
reject writable-volume-alias-helper 'unsupported volume metadata' --skip-archive --allow-exited-helper "$helper"
remove_legacy_helper 3
jobs[3]=$("${D[@]}" create --pull never --network none --no-healthcheck --log-driver none \
    --mount "type=volume,source=$helper_alias,target=/alias,volume-nocopy" \
    --entrypoint /bin/bash "$image" -c 'exec sleep 120')
"${D[@]}" start "${jobs[3]}" >/dev/null
reject active-volume-alias 'cannot establish distinct backing' --skip-archive
"${D[@]}" stop -t 1 "${jobs[3]}" >/dev/null
remove_legacy_helper 3
legacy_helper 3 ',readonly' 'exec sleep 120'
reject running-listed-helper 'unknown or unverified' --skip-archive --allow-exited-helper "$helper"
"${D[@]}" stop -t 1 "$helper" >/dev/null
remove_legacy_helper 3

for vol in "$data" "$home"; do
    fixture_job "$vol" '' /usr/bin/python3 - "$vol" <<'PY'
import os
import pathlib
import struct
import sys

os.chdir('/tree')
pathlib.Path('private').mkdir()
f = pathlib.Path('private/.secret')
f.write_text(sys.argv[1])
os.link(f, 'hard-link')
os.symlink('private/.secret', 'sym-link')
os.symlink('missing', 'dangling-link')
os.chown(f, 10001, 10002)
os.chown('sym-link', 10002, 10001, follow_symlinks=False)
os.chmod(f, 0o2640)
os.setxattr(f, 'user.snapshot-test', b'\x00binary')
# Linux POSIX ACL encoding: owner, named user, group, mask, other.
acl = struct.pack('<I', 2) + b''.join(struct.pack('<HHI', tag, perms, uid) for tag, perms, uid in [
    (1, 6, 0xffffffff), (2, 4, 10003), (4, 0, 0xffffffff), (16, 4, 0xffffffff), (32, 0, 0xffffffff)])
os.setxattr(f, 'system.posix_acl_access', acl)
os.chown('private', 10001, 10003)
os.chmod('private', 0o2700)
os.chown('.', 10002, 10003)
os.chmod('.', 0o750)
for p in [f, 'sym-link', 'dangling-link', 'private', '.']:
    os.utime(p, ns=(1600000000000000000, 1600000000123456789), follow_symlinks=False)
PY
done

# GNU tar warns (but may exit zero) on the socket. The helper must not publish a manifest.
fixture_job "$data" '' /usr/bin/python3 -c \
    'import socket; s = socket.socket(socket.AF_UNIX); s.bind("/tree/ignored.sock")'
reject archive-warning 'job failed or emitted warnings' --archive-image "$image"
grep -F 'socket ignored' archive-warning/.incomplete.*/job.stderr
fixture_job "$data" '' /usr/bin/python3 -c \
    'import os; os.unlink("/tree/ignored.sock"); os.utime("/tree", ns=(1600000000000000000, 1600000000123456789))'

# Shorten only the snapshot's known timeouts and simulate stalled Docker CLI
# calls for the specific archive job this invocation creates.
mkdir timeout-bin
REAL_TIMEOUT=$(command -v timeout)
export REAL_TIMEOUT
read -r -d '' timeout_shim <<'BASH' || true
#!/usr/bin/env bash
[[ $1 == -k && $2 == 2 ]] || exit 99
case "$STALL_CALL:$3:${7-}:${8-}" in
    attach:1800:start:-a|attach-and-cleanup:1800:start:-a|attach-and-cleanup:15:rm:-f|normal-remove:15:rm:*)
        if [[ $STALL_CALL != normal-remove || ${8-} != -f ]]; then
            exec "$REAL_TIMEOUT" -k 0.1 0.3 "${@:4}"
        fi ;;
esac
exec "$REAL_TIMEOUT" "$@"
BASH
printf '%s\n' "$timeout_shim" >timeout-bin/timeout
read -r -d '' docker_shim <<'BASH' || true
#!/usr/bin/env bash
set -euo pipefail
case "${3-}:${4-}" in
    create:*)
        id=$("$REAL_DOCKER" "$@")
        [[ $id =~ ^[0-9a-f]{64}$ ]]
        printf '%s\n' "$id" > "$JOB_RECORD"
        printf '%s\n' "$id"
        exit 0 ;;
    container:inspect)
        if [[ $STALL_CALL == bad-inspect && ${5-} == -f && ${7-} == "$(<"$JOB_RECORD")" ]]; then
            printf '%s\n' 'exited 0'
            exit 124
        fi ;;
    start:-a|rm:*)
        id=$(<"$JOB_RECORD")
        [[ ${5:-$4} == "$id" ]] || exit 99
        case "$STALL_CALL:$3:$4" in
            attach:start:-a|attach-and-cleanup:start:-a|attach-and-cleanup:rm:-f|normal-remove:rm:"$id")
                trap '' TERM
                exec sleep 30 ;;
            cancel:start:-a)
                : > "$JOB_RECORD.attaching"
                exec sleep 30 ;;
        esac ;;
esac
exec "$REAL_DOCKER" "$@"
BASH
printf '%s\n' "$docker_shim" >timeout-bin/docker
chmod +x timeout-bin/{timeout,docker}
for stall_call in attach attach-and-cleanup normal-remove bad-inspect; do
    name=job-timeout-$stall_call
    rc=0
    PATH="$root/timeout-bin:$PATH" JOB_RECORD="$root/$name.job" STALL_CALL="$stall_call" \
        "$REAL_TIMEOUT" -k 2 12 bash "$repo/infra/operator/volume-snapshot.sh" --context "$context" --project "$project" \
        --backup-dir "$root/$name" --archive-image "$image" >"$name.stdout" 2>"$name.stderr" || rc=$?
    jobs[3]=$(<"$name.job")
    [[ $rc == 1 && ! -e $name/manifest.json ]]
    if [[ $stall_call == normal-remove ]]; then
        grep -F 'could not confirm normal removal' "$name.stderr"
    elif [[ $stall_call == bad-inspect ]]; then
        grep -F 'archive or clone job failed' "$name.stderr"
    else
        grep -F 'attach exit 137' "$name.stderr"
    fi
    if [[ $stall_call == attach-and-cleanup ]]; then
        grep -F "removal of job ${jobs[3]} not verified" "$name.stderr"
        remove_legacy_helper 3
    else
        if "${D[@]}" container inspect "${jobs[3]}" >/dev/null 2>&1; then
            printf 'Timed-out archive job was not removed: %s\n' "${jobs[3]}" >&2
            exit 1
        fi
        unset 'jobs[3]'
    fi
done

PATH="$root/timeout-bin:$PATH" JOB_RECORD="$root/cancel.job" STALL_CALL=cancel \
    python3 - "$repo/infra/operator/volume-snapshot.sh" "$context" "$project" "$root" "$image" <<'PY'
import os
from pathlib import Path
import subprocess
import sys
import time

script, context, project, root, image = sys.argv[1:]
record = Path(os.environ['JOB_RECORD'])
with Path(root, 'cancel.stderr').open('wb') as err:
    child = subprocess.Popen(['bash', script, '--context', context, '--project', project,
                              '--backup-dir', str(Path(root, 'cancel')), '--archive-image', image],
                             stderr=err, stdout=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 10
        while not record.with_suffix('.job.attaching').exists():
            assert child.poll() is None and time.monotonic() < deadline, 'attach did not start'
            time.sleep(.05)
        child.terminate()  # Signal only the snapshot shell, not its foreground process group.
        assert child.wait(timeout=8) == 143
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
assert not Path(root, 'cancel/manifest.json').exists()
PY
if "${D[@]}" container inspect "$(<cancel.job)" >/dev/null 2>&1; then
    echo 'cancelled archive job was not removed' >&2; exit 1
fi

reject source-target 'invalid clone destination' --skip-archive --archive-image "$image" --clone-data-to "$data"
# No kept factory's volumes may be a destination. The helper refuses the name before it looks for the volume.
for live in gascity-factory-clean-v1 gascity-factory-auto-v1 gascity-factory-luna-v1 gascity-factory-luna-v2 \
    gascity-factory-auto-v2 gascity-factory-auto-v3 gascity-factory-auto-v4 \
    gascity-factory-auto-v5; do
    for role in data home; do
        reject "live-target-$live-$role" 'invalid clone destination' --skip-archive --archive-image "$image" \
            --clone-$role-to "${live}_city-$role"
    done
done
# An existing empty destination is also somebody else's resource.
new_volume "${project}-occupied_city-data"
reject existing-target 'already exists' --skip-archive --archive-image "$image" \
    --clone-data-to "${project}-occupied_city-data"

# Reproduce the live collision: archive jobs inherit the exact source project/service labels.
# Commit only an unstarted auxiliary container with no mounts, never a controller or fixture volume.
archive_seed=$("${D[@]}" create --pull never --network none --no-healthcheck --log-driver none \
    --entrypoint /bin/bash "$image" -c 'exit 0')
[[ $archive_seed =~ ^[0-9a-f]{64}$ ]]
"${D[@]}" container inspect "$archive_seed" | jq -e 'length == 1 and (.[0] | .State.Status == "created" and .Mounts == [])' >/dev/null
labelled_image=$("${D[@]}" commit --change "LABEL $fixture_label=$nonce" \
    --change "LABEL com.docker.compose.project=$project" --change 'LABEL com.docker.compose.service=city' \
    --change 'LABEL com.docker.compose.oneoff=""' "$archive_seed")
[[ $labelled_image =~ ^sha256:[0-9a-f]{64}$ && $labelled_image != "$image" ]]
"${D[@]}" image inspect "$labelled_image" | jq -e --arg p "$project" --arg k "$fixture_label" --arg n "$nonce" '
    length == 1 and (.[0].Config.Labels | .[$k] == $n and .["com.docker.compose.project"] == $p and
        .["com.docker.compose.service"] == "city" and .["com.docker.compose.oneoff"] == "")' >/dev/null

worker_a=.cursor/projects/factory-pilot-a/worker.sock
worker_b=.cursor/projects/factory-pilot-b/worker.sock
omissions=(--omit-home-worker-socket "$worker_a" --omit-home-worker-socket "$worker_b")
fixture_job "$home" '' /usr/bin/python3 - "$worker_a" "$worker_b" <<'PY'
import os
from pathlib import Path
import socket
import sys

os.chdir('/tree')
for path in sys.argv[1:]:
    worker = Path(path)
    worker.parent.mkdir(parents=True)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(path)
    worker.with_name('session.json').write_text('synthetic session state\n')
# An identical suffix is not an omission. This is an ordinary durable file.
lookalike = Path('private') / sys.argv[1]
lookalike.parent.mkdir(parents=True)
lookalike.write_text('ordinary file\n')
PY
reject unlisted-home-sockets 'job failed or emitted warnings' --archive-image "$labelled_image" --archive-home
grep -F 'socket ignored' unlisted-home-sockets/.incomplete.*/job.stderr
reject remaining-home-socket 'job failed or emitted warnings' --archive-image "$labelled_image" --archive-home \
    --omit-home-worker-socket "$worker_a"
grep -F "./$worker_b: socket ignored" remaining-home-socket/.incomplete.*/job.stderr
reject unused-omission 'requires archiving or cloning city-home' --skip-archive "${omissions[@]}"
reject glob-omission 'requires .cursor/projects/PROJECT/worker.sock' --archive-image "$labelled_image" --archive-home \
    --omit-home-worker-socket '.cursor/projects/*/worker.sock'
reject duplicate-omission 'duplicate --omit-home-worker-socket path' --archive-image "$labelled_image" --archive-home \
    "${omissions[@]}" --omit-home-worker-socket "$worker_a"

# Missing, regular, symlink leaf and symlink parent paths cannot be omitted.
fixture_job "$home" '' /usr/bin/python3 - <<'PY'
import os
from pathlib import Path
import socket

projects = Path('/tree/.cursor/projects')
(projects / 'regular').mkdir()
(projects / 'regular/worker.sock').write_text('not a socket\n')
(projects / 'leaf-link').mkdir()
os.symlink('../factory-pilot-a/worker.sock', projects / 'leaf-link/worker.sock')
os.symlink('factory-pilot-a', projects / 'parent-link')
(projects / 'newline-link').mkdir()
with socket.socket(socket.AF_UNIX) as server:
    server.bind(str(projects / 'newline-link/worker.sock\n'))
os.symlink('worker.sock\n', projects / 'newline-link/worker.sock')
PY
for kind in missing regular leaf-link parent-link newline-link; do
    reject "omit-$kind" 'job failed or emitted warnings' --archive-image "$labelled_image" --archive-home \
        "${omissions[@]}" --omit-home-worker-socket ".cursor/projects/$kind/worker.sock"
    grep -F 'is not a plain Unix socket' "omit-$kind"/.incomplete.*/job.stderr
done
fixture_job "$home" '' /usr/bin/python3 -c \
    'import shutil; shutil.rmtree("/tree/.cursor/projects/newline-link")'

snapshot full --archive-image "$labelled_image" --archive-home "${omissions[@]}" || { grep . full.stderr >&2; exit 1; }
jq -e --arg image "$labelled_image" --arg a "$worker_a" --arg b "$worker_b" '
    .archive_image == $image and .archives == {data: "city-data.tar.gz", home: "city-home.tar.gz"} and
    (.archive_sha256 | keys == ["data", "home"]) and .omitted_home_worker_sockets == [$a,$b]' full/manifest.json >/dev/null
snapshot clone --archive-image "$labelled_image" --skip-archive --clone-data-to "${staging}_city-data" \
    --clone-home-to "${staging}_city-home" "${omissions[@]}" || { grep . clone.stderr >&2; exit 1; }
jq -e --arg image "$labelled_image" --arg stage "$staging" --arg a "$worker_a" --arg b "$worker_b" '
    .archive_image == $image and .archives == {} and .archive_sha256 == {} and .omitted_home_worker_sockets == [$a,$b] and
    .clone == {data_to: ($stage + "_city-data"), home_to: ($stage + "_city-home")}' clone/manifest.json >/dev/null

for role in data home; do
    arc="full/city-$role.tar.gz"
    [[ $(shasum -a 256 "$arc" | cut -d ' ' -f1) == "$(jq -r --arg role "$role" '.archive_sha256[$role]' full/manifest.json)" ]]
    gzip -t "$arc"
    vol="${restored}_city-$role"
    new_volume "$vol"
    fixture_job "$vol" '' /usr/bin/tar --extract --gzip --file=- --directory=/tree \
        --numeric-owner --same-owner --same-permissions --acls --xattrs '--xattrs-include=user.*' <"$arc"
    for variant in "$project" "$staging" "$restored"; do
        fixture_job "${variant}_city-$role" ',readonly' /usr/bin/python3 - "$role" "$variant" "$project" "$worker_a" "$worker_b" >"$role.$variant.json" <<'PY'
import json
import os
from pathlib import Path
import stat
import sys

os.chdir('/tree')
role, variant, source, *workers = sys.argv[1:]
paths = ['.', 'private', 'private/.secret', 'hard-link', 'sym-link', 'dangling-link']
if role == 'home':
    for p in workers:
        if variant == source:
            assert stat.S_ISSOCK(os.lstat(p).st_mode), p
        else:
            assert not os.path.lexists(p), p
        paths.append(str(Path(p).with_name('session.json')))
    paths.append('private/' + workers[0])
result = {}
for p in paths:
    st = os.lstat(p)
    obj = dict(mode=st.st_mode, uid=st.st_uid, gid=st.st_gid, mtime=st.st_mtime_ns)
    if stat.S_ISLNK(st.st_mode):
        obj['target'] = os.readlink(p)
    elif stat.S_ISREG(st.st_mode):
        with open(p, 'rb') as f:
            obj['content'] = f.read().hex()
        obj['xattrs'] = {a: os.getxattr(p, a).hex() for a in os.listxattr(p)}
        obj['links'] = st.st_nlink
    result[p] = obj
assert os.path.samefile('private/.secret', 'hard-link')
print(json.dumps(result, sort_keys=True))
PY
    done
    cmp "$role.$project.json" "$role.$staging.json"
    cmp "$role.$project.json" "$role.$restored.json"
    jq -e --arg p "$staging" --arg name "city-$role" '
        .[0].Labels | .["com.docker.compose.project"] == $p and .["com.docker.compose.volume"] == $name' \
        < <("${D[@]}" volume inspect "${staging}_city-$role") >/dev/null
done
# A local process can bind fresh listeners at the restored paths; no Cursor process runs.
fixture_job "${restored}_city-home" '' /usr/bin/python3 - "$worker_a" "$worker_b" <<'PY'
import os
import socket
import sys

os.chdir('/tree')
for path in sys.argv[1:]:
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(path)
        server.listen()
        with socket.socket(socket.AF_UNIX) as client:
            client.connect(path)
            connection, _ = server.accept()
            connection.close()
    os.unlink(path)
PY

# Fail the final data target inspect, after both clones were copied.
mkdir recheck-bin
printf '%s\n' '#!/usr/bin/env bash' 'set -euo pipefail' \
    'if [[ $3 == volume && ${4:-} == inspect && ${5:-} == "$RECHECK_DATA" ]]; then' \
    '    n=0; if [[ -f recheck.count ]]; then read -r n <recheck.count; fi' \
    '    n=$((n + 1)); echo "$n" >recheck.count; if ((n == 3)); then exit 42; fi' \
    'fi' 'exec "$REAL_DOCKER" "$@"' >recheck-bin/docker
chmod +x recheck-bin/docker
PATH="$root/recheck-bin:$PATH" RECHECK_DATA="${recheck}_city-data" \
    reject recheck 'clone destination changed' --skip-archive --archive-image "$image" \
    --clone-data-to "${recheck}_city-data" --clone-home-to "${recheck}_city-home" "${omissions[@]}"
recheck_work=(recheck/.incomplete.*)
[[ ${#recheck_work[@]} == 1 && -d ${recheck_work[0]} ]]
for role in data home; do
    volume_label_matches "${recheck}_city-$role" "$claim_label" "${recheck_work[0]##*/}"
done

controller False "$home" 'exit 0'
reject multiple-controllers 'expected exactly one' --skip-archive
extra=${jobs[3]}
"${D[@]}" rm "$extra" >/dev/null
unset 'jobs[3]'
"${D[@]}" rm "$cid" >/dev/null
unset 'jobs[0]'
reject missing-controller 'expected exactly one' --skip-archive
controller False "$data" 'exit 0'
reject wrong-mount 'mounts do not match' --skip-archive
wrong=${jobs[3]}
"${D[@]}" rm "$wrong" >/dev/null
unset 'jobs[3]'
controller False "$home" 'exit 0' \
    --mount "type=volume,source=$home,target=/factory/private,volume-nocopy,readonly"
reject nested-mount 'mounts do not match' --skip-archive
extra_mount=${jobs[3]}
"${D[@]}" rm "$extra_mount" >/dev/null
unset 'jobs[3]'
# Cover volume subpath separately: the visible mount names and destinations still match.
controller False "$home,volume-subpath=private" 'exit 0'
reject subpath 'mounts do not match' --skip-archive
subpath=${jobs[3]}
"${D[@]}" rm "$subpath" >/dev/null
unset 'jobs[3]'
controller False "$home" 'exit 0' --tmpfs /factory/private
reject tmpfs 'mounts do not match' --skip-archive
remove_legacy_helper 3
controller False "$home" 'exec sleep 120'
reject running-controller 'controller is not stopped' --skip-archive
printf 'PASS: controller and volume guards; data/home archive, clone, and restore metadata\n'
