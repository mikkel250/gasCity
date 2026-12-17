#!/usr/bin/env bash
# Inspect only. Never start a job, accept an external volume, or grant extra capabilities.
set -euo pipefail
umask 077
[[ $# == 0 ]]
repo=$(cd "$(dirname "$0")/../.." && pwd -P)
filter=$repo/infra/operator/socket-job-inspect.jq
image=sha256:da1706de4ce53edc8fc113b5e0f37d1f6b1551d4055bdcdda08d929cac31acfc
d() { timeout -k 2 15 docker --context desktop-linux "$@"; }
d context inspect desktop-linux | jq -e 'length == 1 and (.[0].Endpoints.docker.Host | startswith("unix:///"))' >/dev/null
root=$(mktemp -d "${TMPDIR:-/tmp}/gc-socket-job.XXXXXXXX")
# No --env overrides are approved. Keep the image's exact ordered environment private.
d image inspect "$image" | jq -e --arg img "$image" '
  select(length == 1) | .[0] | select(.Id == $img and .Os == "linux" and .Architecture == "arm64" and
    (.Config.Volumes == null or .Config.Volumes == {}) and (.Config.Env | type == "array" and length > 0)) |
    {Id, Env: .Config.Env}' >"$root/image.json"
nonce=gc-socket-test-${root##*.}
home=${nonce}_city-home
printf 'Evidence: %s\nRetained disposable volume: %s\n' "$root" "$home"
found=$(d volume ls --filter "name=^${home}$" --format '{{.Name}}')
[[ -z $found ]]
d volume create --driver local --label "io.gascity.socket-test=$nonce" "$home" >"$root/created-volume"
check_volume() {
    d volume inspect "$home" | jq -eS --arg v "$home" --arg label "$nonce" '
      select(length == 1) | .[0] | select(.Name == $v and .Driver == "local" and .Scope == "local" and
        (.Options == null or .Options == {}) and (.Mountpoint | type == "string" and startswith("/")) and
        .Labels == {"io.gascity.socket-test": $label}) | del(.Status)'
    local users
    users=$(d ps -aq --filter "volume=$home")
    [[ -z $users ]]
}
check_volume >"$root/volume.before.json"

script='cd /from; for p; do [[ ! -L .cursor && ! -L .cursor/projects && ! -L ${p%/*} && ! -L $p && -S $p ]]; done; printf "%s\n" "$@"'
cmd=(-k 2 25 /bin/bash -euc "$script" _ .cursor/projects/test-one/worker.sock .cursor/projects/test-two/worker.sock)
expected=$(jq -cn '$ARGS.positional' --args -- "${cmd[@]}")
job=
remove_job() {
    trap - EXIT
    [[ $job =~ ^[a-f0-9]{64}$ ]]
    d container inspect "$job" | jq -e --arg id "$job" --arg label "$nonce" '
      length == 1 and (.[0] | .Id == $id and .State.Status == "created" and
        .Config.Labels["io.gascity.tier-c-snapshot"] == $label)' >/dev/null
    d rm "$job" >"$root/removed-id"
    job=
}
trap 'if [[ -n $job ]]; then remove_job; fi' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
job=$(d create --pull never --init=false --network none --read-only --no-healthcheck --log-driver none --user 0:0 \
    --cap-drop ALL --cap-add DAC_OVERRIDE --security-opt no-new-privileges:true --workdir / \
    --label "io.gascity.tier-c-snapshot=$nonce" --label com.docker.compose.project= --label com.docker.compose.service= \
    --mount "type=volume,source=$home,target=/from,volume-nocopy,readonly" --entrypoint /usr/bin/timeout "$image" "${cmd[@]}")
[[ $job =~ ^[a-f0-9]{64}$ ]]
d container inspect "$job" >"$root/inspect.json"
inspect() {
    jq -es --arg id "$job" --arg img "$image" --arg v "$home" --arg label "$nonce" --argjson cmd "$expected" \
        --slurpfile image "$root/image.json" --slurpfile volume "$root/volume.before.json" -f "$filter" "$1"
}
inspect "$root/inspect.json" >"$root/positive.result"
printf 'PASS never-started one-shot, direct non-TTY command, ID-derived hostname, pinned image environment, private/default namespaces, no devices, canonical CAP_DAC_OVERRIDE, drop ALL, verified read-only NoCopy volume\n'

# Change only the saved JSON. A jq error is not an expected refusal.
reject() {
    local name=$1 mutation=$2 rc=0
    jq -e ".[0] |= ($mutation)" "$root/inspect.json" >"$root/$name.json"
    inspect "$root/$name.json" >"$root/$name.result" || rc=$?
    [[ $rc == 1 && $(<"$root/$name.result") == false ]]
    printf 'PASS refused %s\n' "$name"
}
reject init-wrapper '.HostConfig.Init = true'
reject implicit-init 'del(.HostConfig.Init)'
reject alternate-runtime '.HostConfig.Runtime = "other"'
reject tty '.Config.Tty = true'
reject changed-hostname '.Config.Hostname = "other"'
reject domainname '.Config.Domainname = "example.invalid"'
reject link-env '.HostConfig.Links = ["other:alias"]'
reject open-stdin '.Config.OpenStdin = true'
reject stdin-once '.Config.StdinOnce = true'
reject attach-stdin '.Config.AttachStdin = true'
reject detached-stdout '.Config.AttachStdout = false'
reject detached-stderr '.Config.AttachStderr = false'
reject changed-config-image '.Config.Image = "other"'
reject changed-entrypoint '.Config.Entrypoint = ["/bin/bash"]'
reject changed-command '.Config.Cmd += ["extra"]'
reject changed-path '.Path = "/bin/bash"'
reject changed-args '.Args += ["extra"]'
reject enabled-healthcheck '.Config.Healthcheck.Test = ["CMD", "true"]'
reject wrong-status '.State.Status = "exited"'
reject running '.State.Running = true'
reject paused '.State.Paused = true'
reject restarting '.State.Restarting = true'
reject oom-killed '.State.OOMKilled = true'
reject dead '.State.Dead = true'
reject nonzero-pid '.State.Pid = 1234'
reject nonzero-exit '.State.ExitCode = 1'
reject state-error '.State.Error = "failed"'
reject started-at '.State.StartedAt = "2026-01-01T00:00:00Z"'
reject finished-at '.State.FinishedAt = "2026-01-01T00:00:00Z"'
reject incomplete-state 'del(.State.Running)'
reject restart-count '.RestartCount = 1'
reject active-exec '.ExecIDs = ["other"]'
reject automatic-restart '.HostConfig.RestartPolicy.Name = "always"'
reject restart-retries '.HostConfig.RestartPolicy.MaximumRetryCount = 1'
reject automatic-removal '.HostConfig.AutoRemove = true'
reject extra-capability '.HostConfig.CapAdd += ["CAP_CHOWN"]'
reject noncanonical-capability '.HostConfig.CapAdd = ["DAC_OVERRIDE"]'
reject missing-drop '.HostConfig.CapDrop = []'
reject bash-env '.Config.Env += ["BASH_ENV=/from/test"]'
reject unexpected-env '.Config.Env += ["EXTRA=value"]'
reject changed-env '.Config.Env[0] += "-changed"'
reject missing-env '.Config.Env |= .[1:]'
reject host-pid '.HostConfig.PidMode = "host"'
reject host-ipc '.HostConfig.IpcMode = "host"'
reject host-uts '.HostConfig.UTSMode = "host"'
reject host-userns '.HostConfig.UsernsMode = "host"'
reject host-cgroupns '.HostConfig.CgroupnsMode = "host"'
reject device-mapping '.HostConfig.Devices = [{PathOnHost:"/dev/test", PathInContainer:"/dev/test", CgroupPermissions:"rw"}]'
reject device-request '.HostConfig.DeviceRequests = [{Count:1, Capabilities:[["gpu"]]}]'
reject device-rule '.HostConfig.DeviceCgroupRules = ["c 1:3 rw"]'
reject malformed-devices '.HostConfig.Devices = false'
reject malformed-ports '.HostConfig.PortBindings = false'
reject malformed-binds '.HostConfig.Binds = false'
reject malformed-volumes-from '.HostConfig.VolumesFrom = false'
reject malformed-tmpfs '.HostConfig.Tmpfs = false'
reject keyed-mounts '.Mounts = {entry: .Mounts[0]}'
reject wrong-resolved-source '.Mounts[0].Source = "/other/_data"'
reject wrong-volume '(.Mounts[0].Name, .HostConfig.Mounts[0].Source) = "wrong-home"'
reject wrong-resolved-target '.Mounts[0].Destination = "/other"'
reject wrong-requested-source '.HostConfig.Mounts[0].Source = "wrong-home"'
reject writable-resolved '.Mounts[0].RW = true'
reject writable-requested '.HostConfig.Mounts[0].ReadOnly = false'
reject copy-enabled '.HostConfig.Mounts[0].VolumeOptions.NoCopy = false'
reject subpath '.HostConfig.Mounts[0].VolumeOptions.Subpath = "other"'
reject extra-mount '.Mounts += [.Mounts[0] | .Destination = "/other"]'
remove_job
check_volume >"$root/volume.after.json"
cmp "$root/volume.before.json" "$root/volume.after.json"
printf 'PASS removed unstarted job by ID; disposable volume unchanged and unused\n'
