"""The only place the batch canaries know the format of a run's ledger.jsonl.

Every record a canary seeds, reads or tampers with goes through here, and so does
the self-test's stand-in gate, so a new record format is adopted in this file.
The refusal reasons that batch-stage's integrity checks give are expected by the
batch cases in gate-canaries.
"""
import json


def launch(identity, bead, stage, parent):
    return _row('launch', identity, bead, stage, parent=parent, n=1, launch='canary-launch')


def passed(identity, bead, stage, parent, commit):
    """An accepted verdict, as the gate records one. It has no reason, which verdicts() relies on."""
    return _row('verdict', identity, bead, stage, parent=parent, commit=commit, seed=7, check=f'{stage}:pass',
                **{'class': 'pass'})


def judged(attempt, commit, result, check, reason):
    """The fields that verdicts() reads, for the self-test's stand-in gate."""
    return {'type': 'verdict', 'attempt': attempt, 'commit': commit, 'class': result, 'check': check,
            'reason': reason}


def _row(kind, identity, bead, stage, **fields):
    return {'type': kind, 'bead': bead, 'stage': stage, 'attempt': f'{bead.lower()}-{stage}', 'iteration': 1,
            **identity, **fields}


def create(path):
    path.touch()


def rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def append(path, row):
    with path.open('a') as out:
        out.write(json.dumps(row, sort_keys=True) + '\n')


def rewrite(path, records):
    """Replace the ledger, as someone who can write the run directory could."""
    path.write_text('')
    for row in records:
        append(path, row)


def launches(path):
    """(attempt, parent) of every launch."""
    return [(row['attempt'], row['parent']) for row in rows(path) if row['type'] == 'launch']


def verdicts(path, attempt):
    """The verdicts a gate wrote for one attempt, not the ones passed() seeded."""
    try:
        records = rows(path)
    except (OSError, ValueError):
        return []
    return [row for row in records if row['type'] == 'verdict' and row['attempt'] == attempt and 'reason' in row]


def without(records, kind):
    return [row for row in records if row['type'] != kind]


def naming(records, bead, stage, commit):
    """The records, with every one for this stage naming another commit."""
    return [{**row, 'commit': commit} if (row['bead'], row['stage']) == (bead, stage) else row for row in records]
