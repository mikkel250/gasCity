#!/usr/bin/env python3
"""Fail-closed allowlist policy for the effective Docker Compose configuration.

  compose-policy.py <rendered.json> [...]

Each argument is the output of `docker compose config --format json` for one
supported stack, with "__stack__" naming the files. security-scan.sh renders
them with a pinned Docker CLI, so overlay tags (!reset, !override), variable
defaults, anchors and YAML truthy values are already resolved the way Compose
resolves them when it starts a container. Trivy and Semgrep don't scan
Compose, so this is the only check on the files that start the factory.

It is an allowlist: any top-level, service, volume or network key not listed
below fails, so a new capability (ports, secrets, devices, volumes_from, extra
security options, ...) needs a deliberate policy change. Loosening this file
is an owner-merge change (AGENTS.md).
"""
import json
import sys

TOP_KEYS = {'name', 'services', 'volumes', 'networks'}
SERVICE_KEYS = {'build', 'cap_drop', 'command', 'entrypoint', 'healthcheck', 'image', 'init',
                'network_mode', 'networks', 'pull_policy', 'security_opt', 'stop_grace_period',
                'volumes'}
MOUNT_KEYS = {'type', 'source', 'target', 'volume', 'read_only'}
VOLUME_KEYS = {'name', 'external'}
NETWORK_KEYS = {'name', 'ipam'}  # Compose renders an empty ipam on the default network
SECURITY_OPTS = {'no-new-privileges:true'}
NETWORK_MODES = {'none'}


def unknown(where, obj, allowed):
    return [f'{where}: unreviewed key {k}' for k in sorted(set(obj) - allowed)]


def check_service(where, svc):
    errs = unknown(where, svc, SERVICE_KEYS)
    opts = {str(o).lower().replace('=', ':') for o in svc.get('security_opt') or []}
    errs += [f'{where}: security_opt {o} not allowed' for o in sorted(opts - SECURITY_OPTS)]
    if 'no-new-privileges:true' not in opts:
        errs.append(f'{where}: missing security_opt no-new-privileges:true')
    if 'ALL' not in [str(c).upper() for c in svc.get('cap_drop') or []]:
        errs.append(f'{where}: missing cap_drop: [ALL]')
    mode = svc.get('network_mode')
    if mode is not None and str(mode).lower() not in NETWORK_MODES:
        errs.append(f'{where}: network_mode: {mode}')
    for mount in svc.get('volumes') or []:
        if not isinstance(mount, dict) or mount.get('type') != 'volume':
            errs.append(f'{where}: non-volume mount: {mount}')
        else:
            errs += unknown(f'{where} mount {mount.get("target")}', mount, MOUNT_KEYS)
    return errs


def check_stack(doc):
    stack = doc.pop('__stack__', '?')
    errs = unknown(stack, doc, TOP_KEYS)
    services = doc.get('services') or {}
    if not services:
        errs.append(f'{stack}: no services rendered')
    for name, svc in services.items():
        errs += check_service(f'{stack} service {name}', svc or {})
    for name, vol in (doc.get('volumes') or {}).items():
        errs += unknown(f'{stack} volume {name}', vol or {}, VOLUME_KEYS)
    for name, net in (doc.get('networks') or {}).items():
        where = f'{stack} network {name}'
        errs += unknown(where, net or {}, NETWORK_KEYS)
        if (net or {}).get('ipam'):
            errs.append(f"{where}: ipam settings {net['ipam']}")
        if str((net or {}).get('name', '')).lower() in ('host', 'bridge'):
            errs.append(f"{where}: name {net['name']}")
    return errs, len(services)


def main(paths):
    if not paths:
        sys.exit('compose-policy: no rendered stacks given')
    errs, services = [], 0
    for path in paths:
        with open(path) as fh:
            e, n = check_stack(json.load(fh))
        errs += e
        services += n
    for e in errs:
        print(f'compose-policy: {e}', file=sys.stderr)
    print(f'compose-policy: {len(paths)} stacks, {services} services, {len(errs)} violations')
    return 1 if errs else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
