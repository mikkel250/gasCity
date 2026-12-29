"""The only place the batch canaries know the format of a run's ledger.jsonl.

Every record a canary seeds, reads or tampers with goes through here, and so does
the self-test's stand-in gate, so a new record format is adopted in this file.
The refusal reasons that batch-stage's integrity checks give are expected by the
batch cases in gate-canaries.
"""
import hashlib
import json

IDENTITY = ('run', 'profile', 'config_sha256', 'plan_sha256')


def launch(identity, bead, stage, parent):
    return _row('launch', identity, bead, stage, parent, n=1, launch='canary-launch')


def passed(identity, bead, stage, parent, commit):
    """The records of an accepted attempt."""
    judged_commit = dict(commit=commit, seed=7)
    return [launch(identity, bead, stage, parent),
            _row('judging', identity, bead, stage, parent, **judged_commit),
            _row('verdict', identity, bead, stage, parent, **judged_commit, check=f'{stage}:pass',
                 **{'class': 'pass'})]


def judged(attempt, commit, result, check, reason):
    """The fields of a verdict that the canaries read, for the self-test's stand-in gate."""
    return {'type': 'verdict', 'attempt': attempt, 'commit': commit, 'class': result, 'check': check,
            'reason': reason}


def _row(kind, identity, bead, stage, parent, **fields):
    return {'type': kind, 'bead': bead, 'stage': stage, 'attempt': f'{bead.lower()}-{stage}', 'iteration': 1,
            'parent': parent, **identity, **fields}


def _digest(previous, body):
    return hashlib.sha256((previous + json.dumps(body, sort_keys=True)).encode()).hexdigest()


def sealed(records):
    """The records with the digest chain that batch-stage would give them, computed here from its description."""
    done = []
    previous = _digest('', {key: records[0].get(key) for key in IDENTITY}) if records else ''
    for row in records:
        body = {key: value for key, value in row.items() if key != 'digest'}
        previous = _digest(previous, body)
        done.append({**body, 'digest': previous})
    return done


def create(path):
    path.touch()


def rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def append(path, *records):
    """Add records in a valid chain."""
    rewrite(path, [*rows(path), *records])


def _line(record):
    return json.dumps(record, sort_keys=True) + '\n'


def append_unsealed(path, record):
    """Add one record as it is."""
    with path.open('a') as out:
        out.write(_line(record))


def intact(path):
    """Whether every record is a complete line and continues the chain, without which the next stage refuses all."""
    try:
        return path.read_bytes() == ''.join(map(_line, sealed(rows(path)))).encode()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def rewrite(path, records):
    """Replace the ledger and recompute its chain, as someone who can write the run directory could."""
    path.write_text('')
    for record in sealed(records):
        append_unsealed(path, record)


def alter_first(path):
    """Change one field of the first record and leave the chain as it was."""
    first, *rest = rows(path)
    path.write_text('')
    for record in ({**first, 'n': 2}, *rest):
        append_unsealed(path, record)


def launches(path, attempt):
    """The parent of every launch of one attempt."""
    return [row['parent'] for row in rows(path) if row['type'] == 'launch' and row['attempt'] == attempt]


def content(path):
    """The ledger as it is, or None without one: some cases remove it on purpose."""
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def new_verdicts(path, before):
    """Every verdict added since content(path) was `before`. ValueError if the two cannot be compared."""
    after = content(path)
    if after == before:
        return []  # Also when a case damaged or removed it.
    if after is None:
        raise ValueError('the ledger is gone')
    # A stand-in gate recomputes the digests of a damaged chain, so compare the records without them.
    old, new = ([{key: value for key, value in dict(json.loads(line)).items() if key != 'digest'}
                 for line in data.splitlines()] for data in (before or b'', after))
    if new[:len(old)] != old:
        raise ValueError('the gate changed earlier ledger records')
    return [row for row in new[len(old):] if row.get('type') == 'verdict']


def without_launch(records, attempt):
    return [row for row in records if (row['type'], row['attempt']) != ('launch', attempt)]


def naming(records, bead, stage, commit):
    """The records, with every one that names this stage's commit naming another."""
    return [{**row, 'commit': commit} if (row['bead'], row['stage']) == (bead, stage) and 'commit' in row else row
            for row in records]
