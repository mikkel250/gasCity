#!/usr/bin/env python3
"""Fail-closed policy for the effective Docker Compose configuration.

  compose-policy.py <rendered.json> [...]

Each argument is the output of `docker compose config --format json` for one
supported stack (compose.yaml plus overlays), with "__stack__" naming the
files. security-scan.sh renders them with a pinned Docker CLI, so overlay tags
(!reset, !override), variable defaults, anchors and YAML truthy values are
already resolved the way Compose resolves them when it starts a container.
Trivy and Semgrep don't scan Compose, so this is the only check on the files
that start the factory containers.

Every service in every stack must:
  - keep cap_drop: [ALL] and no-new-privileges:true;
  - not run privileged, add capabilities or pass through devices;
  - not share the host's network, PID, IPC, UTS, user or cgroup namespace;
  - not weaken seccomp or AppArmor;
  - mount only named volumes (no bind or tmpfs mounts), and every
    top-level volume must use the default local driver with no driver_opts;
  - publish ports only on 127.0.0.1.
"""
import json
import sys

HOST_NS = ('network_mode', 'pid', 'ipc', 'uts', 'userns_mode', 'cgroup')


def check_service(where, svc):
    errs = []
    if svc.get('privileged') not in (None, False):
        errs.append(f"privileged: {svc.get('privileged')}")
    if svc.get('cap_add'):
        errs.append(f"cap_add: {svc['cap_add']}")
    if svc.get('devices'):
        errs.append('devices passed through')
    for key in HOST_NS:
        if str(svc.get(key) or '').lower() == 'host':
            errs.append(f'{key}: host')
    opts = [str(o).lower().replace('=', ':') for o in svc.get('security_opt') or []]
    for o in opts:
        if 'unconfined' in o or o.startswith('no-new-privileges:') and o != 'no-new-privileges:true':
            errs.append(f'security_opt: {o}')
    if 'no-new-privileges:true' not in opts:
        errs.append('missing security_opt no-new-privileges:true')
    if 'ALL' not in [str(c).upper() for c in svc.get('cap_drop') or []]:
        errs.append('missing cap_drop: [ALL]')
    for vol in svc.get('volumes') or []:
        if not isinstance(vol, dict) or vol.get('type') != 'volume':
            errs.append(f'non-volume mount: {vol}')
    for port in svc.get('ports') or []:
        ip = port.get('host_ip') if isinstance(port, dict) else None
        if ip != '127.0.0.1':
            errs.append(f'port not bound to 127.0.0.1: {port}')
    return [f'{where}: {e}' for e in errs]


def check_volume(where, vol):
    vol = vol or {}
    errs = []
    if vol.get('driver') not in (None, 'local'):
        errs.append(f"volume driver: {vol.get('driver')}")
    if vol.get('driver_opts'):
        errs.append(f"volume driver_opts: {vol.get('driver_opts')}")
    return [f'{where}: {e}' for e in errs]


def main(paths):
    if not paths:
        sys.exit('compose-policy: no rendered stacks given')
    errs, services = [], 0
    for path in paths:
        with open(path) as fh:
            doc = json.load(fh)
        stack = doc.get('__stack__', path)
        svcs = doc.get('services') or {}
        if not svcs:
            errs.append(f'{stack}: no services rendered')
        for name, svc in svcs.items():
            services += 1
            errs += check_service(f'{stack} service {name}', svc or {})
        for name, vol in (doc.get('volumes') or {}).items():
            errs += check_volume(f'{stack} volume {name}', vol)
    for e in errs:
        print(f'compose-policy: {e}', file=sys.stderr)
    print(f'compose-policy: {len(paths)} stacks, {services} services, {len(errs)} violations')
    return 1 if errs else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
