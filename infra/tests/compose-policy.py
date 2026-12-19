#!/usr/bin/env python3
"""Fail-closed policy for this repo's Docker Compose files.

  compose-policy.py <file.json> [...]

Each argument is one Compose file already converted to JSON (security-scan.sh
does that with a pinned yq image). The file name is recorded in the JSON as
"__file__". Trivy and Semgrep don't scan Compose, so this is the only check on
the files that actually start the factory containers.

Every service in every file must not:
  - run privileged, add capabilities or pass through devices;
  - share the host's network, PID, IPC, UTS, user or cgroup namespace;
  - weaken seccomp/AppArmor or turn no-new-privileges off;
  - bind-mount a host path (factory state lives in named volumes only);
  - publish a port on anything but 127.0.0.1.
Services in the base compose.yaml must also keep cap_drop: [ALL] and
no-new-privileges:true, since every overlay inherits them.
"""
import json
import sys

HOST_NS = ('network_mode', 'pid', 'ipc', 'uts', 'userns_mode', 'cgroup')


def check_service(where, svc, base):
    errs = []
    if svc.get('privileged') is True:
        errs.append('privileged: true')
    if svc.get('cap_add'):
        errs.append(f"cap_add: {svc['cap_add']}")
    if svc.get('devices'):
        errs.append('devices passed through')
    for key in HOST_NS:
        if str(svc.get(key, '')).lower() == 'host':
            errs.append(f'{key}: host')
    opts = [str(o).lower().replace('=', ':') for o in svc.get('security_opt') or []]
    for o in opts:
        if 'unconfined' in o or o in ('no-new-privileges:false', 'no-new-privileges=false'):
            errs.append(f'security_opt: {o}')
    for vol in svc.get('volumes') or []:
        if isinstance(vol, dict):
            if vol.get('type') == 'bind' or str(vol.get('source', '')).startswith(('/', '.', '~', '$')):
                errs.append(f"bind mount: {vol.get('source')}")
        elif str(vol).startswith(('/', '.', '~', '$')):
            errs.append(f'bind mount: {vol}')
    for port in svc.get('ports') or []:
        if isinstance(port, dict):
            ip = port.get('host_ip')
        else:
            parts = str(port).split(':')
            ip = parts[0] if len(parts) == 3 else None
        if ip != '127.0.0.1':
            errs.append(f'port not bound to 127.0.0.1: {port}')
    if base:
        if 'ALL' not in [str(c).upper() for c in svc.get('cap_drop') or []]:
            errs.append('base service must keep cap_drop: [ALL]')
        if 'no-new-privileges:true' not in opts:
            errs.append('base service must keep no-new-privileges:true')
    return [f'{where}: {e}' for e in errs]


def main(paths):
    if not paths:
        sys.exit('compose-policy: no files given')
    errs, services, saw_base = [], 0, False
    for path in paths:
        with open(path) as fh:
            doc = json.load(fh)
        name = doc.get('__file__', path)
        base = name == 'compose.yaml'
        saw_base |= base
        for svc_name, svc in (doc.get('services') or {}).items():
            services += 1
            errs += check_service(f'{name} service {svc_name}', svc or {}, base)
    if not saw_base:
        errs.append('compose.yaml was not checked')
    if services == 0:
        errs.append('no services found')
    for e in errs:
        print(f'compose-policy: {e}', file=sys.stderr)
    print(f'compose-policy: {len(paths)} files, {services} services, {len(errs)} violations')
    return 1 if errs else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
