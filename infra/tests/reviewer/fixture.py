"""Synthetic spec, plan, trees and reviewer answers for the reviewer tests."""
import hashlib
import json
from pathlib import Path

SPEC = (
    '# Holds\n\n'
    '- **R1.** A hold reduces the available quantity until it expires.\n'
    '- **R2.** A hold is no longer active at its expiry instant.\n'
    '- **R3.** `balance` prints one line per SKU, sorted by SKU.\n'
)
HOLD_BASE = (
    'package ledger\n\n'
    '// Hold reserves stock.\n'
    'type Hold struct {\n'
    '\tQuantity int\n'
    '\tExpiry   int64\n'
    '}\n'
)
HOLD_CANDIDATE = HOLD_BASE + (
    '\n// Active reports whether the hold still reserves stock.\n'
    'func (h Hold) Active(now int64) bool {\n'
    '\treturn now <= h.Expiry\n'
    '}\n'
)
HOLD_TEST = (
    'package ledger\n\nimport "testing"\n\n'
    'func TestHoldActive(t *testing.T) {\n'
    '\tif !(Hold{Expiry: 10}).Active(9) {\n'
    '\t\tt.Fatal("want active before expiry")\n'
    '\t}\n'
    '}\n'
)
LEDGER = 'package ledger\n\n// Ledger holds balances.\ntype Ledger struct{ Balances map[string]int }\n'
RENDER_BASE = 'package render\n\n// Balance prints balances.\nfunc Balance() string { return "" }\n'
RENDER_CANDIDATE = RENDER_BASE + '\n// Sorted is used by Balance.\nfunc Sorted(keys []string) []string { return keys }\n'
RENDER_TEST = 'package render\n\nimport "testing"\n\nfunc TestSorted(t *testing.T) { Sorted(nil) }\n'
BASE_FILES = {
    'go.mod': 'module stockroom\n\ngo 1.27\n',
    'main.go': 'package main\n\nfunc main() {}\n',
    'internal/ledger/hold.go': HOLD_BASE,
    'internal/ledger/ledger.go': LEDGER,
    'internal/render/render.go': RENDER_BASE,
}
CANDIDATE_FILES = {
    **BASE_FILES,
    'internal/ledger/hold.go': HOLD_CANDIDATE,
    'internal/ledger/hold_test.go': HOLD_TEST,
    'internal/render/render.go': RENDER_CANDIDATE,
    'internal/render/render_test.go': RENDER_TEST,
}
REQUIREMENTS = ['R1', 'R2', 'R3']


def bead(id_, path, test, requirements, reads=()):
    return {
        'id': id_, 'title': f'Bead {id_}', 'needs': [],
        'files': [{'path': path, 'action': 'modify'}], 'test_files': [test],
        'criteria': [{'id': f'{id_}.1', 'requirements': list(requirements), 'given': 'an input', 'expect': 'a result'}],
        'red': {'tests': [], 'missing_symbols': []}, 'consumes': [], 'produces': [],
        'reads': [{'path': read, 'symbols': []} for read in reads], 'keep': [],
        # Never part of a packet: this would tell the reviewer where to look.
        'traps': ['TRAP-TEXT-NOT-FOR-REVIEWERS'],
    }


def default_beads():
    return [
        bead('B1', 'internal/ledger/hold.go', 'internal/ledger/hold_test.go', ['R1', 'R2'],
             reads=['internal/ledger/ledger.go']),
        bead('B2', 'internal/render/render.go', 'internal/render/render_test.go', ['R3']),
    ]


def write_tree(root, files):
    for path, text in files.items():
        target = Path(root, path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding='utf-8')
    return Path(root)


def write_inputs(work, *, base=None, candidate=None, beads=None, spec=SPEC):
    """Write spec.md, plan.json and both trees under `work`; return their paths."""
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    spec_path = work / 'spec.md'
    spec_path.write_text(spec, encoding='utf-8')
    plan = {'schema': 2, 'status': 'ready', 'spec_sha256': hashlib.sha256(spec.encode()).hexdigest(),
            'base_commit': 'a' * 40, 'questions': [], 'decisions': [],
            'beads': default_beads() if beads is None else beads}
    plan_path = work / 'plan.json'
    plan_path.write_text(json.dumps(plan), encoding='utf-8')
    return (spec_path, plan_path, write_tree(work / 'base', BASE_FILES if base is None else base),
            write_tree(work / 'candidate', CANDIDATE_FILES if candidate is None else candidate))


def finding(**fields):
    return {
        'id': 'F1', 'title': 'Hold is still active at its expiry instant', 'severity': 'P1', 'confidence': 75,
        'requirement': 'R2', 'file': 'internal/ledger/hold.go', 'line': 11,
        'evidence': {'source': 'code', 'file': 'internal/ledger/hold.go', 'quote': 'return now <= h.Expiry'},
        'failure': {'input': 'now equal to Expiry', 'actual': 'Active is true', 'expected': 'Active is false'},
        'repro': None, 'fix_complexity': 'Routine', 'specific_fix': 'Use < instead of <=', **fields,
    }


def answer(*findings, requirements=REQUIREMENTS, **fields):
    return {
        'schema': 1, 'status': 'reviewed', 'status_reason': '',
        'coverage': [{'requirement': id_, 'result': 'met', 'code': 'internal/ledger/hold.go:11', 'test': ''}
                     for id_ in requirements],
        'findings': list(findings), **fields,
    }


REPRO = {'args': ['balance'], 'stdin': '', 'exit': 0, 'stdout': 'AB-123 40\n', 'stderr': ''}
