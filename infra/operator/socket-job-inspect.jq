# jq -es -f: one docker container inspect response. Supply id, img, label,
# v (verified home volume) and cmd (expected argv) independently of inspect.
# --slurpfile image: pinned image {Id, Env: .Config.Env}; no env overrides.
# --slurpfile volume: independently verified home volume inspect object.
def no_list: . == null or . == [];
def no_map: . == null or . == {};

# One never-started job, with no previous exit, active exec or automatic
# restart/removal. A status string alone cannot establish these invariants.
def unstarted_job:
  .State == {
    Status: "created", Running: false, Paused: false, Restarting: false, OOMKilled: false, Dead: false,
    Pid: 0, ExitCode: 0, Error: "", StartedAt: "0001-01-01T00:00:00Z", FinishedAt: "0001-01-01T00:00:00Z"
  } and .RestartCount == 0 and (.ExecIDs | no_list) and
  .HostConfig.RestartPolicy == {Name: "no", MaximumRetryCount: 0} and .HostConfig.AutoRemove == false;

# Check inspectable launch inputs, not a running process or daemon internals.
# No init wrapper, interactive input, legacy link env or TTY-derived TERM.
# Docker derives HOSTNAME from the full ID returned by create, not image Env.
def socket_process:
  .HostConfig.Runtime == "runc" and .HostConfig.Init == false and (.HostConfig.Links | no_list) and
  .Config.Hostname == $id[:12] and .Config.Domainname == "" and .Config.Env == $image[0].Env and
  .Config.Tty == false and .Config.OpenStdin == false and .Config.StdinOnce == false and
  .Config.AttachStdin == false and .Config.AttachStdout == true and .Config.AttachStderr == true and
  .Config.User == "0:0" and .Config.WorkingDir == "/" and
  .Config.Entrypoint == ["/usr/bin/timeout"] and .Config.Cmd == $cmd and
  .Path == "/usr/bin/timeout" and .Args == $cmd and .Config.Healthcheck == {Test: ["NONE"]};

($id | type == "string" and length == 64 and test("^[a-f0-9]{64}$")) and
($image | length == 1 and .[0].Id == $img and (.[0].Env | type == "array" and length > 0 and all(.[]; type == "string"))) and
($volume | length == 1 and .[0].Name == $v and (.[0].Mountpoint | type == "string" and startswith("/"))) and
length == 1 and (.[0] | type == "array" and length == 1 and (.[0] |
  .Id == $id and .Image == $img and .Config.Image == $img and unstarted_job and socket_process and
  .Config.Labels["io.gascity.tier-c-snapshot"] == $label and
  .Config.Labels["com.docker.compose.project"] == "" and .Config.Labels["com.docker.compose.service"] == "" and
  .HostConfig.NetworkMode == "none" and .HostConfig.ReadonlyRootfs == true and
  .HostConfig.PidMode == "" and .HostConfig.IpcMode == "private" and .HostConfig.UTSMode == "" and
  .HostConfig.UsernsMode == "" and .HostConfig.CgroupnsMode == "private" and
  (.HostConfig.Devices | no_list) and (.HostConfig.DeviceRequests | no_list) and (.HostConfig.DeviceCgroupRules | no_list) and
  .HostConfig.Privileged == false and .HostConfig.SecurityOpt == ["no-new-privileges:true"] and
  # Docker canonicalizes --cap-add DAC_OVERRIDE. Require the entire inspected set.
  .HostConfig.CapDrop == ["ALL"] and .HostConfig.CapAdd == ["CAP_DAC_OVERRIDE"] and
  .HostConfig.LogConfig.Type == "none" and (.HostConfig.PortBindings | no_map) and
  (.HostConfig.Binds | no_list) and (.HostConfig.VolumesFrom | no_list) and (.HostConfig.Tmpfs | no_map) and
  .Mounts == [{Type: "volume", Driver: "local", Name: $v, Source: $volume[0].Mountpoint,
               Destination: "/from", Mode: "z", RW: false, Propagation: ""}] and
  .HostConfig.Mounts == [{Type: "volume", Source: $v, Target: "/from", ReadOnly: true, VolumeOptions: {NoCopy: true}}]
))
