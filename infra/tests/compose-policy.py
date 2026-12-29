#!/usr/bin/env python3
"""Fail-closed allowlist policy for the effective Docker Compose configuration.

  compose-policy.py --root <repo> --snapshot <file> [--update] <rendered.json> [...]

Each argument is the output of `docker compose config --format json` for one
supported stack, with "__stack__" naming the files. A stack rendered the
way the host runs it ("live: ...") may instead hold "__render_error__", the
missing ${VAR:?} error Compose printed; that is snapshotted, not checked. security-scan.sh renders
them with a pinned Docker CLI, so overlay tags (!reset, !override), variable
defaults, anchors and YAML truthy values are already resolved the way Compose
resolves them when it starts a container. Trivy and Semgrep don't scan
Compose, so this is the only check on the files that start the factory.

Two checks, both fail closed:
  - An allowlist of keys and values. Any top-level, service, mount, volume or
    network key not listed below fails, so a new capability (ports, secrets,
    devices, volumes_from, extra security options, ...) needs a policy change.
  - A snapshot. The rendered stacks, with the repo path replaced by <repo>,
    must equal the committed snapshot exactly. This catches every change the
    allowlist can't express (nested build options, a dropped network_mode:
    none, an extra network) and shows it as a diff. --update rewrites the
    snapshot after the allowlist passes.
One stack may pass an environment variable: LOGIN_FILE passes LOGIN_VARIABLE, by
name. Every render sets it to a sentinel of its own, so any other value is
written in a file, is a default or comes from another input, and fails. So does
the login's sentinel anywhere else. Environment values are never printed or
written to the snapshot, except the sentinels: one may be a real token.
Changing this file or the snapshot is an owner-merge change (AGENTS.md).
"""
import argparse
import difflib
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
# The Claude login of a Haiku factory (infra/operator/claude-factory-up).
LOGIN_FILE, LOGIN_VARIABLE = 'infra/compose-claude-login.yaml', 'CLAUDE_CODE_OAUTH_TOKEN'
# What security-scan.sh gives that variable, and every other one.
LOGIN_SENTINEL, SENTINEL = 'policy-login-sentinel', 'policy-sentinel'


def unknown(where, obj, allowed):
    return [f'{where}: unreviewed key {k}' for k in sorted(set(obj) - allowed)]


def redacted(doc):
    """A copy without the environment values."""
    doc = json.loads(json.dumps(doc))
    for svc in (doc.get('services') or {}).values():
        if svc and 'environment' in svc:
            values = svc['environment']
            svc['environment'] = {name: value if value in (SENTINEL, LOGIN_SENTINEL) else '<redacted>'
                                  for name, value in values.items()} if isinstance(values, dict) else '<redacted>'
    return doc


def check_service(where, svc, login=False):
    errs = unknown(where, svc, SERVICE_KEYS | ({'environment'} if login else set()))
    if login and svc.get('environment') != {LOGIN_VARIABLE: LOGIN_SENTINEL}:
        errs.append(f'{where}: environment must be {LOGIN_VARIABLE} alone, required from the caller')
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
    if '__render_error__' in doc:
        if set(doc) != {'__render_error__'} or not stack.startswith('live: '):
            return [f'{stack}: unexpected render error record'], 0
        return [], 0
    errs = unknown(stack, doc, TOP_KEYS)
    services = doc.get('services') or {}
    if not services:
        errs.append(f'{stack}: no services rendered')
    login = LOGIN_FILE in stack.split(' ')
    if json.dumps(doc).count(LOGIN_SENTINEL) != login:
        errs.append(f'{stack}: {LOGIN_VARIABLE} may reach the environment of the login overlay and nothing else')
    for name, svc in services.items():
        errs += check_service(f'{stack} service {name}', svc or {}, login)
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


def normalize(doc, root):
    text = json.dumps(doc, sort_keys=True).replace(json.dumps(root)[1:-1], '<repo>')
    return json.loads(text)


def check_snapshot(stacks, path, update):
    current = json.dumps(stacks, indent=2, sort_keys=True) + '\n'
    if update:
        with open(path, 'w') as fh:
            fh.write(current)
        print(f'compose-policy: wrote {path}')
        return []
    try:
        with open(path) as fh:
            committed = fh.read()
    except FileNotFoundError:
        return [f'snapshot {path} missing; run with COMPOSE_SNAPSHOT_UPDATE=1 and review it']
    if committed == current:
        return []
    try:
        shown = json.dumps({name: redacted(doc) for name, doc in json.loads(committed).items()}, indent=2, sort_keys=True)
    except (ValueError, AttributeError):
        return [f'snapshot {path} is not a snapshot; regenerate it with COMPOSE_SNAPSHOT_UPDATE=1']
    diff = difflib.unified_diff(shown.splitlines(), current.splitlines(), path, 'rendered', lineterm='', n=2)
    print('\n'.join(diff), file=sys.stderr)
    return [f'rendered config differs from {path}; review the diff, then regenerate with COMPOSE_SNAPSHOT_UPDATE=1']


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument('--root', required=True)
    ap.add_argument('--snapshot', required=True)
    ap.add_argument('--update', action='store_true')
    ap.add_argument('rendered', nargs='+')
    a = ap.parse_args(argv)
    errs, services, stacks = [], 0, {}
    for path in a.rendered:
        with open(path) as fh:
            doc = normalize(json.load(fh), a.root)
        name = doc.get('__stack__', path)
        if name in stacks:
            errs.append(f'{name}: rendered twice')
        e, n = check_stack(dict(doc))
        stacks[name] = redacted({k: v for k, v in doc.items() if k != '__stack__'})
        errs += e
        services += n
    if a.update and errs:
        errs.append('snapshot not updated: fix the policy violations first')
    else:
        errs += check_snapshot(stacks, a.snapshot, a.update)
    for e in errs:
        print(f'compose-policy: {e}', file=sys.stderr)
    print(f'compose-policy: {len(a.rendered)} stacks, {services} services, {len(errs)} violations')
    return 1 if errs else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
