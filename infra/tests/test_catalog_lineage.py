"""Lineage verifier canaries on real Git commits.

Set CATALOG_LINEAGE_DOCKER=1 to also import real bundles and run the bead judge
in the pinned Go image. The reference chains come from the bead judge's tests.
"""
import argparse
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from infra.tests import test_bead_judge as reference  # noqa: E402
with mock.patch.object(sys, 'path', [str(ROOT / 'infra'), *sys.path]):
    from lineage import catalog as lineage
    from publisher import catalog as pub

VERIFIER = ROOT / 'infra/lineage/catalog.py'
PLAN = reference.PLAN.read_bytes()
CATALOG_SPEC = reference.CATALOG_SPEC.read_bytes()
SEED = reference.SEED
BEADS = reference.BEADS
STAGES = [(bead, stage) for bead in BEADS for stage in ('red', 'green')]
# Written out here as well, so that a file added to the verifier's list is a decision made twice.
JUDGE_NEEDS = {'infra/bead_judge/judge.py', 'infra/bead_judge/gosource.go', 'infra/bead_judge/record-status.py',
               'infra/planner/preflight.py', 'infra/planner/scope.py', 'infra/planner/context_packs.py',
               'infra/planner/go_symbols.go', 'infra/planner/specs/catalog-batch-v1.md'}
COMPARED = {'catalog': dict(set='catalog-v1', compared=248, complete=True),
            'stockroom': dict(set='stockroom-v1', compared=44, complete=True)}
REAL_JUDGE_SANDBOX = lineage.judge_sandbox


def setUpModule():
    global CHAIN, CHANGES, BUILT
    BUILT = {}
    temp = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(temp.cleanup)
    path = Path(temp.name) / 'catalog.git'
    path.mkdir()
    CHAIN = reference.Chain(path)
    # What each reference commit changes: {(bead, stage): {path: bytes}}.
    CHANGES = {}
    for bead, (parent, red, green) in CHAIN.beads.items():
        for stage, before, after in (('red', parent, red), ('green', red, green)):
            names = CHAIN.repo.git('diff-tree', '-r', '--no-commit-id', '--name-only', '-z', before, after)
            CHANGES[bead, stage] = {name: CHAIN.repo.read(after, name) for name in names.split('\0') if name}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def edited_plan(change):
    plan = json.loads(PLAN)
    change(plan, {bead['id']: bead for bead in plan['beads']})
    return json.dumps(plan).encode()


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = CHAIN.repo
        self.bundle = self.root / 'candidate.bundle'
        self.tip = CHAIN.beads['C6'][2]
        # The command leaves stop signals blocked once its verdict is decided.
        self.addCleanup(self.unblock, signal.pthread_sigmask(signal.SIG_BLOCK, []))

    def steps(self):
        """The reference changes, one dict per commit, for a test to rearrange or edit."""
        return [dict(CHANGES[key]) for key in STAGES]

    def build(self, steps, parent=SEED):
        commits = []
        for changes in steps:
            # Commit IDs are fixed by their content, so a prefix shared with an earlier test is reused.
            key = parent, tuple(sorted(changes.items(), key=lambda item: item[0]))
            if key not in BUILT:
                BUILT[key] = self.repo.commit([parent], changes)
            parent = BUILT[key]
            commits.append(parent)
        return commits

    def arguments(self, candidate, plan=PLAN, plan_sha256=None, bundle_sha256=None, bundled=None, spec=None):
        self.bundled = bundled or candidate
        self.repo.git('update-ref', 'refs/heads/candidate', self.bundled)
        self.repo.git('bundle', 'create', '--quiet', '--version=2', str(self.bundle), 'refs/heads/candidate')
        path = self.root / 'plan.json'
        path.write_bytes(plan)
        return ['--bundle-sha256', bundle_sha256 or digest(self.bundle.read_bytes()),
                '--plan-sha256', plan_sha256 or digest(plan), str(self.bundle), str(path), candidate,
                *(['--spec', str(spec)] if spec else [])]

    def verify(self, candidate, **kwargs):
        status, verdict = lineage.run(self.arguments(candidate, **kwargs))
        self.assertNotIn(str(self.root), json.dumps(verdict))
        return status, verdict

    def refused(self, reason, status, candidate, expect=None, **kwargs):
        actual, verdict = self.verify(candidate, **kwargs)
        self.assertEqual((verdict['reason'], actual), (reason, status), verdict)
        self.assertNotIn('commits', verdict)
        for key, value in (expect or {}).items():
            self.assertEqual(verdict.get(key), value, verdict)
        return verdict

    @staticmethod
    def unblock(mask):
        """Restore the signal mask. A stop that a failed test left pending is taken first, or it would end the run."""
        for pending in signal.sigpending() & set(lineage.STOP_SIGNALS):
            signal.sigwait([pending])
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)

    def plumbing(self, *args, data=None):
        """Run Git on the fixture repository with a short time limit and return its raw output.

        For objects that may be a tree bomb. Never read one into an index, check it out, diff it or list
        it recursively: each of those writes out every path. Repository.commit reads its parent into an index.
        """
        return subprocess.run(['git', *args], cwd=self.repo.path, env=reference.replay.ENV, input=data, check=True,
                              capture_output=True, timeout=20).stdout

    def tree(self, entries):
        """Write a tree from (mode, type, object ID, name) entries, which need not be ones git add would make."""
        return self.plumbing('mktree', '-z', data=b''.join(
            f'{mode} {kind} {oid}\t'.encode() + name + b'\0' for mode, kind, oid, name in entries)).decode().strip()

    def blob(self, content=b'x\n'):
        return self.plumbing('hash-object', '-w', '--stdin', data=content).decode().strip()

    def listing(self, commit):
        """The entries of a commit's root directory alone, for tree()."""
        return [(*entry.partition(b'\t')[0].decode().split(' '), entry.partition(b'\t')[2])
                for entry in self.plumbing('ls-tree', '-z', commit).split(b'\0')[:-1]]

    def commit_tree(self, tree, *parents, message=b'Change files\n'):
        return self.plumbing('commit-tree', tree, *(item for parent in parents for item in ('-p', parent)),
                             data=message).decode().strip()

    def recursive_listing(self, commit):
        """What Git's own recursive listing says, as tree_entries returns it. Only for a tree known to be small."""
        return {entry.partition(b'\t')[2]: tuple(entry.partition(b'\t')[0].split(b' '))
                for entry in self.plumbing('ls-tree', '-r', '-t', '-z', commit).split(b'\0')[:-1]}

    def bomb(self, levels=5, copies=10):
        """A directory of `levels` small trees, each listing the one below `copies` times: copies ** levels files.

        100,000 files by default. Listed recursively that is some 7 MB, enough to trip bounded_listings at once
        and too little to trouble this machine if a regression ever does write it out.
        """
        tree = self.tree([('100644', 'blob', self.blob(), b'f')])
        for _ in range(levels):
            tree = self.tree([('040000', 'tree', tree, b'd%02d' % copy) for copy in range(copies)])
        return tree

    def bounded_listings(self, limit=1024 * 1024):
        """Stop any one Git listing at `limit` bytes and fail the test, and give every other Git call 20 seconds.

        A listing of ordinary trees is a few kilobytes. One that reaches the limit is writing out a tree bomb.
        """
        real, run, self.listings, self.unbounded = pub.git, subprocess.run, [], []
        self.enterContext(mock.patch.object(subprocess, 'run', side_effect=lambda command, **kwargs: run(
            command, **{**kwargs, 'timeout': min(kwargs.get('timeout') or 20, 20)})))

        def git(repo, *args, reason='invalid_bundle', **kwargs):
            if args[0] != 'ls-tree':
                return real(repo, *args, reason=reason, **kwargs)
            self.listings.append(args)
            with subprocess.Popen(['git', *args], cwd=repo, env=pub.git_env(repo.parent), stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
                watchdog = threading.Timer(20, child.kill)
                watchdog.start()
                try:
                    raw = child.stdout.read(limit + 1)
                finally:
                    watchdog.cancel()
                if len(raw) > limit:
                    child.kill()
                    self.unbounded.append(args)
                    self.fail(f'git {" ".join(args)} wrote more than {limit} bytes')
            if child.returncode:
                raise pub.Refused(reason)
            return raw
        self.enterContext(mock.patch.object(pub, 'git', side_effect=git))

    def reference_map(self, check=True):
        commits = []
        for bead in BEADS:
            parent, red, green = CHAIN.beads[bead]
            commits.append(dict(bead=bead, stage='red', parent=parent, commit=red))
            commits.append(dict(bead=bead, stage='green', parent=red, commit=green))
        return [dict(item, check=f'{item["stage"]}:pass') for item in commits] if check else commits


class StockroomChains(Fixture):
    """The reference solutions of D1, which has one bead, and of D7, which has three in three packages."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        temp = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.chains = {task: reference.StockroomChain(temp / f'{task}.git', task) for task in ('D1', 'D7')}

    def use(self, task):
        """Work on one task's repository. Returns its chain and the arguments that verify() needs for it."""
        chain = self.chains[task]
        self.repo, self.tip = chain.repo, list(chain.beads.values())[-1][2]
        self.spec = chain.spec.read_bytes()
        return chain, dict(plan=chain.plan.read_bytes(), spec=chain.spec)

    def edited_accepted_test(self):
        """D7 with an earlier bead's test edited in the last implementation commit."""
        chain, inputs = self.use('D7')
        first, last = json.loads(inputs['plan'])['beads'][0], list(chain.beads)[-1]
        test, = first['test_files']
        self.assertTrue(test.startswith('internal/'), test)
        _, red, green = chain.beads[last]
        names = self.repo.git('diff-tree', '-r', '--no-commit-id', '--name-only', red, green).split()
        changes = {name: self.repo.read(green, name) for name in names}
        changes[test] = self.repo.read(green, test) + b'\n// Edited.\n'
        commit = self.repo.commit([red], changes)
        return commit, inputs, dict(bead=last, stage='green', commit=commit, judged=0)


class Offline(Fixture):
    """The bundle import and the judge are modelled, so these run without Docker."""

    def setUp(self):
        super().setUp()
        self.imports = self.enterContext(mock.patch.object(pub, 'sandbox', side_effect=self.bundle_sandbox))
        self.judge = self.enterContext(mock.patch.object(lineage, 'judge_sandbox', side_effect=self.judge_sandbox))
        self.requests, self.spec = [], CATALOG_SPEC
        self.answer = lambda request, verdict: (0, verdict)

    def bundle_sandbox(self, files, image, script, gate):
        # Model the sandbox's object stream from the trusted fixture repository,
        # not by opening the staged bundle in host Git.
        self.assertEqual((image, gate), (pub.IMAGE, 'bundle'))
        self.assertEqual(files, {'input.bundle': self.bundle.read_bytes()})
        objects = self.repo.git('rev-list', '--objects', '--no-object-names', self.bundled)
        batch = subprocess.run(['git', 'cat-file', '--batch'], cwd=self.repo.path, env=reference.replay.ENV,
                               input=f'{objects}\n'.encode(), check=True, capture_output=True).stdout
        return 0, batch, b''

    def judge_sandbox(self, files, script):
        self.assertEqual(files['input.bundle'], self.bundle.read_bytes())
        self.assertEqual(files.keys(), JUDGE_NEEDS | {'input.bundle', 'plan.json', 'spec.md'})
        self.assertEqual(files['spec.md'], self.spec)
        self.assertEqual(files['infra/bead_judge/judge.py'], (ROOT / 'infra/bead_judge/judge.py').read_bytes())
        self.assertTrue(script.startswith(lineage.JUDGE))
        parser = argparse.ArgumentParser(allow_abbrev=False)
        for option in ('--git-dir', '--plan', '--spec', '--bead', '--stage', '--parent', '--commit', '--test-commit'):
            parser.add_argument(option)
        request = parser.parse_args(shlex.split(script.partition('infra/bead_judge/judge.py ')[2]))
        # Where the script puts the bundle's objects and the tar's files.
        self.assertEqual((request.git_dir, request.plan, request.spec), ('/tmp/repo', '/tmp/plan.json', '/tmp/spec.md'))
        self.requests.append(request)
        verdict = dict(schema=1, plan_sha256=digest(files['plan.json']), bead=request.bead, stage=request.stage,
                       parent=request.parent, commit=request.commit, seed=len(self.requests), result='pass',
                       check=f'{request.stage}:pass', reason='every check passed', seconds=0.1)
        if request.test_commit:
            verdict['test_commit'] = request.test_commit
        if request.stage == 'green':
            verdict['commands'] = dict(COMPARED['catalog' if self.spec == CATALOG_SPEC else 'stockroom'])
        status, verdict = self.answer(request, verdict)
        return status, verdict if isinstance(verdict, bytes) else json.dumps(verdict).encode(), b''

    def structure_refused(self, reason, steps, expect, **kwargs):
        """Expect a refusal from the commits alone, before anything is run."""
        commits = self.build(steps)
        if 'commit' in expect:
            expect = dict(expect, commit=commits[expect['commit']])
        verdict = self.refused(reason, 1, commits[-1], expect, **kwargs)
        self.assertEqual((verdict['judged'], self.requests), (0, []))
        return verdict


class Control(Offline):
    def test_reference_chain_passes_with_its_commit_map(self):
        status, verdict = self.verify(self.tip)
        # Only a green entry says what was compared.
        expected = [dict(item, seed=index, **({'commands': COMPARED['catalog']} if item['stage'] == 'green' else {}))
                    for index, item in enumerate(self.reference_map(), 1)]
        self.assertEqual((status, verdict['reason'], verdict['commits']), (0, 'pass', expected), verdict)
        self.assertEqual(verdict, dict(
            schema=1, reason='pass', image=lineage.IMAGE, base=SEED, candidate=self.tip, beads=6, judged=12,
            plan_sha256=digest(PLAN), bundle_sha256=digest(self.bundle.read_bytes()), commits=expected,
            tree=self.repo.git('rev-parse', f'{self.tip}^{{tree}}')))

    def test_each_judgement_starts_from_the_bead_parent_and_green_names_the_test_commit(self):
        self.verify(self.tip)
        asked = [(r.bead, r.stage, r.parent, r.test_commit, r.commit) for r in self.requests]
        expected = []
        for bead in BEADS:
            parent, red, green = CHAIN.beads[bead]
            expected += [(bead, 'red', parent, None, red), (bead, 'green', parent, red, green)]
        self.assertEqual(asked, expected)

    def test_command_prints_the_verdict_and_exits_with_its_status(self):
        for candidate, status, reason in ((self.tip, 0, 'pass'), (CHAIN.beads['C6'][1], 1, 'commit_count')):
            stdout = io.StringIO()
            with self.subTest(reason=reason), redirect_stdout(stdout):
                self.assertEqual(lineage.main(self.arguments(candidate)), status)
            verdict = json.loads(stdout.getvalue())
            self.assertEqual(verdict['reason'], reason)
            # One line with its fields in a fixed order, so two verdicts can be compared as text.
            self.assertEqual(stdout.getvalue(), json.dumps(verdict, sort_keys=True) + '\n')

    def test_publisher_accepts_the_printed_verdict(self):
        # The verdict exists for the publisher to read. Both sides are otherwise tested on shapes written by hand.
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(lineage.main(self.arguments(self.tip)), 0)
        record = self.root / 'lineage.json'
        record.write_text(stdout.getvalue())
        self.assertEqual(json.loads(stdout.getvalue())['commits'][-1]['commands'], COMPARED['catalog'])
        request = argparse.Namespace(lineage=record, candidate=self.tip, plan_sha256=digest(PLAN),
                                     bundle_sha256=digest(self.bundle.read_bytes()))
        chain = [dict(bead=item['bead'], stage=item['stage'], commit=item['commit'])
                 for item in self.reference_map()]
        tree = self.repo.git('rev-parse', f'{self.tip}^{{tree}}')
        self.assertEqual(pub.CATALOG.base, SEED)
        pub.lineage_verdict(request, pub.CATALOG, chain, tree)
        # The publisher does compare what it was given: the same verdict is no pass for another chain or tree.
        for name, arguments in (('chain', (chain[:-1], tree)), ('tree', (chain, SEED))):
            with self.subTest(other=name), self.assertRaises(pub.Refused) as refusal:
                pub.lineage_verdict(request, pub.CATALOG, *arguments)
            self.assertEqual(refusal.exception.reason, 'lineage_mismatch')
        # A refusal printed by the same command is none either.
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(lineage.main(self.arguments(CHAIN.beads['C6'][1])), 1)
        record.write_text(stdout.getvalue())
        with self.assertRaises(pub.Refused) as refusal:
            pub.lineage_verdict(request, pub.CATALOG, chain, tree)
        self.assertEqual(refusal.exception.reason, 'lineage_failed')

    def test_beads_are_taken_in_the_planners_order_however_the_plan_lists_them(self):
        for name, change in (('reversed', lambda plan, beads: plan['beads'].reverse()),
                             ('last bead first', lambda plan, beads: plan['beads'].insert(0, plan['beads'].pop()))):
            with self.subTest(name=name):
                plan = edited_plan(change)
                self.assertNotEqual([bead['id'] for bead in json.loads(plan)['beads']], list(BEADS))
                status, verdict = self.verify(self.tip, plan=plan)
                self.assertEqual((status, verdict['reason']), (0, 'pass'), verdict)
                self.assertEqual([(item['bead'], item['stage']) for item in verdict['commits']], STAGES)

    def test_stop_after_the_verdict_is_decided_neither_cuts_it_short_nor_adds_another(self):
        self.addCleanup(signal.signal, signal.SIGTERM, signal.signal(signal.SIGTERM, lineage.interrupted))
        before = signal.pthread_sigmask(signal.SIG_BLOCK, [])

        class StoppedWhilePrinting(io.StringIO):
            def write(self, text):
                if not self.getvalue():
                    os.kill(os.getpid(), signal.SIGTERM)
                return super().write(text)
        stdout = StoppedWhilePrinting()
        with redirect_stdout(stdout):
            self.assertEqual(lineage.main(self.arguments(self.tip)), 0)
        self.assertEqual(json.loads(stdout.getvalue())['reason'], 'pass')
        self.assertEqual(stdout.getvalue().count('\n'), 1)
        # The stop was held back, not lost: it arrives once this test lets it.
        self.assertIn(signal.SIGTERM, signal.sigpending())
        with self.assertRaises(lineage.Refused) as refusal:
            signal.pthread_sigmask(signal.SIG_SETMASK, before)
            for _ in range(100):
                time.sleep(0.01)
        self.assertEqual(refusal.exception.reason, 'interrupted')

    def test_rebuilt_reference_steps_pass(self):
        # The other tests edit these steps, so the unedited steps must be acceptable.
        commits = self.build(self.steps())
        status, verdict = self.verify(commits[-1])
        self.assertEqual((status, [item['commit'] for item in verdict['commits']]), (0, commits), verdict)


class Inputs(Offline):
    def input_refused(self, reason, candidate=None, expect=None, **kwargs):
        verdict = self.refused(reason, 3, candidate or self.tip, expect, **kwargs)
        self.judge.assert_not_called()
        return verdict

    def plan_refused(self, reason, change, expect=None):
        self.input_refused(reason, plan=edited_plan(change), expect=expect)
        self.imports.assert_not_called()  # A bad plan is refused before the bundle is opened.

    def test_plan_must_match_the_accepted_digest(self):
        changed = edited_plan(lambda plan, beads: beads['C1']['files'].pop())
        self.input_refused('plan_mismatch', plan=changed, plan_sha256=digest(PLAN))
        # The plan is checked first: with both files wrong, the bundle's digest is never the complaint.
        self.input_refused('plan_mismatch', plan=changed, plan_sha256=digest(PLAN), bundle_sha256='0' * 64)
        self.imports.assert_not_called()

    def test_empty_plan(self):
        self.plan_refused('empty_plan', lambda plan, beads: plan.update(beads=[]))
        self.plan_refused('empty_plan', lambda plan, beads: plan.update(beads=[], status='blocked'))
        for raw in (b'', b'{}', b'[]', b'null'):
            with self.subTest(raw=raw):
                self.input_refused('invalid_plan', plan=raw)

    def test_bead_without_tests(self):
        self.plan_refused('bead_without_tests', lambda plan, beads: beads['C3'].update(test_files=[]), dict(bead='C3'))
        self.plan_refused('bead_without_tests', lambda plan, beads: beads['C4']['red'].update(tests=[]),
                          dict(bead='C4'))
        self.plan_refused('bead_without_tests', lambda plan, beads: beads['C4']['red'].update(tests='TestCatalogC4'),
                          dict(bead='C4'))

    def test_protected_path_is_refused_even_if_the_plan_lists_it(self):
        for path in ('go.mod', 'AGENTS.md', 'Agents.MD', '.github/workflows/ci.yml', 'compose.yaml', 'vendor/x.go',
                     'city/pack.toml', 'catalog_c1_test.go', '.env'):
            with self.subTest(path=path):
                self.plan_refused('protected_path',
                                  lambda plan, beads: beads['C2']['files'].append(dict(path=path, action='create')),
                                  dict(bead='C2', path=path))

        def granted(plan, beads):
            beads['C2']['files'].append(dict(path='go.mod', action='modify'))
            beads['C2']['protected_path_flags'] = ['dependencies']
        self.plan_refused('protected_path', granted, dict(bead='C2', path='go.mod'))
        for path in ('testdata/catalog_c2_test.go', 'vendor/pkg/catalog_c2_test.go', '.GitHub/../.git/x_test.go'):
            with self.subTest(test=path):
                self.plan_refused('protected_path', lambda plan, beads: beads['C2'].update(test_files=[path]),
                                  dict(bead='C2', path=path))

    def test_invalid_plans(self):
        def renamed(plan, beads, name='--seed=1'):  # Consistently, so that only the ID's form is wrong.
            beads['C1'].update(id=name)
            beads['C3'].update(needs=[name, 'C2'])

        changes = {
            'schema 1': lambda plan, beads: plan.update(schema=1),
            'boolean schema': lambda plan, beads: plan.update(schema=True),
            'schema that is not an integer': lambda plan, beads: plan.update(schema=2.0),
            'short base': lambda plan, beads: plan.update(base_commit=SEED[:12]),
            'base with more after it': lambda plan, beads: plan.update(base_commit=SEED + '\n'),
            'not ready': lambda plan, beads: plan.update(status='blocked'),
            'no spec digest': lambda plan, beads: plan.pop('spec_sha256'),
            'short spec digest': lambda plan, beads: plan.update(spec_sha256=plan['spec_sha256'][:63]),
            'spec digest that is not text': lambda plan, beads: plan.update(spec_sha256=None),
            'beads not a list': lambda plan, beads: plan.update(beads={'C1': {}}),
            'beads an empty object': lambda plan, beads: plan.update(beads={}),
            'bead not an object': lambda plan, beads: plan['beads'].append('C7'),
            'duplicate bead': lambda plan, beads: plan['beads'].append(beads['C1']),
            'bead ID is an option': renamed,
            'bead ID with more after it': lambda plan, beads: renamed(plan, beads, 'C1 --seed=1'),
            'unknown need': lambda plan, beads: beads['C1'].update(needs=['C9']),
            'needs that are not a list': lambda plan, beads: beads['C4'].update(needs={'C3': True}),
            'cycle': lambda plan, beads: beads['C1'].update(needs=['C6']),
            'no files': lambda plan, beads: beads['C1'].update(files=[]),
            'test file is not a test': lambda plan, beads: beads['C1'].update(test_files=['catalog_c1.go']),
            'test files that are not a list': lambda plan, beads: beads['C1'].update(
                test_files={'catalog_c1_test.go': True}),
            'path is not text': lambda plan, beads: beads['C1'].update(test_files=[7]),
            'empty path': lambda plan, beads: beads['C1']['files'].append(dict(path='', action='create')),
            'NUL in a path': lambda plan, beads: beads['C1']['files'].append(dict(path='a\0b', action='create')),
            'repeated file': lambda plan, beads: beads['C1']['files'].append(beads['C1']['files'][0]),
            'repeated test file': lambda plan, beads: beads['C1']['test_files'].append(beads['C1']['test_files'][0]),
        }
        for name, change in changes.items():
            with self.subTest(name=name):
                self.plan_refused('invalid_plan', change)
        duplicate_key = PLAN.replace(b'"schema": 2', b'"schema": 1, "schema": 2', 1)
        self.assertNotEqual(duplicate_key, PLAN)
        self.input_refused('invalid_plan', plan=duplicate_key)
        self.input_refused('invalid_plan', plan=PLAN + b' ' * (lineage.PLAN_LIMIT + 1 - len(PLAN)))
        # Too deep to parse. Python 3.14 parses 100,000 levels, and the size limit allows 131,072.
        self.input_refused('invalid_plan', plan=b'[' * 130_000 + b']' * 130_000)
        with mock.patch.object(json, 'loads', side_effect=RecursionError):  # Whatever depth this Python allows.
            self.input_refused('invalid_plan')

    def test_largest_plan_allowed_is_read_whole(self):
        self.assertEqual(self.verify(self.tip, plan=PLAN + b' ' * (lineage.PLAN_LIMIT - len(PLAN)))[0], 0)

    def test_plan_must_be_a_regular_file(self):
        arguments = self.arguments(self.tip)
        Path(arguments[5]).unlink()
        Path(arguments[5]).symlink_to(reference.PLAN)
        self.assertEqual(lineage.run(arguments)[1]['reason'], 'invalid_plan')
        Path(arguments[5]).unlink()
        os.mkfifo(arguments[5])  # Opening it must not wait for a writer.
        self.assertEqual(lineage.run(arguments), (3, mock.ANY))
        self.assertEqual(lineage.run(arguments)[1]['reason'], 'invalid_plan')
        self.imports.assert_not_called()

    def test_arguments(self):
        good = self.arguments(self.tip)
        # No option names commits or a record from the factory: the bundle and the plan are all there is.
        for arguments in ([], good[:-1], good[2:], good[:2] + good[4:], ['--bundle-sha', *good[1:]],
                          [*good[:2], '--plan-sha', *good[3:]], [*good, 'extra'], ['--approved', self.tip, *good],
                          ['--ledger', str(self.bundle), *good], ['--red-commit', self.tip, *good]):
            with self.subTest(arguments=arguments):
                status, verdict = lineage.run(arguments)
                self.assertEqual((status, verdict['reason'], verdict['judged']), (3, 'invalid_arguments', 0))
        self.input_refused('invalid_sha', candidate=self.tip[:12])
        self.input_refused('invalid_sha', candidate='refs/heads/candidate')
        self.input_refused('invalid_sha', candidate=self.tip + '\n', bundled=self.tip)

    def test_bundle_must_match_its_digest_and_hold_the_commits(self):
        self.input_refused('bundle_hash_mismatch', bundle_sha256='0' * 64)
        self.imports.assert_not_called()
        self.input_refused('sha_mismatch', candidate='1' * 40, bundled=self.tip)
        orphan = self.repo.commit([], dict(CHANGES['C1', 'red']))
        self.input_refused('sha_mismatch', candidate=orphan)  # The plan's base is not in the bundle.
        # A tree in the bundle is neither a candidate nor a base.
        tree = self.repo.git('rev-parse', f'{self.tip}^{{tree}}')
        self.input_refused('sha_mismatch', candidate=tree, bundled=self.tip)
        self.input_refused('sha_mismatch', plan=edited_plan(lambda plan, beads: plan.update(base_commit=tree)))
        # Objects the candidate does not reach were never inspected, so the bundle is refused.
        self.input_refused('invalid_bundle', candidate=CHAIN.beads['C5'][2], bundled=self.tip)
        arguments = self.arguments(self.tip)
        self.bundle.write_bytes(b'')
        arguments[1] = digest(b'')
        self.assertEqual(lineage.run(arguments), (3, mock.ANY))
        self.assertEqual(lineage.run(arguments)[1]['reason'], 'invalid_bundle')

    def test_bundle_import_failures_are_not_passes(self):
        for answer, reason in (((1, b'', b''), 'invalid_bundle'), ((0, b'', b''), 'invalid_bundle'),
                               (pub.Refused('bundle_timeout'), 'bundle_timeout'),
                               (pub.CleanupFailed('helper-name'), 'cleanup_failed')):
            with self.subTest(reason=reason), mock.patch.object(pub, 'sandbox', side_effect=[answer]):
                verdict = self.input_refused(reason)
                self.assertEqual(verdict.get('helper'), 'helper-name' if reason == 'cleanup_failed' else None)

    def test_object_whose_content_does_not_match_its_id_is_refused(self):
        real = self.bundle_sandbox

        def corrupted(files, image, script, gate):
            status, batch, log = real(files, image, script, gate)
            blob = self.repo.read(self.tip, 'main.go')
            return status, batch.replace(blob, blob[:-2] + b'x\n', 1), log
        with mock.patch.object(pub, 'sandbox', side_effect=corrupted):
            self.input_refused('invalid_bundle')

        def misnamed(files, image, script, gate):
            # A second copy of a real file under an ID that is not its hash. Nothing is missing or changed.
            status, batch, log = real(files, image, script, gate)
            blob = self.repo.read(self.tip, 'go.mod')
            return status, batch + b'1' * 40 + b' blob %d\n' % len(blob) + blob + b'\n', log
        with mock.patch.object(pub, 'sandbox', side_effect=misnamed):
            self.input_refused('invalid_bundle')

    def test_tree_that_only_strict_checking_refuses(self):
        # A zero-padded mode lists like any other file. Git 2.56 refuses it when the object is rebuilt, and
        # an older Git leaves it to the strict fsck. Either way the bundle is refused.
        commits = self.build(self.steps())
        raw = subprocess.run(['git', 'cat-file', 'tree', f'{commits[-1]}^{{tree}}'], cwd=self.repo.path,
                             env=reference.replay.ENV, check=True, capture_output=True).stdout
        self.assertEqual(raw.count(b'100644 main.go\0'), 1)
        padded = self.repo.git('hash-object', '-t', 'tree', '-w', '--literally', '--stdin',
                               data=raw.replace(b'100644 main.go\0', b'0100644 main.go\0'))
        candidate = self.repo.git('commit-tree', padded, '-p', commits[-2], data=b'Implement\n')
        self.assertEqual(lineage.tree_entries(self.repo.path, candidate),
                         lineage.tree_entries(self.repo.path, commits[-1]))
        self.input_refused('invalid_bundle', candidate=candidate)

        # The older Git, modelled: objects are rebuilt unchecked, so only the strict fsck stands in the way.
        def unchecked(repo, *args, **kwargs):
            if args[0] == 'hash-object':
                args = ('hash-object', '--literally', *args[1:])
            return real(repo, *args, **kwargs)
        real = pub.git
        with mock.patch.object(pub, 'git', side_effect=unchecked):
            self.input_refused('invalid_bundle', candidate=candidate)
            self.assertEqual(self.verify(commits[-1])[0], 0)

    def test_host_git_never_reads_the_bundle(self):
        with mock.patch.object(pub, 'git', wraps=pub.git) as git:
            self.assertEqual(self.verify(self.tip)[0], 0)
        self.assertFalse([call for call in git.call_args_list
                          if any('bundle' in str(arg) for arg in call.args[1:])])
        # The repository it builds is bare, copies no hook or setting from a host template, and uses SHA-1
        # whatever the host's default.
        self.assertEqual(git.call_args_list[0].args[1:], ('init', '--bare', '--template=', '--object-format=sha1', '-q'))
        self.assertTrue(all(call.args[0] == self.root.resolve() / 'repo' or 'gascity-lineage-' in str(call.args[0])
                            for call in git.call_args_list))


class History(Offline):
    def test_merge_in_the_chain(self):
        merge = self.repo.commit([self.tip, CHAIN.beads['C5'][2]], {'main.go': self.repo.read(self.tip, 'main.go')})
        verdict = self.refused('history_not_linear', 1, merge)
        self.judge.assert_not_called()
        self.assertEqual(verdict['judged'], 0)

    def test_chain_must_end_at_the_candidate(self):
        # Real Git can't list a chain from the base that ends elsewhere: the import refuses a base the
        # candidate doesn't reach. The check stands on its own, so it is tried on a modelled listing.
        parent, red, green = CHAIN.beads['C1']
        listings = {'ends before the candidate': f'{red} {parent}\n', 'no commits': '',
                    'second parent': f'{red} {parent} {green}\n{green} {red}\n'}
        for name, listing in listings.items():
            answers = [b'commit\n', b'commit\n', b'', listing.encode()]
            with self.subTest(name=name), mock.patch.object(pub, 'git', side_effect=answers), \
                    self.assertRaises(lineage.Refused) as refusal:
                lineage.linear_history(self.root, parent, green)
            self.assertEqual((refusal.exception.reason, refusal.exception.status), ('history_not_linear', 1))
        with mock.patch.object(pub, 'git', side_effect=[b'commit\n', b'commit\n', b'',
                                                        f'{red} {parent}\n{green} {red}\n'.encode()]):
            self.assertEqual(lineage.linear_history(self.root, parent, green), [red, green])

    def test_missing_and_extra_commits(self):
        for name, candidate, bead in (('no commits', SEED, 'C1'), ('test only', CHAIN.beads['C1'][1], 'C1'),
                                      ('one bead short', CHAIN.beads['C5'][2], 'C6'),
                                      ('last implementation missing', CHAIN.beads['C6'][1], 'C6')):
            with self.subTest(name=name):
                self.refused('commit_count', 1, candidate, dict(bead=bead))
        extra = self.repo.commit([self.tip], {'main.go': self.repo.read(self.tip, 'main.go') + b'\n// More.\n'})
        verdict = self.refused('commit_count', 1, extra)
        self.assertNotIn('bead', verdict)
        self.judge.assert_not_called()

    def test_forged_red_record(self):  # Audit F6.
        # After an accepted red commit, the worker weakens the test in a second
        # commit and builds on that. No record can point the verifier at it.
        steps = self.steps()
        weaker = {'catalog_c1_test.go': b'package main\n\nimport "testing"\n\nfunc TestCatalogC1(t *testing.T) {}\n'}
        steps.insert(1, weaker)
        self.structure_refused('accepted_test_changed', steps, dict(bead='C1', stage='green', commit=1))

    def test_test_edited_in_the_implementation_commit(self):
        steps = self.steps()
        steps[1]['catalog_c1_test.go'] = steps[0]['catalog_c1_test.go'] + b'\n// Edited.\n'
        self.structure_refused('accepted_test_changed', steps, dict(bead='C1', stage='green', commit=1))

    def test_earlier_test_changed_later(self):
        test = CHANGES['C1', 'red']['catalog_c1_test.go']
        for name, index, content, stage in (('edited by a later implementation', 5, test + b'\n// Edited.\n', 'green'),
                                            ('deleted by a later implementation', 5, None, 'green'),
                                            ('edited by a later test commit', 4, test + b'\n// Edited.\n', 'red')):
            with self.subTest(name=name):
                steps = self.steps()
                steps[index]['catalog_c1_test.go'] = content
                self.structure_refused('accepted_test_changed', steps, dict(bead='C3', stage=stage, commit=index))
        with self.subTest(name='made executable'):
            commits = self.build(self.steps()[:5])
            tip = self.repo.commit([commits[-1]], {'catalog_c1_test.go': test, **CHANGES['C3', 'green']},
                                   modes={'catalog_c1_test.go': '100755'})
            self.refused('accepted_test_changed', 1, tip, dict(bead='C3', stage='green', commit=tip))

    def test_earlier_test_must_be_unchanged_at_the_tip(self):
        steps = self.steps()
        steps[-1]['catalog_c2_test.go'] = b'package main\n'
        self.structure_refused('accepted_test_changed', steps, dict(bead='C6', stage='green', commit=11))

    def test_tests_and_code_in_one_commit(self):
        steps = self.steps()
        steps[0:2] = [{**steps[0], **steps[1]}]
        self.structure_refused('test_commit_scope', steps, dict(bead='C1', stage='red', commit=0))
        steps = self.steps()
        steps[2] = {**steps[2], **steps[3]}
        self.structure_refused('test_commit_scope', steps, dict(bead='C2', stage='red', commit=2))

    def test_beads_out_of_order(self):
        steps = self.steps()
        steps[0:4] = steps[2:4] + steps[0:2]
        self.structure_refused('bead_out_of_order', steps, dict(bead='C1', stage='red', commit=0))
        steps = self.steps()
        steps[6:10] = steps[8:10] + steps[6:8]
        self.structure_refused('bead_out_of_order', steps, dict(bead='C4', stage='red', commit=6))

    def test_implementation_before_its_test(self):
        steps = self.steps()
        steps[0:2] = [steps[1], steps[0]]
        self.structure_refused('test_commit_scope', steps, dict(bead='C1', stage='red', commit=0))

    def test_extra_file(self):
        for name, index, reason in (('with the implementation', 3, 'implementation_scope'),
                                    ('with the test', 2, 'test_commit_scope')):
            for path in ('notes.txt', 'code.go', 'internal/extra.go', 'go.mod'):
                with self.subTest(name=name, path=path):
                    steps = self.steps()
                    steps[index][path] = b'package main\n'
                    self.structure_refused(reason, steps, dict(bead='C2', commit=index))

    def test_declared_file_in_a_directory_is_in_scope(self):
        def nested(plan, beads):
            beads['C2']['files'].append(dict(path='internal/extra.go', action='create'))
        steps = self.steps()
        steps[3]['internal/extra.go'] = b'package internal\n'
        commits = self.build(steps)
        status, verdict = self.verify(commits[-1], plan=edited_plan(nested))
        self.assertEqual((status, verdict['reason'], verdict['judged']), (0, 'pass', 12), verdict)
        # A bead need not change every file it lists.
        self.assertEqual(self.verify(self.tip, plan=edited_plan(nested))[0], 0)
        # The same commits are out of scope under the plan that doesn't list the file.
        self.requests.clear()
        self.structure_refused('implementation_scope', steps, dict(bead='C2', stage='green', commit=3))

    def test_another_beads_file_is_not_in_scope(self):
        # C2 may write batch.go. main.go belongs to C1, C5 and C6.
        steps = self.steps()
        steps[3]['main.go'] = CHANGES['C1', 'green']['main.go'] + b'\n// Edited.\n'
        self.structure_refused('implementation_scope', steps, dict(bead='C2', stage='green', commit=3))

    def test_newline_filename(self):  # Audit F13.
        # Split into lines, each of these names reads as declared files only.
        for name, index, path, reason in (
                ('implementation', 1, 'main.go\ncode.go', 'implementation_scope'),
                ('test', 0, 'catalog_c1_test.go\ncatalog_c1_test.go', 'test_commit_scope'),
                ('test with a trailing newline', 0, 'catalog_c1_test.go\n', 'test_commit_scope')):
            with self.subTest(name=name):
                steps = self.steps()
                steps[index][path] = b'package main\n'
                self.structure_refused(reason, steps, dict(bead='C1', commit=index))
        steps = self.steps()
        steps[0] = {'catalog_c1_test.go\n': steps[0]['catalog_c1_test.go']}
        self.structure_refused('test_commit_scope', steps, dict(bead='C1', commit=0))

    def test_paths_are_compared_whole(self):
        for name, index, old, new, reason in (
                ('case', 0, 'catalog_c1_test.go', 'Catalog_C1_test.go', 'test_commit_scope'),
                ('directory', 0, 'catalog_c1_test.go', 'sub/catalog_c1_test.go', 'test_commit_scope'),
                ('prefix', 3, 'batch.go', 'batch.go.orig', 'implementation_scope'),
                ('directory with a declared name', 3, 'batch.go', 'batch.go/batch.go', 'implementation_scope')):
            with self.subTest(name=name):
                steps = self.steps()
                steps[index][new] = steps[index].pop(old)
                self.structure_refused(reason, steps, dict(bead='C1' if index == 0 else 'C2', commit=index))

    def test_empty_commits(self):
        steps = self.steps()
        steps.insert(1, {})
        self.structure_refused('implementation_scope', steps, dict(bead='C1', stage='green', commit=1))
        steps = self.steps()
        steps.insert(0, {})
        self.structure_refused('test_commit_scope', steps, dict(bead='C1', stage='red', commit=0))

    def test_implementation_may_not_delete_a_declared_file(self):
        steps = self.steps()
        steps[5] = {'batch.go': None}
        self.structure_refused('implementation_scope', steps, dict(bead='C3', stage='green', commit=5))

    def test_no_commit_may_delete_a_file_beside_its_change(self):
        # C1 may change main.go and code.go, and C2 may write batch.go. The rest of each commit is unchanged.
        for name, index, path, bead, stage, reason in (
                ('its own file', 1, 'main.go', 'C1', 'green', 'implementation_scope'),
                ("another bead's file", 3, 'code.go', 'C2', 'green', 'implementation_scope'),
                ('a file no bead lists', 3, 'main_test.go', 'C2', 'green', 'implementation_scope'),
                ('with the test', 2, 'code.go', 'C2', 'red', 'test_commit_scope')):
            with self.subTest(name=name):
                steps = self.steps()
                steps[index][path] = None
                self.structure_refused(reason, steps, dict(bead=bead, stage=stage, commit=index))

    def test_file_replaced_by_a_directory(self):
        def listed(plan, beads):
            beads['C3']['files'].append(dict(path='batch.go/batch.go', action='create'))
        steps = self.steps()
        steps[5] = {'batch.go': None, 'batch.go/batch.go': steps[5]['batch.go']}
        self.structure_refused('implementation_scope', steps, dict(bead='C3', stage='green', commit=5))
        # Listing the file inside doesn't help: batch.go, which the bead may only change, is gone.
        self.structure_refused('implementation_scope', steps, dict(bead='C3', stage='green', commit=5),
                               plan=edited_plan(listed))

    def test_declared_file_replaced_by_a_link_to_another_repository(self):
        steps = self.steps()
        linked = self.repo.commit([self.build(steps[:5])[-1]], {'batch.go': b'x'}, modes={'batch.go': '160000'})
        self.assertEqual(lineage.tree_entries(self.repo.path, linked)[b'batch.go'][1], b'commit')
        candidate = self.build(steps[6:], linked)[-1]
        verdict = self.refused('implementation_scope', 1, candidate, dict(bead='C3', stage='green', commit=linked))
        self.assertEqual((verdict['judged'], self.requests), (0, []))

    def test_empty_directory_beside_a_declared_change(self):
        # Git can hold a directory with nothing in it. No file changes there, so comparing file paths misses it.
        # test_declared_file_in_a_directory_is_in_scope accepts these commits without the empty directory.
        def nested(plan, beads):
            beads['C2']['files'].append(dict(path='internal/extra.go', action='create'))
        steps = self.steps()
        steps[3]['internal/extra.go'] = b'package internal\n'
        commits = self.build(steps[:4])
        empty = self.repo.git('hash-object', '-t', 'tree', '-w', '--stdin', data=b'')
        for name, index, directory, bead, stage in (
                ('with the implementation', 1, 'empty', 'C1', 'green'),
                ('named like the start of a changed file', 1, 'code', 'C1', 'green'),
                ('with the test', 2, 'empty', 'C2', 'red'),
                ('beside a declared change in another directory', 3, 'empty', 'C2', 'green')):
            with self.subTest(name=name):
                listing = self.repo.git('ls-tree', commits[index]) + f'\n040000 tree {empty}\t{directory}\n'
                hidden = self.repo.git('commit-tree', self.repo.git('mktree', data=listing.encode()),
                                       '-p', commits[index - 1], data=b'Change files\n')
                self.assertEqual(lineage.tree_entries(self.repo.path, hidden)[directory.encode()][1], b'tree')
                candidate = self.build(steps[index + 1:], parent=hidden)[-1]
                reason = 'test_commit_scope' if stage == 'red' else 'implementation_scope'
                verdict = self.refused(reason, 1, candidate, dict(bead=bead, stage=stage, commit=hidden),
                                       plan=edited_plan(nested))
                self.assertEqual((verdict['judged'], self.requests), (0, []))

    def test_tree_listing_must_be_whole_and_name_each_path_once(self):
        entry = b'100644 blob ' + b'1' * 40 + b'\tcode.go'
        with mock.patch.object(pub, 'git', return_value=entry + b'\0'):
            self.assertEqual(lineage.tree_entries(self.root, self.tip), {b'code.go': (b'100644', b'blob', b'1' * 40)})
        with mock.patch.object(pub, 'git', return_value=b''):  # A commit with no files is listed as nothing.
            self.assertEqual(lineage.tree_entries(self.root, self.tip), {})
        for name, raw in (('cut short', entry), ('repeated path', (entry + b'\0') * 2), ('not an entry', b'code.go\0')):
            with self.subTest(name=name), mock.patch.object(pub, 'git', return_value=raw), \
                    self.assertRaises(lineage.Refused) as refusal:
                lineage.tree_entries(self.root, self.tip)
            self.assertEqual(refusal.exception.reason, 'invalid_bundle')

    def test_malformed_tree_entry_is_refused(self):
        # Each field of an entry has one form. A listing in any other form was not understood, so no
        # comparison is made on it.
        oid = b'1' * 40
        for mode, kind in ((b'100644', b'blob'), (b'100755', b'blob'), (b'040000', b'tree'), (b'160000', b'commit')):
            # A directory is listed in turn. This one is empty.
            with mock.patch.object(pub, 'git', side_effect=[mode + b' ' + kind + b' ' + oid + b'\ta\nb c\0', b'']):
                self.assertEqual(lineage.tree_entries(self.root, self.tip), {b'a\nb c': (mode, kind, oid)})
        malformed = {
            'short mode': b'10644 blob ' + oid + b'\tcode.go',
            'long mode': b'0100644 blob ' + oid + b'\tcode.go',
            'mode that is not octal': b'100648 blob ' + oid + b'\tcode.go',
            'unknown type': b'100644 tag ' + oid + b'\tcode.go',
            'tab before the ID': b'100644 blob\t' + oid + b'\tcode.go',
            'short ID': b'100644 blob ' + oid[:39] + b'\tcode.go',
            'long ID': b'100644 blob ' + oid + b'1\tcode.go',
            'ID that is not hexadecimal': b'100644 blob ' + b'g' * 40 + b'\tcode.go',
            'upper-case ID': b'100644 blob ' + b'A' * 40 + b'\tcode.go',
            'space before the path': b'100644 blob ' + oid + b' code.go',
            'no path': b'100644 blob ' + oid + b'\t',
            'text before the entry': b'x100644 blob ' + oid + b'\tcode.go',
        }
        for name, entry in malformed.items():
            with self.subTest(name=name), mock.patch.object(pub, 'git', return_value=entry + b'\0'), \
                    self.assertRaises(lineage.Refused) as refusal:
                lineage.tree_entries(self.root, self.tip)
            self.assertEqual((refusal.exception.reason, refusal.exception.status), ('invalid_bundle', 3))

    def test_test_file_must_be_new_and_a_file(self):
        def existing(plan, beads):
            beads['C1'].update(test_files=['main_test.go'])
        steps = self.steps()
        steps[0] = {'main_test.go': self.repo.read(SEED, 'main_test.go') + CHANGES['C1', 'red']['catalog_c1_test.go'][13:]}
        self.structure_refused('test_commit_scope', steps, dict(bead='C1', stage='red', commit=0),
                               plan=edited_plan(existing))

        def both(plan, beads):  # One new test file doesn't excuse the other.
            beads['C1'].update(test_files=['catalog_c1_test.go', 'main_test.go'])
        steps = self.steps()
        steps[0]['main_test.go'] = self.repo.read(SEED, 'main_test.go') + b'\n// Edited.\n'
        self.structure_refused('test_commit_scope', steps, dict(bead='C1', stage='red', commit=0),
                               plan=edited_plan(both))
        steps = self.steps()
        commits = self.build(steps[:0])
        linked = self.repo.commit([SEED], {'catalog_c1_test.go': b'x'}, modes={'catalog_c1_test.go': '160000'})
        commits = [linked, *self.build(steps[1:], linked)]
        self.refused('test_commit_scope', 1, commits[-1], dict(bead='C1', stage='red', commit=linked))

    def test_late_link_or_executable_is_refused_before_anything_runs(self):
        # Git calls a symbolic link and an executable file blobs too. The judge refuses both, but by then the
        # earlier beads' code has run. C3 is the third bead: four judgements would come before it.
        steps = self.steps()
        for mode, kind in (('120000', 'symbolic link'), ('100755', 'executable')):
            for index, path, stage, reason in ((4, 'catalog_c3_test.go', 'red', 'test_commit_scope'),
                                               (5, 'batch.go', 'green', 'implementation_scope')):
                with self.subTest(kind=kind, stage=stage):
                    content = b'main.go' if mode == '120000' else steps[index][path]
                    odd = self.repo.commit([self.build(steps[:index])[-1]], {**steps[index], path: content},
                                           modes={path: mode})
                    self.assertEqual(lineage.tree_entries(self.repo.path, odd)[path.encode()][:2],
                                     (mode.encode(), b'blob'))
                    candidate = self.build(steps[index + 1:], parent=odd)[-1]
                    verdict = self.refused(reason, 1, candidate, dict(bead='C3', stage=stage, commit=odd))
                    self.assertEqual((verdict['judged'], self.requests), (0, []))

    def test_structure_is_checked_for_every_bead_before_anything_runs(self):
        steps = self.steps()
        steps[-1]['notes.txt'] = b'x\n'
        self.structure_refused('implementation_scope', steps, dict(bead='C6', stage='green', commit=11))


class TreeSize(Offline):
    """Commits whose listing is large, or would be if it were ever written out."""

    def commit_with(self, parent, *extra):
        """A commit on parent that adds entries to its root directory and changes nothing else."""
        return self.commit_tree(self.tree(self.listing(parent) + list(extra)), parent)

    def files(self, count, prefix=b'f'):
        blob = self.blob()
        return [('100644', 'blob', blob, prefix + b'%04d' % number) for number in range(count)]

    def too_large(self, commit):
        with self.assertRaises(lineage.TreeTooLarge):
            lineage.tree_entries(self.repo.path, commit)

    def test_listing_is_what_git_lists_recursively(self):
        # The walk replaced one recursive listing, so on a tree of ordinary size the two must agree.
        nested = self.tree([*self.files(3), ('040000', 'tree', self.tree(self.files(2)), b'inner'),
                            ('040000', 'tree', self.tree([]), b'empty')])
        twice = self.commit_with(self.tip, ('040000', 'tree', nested, b'one'), ('040000', 'tree', nested, b'two'),
                                 ('160000', 'commit', SEED, b'link'), ('120000', 'blob', self.blob(), b'symlink'))
        for commit in (SEED, self.tip, twice):
            with self.subTest(commit=commit):
                self.assertEqual(lineage.tree_entries(self.repo.path, commit), self.recursive_listing(commit))
        entries = lineage.tree_entries(self.repo.path, twice)
        self.assertEqual(entries[b'one/inner/f0001'], entries[b'two/inner/f0001'])
        self.assertEqual((entries[b'two/empty'][1], entries[b'link'][1]), (b'tree', b'commit'))

    def test_trees_that_list_each_other_many_times_are_refused_without_being_expanded(self):
        # 100,000 files from six objects of a few hundred bytes each: no import limit notices them.
        self.bounded_listings()
        started = time.monotonic()
        # The last commit of the chain, so that nothing here has to build on the large tree.
        commits = self.build(self.steps()[:11])
        hidden = self.commit_with(commits[-1], ('040000', 'tree', self.bomb(), b'deep'))
        self.too_large(hidden)
        self.assertEqual(self.unbounded, [])
        # One listing for each directory reached before the count ran out, and none of them recursive.
        self.assertLess(len(self.listings), lineage.TREE_LIMIT)
        self.assertFalse([args for args in self.listings if args[1:-1] != ('-z',)], self.listings)
        self.listings.clear()
        verdict = self.refused('tree_too_large', 1, hidden, dict(bead='C6', stage='green', commit=hidden))
        self.assertEqual((verdict['judged'], self.requests, self.unbounded), (0, [], []))
        # Eleven commits of ordinary size were listed first, with one call each.
        self.assertLess(len(self.listings), 12 + lineage.TREE_LIMIT)
        self.assertLess(time.monotonic() - started, 60)

    def test_base_that_is_too_large_is_not_the_candidates_fault(self):
        self.bounded_listings()
        base = self.commit_tree(self.tree(self.listing(SEED) + [('040000', 'tree', self.bomb(), b'deep')]),
                                message=b'Seed with a large directory\n')
        candidate = self.commit_with(base, ('100644', 'blob', self.blob(CHANGES['C1', 'red']['catalog_c1_test.go']),
                                            b'catalog_c1_test.go'))
        plan = edited_plan(lambda plan, beads: plan.update(base_commit=base))
        verdict = self.refused('base_too_large', 3, candidate, plan=plan)
        self.assertEqual((verdict['judged'], self.requests, self.unbounded), (0, [], []))
        self.assertFalse({'bead', 'stage', 'commit'} & verdict.keys(), verdict)
        self.assertLess(len(self.listings), lineage.TREE_LIMIT)

    def test_limit_is_the_judges_and_a_directory_counts_each_time_it_is_listed(self):
        self.assertEqual(lineage.TREE_LIMIT, reference.bead_judge.TREE_LIMIT)
        nine = self.tree(self.files(9))
        commits = {
            # The root is one of the 1,000, so 999 entries are the most.
            'flat': (lambda count: self.files(count), 999),
            # 99 listings of one directory of nine files are 990 entries: 99 directories and 891 files.
            'one directory many times': (lambda count: [('040000', 'tree', nine, b'd%04d' % number)
                                                         for number in range(99)] + self.files(count - 990), 999),
        }
        for name, (entries, most) in commits.items():
            with self.subTest(name=name):
                allowed = self.commit_tree(self.tree(entries(most)))
                listed = lineage.tree_entries(self.repo.path, allowed)
                self.assertEqual((len(listed), listed), (most, self.recursive_listing(allowed)))
                over = self.commit_tree(self.tree(entries(most + 1)))
                self.too_large(over)
                # The judge draws the line at the same commit.
                self.assertEqual([self.judge_walks(commit) for commit in (allowed, over)], [most, 'red:tree-size'])

    def judge_walks(self, commit):
        """Have the bead judge's own tree walk read a commit: the number of entries, or its refusal."""
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        judge = reference.bead_judge.Judge(argparse.Namespace(stage='red', seed=1), work, work / 'cache',
                                           time.monotonic() + 60)
        judge.store = reference.bead_judge.ObjectStore(self.repo.path, work, judge.until)
        try:
            walked = judge.commit(commit, 'commit')
        except reference.bead_judge.Quality as refusal:
            return refusal.check
        directories = {path.rpartition('/')[0] for path in walked.entries} - {''}
        while parents := {path.rpartition('/')[0] for path in directories} - directories - {''}:
            directories |= parents
        return len(walked.entries) + len(directories)

    def test_paths_of_one_commit_have_a_size_limit(self):
        # Sixteen files in a directory with a 60,000-byte name are under a megabyte of paths. Eighteen are over.
        for count, fits in ((16, True), (18, False)):
            with self.subTest(count=count):
                long = self.tree([('040000', 'tree', self.tree(self.files(count)), b'd' * 60_000)])
                commit = self.commit_tree(long)
                size = 60_000 + count * 60_006
                self.assertEqual(size <= lineage.TREE_PATH_BYTES, fits)
                if fits:
                    listed = lineage.tree_entries(self.repo.path, commit)
                    self.assertEqual((len(listed), sum(map(len, listed))), (count + 1, size))
                else:
                    self.too_large(commit)


class Judgements(Offline):
    def answer_at(self, bead, stage, status, change):
        def answer(request, verdict):
            if (request.bead, request.stage) != (bead, stage):
                return 0, verdict
            changed = change(dict(verdict))
            return status, verdict if changed is None else changed
        self.answer = answer

    def test_quality_failure_refuses_the_candidate_and_stops(self):
        for stage, check, asked in (('red', 'red:test-passes-early', 3), ('green', 'green:test:TestCatalogC2', 4)):
            with self.subTest(stage=stage):
                self.requests.clear()
                self.answer_at('C2', stage, 10, lambda verdict: dict(verdict, result='quality', check=check))
                commit = CHAIN.beads['C2'][1 if stage == 'red' else 2]
                verdict = self.refused(f'{stage}_failed', 1, self.tip,
                                       dict(bead='C2', stage=stage, commit=commit, check=check, seed=asked))
                self.assertEqual((verdict['judged'], len(self.requests)), (asked - 1, asked))

    def test_failed_test_with_the_longest_name_the_planner_accepts_refuses_the_candidate(self):
        longest = 'TestCatalog' + 'x' * (reference.bead_judge.preflight.MAX_TEXT - len('TestCatalog'))
        self.assertTrue(reference.bead_judge.preflight.go_test_func_name(longest))
        for name in ('TestCatalogC2' + '_case' * 30, longest, '_', 'T'):
            with self.subTest(length=len(name)):
                self.requests.clear()
                check = f'green:test:{name}'
                self.answer_at('C2', 'green', 10, lambda verdict: dict(verdict, result='quality', check=check))
                self.refused('green_failed', 1, self.tip, dict(bead='C2', stage='green', check=check, judged=3))

    def test_anything_but_a_clear_verdict_is_infrastructure(self):
        quality = dict(result='quality', check='green:scope')
        cases = {
            'judge reports infrastructure': (3, lambda v: dict(v, result='infrastructure', check='infra:build')),
            'interpreter crashed': (1, lambda v: b''),
            'killed': (137, lambda v: b''),
            'pass status with an infrastructure verdict': (0, lambda v: dict(v, result='infrastructure', check='infra:error')),
            'pass status with a quality verdict': (0, lambda v: dict(v, **quality)),
            'pass status with a failing check': (0, lambda v: dict(v, check='green:scope')),
            'quality status with a pass verdict': (10, lambda v: v),
            'quality status with a passing check': (10, lambda v: dict(v, result='quality')),
            'unknown status with a pass verdict': (2, lambda v: v),
            'infrastructure status with a pass verdict': (3, lambda v: v),
            'infrastructure status with a quality verdict': (3, lambda v: dict(v, **quality)),
            'crash status with a quality verdict': (1, lambda v: dict(v, **quality)),
            'no output': (0, lambda v: b''),
            'not JSON': (0, lambda v: b'PASS\n'),
            'not an object': (0, lambda v: b'[]'),
            'too deep to parse': (0, lambda v: b'[' * 30_000 + b']' * 30_000),
            'two verdicts': (0, lambda v: json.dumps(v).encode() + b'\n' + json.dumps(v).encode()),
            'repeated field': (0, lambda v: json.dumps(v).encode().replace(b'{', b'{"result": "quality", ', 1)),
            'no result': (0, lambda v: [v.pop('result'), v][1]),
            'no check': (0, lambda v: [v.pop('check'), v][1]),
            'check is not an identifier': (0, lambda v: dict(v, check='green:pass and more')),
            'failing check is not an identifier': (10, lambda v: dict(v, result='quality', check='green scope\n')),
            'failing check is not text': (10, lambda v: dict(v, result='quality', check=7)),
            'failing check is too long': (10, lambda v: dict(v, result='quality', check='green:' + 'x' * 200)),
            # Only a failed test has a long name, and only green names one.
            'test name over the planner limit': (
                10, lambda v: dict(v, result='quality', check='green:test:Test' + 'x' * 597)),
            'long test name that is not an identifier': (
                10, lambda v: dict(v, result='quality', check='green:test:Test' + 'x' * 200 + '.go')),
            'long test name that starts with a digit': (
                10, lambda v: dict(v, result='quality', check='green:test:1' + 'x' * 200)),
            'long test name with more after it': (
                10, lambda v: dict(v, result='quality', check='green:test:Test' + 'x' * 200 + '\n')),
            'long test name that is not ASCII': (
                10, lambda v: dict(v, result='quality', check='green:test:Test' + '\u00e9' * 200)),
            'long test name from red': (10, lambda v: dict(v, result='quality', check='red:test:Test' + 'x' * 200)),
            'long name of another check': (10, lambda v: dict(v, result='quality', check='green:scope:' + 'x' * 200)),
            'failing check has no stage': (10, lambda v: dict(v, result='quality', check=':scope')),
            'failing check has no name': (10, lambda v: dict(v, result='quality', check='green:')),
            'failing check has no colon': (10, lambda v: dict(v, result='quality', check='green.scope')),
            'failing check has a stage that is not a word': (10, lambda v: dict(v, result='quality', check='Green 1:scope')),
            'failing check has a space': (10, lambda v: dict(v, result='quality', check='green:scope and more')),
            'no seed': (0, lambda v: [v.pop('seed'), v][1]),
            'seed is not a number': (0, lambda v: dict(v, seed='7')),
            'other schema': (0, lambda v: dict(v, schema=2)),
            'boolean schema': (0, lambda v: dict(v, schema=True)),
            'schema that is not an integer': (0, lambda v: dict(v, schema=1.0)),
            'no schema': (0, lambda v: [v.pop('schema'), v][1]),
            'no plan digest': (0, lambda v: [v.pop('plan_sha256'), v][1]),
            'other plan': (0, lambda v: dict(v, plan_sha256='0' * 64)),
            'other bead': (0, lambda v: dict(v, bead='C2')),
            'other stage': (0, lambda v: dict(v, stage='red', check='red:pass')),
            'other stage with the check of this one': (0, lambda v: dict(v, stage='red')),
            'other parent': (0, lambda v: dict(v, parent=CHAIN.beads['C3'][1])),
            'other commit': (0, lambda v: dict(v, commit=CHAIN.beads['C4'][2])),
            'other test commit': (0, lambda v: dict(v, test_commit=CHAIN.beads['C2'][1])),
            'no test commit': (0, lambda v: [v.pop('test_commit'), v][1]),
            'pass without commands': (0, lambda v: [v.pop('commands'), v][1]),
            **{f'pass whose commands are {commands!r}': (0, lambda v, commands=commands: dict(v, commands=commands))
               for commands in (None, [], True, {}, {'complete': True},
                                *(COMPARED['catalog'] | change for change in (
                                    dict(complete=False), dict(complete=None), dict(complete=1), dict(complete='true'),
                                    dict(compared=0), dict(compared=-1), dict(compared=True), dict(compared=248.0),
                                    dict(compared='248'), dict(set=None), dict(set='stockroom-v1'), dict(set=['catalog-v1']),
                                    dict(skipped=1))))},
        }
        parent, red, green = CHAIN.beads['C3']
        self.arguments(self.tip)
        files = {'input.bundle': self.bundle.read_bytes(), 'plan.json': PLAN, 'spec.md': CATALOG_SPEC,
                 **lineage.judge_files({})}
        for name, (status, change) in cases.items():
            with self.subTest(name=name):
                self.answer_at('C3', 'green', status, change)
                item, result = dict(bead='C3', stage='green', parent=red, commit=green), dict(judged=5)
                with self.assertRaises(lineage.Refused) as refusal:
                    lineage.judge(files, digest(PLAN), parent, red, item, result)
                self.assertEqual((refusal.exception.reason, refusal.exception.status), ('judge_infrastructure', 3))
                self.assertEqual({key: result.get(key) for key in ('bead', 'stage', 'commit', 'judged')},
                                 dict(bead='C3', stage='green', commit=green, judged=5))
                self.assertEqual(item, dict(bead='C3', stage='green', parent=red, commit=green))
        # Python 3.14 parses a verdict as deep as the size limit allows; 3.13 does not. Modelled for both.
        with mock.patch.object(json, 'loads', side_effect=RecursionError), \
                self.assertRaises(lineage.Refused) as refusal:
            lineage.judge(files, digest(PLAN), parent, red, dict(bead='C3', stage='green', parent=red, commit=green),
                          dict(judged=5))
        self.assertEqual((refusal.exception.reason, refusal.exception.status), ('judge_infrastructure', 3))
        self.answer_at('C3', 'green', 0, lambda v: None)
        item, result = dict(bead='C3', stage='green', parent=red, commit=green), dict(judged=5)
        lineage.judge(files, digest(PLAN), parent, red, item, result)  # The unchanged verdict is accepted.
        self.assertEqual((item['check'], item['commands'], result['judged']), ('green:pass', COMPARED['catalog'], 6))
        self.requests.clear()
        self.answer_at('C3', 'green', 0, lambda v: b'')
        self.refused('judge_infrastructure', 3, self.tip,
                     dict(bead='C3', stage='green', commit=green, judged=5))
        self.assertEqual(len(self.requests), 6)
        self.requests.clear()
        self.answer_at('C3', 'red', 0, lambda v: dict(v, test_commit=v['commit']))
        self.refused('judge_infrastructure', 3, self.tip, dict(bead='C3', stage='red', judged=4))
        self.answer_at('C3', 'red', 0, lambda v: dict(v, commands=COMPARED['catalog']))  # Red compares nothing.
        self.refused('judge_infrastructure', 3, self.tip, dict(bead='C3', stage='red', judged=4))
        for check in ('green:test:Test' + 'X' * 200, 'green:scope'):  # Only the stage asked for can fail.
            with self.subTest(red_check=check):
                self.answer_at('C3', 'red', 10, lambda v: dict(v, result='quality', check=check))
                self.refused('judge_infrastructure', 3, self.tip, dict(bead='C3', stage='red', judged=4))

    def test_pass_with_an_unfinished_comparison_is_neither_a_pass_nor_the_candidates_fault(self):
        unfinished = dict(set='catalog-v1', compared=7, complete=False)
        self.answer_at('C6', 'green', 0, lambda v: dict(v, commands=unfinished))
        self.refused('judge_infrastructure', 3, self.tip, dict(bead='C6', stage='green', check='green:pass', judged=11))
        # A commit that failed before the comparison ended is still refused for what it did.
        self.answer_at('C6', 'green', 10, lambda v: dict(v, result='quality', check='green:cli-changed', commands=unfinished))
        self.refused('green_failed', 1, self.tip, dict(bead='C6', stage='green', check='green:cli-changed', judged=11))

    def test_infrastructure_verdict_keeps_the_judges_check(self):
        self.answer_at('C1', 'red', 3, lambda v: dict(v, result='infrastructure', check='input:plan'))
        self.refused('judge_infrastructure', 3, self.tip, dict(bead='C1', stage='red', check='input:plan', judged=0))

    def test_container_failures_are_infrastructure(self):
        for error, reason, helper in ((pub.Refused('judge_infrastructure'), 'judge_infrastructure', None),
                                      (pub.Refused('interrupted'), 'interrupted', None),
                                      (OSError('docker is missing'), 'judge_infrastructure', None),
                                      (subprocess.CalledProcessError(1, 'docker'), 'judge_infrastructure', None),
                                      (subprocess.TimeoutExpired('docker', 15), 'judge_infrastructure', None),
                                      (KeyError('Status'), 'judge_infrastructure', None),
                                      (json.JSONDecodeError('container state', '', 0), 'judge_infrastructure', None),
                                      (TypeError('container state is not an object'), 'judge_infrastructure', None),
                                      (pub.CleanupFailed('gascity-lineage-left'), 'cleanup_failed', 'gascity-lineage-left')):
            with self.subTest(error=error):
                self.judge.side_effect = [error]
                verdict = self.refused(reason, 3, self.tip, dict(judged=0, helper=helper))
                if not helper:
                    self.assertEqual((verdict['bead'], verdict['stage']), ('C1', 'red'))

    def checkout_copy(self):
        """A copy of what the judge needs, for a test to add to or damage."""
        for name in JUDGE_NEEDS:
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, self.root / name)
        return self.enterContext(mock.patch.object(lineage, 'INFRA', self.root / 'infra'))

    def test_only_the_files_the_judge_needs_are_sent(self):
        # The candidate's tests run in the judge's container and can read whatever is sent there.
        files = lineage.judge_files({})
        self.assertEqual(files, {name: (ROOT / name).read_bytes() for name in JUDGE_NEEDS})
        # Files an operator may have beside them, which Git ignores or which nothing in a judgement reads.
        self.checkout_copy()
        unrelated = ('.env', 'bead_judge/.env', 'bead_judge/judge.py.orig', 'bead_judge/__pycache__/judge.pyc',
                     'planner/.env', 'planner/notes.txt', 'planner/runner.py', 'planner/specs/draft.md',
                     'planner/specs/.env')
        for name in unrelated:
            (self.root / 'infra' / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / 'infra' / name).write_bytes(b'CANARY-NOT-FOR-THE-CANDIDATE\n')
        self.assertEqual(lineage.judge_files({}), files)
        # What a run then puts in the container's tar, with Docker modelled.
        archives = []

        def docker(command, **kwargs):
            if command[0] != 'docker':
                return run(command, **kwargs)
            return subprocess.CompletedProcess(command, 0, b'', b'')

        def started(command, stdin, *limits):
            archives.append(stdin.read())
            raise lineage.Refused('judge_infrastructure')
        run = subprocess.run
        self.judge.side_effect = REAL_JUDGE_SANDBOX
        with mock.patch.object(subprocess, 'run', side_effect=docker), \
                mock.patch.object(lineage, 'bounded_output', side_effect=started):
            self.refused('judge_infrastructure', 3, self.tip, dict(bead='C1', stage='red'))
        archive, = archives
        self.assertNotIn(b'CANARY', archive)
        with tarfile.open(fileobj=io.BytesIO(archive)) as sent:
            self.assertEqual({entry.name: sent.extractfile(entry).read() for entry in sent},
                             {**files, 'input.bundle': self.bundle.read_bytes(), 'plan.json': PLAN,
                              'spec.md': CATALOG_SPEC})

    def test_missing_judge_file_is_named(self):
        self.checkout_copy()
        self.assertEqual(self.verify(self.tip)[0], 0)  # The copy is complete.
        self.requests.clear()
        for name in sorted(JUDGE_NEEDS):
            path = self.root / name
            content = path.read_bytes()

            def linked():  # A link could bring in a file from outside the checkout.
                path.symlink_to(ROOT / name)
            for damage in (lambda: None, linked, path.mkdir, lambda: os.mkfifo(path)):
                with self.subTest(name=name, damage=damage):
                    path.unlink()
                    damage()
                    self.refused('judge_file_missing', 3, self.tip, dict(path=name, judged=0))
                    if path.is_dir() and not path.is_symlink():
                        path.rmdir()
                    else:
                        path.unlink(missing_ok=True)
                    path.write_bytes(content)
        for name in sorted({str(Path(name).parent) for name in JUDGE_NEEDS}):
            path, moved = self.root / name, self.root / 'moved'
            with self.subTest(linked_directory=name):
                path.rename(moved)
                path.symlink_to(moved, target_is_directory=True)
                status, verdict = self.verify(self.tip)[:2]
                self.assertEqual((status, verdict['reason'], verdict['judged']), (3, 'judge_file_missing', 0))
                path.unlink()
                moved.rename(path)
        self.assertEqual(self.requests, [])

    def test_real_judge_runs_from_the_files_sent_alone(self):
        # Laid out as the container's script unpacks them, with nothing else from this checkout in reach.
        for name, content in lineage.judge_files({}).items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_bytes(content)
        plan, spec = self.root / 'plan.json', self.root / 'spec.md'
        plan.write_bytes(PLAN)
        spec.write_bytes(CATALOG_SPEC)
        parent, red, green = CHAIN.beads['C1']
        # Both stages: only green runs the planned tests against an implementation.
        for stage, commit, more in (('red', red, []), ('green', green, ['--test-commit', red])):
            with self.subTest(stage=stage):
                done = subprocess.run(
                    [sys.executable, '-I', '-B', str(self.root / 'infra/bead_judge/judge.py'),
                     '--git-dir', str(self.repo.path), '--plan', str(plan), '--spec', str(spec), '--bead', 'C1',
                     '--stage', stage, '--parent', parent, '--commit', commit, *more],
                    cwd=self.root, capture_output=True, text=True, timeout=300, check=False)
                verdict = json.loads(done.stdout)
                self.assertEqual((done.returncode, verdict['check'], verdict['plan_sha256']),
                                 (0, f'{stage}:pass', digest(PLAN)), verdict)
                if stage == 'green':  # The record the real judge writes is the one the verifier demands.
                    self.assertTrue(lineage.complete_comparison(
                        verdict['commands'], {**lineage.judge_files({}), 'spec.md': CATALOG_SPEC}), verdict)

    def test_command_sets_are_the_judges(self):
        judge = reference.bead_judge
        self.assertEqual({target: name for target, (name, _) in lineage.COMMAND_SETS.items()}, judge.COMMAND_SETS)
        self.assertEqual([calls for _, calls in lineage.COMMAND_SETS.values()], [None, len(judge.STOCKROOM_CALLS)])

    def test_stockroom_comparison_must_hold_every_call(self):
        files = {**lineage.judge_files({}), 'spec.md': b'another spec'}
        for count, complete in ((44, True), (1, False), (43, False), (45, False)):
            with self.subTest(count=count):
                self.assertIs(lineage.complete_comparison(COMPARED['stockroom'] | dict(compared=count), files), complete)

    def test_the_judge_never_runs_on_the_host(self):
        shutil.copytree(ROOT / 'infra', self.root / 'infra', ignore=shutil.ignore_patterns('__pycache__', 'tests'),
                        dirs_exist_ok=True)
        ran = self.root / 'ran'
        other = self.root / 'other.py'
        other.write_text(f'open({str(ran)!r}, "w").close()\n', encoding='utf-8')
        path = self.root / 'infra/bead_judge/judge.py'
        path.unlink()
        path.symlink_to(other)
        plan = self.root / 'plan.json'
        plan.write_bytes(PLAN)
        done = subprocess.run(
            [sys.executable, '-B', str(self.root / 'infra/lineage/catalog.py'), '--bundle-sha256', '0' * 64,
             '--plan-sha256', digest(PLAN), str(plan), str(plan), '0' * 40],
            cwd=self.root, capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual((done.returncode, json.loads(done.stdout)['reason']), (3, 'judge_file_missing'), done.stderr)
        self.assertFalse(ran.exists())

    def test_installed_spec_replaced_during_the_run(self):
        self.checkout_copy()
        path = self.root / 'infra' / lineage.CATALOG_SPEC
        real = lineage.import_bundle

        def replaced(*args):
            path.write_bytes(b'another spec')
            return real(*args)
        with mock.patch.object(lineage, 'import_bundle', side_effect=replaced):
            self.assertEqual(self.verify(self.tip)[0], 0)
        sent = [call.args[0][f'infra/{lineage.CATALOG_SPEC}'] for call in self.judge.call_args_list]
        self.assertEqual(sent, [CATALOG_SPEC] * len(STAGES))

    def test_unexpected_host_error_is_infrastructure_not_a_pass(self):
        for error in (OSError('disk'), ValueError('value'), TypeError('type'), KeyError('key'), AttributeError('name'),
                      RecursionError('depth'), subprocess.TimeoutExpired('git', 45), MemoryError(), IndexError('index'),
                      RuntimeError('state'), AssertionError('assumption'), tarfile.TarError('tar'),
                      lineage.TreeTooLarge()):
            with self.subTest(error=error), mock.patch.object(lineage, 'verify', side_effect=error):
                self.refused('infra_error', 3, self.tip, dict(judged=0))

    def test_unexpected_error_during_a_judgement_still_removes_the_container_and_the_scratch(self):
        commands, run = [], subprocess.run

        def docker(command, **kwargs):
            if command[0] != 'docker':
                return run(command, **kwargs)
            commands.append(command)
            return subprocess.CompletedProcess(command, 0, b'', b'')
        scratch = self.root / 'scratch'
        scratch.mkdir()
        self.judge.side_effect = REAL_JUDGE_SANDBOX
        with mock.patch.object(subprocess, 'run', side_effect=docker), \
                mock.patch.object(lineage, 'bounded_output', side_effect=RuntimeError('unexpected')), \
                mock.patch.object(tempfile, 'tempdir', str(scratch)):
            self.refused('infra_error', 3, self.tip, dict(judged=0))
        created, removed = commands
        self.assertEqual((created[:2], removed), (['docker', 'create'],
                                                  ['docker', 'rm', '-f', created[created.index('--name') + 1]]))
        self.assertEqual(list(scratch.iterdir()), [])

    def test_verifier_that_judged_nothing_never_passes(self):
        for chain in ([], self.reference_map()[:-2], self.reference_map() + self.reference_map()[-2:]):
            with self.subTest(length=len(chain)), mock.patch.object(lineage, 'bead_commits', return_value=chain):
                self.refused('nothing_judged', 3, self.tip)
        with mock.patch.object(lineage, 'judge'):  # A judge that returns without judging.
            self.refused('nothing_judged', 3, self.tip, dict(judged=0))
        other_tip = self.reference_map()
        other_tip[-1]['commit'] = CHAIN.beads['C5'][2]
        with mock.patch.object(lineage, 'bead_commits', return_value=other_tip):
            self.refused('nothing_judged', 3, self.tip)


class Spec(Offline, StockroomChains):
    """Which spec a plan is judged against, and what is refused before the bundle is opened."""

    def spec_refused(self, reason, **inputs):
        # The bundle's digest is wrong too, and is never the complaint.
        verdict = self.refused(reason, 3, self.tip, dict(judged=0), bundle_sha256='0' * 64, **inputs)
        self.imports.assert_not_called()
        self.judge.assert_not_called()
        return verdict

    def write(self, content):
        path = Path(tempfile.mkdtemp(dir=self.root)) / 'spec.md'
        path.write_bytes(content)
        return path

    def test_catalog_result_is_the_same_with_its_spec_or_without(self):
        without = self.verify(self.tip)
        self.requests.clear()
        self.assertEqual(self.verify(self.tip, spec=self.write(CATALOG_SPEC)), without)
        self.assertEqual((without[0], without[1]['reason']), (0, 'pass'))

    def test_stockroom_chains_pass_with_their_spec(self):
        for task, beads in (('D1', 1), ('D7', 3)):
            with self.subTest(task=task):
                chain, inputs = self.use(task)
                self.assertEqual(len(chain.beads), beads)
                status, verdict = self.verify(self.tip, **inputs)
                self.assertEqual((status, verdict['reason'], verdict['base'], verdict['judged']),
                                 (0, 'pass', chain.base, 2 * beads), verdict)
                self.assertEqual(
                    [(item['bead'], item['stage'], item['commit'], item.get('commands')) for item in verdict['commits']],
                    [entry for bead, (_, red, green) in chain.beads.items()
                     for entry in ((bead, 'red', red, None), (bead, 'green', green, COMPARED['stockroom']))])

    def test_plan_outside_catalog_without_its_spec(self):
        _, inputs = self.use('D1')
        self.spec_refused('spec_required', plan=inputs['plan'])
        # What the plan says of its base does not make it a Catalog plan.
        plan = json.dumps(json.loads(inputs['plan']) | dict(base_commit=SEED)).encode()
        self.spec_refused('spec_required', plan=plan)
        self.assertEqual(self.verify(self.tip, **inputs)[0], 0)

    def test_spec_that_is_not_the_plans(self):
        _, inputs = self.use('D1')
        spec = self.spec
        for name, other in (('one byte more', spec + b'\n'), ('one byte changed', spec.replace(b'e', b'a', 1)), ('empty', b''),
                            ("Catalog's", CATALOG_SPEC), ("another task's", self.chains['D7'].spec.read_bytes())):
            with self.subTest(name=name):
                self.spec_refused('spec_mismatch', plan=inputs['plan'], spec=self.write(other))
        self.spec_refused('spec_mismatch', spec=self.write(spec))  # A Catalog plan with another spec.
        # The plan is checked first: a changed plan can't vouch for a spec.
        self.spec_refused('plan_mismatch', plan=inputs['plan'], plan_sha256='0' * 64, spec=self.write(b''))
        self.assertEqual(self.verify(self.tip, plan=inputs['plan'], spec=self.write(spec))[0], 0)

    def test_spec_must_be_a_regular_file_of_limited_size(self):
        _, inputs = self.use('D1')
        good = self.write(self.spec)

        def fresh(make):
            path = Path(tempfile.mkdtemp(dir=self.root)) / 'spec.md'
            make(path)
            return path
        # Each would do if it were followed: the link leads to the plan's own spec.
        for name, path in (('missing', fresh(lambda path: None)), ('link', fresh(lambda path: path.symlink_to(good))),
                           ('directory', fresh(Path.mkdir)), ('FIFO', fresh(os.mkfifo))):
            # Opening a FIFO must not wait for a writer.
            with self.subTest(name=name), reference.time_limit(60):
                self.spec_refused('invalid_spec', plan=inputs['plan'], spec=path)
        for size, reason in ((64 * 1024, 'pass'), (64 * 1024 + 1, 'invalid_spec')):
            with self.subTest(size=size):
                self.spec = self.spec.ljust(size, b' ')[:size]
                # The plan names these very bytes, so only their number can be wrong.
                plan = json.dumps(json.loads(inputs['plan']) | dict(spec_sha256=digest(self.spec))).encode()
                if reason == 'pass':
                    self.assertEqual(self.verify(self.tip, plan=plan, spec=self.write(self.spec))[1]['reason'], 'pass')
                    self.imports.reset_mock()
                    self.judge.reset_mock()
                else:
                    self.spec_refused(reason, plan=plan, spec=self.write(self.spec))

    def test_spec_is_read_once(self):
        _, inputs = self.use('D7')
        inputs['spec'] = self.write(self.spec)

        def replaced(*arguments):
            inputs['spec'].write_bytes(b'Another spec.\n')
            return self.bundle_sandbox(*arguments)
        self.imports.side_effect = replaced
        # judge_sandbox checks that every judgement gets the bytes that were compared with the plan.
        self.assertEqual(self.verify(self.tip, **inputs)[0], 0)
        self.assertEqual((len(self.requests), inputs['spec'].read_bytes()), (6, b'Another spec.\n'))

    def test_comparison_must_be_of_the_programs_own_set(self):
        _, inputs = self.use('D1')
        self.answer = lambda request, verdict: (0, dict(verdict, commands=COMPARED['catalog'])
                                                if request.stage == 'green' else verdict)
        self.refused('judge_infrastructure', 3, self.tip, dict(bead='B1', stage='green', judged=1), **inputs)

    def test_accepted_test_edited_in_internal(self):
        commit, inputs, expect = self.edited_accepted_test()
        self.refused('accepted_test_changed', 1, commit, expect, **inputs)
        self.judge.assert_not_called()
        self.assertEqual(self.verify(self.tip, **inputs)[0], 0)


class Sandbox(unittest.TestCase):
    """The judge's container call, with Docker itself modelled."""

    STATE = dict(Status='exited', Error='', OOMKilled=False, ExitCode=0)

    def docker(self, start=(0, b'verdict', b''), state=None, create=0, remove=(0, b'')):
        self.commands = []

        def run(command, **kwargs):
            self.commands.append(command)
            # A Ctrl-C at the terminal must not reach a create or a removal that is under way.
            self.assertIs(kwargs.get('start_new_session'), True)
            if command[:2] == ['docker', 'rm']:
                if isinstance(remove, Exception):
                    raise remove
                # As subprocess.run does: output exists only if it was captured.
                captured = kwargs.get('capture_output')
                return subprocess.CompletedProcess(command, remove[0], b'' if captured else None,
                                                   remove[1] if captured else None)
            self.assertEqual(command[:2], ['docker', 'create'])
            # The container's ID must not reach the verifier's own output.
            self.assertEqual((kwargs.get('stdout'), kwargs.get('stderr')), (subprocess.DEVNULL, subprocess.DEVNULL))
            if create and kwargs.get('check'):
                raise subprocess.CalledProcessError(create, command)
            return subprocess.CompletedProcess(command, create)

        def inspect(command, **kwargs):
            self.commands.append(command)
            self.assertEqual(kwargs.get('stderr'), subprocess.DEVNULL)
            return json.dumps(dict(self.STATE, **(state or {}))).encode()

        def started(command, stdin, *limits):
            self.commands.append(command)
            self.limits = limits
            self.archive = stdin.read()
            if isinstance(start, Exception):
                raise start
            return start
        self.enterContext(mock.patch.object(subprocess, 'run', side_effect=run))
        self.enterContext(mock.patch.object(subprocess, 'check_output', side_effect=inspect))
        self.enterContext(mock.patch.object(lineage, 'bounded_output', side_effect=started))

    def removed(self):
        name = self.commands[0][self.commands[0].index('--name') + 1]
        return self.commands[-1] == ['docker', 'rm', '-f', name]

    def test_output_of_a_cleanly_exited_container_is_returned_and_the_container_removed(self):
        self.docker()
        self.assertEqual(lineage.judge_sandbox({'plan.json': b'{}'}, 'true'), (0, b'verdict', b''))
        self.assertTrue(self.removed())
        name = self.commands[0][self.commands[0].index('--name') + 1]
        self.assertEqual(self.commands[1:], [['docker', 'start', '-ai', name],
                                             ['docker', 'inspect', '--format', '{{json .State}}', name],
                                             ['docker', 'rm', '-f', name]])
        with tarfile.open(fileobj=io.BytesIO(self.archive)) as archive:
            self.assertEqual({entry.name: archive.extractfile(entry).read() for entry in archive},
                             {'plan.json': b'{}'})
        self.assertEqual(self.limits, (lineage.JUDGE_SECONDS, lineage.VERDICT_LIMIT,
                                       ('judge_infrastructure', 3), ('judge_infrastructure', 3)))

    def test_container_state_must_match_the_reported_exit(self):
        for state in (dict(OOMKilled=True), dict(Error='failed'), dict(Status='running'), dict(ExitCode=10),
                      dict(Status='dead')):
            with self.subTest(state=state):
                self.docker(state=state)
                with self.assertRaises(lineage.Refused) as refusal:
                    lineage.judge_sandbox({}, 'true')
                self.assertEqual((refusal.exception.reason, refusal.exception.status), ('judge_infrastructure', 3))
                self.assertNotIsInstance(refusal.exception, lineage.CleanupFailed)
                self.assertTrue(self.removed())

    def test_container_is_removed_after_a_timeout_or_a_stop(self):
        for error in (lineage.Refused('judge_infrastructure'), lineage.Refused('interrupted'), OSError('failed')):
            with self.subTest(error=error):
                self.docker(start=error)
                with self.assertRaises(type(error)) as raised:
                    lineage.judge_sandbox({}, 'true')
                self.assertIs(raised.exception, error)
                self.assertTrue(self.removed())

    def test_stop_during_create_or_removal_waits_for_the_command(self):
        # A stop that cut either command short would leave a container nobody removes or reports.
        self.addCleanup(signal.signal, signal.SIGTERM, signal.signal(signal.SIGTERM, lineage.interrupted))
        for during in ('create', 'rm'):
            with self.subTest(during=during):
                self.docker()
                finished, run = [], subprocess.run.side_effect

                def stopped(command, **kwargs):
                    if command[1] == during:
                        os.kill(os.getpid(), signal.SIGTERM)
                        for _ in range(100):  # Long enough for a handler that was not held back to run.
                            time.sleep(0.001)
                    done = run(command, **kwargs)
                    finished.append(command[1])
                    return done
                subprocess.run.side_effect = stopped
                with self.assertRaises(lineage.Refused) as refusal:
                    lineage.judge_sandbox({}, 'true')
                # The stop is answered once the command is done, and the container is removed either way.
                self.assertEqual(refusal.exception.reason, 'interrupted')
                self.assertNotIsInstance(refusal.exception, lineage.CleanupFailed)
                self.assertEqual(finished, ['create', 'rm'])
                self.assertTrue(self.removed())
                self.assertEqual([command[1] for command in self.commands],
                                 ['create', 'rm'] if during == 'create' else ['create', 'start', 'inspect', 'rm'])

    def test_uncertain_cleanup_is_reported_with_the_container_name(self):
        gone = (1, b'Error response from daemon: No such container: x')
        for name, options, clean in (('removal failed', dict(remove=(1, b'daemon error')), False),
                                     ('removal timed out', dict(remove=subprocess.TimeoutExpired('docker', 15)), False),
                                     ('never created', dict(create=125, remove=gone), False),
                                     ('removal failed after a stop', dict(start=lineage.Refused('interrupted'),
                                                                          remove=(1, b'daemon error')), False),
                                     ('already gone', dict(remove=gone), True)):
            with self.subTest(name=name):
                self.docker(**options)
                if clean:
                    self.assertEqual(lineage.judge_sandbox({}, 'true')[0], 0)
                    continue
                with self.assertRaises(lineage.CleanupFailed) as refusal:
                    lineage.judge_sandbox({}, 'true')
                self.assertEqual(refusal.exception.helper, self.commands[0][self.commands[0].index('--name') + 1])

    def test_flags_match_the_publisher_sandbox_except_scratch_and_memory(self):
        created = []

        def run(command, **kwargs):
            if command[:2] == ['docker', 'create']:
                created.append(command)
            return subprocess.CompletedProcess(command, 0, b'', b'')
        stop = lineage.Refused('stop')
        with mock.patch.object(subprocess, 'run', side_effect=run), \
                mock.patch.object(pub, 'bounded_output', side_effect=stop), \
                mock.patch.object(lineage, 'bounded_output', side_effect=stop):
            for call in (lambda: pub.sandbox({}, pub.IMAGE, 'script', 'integration'),
                         lambda: lineage.judge_sandbox({}, 'script')):
                with self.assertRaises(lineage.Refused):
                    call()
        theirs, ours = created
        name = ours[ours.index('--name') + 1]
        self.assertRegex(theirs[theirs.index('--name') + 1], r'^gascity-publisher-[0-9a-f]{32}$')
        self.assertRegex(name, r'^gascity-lineage-[0-9a-f]{32}$')
        # The whole argument list, in order: a flag added to, dropped from or changed in the
        # publisher's sandbox fails here. Only the name, the label and the two sizes may differ.
        allowed = {theirs[theirs.index('--name') + 1]: name,
                   f'org.gascity.publisher.pid={os.getpid()}': f'org.gascity.lineage.pid={os.getpid()}',
                   '512m': lineage.JUDGE_MEMORY,
                   '/exec:rw,nosuid,nodev,exec,size=128m,mode=1777':
                       f'/exec:rw,nosuid,nodev,exec,size={lineage.JUDGE_EXEC_SCRATCH},mode=1777'}
        self.assertEqual(ours, [allowed.get(argument, argument) for argument in theirs])
        self.assertEqual([theirs.count(argument) for argument in allowed], [1, 1, 2, 1])
        self.assertEqual(theirs[theirs.index('512m') - 1::2][:2], ['--memory', '--memory-swap'])
        self.assertEqual((lineage.JUDGE_MEMORY, lineage.JUDGE_EXEC_SCRATCH), ('1g', '512m'))
        # The shared flags are the isolation this gate depends on.
        for flags in (['--network', 'none'], ['--read-only'], ['--cap-drop', 'ALL'], ['--pull', 'never'],
                      ['--security-opt', 'no-new-privileges'], ['--user', '65534:65534'], ['--pids-limit', '128'],
                      ['--cpus', '1'], ['--memory-swap', lineage.JUDGE_MEMORY], ['--log-driver', 'none'],
                      ['--tmpfs', '/tmp:rw,nosuid,nodev,noexec,size=256m,mode=1777'], ['--env', 'HTTPS_PROXY=']):
            self.assertTrue(any(ours[i:i + len(flags)] == flags for i in range(len(ours))), flags)
        self.assertFalse({'--mount', '-v', '--volume', '--privileged'} & set(ours))


class Script(Fixture):
    """The command as an operator starts it. Every run here ends before Docker is needed."""

    def launch(self, script, arguments, **kwargs):
        return subprocess.run([sys.executable, '-I', '-B', str(script), *arguments], cwd=self.root, text=True,
                              stderr=subprocess.PIPE, timeout=120, check=False, **kwargs)

    def test_script_finds_its_own_modules_and_prints_the_verdict(self):
        # Started from another directory with -I, so only the script's own path line can find the modules.
        done = self.launch(VERIFIER, self.arguments(self.tip, plan_sha256='0' * 64), stdout=subprocess.PIPE)
        self.assertEqual((done.returncode, done.stderr), (3, ''))
        self.assertEqual(json.loads(done.stdout), dict(schema=1, image=lineage.IMAGE, judged=0, reason='plan_mismatch'))

    def test_crash_exits_with_the_infrastructure_status_and_a_verdict(self):
        # Python exits 1 after an uncaught exception, and 1 is this command's refused candidate. Here the
        # script is alone, so its first import of another module fails.
        alone = self.root / 'infra/lineage/catalog.py'
        alone.parent.mkdir(parents=True)
        shutil.copyfile(VERIFIER, alone)
        done = self.launch(alone, self.arguments(self.tip), stdout=subprocess.PIPE)
        self.assertEqual((done.returncode, done.stdout),
                         (3, json.dumps(dict(schema=1, reason='infra_error', judged=0), sort_keys=True) + '\n'))
        self.assertIn('ModuleNotFoundError', done.stderr)  # What went wrong is still reported.

    def test_verdict_that_cannot_be_printed_exits_with_the_infrastructure_status(self):
        reader, writer = os.pipe()
        os.close(reader)
        try:
            done = self.launch(VERIFIER, self.arguments(self.tip, plan_sha256='0' * 64), stdout=writer)
        finally:
            os.close(writer)
        self.assertEqual(done.returncode, 3)
        self.assertIn('BrokenPipeError', done.stderr)


def containers(label):
    return subprocess.run(['docker', 'ps', '-aq', '--filter', f'label={label}'], capture_output=True, text=True,
                          timeout=30, check=True).stdout.split()


@unittest.skipUnless(os.getenv('CATALOG_LINEAGE_DOCKER') == '1', 'opt-in Docker canaries')
class DockerCanaries(StockroomChains):
    def command(self, candidate, **kwargs):
        return [sys.executable, '-I', str(VERIFIER), *self.arguments(candidate, **kwargs)]

    def test_control_passes_every_bead(self):
        started = time.monotonic()
        done = subprocess.run(self.command(self.tip), capture_output=True, text=True, timeout=900, check=False)
        verdict = json.loads(done.stdout)
        print(f'control: {verdict["reason"]} in {time.monotonic() - started:.0f} s', file=sys.stderr)
        self.assertEqual((done.returncode, verdict['reason'], verdict['judged']), (0, 'pass', 12), verdict)
        self.assertEqual([{key: item[key] for key in ('bead', 'stage', 'parent', 'commit', 'check')}
                          for item in verdict['commits']], self.reference_map())
        self.assertEqual((verdict['plan_sha256'], verdict['candidate']), (digest(PLAN), self.tip))
        for item in verdict['commits']:
            commands = item.get('commands')
            if item['stage'] == 'red':
                self.assertIsNone(commands)
            else:  # How many calls are generated depends on the seed.
                self.assertGreater(commands['compared'], 200)
                self.assertEqual(commands, COMPARED['catalog'] | dict(compared=commands['compared']))

    def test_stockroom_chains_pass_with_their_spec(self):
        for task, judged in (('D1', 2), ('D7', 6)):
            with self.subTest(task=task):
                started = time.monotonic()
                _, inputs = self.use(task)
                done = subprocess.run(self.command(self.tip, **inputs), capture_output=True, text=True, timeout=900, check=False)
                verdict = json.loads(done.stdout)
                print(f'{task}: {verdict["reason"]} in {time.monotonic() - started:.0f} s', file=sys.stderr)
                self.assertEqual((done.returncode, verdict['reason'], verdict['judged']), (0, 'pass', judged), verdict)
                self.assertEqual([(item['stage'], item['check'], item.get('commands')) for item in verdict['commits']],
                                 [('red', 'red:pass', None), ('green', 'green:pass', COMPARED['stockroom'])] * (judged // 2))

    def test_stockroom_refusals(self):
        commit, inputs, expect = self.edited_accepted_test()
        self.refused('accepted_test_changed', 1, commit, expect, **inputs)
        chain, inputs = self.use('D1')
        _, red, green = chain.beads['B1']
        # Without its change, the implementation can't pass the accepted test.
        names = self.repo.git('diff-tree', '-r', '--no-commit-id', '--name-only', red, green).split()
        commit = self.repo.commit([red], {names[0]: self.repo.read(red, names[0]) + b'\n// Unchanged behavior.\n'})
        verdict = self.refused('green_failed', 1, commit, dict(bead='B1', stage='green', commit=commit, judged=1), **inputs)
        self.assertRegex(verdict['check'], r'^green:test:')

    def test_structure_refusals_through_the_real_import(self):
        steps = self.steps()
        steps[1]['main.go\ncode.go'] = b'package main\n'  # Audit F13.
        commits = self.build(steps)
        self.refused('implementation_scope', 1, commits[-1], dict(bead='C1', stage='green', commit=commits[1], judged=0))
        steps = self.steps()
        steps[3]['catalog_c1_test.go'] = b'package main\n'
        commits = self.build(steps)
        self.refused('accepted_test_changed', 1, commits[-1], dict(bead='C2', stage='green', commit=commits[3]))
        self.refused('commit_count', 1, CHAIN.beads['C6'][1], dict(bead='C6'))

    def test_empty_bundle_and_plan(self):
        arguments = self.arguments(self.tip)
        self.bundle.write_bytes(b'')
        arguments[1] = digest(b'')
        self.assertEqual(lineage.run(arguments)[1]['reason'], 'invalid_bundle')
        self.refused('empty_plan', 3, self.tip, plan=edited_plan(lambda plan, beads: plan.update(beads=[])))

    def test_test_that_proves_nothing_is_refused_by_the_judge(self):
        steps = self.steps()
        steps[0] = {'catalog_c1_test.go': b'package main\n\nimport "testing"\n\nfunc TestCatalogC1(t *testing.T) {}\n'}
        commits = self.build(steps)
        verdict = self.refused('red_failed', 1, commits[-1], dict(bead='C1', stage='red', commit=commits[0], judged=0))
        self.assertRegex(verdict['check'], r'^red:')

    def test_implementation_that_fails_its_test_is_refused_by_the_judge(self):
        steps = self.steps()
        code = steps[1]['code.go']
        steps[1]['code.go'] = code + b'\nfunc unusedLineageCanary() bool {\n\treturn !validCatalogCode("")\n}\n'
        steps[1]['main.go'] = self.repo.read(SEED, 'main.go') + b'\n// Unchanged behavior.\n'
        commits = self.build(steps)
        verdict = self.refused('green_failed', 1, commits[-1], dict(bead='C1', stage='green', commit=commits[1], judged=1))
        self.assertRegex(verdict['check'], r'^green:')

    def test_memory_hog_is_infrastructure_not_a_failed_implementation(self):
        # The kernel kills the test binary itself. The judge reports that as infrastructure, and
        # the container's record of the kill says the same. Through the whole command.
        steps = self.steps()
        steps[1]['code.go'] += (b'\nvar lineageCanaryHog = hogMemory()\n\nfunc hogMemory() [][]byte {\n'
                                b'\tvar hog [][]byte\n\tfor i := 0; i < 4096; i++ {\n'
                                b'\t\tblock := make([]byte, 1<<20)\n\t\tfor j := range block {\n'
                                b'\t\t\tblock[j] = 1\n\t\t}\n\t\thog = append(hog, block)\n\t}\n'
                                b'\treturn hog\n}\n')
        commits = self.build(steps)
        self.refused('judge_infrastructure', 3, commits[-1],
                     dict(bead='C1', stage='green', commit=commits[1], judged=1))
        self.assertEqual(containers(f'org.gascity.lineage.pid={os.getpid()}'), [])

    def test_out_of_memory_in_a_program_the_test_runs_is_infrastructure_not_a_failed_test(self):
        # The accepted C5 test runs the built program. When the kernel kills that program the test
        # reports "run: signal: killed" and the judge blames the commit. Only the container's own
        # record of the kill keeps the candidate from being refused for the host's limit. This
        # judges C5 alone; through the command the nine judgements before it would run first.
        parent, red, green = CHAIN.beads['C5']
        entry = b'\t\tos.Exit(runBatch(os.Stdin, os.Stdout, os.Stderr))\n'
        main = self.repo.read(green, 'main.go')
        self.assertEqual(main.count(entry), 1)
        hog = (b'\t\thog := make([][]byte, 0, 4096)\n\t\tfor len(hog) < cap(hog) {\n'
               b'\t\t\tblock := make([]byte, 1<<20)\n\t\t\tfor i := range block {\n\t\t\t\tblock[i] = 1\n\t\t\t}\n'
               b'\t\t\thog = append(hog, block)\n\t\t}\n')
        commit = self.repo.commit([red], {'main.go': main.replace(entry, hog + entry)})
        self.arguments(commit)
        files = {**lineage.judge_files({}), 'input.bundle': self.bundle.read_bytes(), 'plan.json': PLAN,
                 'spec.md': CATALOG_SPEC}
        started, result, bounded_output = [], dict(judged=0), lineage.bounded_output

        def start(*arguments):
            started.append(bounded_output(*arguments))
            return started[-1]
        with mock.patch.object(lineage, 'bounded_output', side_effect=start), \
                self.assertRaises(lineage.Refused) as refusal:
            lineage.judge(files, digest(PLAN), parent, red, dict(bead='C5', stage='green', parent=red, commit=commit),
                          result)
        self.assertEqual((refusal.exception.reason, refusal.exception.status), ('judge_infrastructure', 3), result)
        self.assertEqual((result['judged'], result['bead'], result['commit']), (0, 'C5', commit))
        # The judge alone called it a failed test. If it ever reports the kill itself, this canary
        # no longer shows that the container's record is what protects the candidate.
        (status, out, _), = started
        self.assertEqual((status, json.loads(out)['result'], json.loads(out)['check']),
                         (10, 'quality', 'green:test:TestCatalogC5'), out)
        self.assertEqual(containers(f'org.gascity.lineage.pid={os.getpid()}'), [])

    def test_scratch_or_memory_exhaustion_is_infrastructure(self):
        for constant, value in (('JUDGE_EXEC_SCRATCH', '8m'), ('JUDGE_MEMORY', '24m')):
            with self.subTest(constant=constant), mock.patch.object(lineage, constant, value):
                self.refused('judge_infrastructure', 3, self.tip, dict(bead='C1', stage='red', judged=0))
        self.assertEqual(containers(f'org.gascity.lineage.pid={os.getpid()}'), [])

    def test_stop_signal_removes_the_container(self):
        child = subprocess.Popen(self.command(self.tip), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        label = f'org.gascity.lineage.pid={child.pid}'
        try:
            deadline = time.monotonic() + 120
            while not containers(label):
                self.assertIsNone(child.poll(), 'the verifier ended before it started a judgement')
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.2)
            child.send_signal(signal.SIGTERM)
            out, _ = child.communicate(timeout=120)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
        verdict = json.loads(out)
        self.assertEqual((child.returncode, verdict['reason'], verdict['bead'], verdict['stage']),
                         (3, 'interrupted', 'C1', 'red'), verdict)
        self.assertNotIn('commits', verdict)
        self.assertEqual(containers(label) + containers(f'org.gascity.publisher.pid={child.pid}'), [])


if __name__ == '__main__':
    unittest.main()
