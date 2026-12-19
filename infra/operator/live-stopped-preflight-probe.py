import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys

city = Path('/factory/city')
pilot = Path('/factory/pilot')
runs = Path('/factory/pilot-runs')

ALLOWED_STDERR_EXACT = frozenset({'gc bd: answering from the city store'})
TMUX_CACHE_STDERR = re.compile(
    r'^(?:.*\btmux state cache: refresh failed in [\d.]+ms: .*no tmux server running|'
    r'.*tmux state cache: refresh failed\b.*\bno tmux server running)\s*$'
)


def allowed_stderr_line(line: str) -> bool:
    if line in ALLOWED_STDERR_EXACT:
        return True
    return TMUX_CACHE_STDERR.match(line) is not None


def require(ok, message):
    if not ok:
        raise ValueError(message)


def directory(p):
    require(stat.S_ISDIR(p.lstat().st_mode), f'not a plain directory: {p.name}')


def file_entry(p):
    s = p.lstat()
    require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1, f'not a plain file: {p.name}')
    return {'sha256': hashlib.sha256(p.read_bytes()).hexdigest(), 'meta': {
        'uid': s.st_uid, 'gid': s.st_gid, 'mode': stat.S_IMODE(s.st_mode), 'mtime_ns': s.st_mtime_ns}}


def _redact_cli_output(stdout: bytes, stderr: bytes) -> str:
    stderr_digest = hashlib.sha256(stderr).hexdigest()[:16] if stderr else 'empty'
    stdout_digest = hashlib.sha256(stdout).hexdigest()[:16] if stdout else 'empty'
    return (
        f'stderr_bytes={len(stderr)}; stderr_sha256_prefix={stderr_digest}; '
        f'stdout_bytes={len(stdout)}; stdout_sha256_prefix={stdout_digest}'
    )


_ACTIVE_SESSION_STATES = frozenset({'active', 'sleeping', 'held', 'running', 'starting'})


def session_is_quiescent(session: dict) -> bool:
    state = session.get('state')
    if state in _ACTIVE_SESSION_STATES:
        return False
    if state == 'closed':
        return True
    return session.get('closed') is True and state in (None, 'closed')


def run_cli(args, timeout=12):
    proc = None
    complete = waiting = False
    interrupted = None

    def interrupt(signum, _frame):
        nonlocal interrupted
        interrupted = signum
        # Defer interrupts until Popen has returned the child handle, and during cleanup.
        if waiting:
            raise SystemExit(128 + signum)

    handlers = {sig: signal.signal(sig, interrupt) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        waiting = True
        if interrupted is not None:
            raise SystemExit(128 + interrupted)
        stdout, stderr = proc.communicate(timeout=timeout)
        complete = True
        return subprocess.CompletedProcess(args, proc.returncode, stdout, stderr)
    finally:
        waiting = False
        try:
            if proc is not None:
                if not complete:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                proc.stdout.close()
                proc.stderr.close()
                proc.wait()
        finally:
            for sig, handler in handlers.items():
                signal.signal(sig, handler)
            if interrupted is not None:
                raise SystemExit(128 + interrupted)


def cli(label, *args):
    try:
        proc = run_cli(args)
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError(f'{label}: unavailable or timed out') from None
    if proc.returncode != 0:
        error = proc.stderr.lower()
        reason = next((msg.decode() for msg in (b'read-only file system', b'connection refused',
                      b'no tmux server', b'permission denied', b'no such file') if msg in error), 'unclassified CLI failure')
        raise ValueError(
            f'{label}: exit {proc.returncode} ({reason}); {_redact_cli_output(proc.stdout, proc.stderr)}'
        )
    stderr = [s for s in proc.stderr.decode('utf-8', 'replace').splitlines() if s.strip()]
    unexpected = [s for s in stderr if not allowed_stderr_line(s)]
    if unexpected:
        raise ValueError(
            f'{label}: unexpected diagnostic; completeness not established '
            f'(unexpected_stderr_lines={len(unexpected)}; {_redact_cli_output(proc.stdout, proc.stderr)})'
        )
    return proc.stdout


def gc(label, *args):
    return json.loads(cli(label, 'gc', '--city', str(city), *args))


def read_store(label, *args):
    def unique_object(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), f'{label}: duplicate JSON member')
        return result

    def invalid_constant(_):
        raise ValueError(f'{label}: non-finite JSON number')

    output = cli(label, 'gc', '--city', str(city), *args)
    return json.loads(output, object_pairs_hook=unique_object, parse_constant=invalid_constant)


def canonical_records(records, label):
    require(isinstance(records, list), f'{label} records are not an array')
    require(all(isinstance(r, dict) and isinstance(r.get('id'), str) and r['id'].strip()
                and r['id'] == r['id'].strip() for r in records), f'invalid {label} id')
    require(len({r['id'] for r in records}) == len(records), f'duplicate {label} id')
    return sorted(records, key=lambda r: r['id'])


def collect_store():
    payload = read_store('session list', 'session', 'list', '--state', 'all', '--json')
    require(isinstance(payload, dict), 'session response is not an object')
    sessions = canonical_records(payload.get('sessions'), 'session')
    require(all(session_is_quiescent(s) for s in sessions), 'active, sleeping or unclassified sessions')
    beads = canonical_records(read_store('bead list', 'bd', 'list', '--all', '--limit', '0', '--json'), 'bead')
    require(all(b.get('status') == 'closed' for b in beads), 'nonclosed bead record')
    require(all(b.get('metadata') is None or isinstance(b['metadata'], dict) for b in beads), 'invalid bead metadata')
    roots = [b for b in beads if (b.get('metadata') or {}).get('gc.kind') == 'workflow']
    data = json.dumps({'sessions': sessions, 'beads': beads}, sort_keys=True, separators=(',', ':'), allow_nan=False)
    observation = {'sha256': hashlib.sha256(data.encode()).hexdigest(), 'sessions': len(sessions),
                   'closed_beads': len(beads), 'roots': len(roots)}
    return roots, observation


def emit(check, **observations):
    print(json.dumps({'check': check, **observations}, sort_keys=True), flush=True)


def project_retained_journal(prior, anchor, collect):
    journal = city / '.gc/events.jsonl'
    require(journal.resolve(strict=True) == journal and stat.S_ISREG(journal.lstat().st_mode),
            'journal not a plain file')
    prefix = hashlib.sha256()
    with journal.open('rb') as source:
        def with_prefix_hash():
            for n, line in enumerate(source, 1):
                if n <= prior['journal']['records']:
                    prefix.update(line)
                yield line

        projected = collect(with_prefix_hash(), anchor)
    require(prefix.hexdigest() == prior['journal']['sha256'], 'journal prefix differs from last stopped snapshot')
    return projected


def project_journal(prior, anchor, observed_head, collect):
    projected = project_retained_journal(prior, anchor, collect)
    require(len(projected) == 3 and projected[0]['seq'] == anchor and projected[1:] == prior['expected_events'],
            'journal tail differs from last verified stop')
    require(projected[-1]['seq'] == observed_head, 'journal differs from last observed API head')
    return projected


def load_managed_paths(pair_source):
    ns = {'__name__': 'preflight_config_pair'}
    # Runs helper source passed by live-stopped-preflight-run.sh from this repo, not external input.
    exec(pair_source, ns)  # nosemgrep: python.lang.security.audit.exec-detected.exec-detected
    return frozenset(ns['MANAGED'])


def verify_protected(prior, layout, managed=frozenset()):
    require(layout in ('guarded', 'migrated'), 'unknown protected layout')
    protected = prior['protected']
    if layout == 'migrated':
        require(managed and managed <= protected.keys(), 'managed paths missing from pairing source or prior')
    else:
        managed = frozenset()
    for rel, expected in protected.items():
        if rel in managed:
            continue  # Caller must verify the migrated layout with the pairing backup.
        p = city / rel
        require(p.resolve(strict=True) == p, f'protected path contains a symlink: {rel}')
        require(file_entry(p) == expected, f'guarded preimage differs: {rel}')
    return len(protected) - len(managed)


def observe_files(prior, layout, managed=frozenset()):
    for p in (Path('/factory'), city, pilot, runs, city / '.gc', city / '.gc/runtime'):
        directory(p)
    for name in ('.city-bootstrap-pending', '.pilot-bootstrap-pending'):
        require(not os.path.lexists(Path('/factory') / name), 'bootstrap pending')
    require(not os.path.lexists(city / '.gc/runtime/option-c-pair.interruption.json'), 'migration intent present')
    require(file_entry(city / '.gc/factory-bootstrap-complete') == prior['bootstrap'], 'bootstrap marker changed')
    suspended = city / '.gc/runtime/suspension-state.json'
    require(file_entry(suspended) == prior['suspension'], 'suspension file changed')
    require(json.loads(suspended.read_bytes())['city']['suspended'] is True, 'city not suspended')
    state = city / '.gc/runtime/cursor-guard'
    if os.path.lexists(state):
        directory(state)
    for name in ('hold', 'inflight', 'history'):
        require(not os.path.lexists(state / name), f'guard {name} present')
    protected_count = verify_protected(prior, layout, managed)
    orig_cfg = file_entry(city / 'city.toml')
    require(orig_cfg == prior['installation_config'], 'city.toml differs from authorized install')
    emit('guarded-files' if layout == 'guarded' else 'migrated-unmanaged-files',
         count=protected_count, suspended=True, latches=0, history_present=False)

    refs = {ref: cli(f'pilot {ref}', 'git', '-C', str(pilot), 'rev-parse', '--verify', f'{ref}^{{commit}}').decode().strip()
            for ref in ('HEAD', 'refs/heads/main')}
    require(refs == prior['refs'], 'pilot refs changed')
    rigs = gc('rig list', 'rig', 'list', '--json')['rigs']
    require(len(rigs) == prior['rigs']['total'] and [r['path'] for r in rigs if r['name'] == 'pilot'] == [str(pilot)],
            'pilot rig identity drift')
    emit('pilot', refs=refs, rig_path=str(pilot), rig_count=len(rigs))

    prior_by_name = observe_runs(prior)

    resolved = gc('provider explain', 'config', 'explain', '--provider', 'cursor', '--json')['resolved']
    require(resolved.get('command') == '/opt/factory/pilot-workflow/cursor-guard', 'unexpected provider route')
    provider_digest = hashlib.sha256(json.dumps(resolved, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    formula_sources = gc('formula list', 'formula', 'list', '--json')
    formulas = ('catalog-cli', 'catalog-whitespace')
    base = city if layout == 'guarded' else Path('/opt/factory/pilot-gates')
    for formula in formulas:
        source = f'{base}/formulas/{formula}.formula.toml'
        require([f['source'] for f in formula_sources['formulas'] if f['name'] == formula] == [source],
                f'unexpected source for {formula}')
        compiled = gc('formula show', 'formula', 'show', formula, '--json')
        paths = [step['metadata'].get('gc.check_path') for step in compiled['steps']
                 if (step.get('metadata') or {}).get('gc.check_mode') == 'exec']
        require(paths == [f'{base}/assets/pilot/check-red', f'{base}/assets/pilot/check-green'],
                f'unexpected check path for {formula}')
    emit(f'{layout}-routing', provider_digest=provider_digest, formula_count=len(formulas))
    return prior_by_name


def observe_runs(prior):
    prior_by_name = {r['run']: r for r in prior['runs']}
    entries = {p.name: p for p in runs.iterdir()}
    lock = entries.pop('launch.lock', None)
    lock_entry = file_entry(lock) if lock is not None else None
    # Historical priors did not record the lock. Compare its emitted receipt across new observations.
    if 'launch_lock' in prior:
        require(lock_entry == prior['launch_lock'], 'launch.lock differs from frozen run inventory')
    require(entries.keys() == prior_by_name.keys(), 'run inventory changed')
    for name, path in sorted(entries.items()):
        directory(path)
        directory(path / 'artifacts')
        for pending in ('.events-after.tmp', 'dispatch.json.tmp', 'cook.json', 'events-after'):
            require(not os.path.lexists(path / pending), f'unexpected launch evidence in {name}')
        expected = prior_by_name[name]
        require(expected['kind'] == 'sling', 'unexpected baseline dispatch shape')
        artifact_files = set()
        for artifact in (path / 'artifacts').rglob('*'):
            if not stat.S_ISDIR(artifact.lstat().st_mode):
                file_entry(artifact)
                artifact_files.add(str(artifact.relative_to(path)))
        require(set(expected['files']) == artifact_files | {'dispatch.json', 'manifest.json'}, f'artifact inventory differs in {name}')
        for rel, entry in expected['files'].items():
            require(file_entry(path / rel) == entry, f'run evidence changed in {name}/{rel}')
        dispatch = json.loads((path / 'dispatch.json').read_bytes())
        require(dispatch.get('workflow_id') == expected['root'], f'root identity changed in {name}')
    emit('filesystem-runs', count=len(entries), prepared_only=0, kinds=['sling'], launch_lock=lock_entry)
    return prior_by_name


def load_projector(source):
    ns = {'__name__': 'preflight_projector'}
    # Runs helper source passed by live-stopped-preflight-run.sh from this repo, not external input.
    exec(source, ns)  # nosemgrep: python.lang.security.audit.exec-detected.exec-detected
    return ns['collect']


def main():
    prior = json.load(sys.stdin)
    collect = load_projector(sys.argv[1])
    anchor, previous_api_head = int(sys.argv[2]), int(sys.argv[3])
    prior_by_name = observe_files(prior, 'guarded')

    # Do not substitute filesystem evidence for an authoritative store response.
    roots, store = collect_store()
    emit('session-store', records=store['sessions'], nonclosed=0)
    require(len(roots) == len(prior_by_name), 'ambiguous workflow inventory')
    for root in roots:
        md = root['metadata']
        run = prior_by_name.get(md.get('gc.var.run'))
        require(run is not None and root['id'] == run['root'] and md.get('gc.formula_name') == run['formula'],
                'authoritative root does not match filesystem inventory')
        require(md.get('gc.outcome') == 'pass', 'outcome differs from verified prior run evidence')
    emit('workflow-queue-store', roots=store['roots'], beads=store['closed_beads'], nonclosed=0)
    emit('full-store', **store)

    projected = project_journal(prior, anchor, previous_api_head, collect)
    emit('journal', anchor=anchor, observed_head=previous_api_head, events=projected,
         journal_sha256=hashlib.sha256(json.dumps(projected, separators=(',', ':')).encode()).hexdigest())


if __name__ == '__main__':
    try:
        if sys.argv[1:] == ['--store-digest']:
            _, observation = collect_store()
            emit('full-store', **observation)
        elif sys.argv[1:2] == ['--files']:
            if sys.argv[2:] == ['guarded']:
                observe_files(json.load(sys.stdin), 'guarded')
            elif len(sys.argv) == 4 and sys.argv[2] == 'migrated':
                observe_files(json.load(sys.stdin), 'migrated', load_managed_paths(sys.argv[3]))
            else:
                raise ValueError('--files requires guarded or migrated with verified config-pair.py source')
        elif len(sys.argv) == 4 and sys.argv[1] == '--journal':
            prior = json.load(sys.stdin)
            for event in project_retained_journal(prior, int(sys.argv[3]), load_projector(sys.argv[2])):
                print(json.dumps(event, separators=(',', ':')))
        else:
            main()
    except ValueError as exc:
        if isinstance(exc, json.JSONDecodeError):
            print('preflight stopped: invalid JSON in probe evidence', file=sys.stderr)
        else:
            print(f'preflight stopped: {exc}', file=sys.stderr)
        sys.exit(1)
    except (AttributeError, KeyError, OSError, TypeError) as exc:
        print(f'preflight stopped: {type(exc).__name__} while inspecting evidence', file=sys.stderr)
        sys.exit(1)