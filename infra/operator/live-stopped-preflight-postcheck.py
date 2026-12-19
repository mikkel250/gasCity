import hashlib
import json
import stat
import sys
from pathlib import Path

city = Path('/factory/city')


def project_journal(prior, anchor, observed_head, collect):
    journal = city / '.gc/events.jsonl'
    st = journal.lstat()
    if not stat.S_ISREG(st.st_mode):
        raise ValueError('journal not a plain file')
    prefix = hashlib.sha256()
    with journal.open('rb') as source:
        def with_prefix_hash():
            for n, line in enumerate(source, 1):
                if n <= prior['journal']['records']:
                    prefix.update(line)
                yield line

        projected = collect(with_prefix_hash(), int(anchor))
    if prefix.hexdigest() != prior['journal']['sha256']:
        raise ValueError('journal prefix differs from last stopped snapshot')
    if len(projected) != 3 or projected[0]['seq'] != anchor or projected[1:] != prior['expected_events']:
        raise ValueError('journal tail differs from last verified stop')
    if projected[-1]['seq'] != observed_head:
        raise ValueError('journal differs from last observed API head')
    return projected


def plain_path(path: Path) -> None:
    if path.resolve(strict=True) != path:
        raise ValueError(f'path contains a symlink: {path}')


def file_entry(path: Path):
    plain_path(path)
    s = path.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1:
        raise ValueError(f'not a plain file: {path}')
    return {
        'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
        'meta': {
            'uid': s.st_uid,
            'gid': s.st_gid,
            'mode': stat.S_IMODE(s.st_mode),
            'mtime_ns': s.st_mtime_ns,
        },
    }


def main():
    prior = json.load(sys.stdin)
    anchor = int(prior['journal_anchor'])
    observed_head = int(prior['journal_observed_head'])
    ns = {'__name__': 'preflight_projector'}
    # Runs helper source passed by live-stopped-preflight-run.sh from this repo, not external input.
    exec(sys.argv[1], ns)  # nosemgrep: python.lang.security.audit.exec-detected.exec-detected
    drift = []
    for rel, expected in prior['protected'].items():
        path = city / rel
        got = file_entry(path)
        if got != expected:
            drift.append(rel)
    for key, rel in (
        ('bootstrap', '.gc/factory-bootstrap-complete'),
        ('suspension', '.gc/runtime/suspension-state.json'),
        ('installation_config', 'city.toml'),
    ):
        path = city / rel
        got = file_entry(path)
        if got != prior[key]:
            drift.append(rel)
    projected = []
    try:
        projected = project_journal(prior, anchor, observed_head, ns['collect'])
    except ValueError as exc:
        drift.append(f'.gc/events.jsonl ({exc})')
    ok = len(drift) == 0
    print(json.dumps({
        'ok': ok,
        'drift': drift,
        'journal_events': len(projected) if ok else 0,
    }, sort_keys=True))
    if not ok:
        sys.exit(1)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}, sort_keys=True))
        sys.exit(1)