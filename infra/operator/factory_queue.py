"""One locked journal of immutable queue inputs. Only the run's own record advances an item."""
from datetime import datetime, timezone
import json
import os
import re
import subprocess
import sys
import time
import uuid

from infra.operator import batch_steps as batch, factory_limits as limits
from infra.publisher import stockroom


def save(path, data):
    temp = path.with_suffix('.tmp')
    with temp.open('w') as out:
        out.write(json.dumps(data, indent=2) + '\n')
        out.flush()
        os.fsync(out.fileno())
    os.replace(temp, path)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def read(path, default=None):
    try:
        value = json.loads(path.read_bytes(), object_pairs_hook=batch.preflight.unique_json_object)
        if value is None:  # Only an absent run.json can mean unstarted.
            raise ValueError
        return value
    except FileNotFoundError:
        return default
    except (ValueError, RecursionError):
        raise batch.Stop(f'unreadable {path}') from None


def options(args):
    return dict(profile=args.profile, repo=str(args.repo.resolve()), base=args.base, target=args.target,
                publish=args.publish or args.merge, merge=args.merge, automatic=True,
                **({'account': args.account} if args.account else {}))


def items(root):
    entries = read(root / 'queue.json', [])
    if not isinstance(entries, list) or not all(isinstance(item, dict) and isinstance(item.get('id'), str)
            and re.fullmatch('[a-f0-9]{16}', item['id']) for item in entries):
        raise batch.Stop('invalid queue.json')
    return entries


def unfinished(data):
    return data.get('summary', {}).get('outcome') in (None, 'paused', 'no_result')


def merged(root, item):
    data = read(root / item['id'] / 'run.json')
    return bool(data) and data.get('summary', {}).get('outcome') == 'merged'


def add(root, args):
    queue = items(root)
    opts = options(args)
    limits.settings(root)
    try:
        stockroom.merge_target(args.base, args.target)
        spec = batch.preflight.read_spec(args.spec).decode('utf-8')
    except stockroom.Refused as exc:
        raise batch.Stop(exc.reason) from None
    except ValueError:
        raise batch.Stop('expected a small UTF-8 spec file') from None
    digest = batch.runner.sha256(spec.encode())
    for item in queue:
        if item['options'] == opts and item['spec_sha256'] == digest:
            print('Already queued:', item['id'])
            return
    if args.base:
        if not all(merged(root, item) for item in queue):
            raise batch.Stop('give --base for the first item only, or after every item has merged; '
                             'later items use the preceding merge')
    elif not queue:
        raise batch.Stop('give --base for the first item')
    elif queue[-1]['options']['repo'] != opts['repo']:
        raise batch.Stop('all queued specs must use the same repository')
    # The copied spec and allocated ID become visible together. A lost acknowledgement is safe to retry.
    entry = dict(id=uuid.uuid4().hex[:16], spec=spec, spec_sha256=digest, options=opts)
    queue.append(entry)
    save(root / 'queue.json', queue)
    print('Queued:', entry['id'])


def show(root):
    for item in items(root):
        data = read(root / item['id'] / 'run.json')
        summary = data.get('summary', {}) if data else {}
        state = summary.get('outcome', 'running' if data else 'queued')
        account = item['options'].get('account')
        print(item['id'], state, summary.get('until', ''), item['options']['profile'],
              *([f'account {account}'] if account else []), item['spec_sha256'])


def clear(root):
    entries = items(root)
    if not entries:
        print('The queue is empty.')
        return
    for item in entries:
        data = read(root / item['id'] / 'run.json')
        if data and unfinished(data):
            raise batch.Stop(f"run {item['id']} is unfinished; resume it until it finishes or needs a person")
    show(root)
    path = root / datetime.now(timezone.utc).strftime('queue-%Y%m%dT%H%M%S.%fZ.json')
    os.replace(root / 'queue.json', path)
    print('Cleared. Run folders are kept. Old queue:', path)


def start(root, item, previous):
    spec = item['spec'].encode()
    if batch.runner.sha256(spec) != item['spec_sha256']:
        raise batch.Stop('queued spec hash mismatch')
    data = dict(item['options'], tries=[], spec_sha256=item['spec_sha256'])
    if previous and not data['base']:  # An item with its own base starts again from there.
        merge = previous.latest('merge')
        commit = merge['merge_commit']
        receipt = batch.parse(previous.file('publish', 'publisher.json').read_bytes(), 'invalid previous receipt')
        summary = previous.data['summary']
        if (summary.get('outcome') != 'merged' or summary.get('merge_commit') != commit or merge['outcome'] != 'pass'
                or previous.latest('sync-fork')['outcome'] != 'pass' or receipt.get('base') != previous.data['base']
                or receipt.get('candidate') != summary.get('candidate') or receipt.get('upstream') != data['target']
                or previous.data['target'] != data['target'] or previous.data['repo'] != data['repo']
                or not batch.runner.COMMIT.fullmatch(commit)):
            raise batch.Stop('invalid previous merge')
        data.update(base=commit, parent=dict(run=previous.path.name, base=receipt['base'], head=receipt['candidate'],
                                            tree=receipt['tree']))
    path = root / item['id']
    path.mkdir(exist_ok=True)  # Only the copy and a temporary journal can predate registration.
    if any(entry.name not in ('spec.md', 'run.tmp') for entry in path.iterdir()):
        raise batch.Stop('missing queue run record; check ' + str(path))
    (path / 'spec.md').write_bytes(spec)
    save(path / 'run.json', data)
    return data


def fetch_base(run):
    """Fetch only the approved public upstream SHA. Never pull, run a hook or move the owner's checkout."""
    parent, commit = run.data['parent'], run.data['base']
    try:
        upstream = stockroom.merge_target(commit, run.data['target']).upstream
        # Local repo configuration can redirect URLs or invoke credential helpers. Fetch into a clean repo.
        repo = run.out / 'base.git'
        repo.mkdir()
        stockroom.pub.git(repo, 'init', '--bare', '--template=', '--object-format=sha1', '-q')
        env = dict(stockroom.pub.git_env(run.out), GIT_ALLOW_PROTOCOL='https')
        result = subprocess.run(['git', '-C', repo, 'fetch', '--no-tags', '--no-recurse-submodules',
                                 f'https://github.com/{upstream}.git', commit], env=env,
                                capture_output=True, stdin=subprocess.DEVNULL, timeout=120)
        if result.returncode:
            raise batch.NoResult('could not fetch previous merge')
        actual = batch.runner.git(repo, 'show', '-s', '--format=%H %P %T', commit).decode().split()
        if actual != [commit, parent['base'], parent['head'], parent['tree']]:
            raise batch.Stop('local merge does not match the previous PR')
    except (stockroom.Refused, batch.runner.Refused):
        raise batch.Stop('cannot verify previous merge') from None


def sent(root):
    try:
        return read(root / 'notices.json', [])
    except batch.Stop:
        return []  # Losing this costs a repeated notice, never work.


def forget(root, prefix):
    notices = sent(root)
    kept = [key for key in notices if not key.startswith(prefix)]
    if kept != notices:
        save(root / 'notices.json', kept)


def notify(root, key, message):
    """Save the key only after delivery. A kill in between repeats the notice; a failure retries on the next tick."""
    notices = sent(root)
    if key in notices:
        return
    print(message, file=sys.stderr)
    try:
        result = batch.command('osascript', '-e', 'on run argv', '-e',
                               'display notification (item 1 of argv) with title "Gas City"', '-e', 'end run',
                               message, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return
    if not result.returncode:
        save(root / 'notices.json', [*notices, key])


def docker_ready(root):
    path = root / 'docker-failures.json'
    for attempt in range(7):
        try:
            if not batch.command('docker', 'info', '--format', '{{.ServerVersion}}', timeout=5, check=False).returncode:
                path.unlink(missing_ok=True)
                forget(root, 'docker')
                return True
        except (OSError, subprocess.SubprocessError):
            pass
        if not attempt:
            try:
                batch.command('open', '-g', '-a', 'Docker', timeout=10, check=False)
            except (OSError, subprocess.SubprocessError):
                pass
        if attempt < 6:
            time.sleep(5)
    failures = read(path, 0) + 1
    save(path, failures)
    if failures >= 3:
        notify(root, 'docker', 'Docker Desktop did not start. Open it, then run factory-run tick.')
    return False
