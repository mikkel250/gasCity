"""The reference solution of a benchmark/dev task as the commits of its plan's beads, each with a host-written test.

These are answers, for tests and offline rehearsals only. Keep them out of images, worker prompts, beads and packs.
"""
import json
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
DEV = ROOT / 'benchmark/dev'
sys.path.insert(0, str(ROOT))
from benchmark import admit  # noqa: E402

# For a file that more than one bead changes: what the earlier bead's version of the reference still lacks, from the
# first text up to the second. The last bead to change the file commits it whole.
NOT_YET = {('D8', 'B2', 'internal/ledger/ledger.go'): (
    b'// Abort closes the open block and rolls it back.\n', b'// rollBack returns the ledger to its state at the BEGIN')}
# The fault of D8's third bead in the rehearsal. Its own test passes; the test of the second bead does not.
COMMIT_ROLLS_BACK = '\tl.rollBack()\n\treturn event.Diagf(line, "block from line %d rolled back", open.line)\n'
COMMIT_SAYS_NOTHING = '\treturn l.Abort(line)\n'


def tree_files(path):
    return {item.relative_to(path).as_posix(): item.read_bytes() for item in path.rglob('*') if item.is_file()}


def reference_files(task):
    """The files of the common seed, and of the seed with the task's reference applied."""
    with tempfile.TemporaryDirectory() as temp:
        seed, solved = Path(temp).resolve() / 'seed', Path(temp).resolve() / 'solved'
        admit.make_tree(seed, [])
        admit.make_tree(solved, [DEV / task / 'reference.patch'])
        return tree_files(seed), tree_files(solved)


def package_clause(path):
    """What a file that the reference deletes is left with, because no bead may delete one."""
    return f'package {Path(path).parent.name}\n'.encode()


def reference_beads(task):
    """{bead: (the files of its red commit, those of its green commit)}, in the plan's order."""
    solution = reference_files(task)[1]
    beads = {}
    for bead in json.loads((DEV / task / 'plan.json').read_bytes())['beads']:
        test, = bead['test_files']
        green = {}
        for path in (entry['path'] for entry in bead['files']):
            green[path] = solution.get(path, package_clause(path))
            if missing := NOT_YET.get((task, bead['id'], path)):
                start, end = (green[path].index(text) for text in missing)
                green[path] = green[path][:start] + green[path][end:]
        beads[bead['id']] = {test: (HERE / f'{Path(test).name}.fixture').read_bytes()}, green
    return beads
