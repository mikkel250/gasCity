"""The §5.5 plan rules, packs rendered from a Git commit (§5.6), and the frozen plans of the dev benchmark."""

import hashlib
import json
import os
from pathlib import Path
import re
import select
import subprocess
import sys
import tempfile
import time
import unittest

from infra.planner import commit_packs, preflight

ROOT = Path(__file__).resolve().parents[2]
PLANNER = ROOT / 'infra' / 'planner'
DEV = ROOT / 'benchmark' / 'dev'
sys.path.insert(0, str(ROOT / 'benchmark'))
import admit  # noqa: E402

LIMIT = 32 * 1024
SPEC = b'# Spec\n\n- **R1.** Count the `events`.\n  Exactly.\n- **R2.** Print the count.\n'
STORE = '''\
// Package store keeps events.
package store

import "example.invalid/m/event"

// Kind is a kind of event.
type Kind int

const (
	In  Kind = iota // stock in
	Out
)

// Store is the state.
type Store struct {
	seen []event.Event
}

// Add records an event.
func (s *Store) Add(ev event.Event) { s.seen = append(s.seen, ev) }
'''
COUNT = '''
// Count says how many events were added — all of them.
func (s *Store) Count(kind Kind, since int) (total int, err error) {
	return len(s.seen), nil
}

// Totals is the result.
type Totals struct {
	Events int // all kinds
	Kinds  int
}
'''
FILES = {
    'go.mod': 'module example.invalid/m\n\ngo 1.27.3\n',
    'main.go': 'package main\n\nfunc main() {}\n',
    'event/event.go': 'package event\n\n// Event is one line.\ntype Event struct{ Line int }\n',
    'store/store.go': STORE,
    'store/store_test.go': 'package store\n\nfunc newStore() *Store { return &Store{} }\n',
}
COUNT_DECLARATION = 'func (s *Store) Count(kind Kind, since int) (total int, err error)'
TOTALS_DECLARATION = 'type Totals struct {\n\tEvents int\n\tKinds  int\n}'
COUNT_TEST = 'package store\n\nimport "testing"\n\nfunc TestCount(t *testing.T) { t.Fatal("not yet") }\n'


def bead(id_, files, test_file, requirement, **fields):
    return {'id': id_, 'title': f'Bead {id_}', 'needs': [], 'files': files, 'test_files': [test_file],
            'criteria': [{'id': f'{id_}.1', 'requirements': [requirement], 'given': 'two events', 'expect': 'the count 2'}],
            'red': {'tests': [f'Test{id_}'], 'missing_symbols': []},
            'consumes': [], 'produces': [], 'reads': [], 'keep': [], 'traps': [], **fields}


def two_beads():
    produced = [{'package': 'store', 'declaration': text} for text in (COUNT_DECLARATION, TOTALS_DECLARATION)]
    return [
        bead('B1', [{'path': 'store/store.go', 'action': 'modify'}, {'path': 'store/count.go', 'action': 'create'}],
             'store/count_test.go', 'R1', red={'tests': ['TestCount'], 'missing_symbols': ['Store.Count', 'Totals']},
             produces=produced, reads=[{'path': 'store/store.go', 'symbols': ['Store', 'In', 'Out', 'Store.Add']}]),
        bead('B2', [{'path': 'main.go', 'action': 'modify'}], 'main_test.go', 'R2', needs=['B1'],
             consumes=[{'from': 'B1', **item} for item in produced],
             reads=[{'path': 'store/store.go', 'symbols': ['Store.Count', 'Store']}, {'path': 'go.mod', 'symbols': []},
                    {'path': 'store/store_test.go', 'symbols': ['newStore']}]),
    ]


def git(repo, *args, stdin=None):
    return subprocess.run(['git', '-C', str(repo), *args], input=stdin, env=admit.COMMIT_ENV, check=True,
                          capture_output=True).stdout


def write(root, files):
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(text.encode('utf-8'))


def commit(repo, files, message='change'):
    """Commit files on top of what the repository holds and return the commit ID."""
    write(repo, files)
    git(repo, 'add', '--all', '--force')
    git(repo, 'commit', '--quiet', '--allow-empty', '-m', message)
    return git(repo, 'rev-parse', 'HEAD').decode().strip()


def new_repository(path):
    git(path.parent, 'init', '--quiet', '--object-format=sha1', str(path))
    return path


class Case(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def draft(self, base, spec, beads):
        return {'schema': 2, 'status': 'ready', 'spec_sha256': hashlib.sha256(spec).hexdigest(), 'base_commit': base,
                'questions': [], 'decisions': [], 'beads': beads}


class PlanRules(Case):
    """Each rule of §5.5: a plan at the edge of the rule passes, and one step past it fails for that reason."""

    def setUp(self):
        super().setUp()
        self.checkout = self.work / 'checkout'
        write(self.checkout, FILES)

    def check(self, beads):
        return preflight.preflight_schema2(self.draft('a' * 40, SPEC, beads), self.checkout, SPEC, plan_sha256='0' * 64)

    def refused(self, beads, reason):
        with self.assertRaises(ValueError) as caught:
            self.check(beads)
        self.assertIn(reason, str(caught.exception))

    def test_each_rule_has_a_passing_control_and_a_refusal(self):
        def first(**fields):
            return lambda beads: beads[0].update(fields)

        def second(**fields):
            return lambda beads: beads[1].update(fields)

        def extra(count, paths=1):
            return lambda beads: beads.extend(
                bead(f'X{number}', [{'path': f'x{number}/f{file}.go', 'action': 'create'} for file in range(paths)],
                     f'x{number}/f_test.go', 'R1') for number in range(count))

        def criteria(count, requirement='R1', **fields):
            return first(criteria=[{'id': f'B1.{number}', 'requirements': [requirement], 'given': 'g', 'expect': 'e', **fields}
                                   for number in range(count)])

        def produced_and_consumed(declaration):
            item = {'package': 'store', 'declaration': declaration}
            return lambda beads: (beads[0]['produces'].append(item), beads[1]['consumes'].append({'from': 'B1', **item}))
        consumed = two_beads()[1]['consumes']
        create, modify = ([{'path': 'store/store.go', 'action': action}] for action in ('create', 'modify'))
        for rule, control, broken, reason in (
            ('every requirement is covered', first(), lambda beads: beads[1]['criteria'][0].update(requirements=['R1']),
             'uncovered requirements: R2'),
            ('no unknown requirement', first(), criteria(1, 'R3'), 'unknown requirement R3'),
            ('modify names a base file', first(files=modify + [{'path': 'store/count.go', 'action': 'create'}]),
             first(files=modify + [{'path': 'store/count.go', 'action': 'modify'}]), 'modify path does not exist in base or an ancestor'),
            ('modify may name an ancestor\'s file', second(files=[{'path': 'store/count.go', 'action': 'modify'}]),
             lambda beads: (beads[1].update(files=[{'path': 'store/late.go', 'action': 'modify'}]),
                            beads.append(bead('B3', [{'path': 'store/late.go', 'action': 'create'}], 'store/late_test.go', 'R2',
                                              needs=['B2']))), 'B2: modify path does not exist in base or an ancestor'),
            ('create names no base file', first(), first(files=create), 'create path exists in base'),
            ('create names no ancestor\'s file', second(files=[{'path': 'store/other.go', 'action': 'create'}]),
             second(files=[{'path': 'store/count.go', 'action': 'create'}]), 'create path already created by B1'),
            ('files are not tests', first(), first(files=[{'path': 'store/count_test.go', 'action': 'create'}]), 'protected path'),
            ('test_files are tests', first(), first(test_files=['store/check.go']), 'test_files must end in _test.go'),
            ('files and test_files do not overlap', first(), first(test_files=['store/count_test.go', 'store/COUNT_test.go']),
             'duplicate file path'),
            ('reads a base symbol', second(reads=[{'path': 'store/store.go', 'symbols': ['Out', 'Store.Add']}]),
             second(reads=[{'path': 'store/store.go', 'symbols': ['Store.Drop']}]), "unknown reads symbol 'Store.Drop'"),
            ('reads an ancestor\'s symbol', second(reads=[{'path': 'store/count.go', 'symbols': ['Totals']}]),
             first(reads=[{'path': 'store/store.go', 'symbols': ['Totals']}]), "B1: unknown reads symbol 'Totals'"),
            ('consumes comes from an ancestor', first(), second(needs=[], reads=[]), 'B1 is not an ancestor'),
            ('consumes is identical', first(), second(consumes=[{**consumed[0], 'declaration':
                                                                COUNT_DECLARATION.replace('since int', 'since int64')}]),
             'consumes from B1 does not match produces'),
            ('declarations parse as Go', first(), second(consumes=[{**consumed[0], 'declaration': 'func (s *Store Count()'}]),
             'invalid Go declaration'),
            ('consumes can be named', produced_and_consumed('func Reset()'), produced_and_consumed('func init()'),
             "B2: consumes a declaration that no other code can name: 'func init()'"),
            ('6 beads', extra(4), extra(5), 'ready plan requires 1 to 6 beads'),
            ('3 files', extra(1, 3), extra(1, 4), 'files: at most 3 files'),
            ('8 criteria', criteria(8), criteria(9), 'criteria: at most 8 criteria'),
            ('3 traps', first(traps=['a', 'b', 'c']), first(traps=['a', 'b', 'c', 'd']), 'traps: at most 3 traps'),
            ('600 characters', first(keep=['é' * 600]), first(keep=['é' * 601]), 'keep must be at most 600 characters'),
        ):
            with self.subTest(rule=rule):
                passing, failing = two_beads(), two_beads()
                control(passing)
                self.check(passing)
                broken(failing)
                self.refused(failing, reason)

    def test_vague_words_warn_and_shared_declarations_are_a_risk_flag(self):
        plan, packs, warnings = self.check(two_beads())
        self.assertEqual(warnings, [])
        flags = {name: json.loads(data)['risk']['flags'] for name, data in packs.items()}
        self.assertIn('public-interface', flags['B1.implementer.json'])
        self.assertNotIn('public-interface', flags['B2.implementer.json'])
        vague = two_beads()
        vague[0]['criteria'][0]['expect'] = 'It handles both properly'
        self.assertEqual(self.check(vague)[2], ['B1.1: vague criterion (handles, properly)'])


class CatalogOutput(Case):
    # SHA-256 of the plan, of what preflight printed for it and of its packs, at a80722c, before packs could be
    # rendered from a commit. If a plan file changes on purpose, record its new values from a run of that commit's code.
    RECORDED = {
        'catalog-batch-v2.json': ('698bcd04d511e13b56b97197ea692c5b19f7b783bedde8d1eda46eaa8edd12f4', 'c03a82c343a8d147cf11d286827c90799e34892b3d6d6baf588b7b034e8068bd', 'd52658da9c721c140ecf68c4e8d93861e3247c99eb76c5d18ea769d7f9827c42'),
        'catalog-batch-v3.json': ('d6f671c1b8d0a00f82bcf4615c23e11cabc28223a054915be8fef2044c186867', 'c095504ce42f61bad7108e5242703b451ea23fd877239c9eed96c57c923d5ea5', 'da5b6f794f62f0ccf970209b2ac1ec599b098fd6bc67e6ed6d426e88b18f52b5'),
    }

    def test_catalog_plans_and_packs_are_byte_identical(self):
        for name, recorded in self.RECORDED.items():
            with self.subTest(plan=name):
                plan, output = PLANNER / name, self.work / name
                arguments = ['--checkout', str(ROOT / 'pilot'), '--spec', str(PLANNER / 'specs/catalog-batch-v1.md'), str(plan)]
                printed = subprocess.run([sys.executable, '-B', str(PLANNER / 'preflight.py'), *arguments],
                                         capture_output=True, check=True).stdout
                subprocess.run([sys.executable, '-B', str(PLANNER / 'render_packs.py'), '--output', str(output), *arguments],
                               capture_output=True, check=True)
                packs = b''.join(path.name.encode() + b'\0' + path.read_bytes() for path in sorted(output.iterdir()))
                self.assertEqual(tuple(hashlib.sha256(data).hexdigest() for data in (plan.read_bytes(), printed, packs)), recorded)


class CommitPacks(Case):
    def setUp(self):
        super().setUp()
        self.repo = new_repository(self.work / 'repo')
        self.base = commit(self.repo, FILES)
        self.spec = self.work / 'spec.md'
        self.spec.write_bytes(SPEC)
        self.plan = self.work / 'plan.json'
        self.save(two_beads())
        self.renders = 0

    def save(self, beads):
        self.plan.write_text(json.dumps(self.draft(self.base, SPEC, beads)), encoding='utf-8')

    def finish_first_bead(self):
        """Commit B1's tests and then its code, and return both commits."""
        return (commit(self.repo, {'store/count_test.go': COUNT_TEST}),
                commit(self.repo, {'store/count.go': 'package store\n' + COUNT}))

    def run_render(self, bead_id, role, at, *more, repo=None):
        self.renders += 1
        output = self.work / f'pack-{self.renders}.json'
        done = subprocess.run(
            [sys.executable, '-B', str(PLANNER / 'commit_packs.py'), '--repo', str(repo or self.repo), '--commit', at, '--bead',
             bead_id, '--role', role, '--run-id', 'run-Ab12Cd34', '--spec', str(self.spec), '--output', str(output), *more,
             str(self.plan)], capture_output=True, text=True, check=False)
        return done, output

    def render(self, bead_id, role, at, **options):
        done, output = self.run_render(bead_id, role, at, **options)
        self.assertEqual((done.returncode, done.stderr), (0, ''))
        data = output.read_bytes()
        self.assertLessEqual(len(data), LIMIT)
        pack, record = json.loads(data), json.loads(done.stdout)
        self.assertEqual(record, {'bead_id': bead_id, 'role': role, 'parent_commit': at, 'omitted': pack['omitted'],
                                  'pack_sha256': hashlib.sha256(data).hexdigest()})
        self.copied(pack, at)
        return data, pack

    def copied(self, pack, at):
        """Everything shown as code must stand in the commit's own blob, on the lines the pack gives."""
        for item in pack['excerpts'] + pack['interfaces']['available']:
            blob = git(self.repo, 'rev-parse', f'{at}:{item["path"]}').decode().strip()
            self.assertEqual(item['blob'], blob)
            lines = git(self.repo, 'cat-file', 'blob', blob).decode('utf-8').split('\n')
            first, last = map(int, item['lines'].split('-'))
            text = '\n'.join(lines[first - 1:last]) + '\n'
            if 'text' in item:
                self.assertEqual(item['text'], text)
            else:
                self.assertIn(item['declaration'], text)

    def refused(self, status, reason, *arguments, **options):
        done, output = self.run_render(*arguments, **options)
        self.assertEqual((done.returncode, done.stdout, output.exists()), (status, '', False), done.stderr)
        self.assertIn(reason, done.stderr)

    def test_roles_see_the_same_task_and_their_own_files(self):
        _, author = self.render('B1', 'test-author', self.base)
        red, green = self.finish_first_bead()
        _, implementer = self.render('B1', 'implementer', red)
        self.assertEqual(author['may_edit'], ['store/count_test.go'])
        self.assertEqual(implementer['may_edit'], ['store/store.go', 'store/count.go'])
        for key in ('requirements', 'criteria', 'keep', 'traps', 'red', 'interfaces', 'title', 'run_id'):
            self.assertEqual(author[key], implementer[key], key)
        self.assertEqual(author['requirements'], [{'id': 'R1', 'text': 'Count the `events`.\n  Exactly.'}])
        self.assertEqual((author['run_id'], author['parent_commit'], author['commands'], author['omitted']),
                         ('run-Ab12Cd34', self.base, ['go test ./...'], []))
        self.assertEqual([item['declaration'] for item in author['interfaces']['must_provide']],
                         [COUNT_DECLARATION, TOTALS_DECLARATION])
        # The group of constants is one excerpt, and only the implementer gets the accepted tests.
        self.assertEqual([(item['path'], item['symbol'], item['lines']) for item in author['excerpts']],
                         [('store/store.go', 'Store', '14-17'), ('store/store.go', 'In, Out', '9-12'),
                          ('store/store.go', 'Store.Add', '19-20')])
        self.assertEqual(implementer['excerpts'], [
            {'path': 'store/count_test.go', 'symbol': '', 'lines': '1-5', 'text': COUNT_TEST,
             'blob': git(self.repo, 'rev-parse', f'{red}:store/count_test.go').decode().strip()}, *author['excerpts']])
        self.refused(2, "B1: the commit has no 'store/count_test.go'", 'B1', 'implementer', self.base)
        # The pack B2 gets shows what B1 wrote, with its own comments and parameter names.
        _, later = self.render('B2', 'test-author', green)
        self.assertEqual([(item['from'], item['path'], item['lines'], item['declaration'])
                          for item in later['interfaces']['available']],
                         [('B1', 'store/count.go', '4-4', COUNT_DECLARATION),
                          ('B1', 'store/count.go', '9-12', 'type Totals struct {\n\tEvents int // all kinds\n\tKinds  int\n}')])
        # The plan put Count in store.go, but B1 wrote it in its other file of the package.
        self.assertEqual([(item['path'], item['symbol']) for item in later['excerpts']],
                         [('store/count.go', 'Store.Count'), ('store/store.go', 'Store'), ('go.mod', ''),
                          ('store/store_test.go', 'newStore')])

    def test_identical_inputs_give_identical_bytes(self):
        _, green = self.finish_first_bead()
        data, _ = self.render('B2', 'test-author', green)
        self.assertEqual(self.render('B2', 'test-author', green)[0], data)
        # Neither the clone, its working tree nor the environment is an input.
        clone = self.work / 'clone.git'
        git(self.work, 'clone', '--quiet', '--bare', str(self.repo), str(clone))
        write(self.repo, {'store/count.go': 'not Go\n', 'store/store.go': 'package other\n'})
        self.assertEqual(self.render('B2', 'test-author', green)[0], data)
        self.assertEqual(self.render('B2', 'test-author', green, repo=clone)[0], data)

    def test_the_plain_pack_is_unchanged_inside_the_commit_pack(self):
        checkout = self.work / 'checkout'
        write(checkout, FILES)
        output = self.work / 'plain'
        subprocess.run([sys.executable, '-B', str(PLANNER / 'render_packs.py'), '--checkout', str(checkout), '--spec',
                        str(self.spec), '--output', str(output), str(self.plan)], check=True, capture_output=True)
        plain = json.loads((output / 'B1.test-author.json').read_bytes())
        _, pack = self.render('B1', 'test-author', self.base)
        self.assertEqual({key: pack[key] for key in plain}, plain)
        self.assertEqual(pack.keys() - plain.keys(), {'run_id', 'parent_commit', 'commands', 'excerpts', 'omitted'})

    def test_interface_drift(self):
        """Code that callers can use as planned is not drift. Declarations.CASES has the rule for each form."""
        accepted = {
            'other parameter names': COUNT.replace('(kind Kind, since int) (total int, err error)', '(k Kind, _ int) (int, error)'),
            'another receiver name': COUNT.replace('(s *Store)', '(st *Store)').replace('s.seen', 'st.seen'),
            'a value receiver': COUNT.replace('(s *Store)', '(s Store)'),
            'more struct fields': COUNT.replace('\tKinds  int\n', '\tExtra  bool\n\tKinds  int\n'),
            'fields that share a type': COUNT.replace('\tEvents int // all kinds\n\tKinds  int\n', '\tEvents, Kinds int\n'),
        }
        drifted = {
            'a parameter type': (COUNT.replace('since int)', 'since int64)'), 'Count'),
            'a result': (COUNT.replace('(total int, err error)', 'int').replace(', nil', ''), 'Count'),
            'one more parameter': (COUNT.replace('since int)', 'since int, more ...int)'), 'Count'),
            'a function, not a method': (COUNT.replace('(s *Store) Count', 'Count').replace('len(s.seen)', '0'),
                                         "does not declare 'Store.Count'"),
            'a missing field': (COUNT.replace('\tKinds  int\n', ''), 'Totals'),
            'another field type': (COUNT.replace('\tKinds  int\n', '\tKinds  int64\n'), 'Totals'),
            'another kind of type': (COUNT[:COUNT.index('type Totals')] + 'type Totals map[string]int\n', 'Totals'),
            'a missing type': (COUNT[:COUNT.index('// Totals')], "does not declare 'Totals'"),
        }
        red, green = self.finish_first_bead()
        for name, code in accepted.items():
            with self.subTest(accepted=name):
                self.assertNotEqual(code, COUNT)
                self.render('B2', 'test-author', commit(self.repo, {'store/count.go': 'package store\n' + code}))
        for name, (code, reason) in drifted.items():
            with self.subTest(drifted=name):
                self.assertNotEqual(code, COUNT)
                at = commit(self.repo, {'store/count.go': 'package store\n' + code})
                self.refused(3, 'commit packs: interface_drift: B2: ', 'B2', 'test-author', at)
                self.refused(3, reason, 'B2', 'test-author', at)
        self.refused(3, "does not declare 'Store.Count' in a file that workers build, but B1 was to produce", 'B2',
                     'test-author', red)

    def test_only_files_that_workers_build_provide_a_declaration(self):
        for path, header in (
            ('store/fake_test.go', 'package store\n'),
            ('store/_count.go', 'package store\n'),
            ('store/count_windows.go', 'package store\n'),
            ('store/count_arm64.go', 'package store\n'),
            ('store/count.go', '//go:build ignore\n\npackage store\n'),
            ('store/count.go', '//go:build cgo\n\npackage store\n'),
            ('other/count.go', 'package store\n'),
        ):
            with self.subTest(path=path, header=header):
                git(self.repo, 'checkout', '--quiet', self.base)
                self.refused(3, "does not declare 'Store.Count' in a file that workers build", 'B2', 'test-author',
                             commit(self.repo, {path: header + COUNT}))
        _, green = self.finish_first_bead()
        # Go never compiles the first file, and the second, a generator, belongs to another package.
        _, pack = self.render('B2', 'test-author', commit(self.repo, {
            'store/_old.go': 'package store\n\ntype Totals int\n',
            'store/gen.go': '//go:build ignore\n\npackage main\n\ntype Totals int\n\nfunc main() {}\n'}))
        self.assertEqual([item['path'] for item in pack['interfaces']['available']], ['store/count.go'] * 2)
        git(self.repo, 'checkout', '--quiet', green)
        self.refused(2, "directory 'store' has files of several packages: other, store", 'B2', 'test-author',
                     commit(self.repo, {'store/other.go': 'package other\n'}))
        git(self.repo, 'checkout', '--quiet', green)
        self.refused(2, "cannot parse 'store/broken.go'", 'B2', 'test-author',
                     commit(self.repo, {'store/broken.go': 'package store\n\nfunc (\n'}))

    def test_a_declaration_that_depends_on_the_platform_is_drift(self):
        def on(platform, code):
            return f'//go:build {platform}\n\npackage store\n{code}'
        same = commit(self.repo, {'store/count.go': on('linux', COUNT), 'store/count_other.go': on('!linux', COUNT)})
        _, pack = self.render('B2', 'test-author', same)
        self.assertEqual([item['path'] for item in pack['interfaces']['available']], ['store/count.go'] * 2)
        self.refused(3, 'Workers do not build that file, so the answer depends on the platform', 'B2', 'test-author',
                     commit(self.repo, {'store/count_other.go': on('!linux', COUNT.replace('since int', 'since int8'))}))
        # Each declaration counts, however the files group the names.
        git(self.repo, 'checkout', '--quiet', self.base)
        beads = two_beads()
        item = {'package': 'store', 'declaration': 'const (\n\tOne = 1\n\tTwo = 2\n)'}
        beads[0].update(produces=[item], red={'tests': ['TestCount'], 'missing_symbols': ['One']})
        beads[1].update(consumes=[{'from': 'B1', **item}], reads=[])
        self.save(beads)
        for one, status in (('1', 0), ('0', 3)):
            for split, grouped in (('linux', 'windows'), ('windows', 'linux')):
                with self.subTest(one=one, split=split):
                    at = commit(self.repo, {
                        'store/a.go': on(split, f'const One = {one}\n'), 'store/c.go': on(split, 'const Two = 2\n'),
                        'store/b.go': on(grouped, 'const (\n\tOne = 1\n\tTwo = 2\n)\n')})
                    done, _ = self.run_render('B2', 'test-author', at)
                    self.assertEqual(done.returncode, status, done.stderr)

    def test_a_read_that_left_the_commit_is_drift(self):
        _, green = self.finish_first_bead()
        # Neither test package may stand in for the other, and tests don't move between files.
        for helper in ('package store_test\n\nfunc newStore() int { return 0 }\n',
                       'package store\n\nfunc newStore() *Store { return nil }\n'):
            with self.subTest(helper=helper):
                gone = commit(self.repo, {'store/store_test.go': 'package store\n', 'store/other_test.go': helper})
                self.refused(3, "reads symbol 'newStore' of 'store/store_test.go' is not declared", 'B2', 'test-author', gone)
        git(self.repo, 'rm', '--quiet', 'store/store_test.go')
        self.refused(3, "reads symbol 'newStore' of 'store/store_test.go' is not declared", 'B2', 'test-author',
                     commit(self.repo, {'store/new.go': 'package store\n\nfunc newStore() *Store { return nil }\n'}))
        git(self.repo, 'checkout', '--quiet', green)
        git(self.repo, 'rm', '--quiet', 'go.mod')
        self.refused(3, "reads path 'go.mod' is not in the commit", 'B2', 'test-author', commit(self.repo, {}))
        # Code that workers don't build can't stand in for a symbol either.
        git(self.repo, 'checkout', '--quiet', green)
        store = STORE.replace('type Store struct', 'type Shop struct').replace('*Store', '*Shop')
        self.refused(3, "reads symbol 'Store' of 'store/store.go' is not declared", 'B2', 'test-author', commit(self.repo, {
            'store/store.go': store, 'store/store_windows.go': 'package store\n\ntype Store struct{}\n'}))

    def test_code_of_the_package_does_not_replace_a_generator_beside_it(self):
        generator = '//go:build ignore\n\npackage main\n\nfunc main() {}\n'
        self.base = commit(self.repo, {'store/gen.go': generator + '\nfunc render() {}\n'})
        beads = two_beads()[:1]
        beads[0]['criteria'][0]['requirements'] = ['R1', 'R2']
        beads[0]['reads'] = [{'path': 'store/gen.go', 'symbols': ['render']}]
        self.save(beads)
        self.render('B1', 'test-author', self.base)
        self.refused(3, "reads symbol 'render' of 'store/gen.go' is not declared", 'B1', 'test-author', commit(self.repo, {
            'store/gen.go': generator, 'store/render.go': 'package store\n\nfunc render() {}\n'}))

    def test_a_rename_that_changes_only_case(self):
        """The host may find a file by its old name, but the commit has no such path."""
        _, green = self.finish_first_bead()
        git(self.repo, 'mv', 'store/store.go', 'store/Store.go')
        _, pack = self.render('B2', 'test-author', commit(self.repo, {}))
        self.assertIn(('store/Store.go', 'Store'), [(item['path'], item['symbol']) for item in pack['excerpts']])
        git(self.repo, 'checkout', '--quiet', green)
        git(self.repo, 'mv', 'go.mod', 'Go.mod')
        self.refused(3, "reads path 'go.mod' is not in the commit", 'B2', 'test-author', commit(self.repo, {}))
        git(self.repo, 'checkout', '--quiet', green)
        git(self.repo, 'mv', 'store', 'moved')
        git(self.repo, 'mv', 'moved', 'Store')
        self.refused(3, "package 'store' does not declare 'Store.Count'", 'B2', 'test-author', commit(self.repo, {}))

    def test_go_syntax_that_a_text_search_would_misread(self):
        tricky = STORE.replace('// Store is the state.\n', '''\
/* type Store struct{ comment bool } */
var text = `
type Store struct{ raw string }
func (s *Store) Add() {}
`

//line other.go:900
// Store is the state.
''')
        self.assertNotEqual(tricky, STORE)
        at = commit(self.repo, {'store/store.go': tricky})
        _, pack = self.render('B1', 'test-author', at)
        self.assertEqual([item['text'] for item in pack['excerpts'] if item['symbol'] in ('Store', 'Store.Add')], [
            '//line other.go:900\n// Store is the state.\ntype Store struct {\n\tseen []event.Event\n}\n',
            '// Add records an event.\nfunc (s *Store) Add(ev event.Event) { s.seen = append(s.seen, ev) }\n'])

    def test_text_that_is_not_plain_lf_utf8(self):
        at = commit(self.repo, {'notes.txt': 'one\r\ntwo\u2028three\rfour — no newline at the end', 'empty.txt': ''})
        # The reads below are of base files, so the base must have them too.
        self.base = at
        beads = two_beads()[:1]
        beads[0]['criteria'][0]['requirements'] = ['R1', 'R2']
        beads[0]['reads'] = [{'path': 'notes.txt', 'symbols': []}, {'path': 'empty.txt', 'symbols': []}]
        self.save(beads)
        done, output = self.run_render('B1', 'test-author', at)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([(item['lines'], item['text']) for item in json.loads(output.read_bytes())['excerpts']],
                         [('1-2', 'one\r\ntwo\u2028three\rfour — no newline at the end'), ('0-0', '')])
        (self.repo / 'notes.txt').write_bytes(b'\xff\xfe')
        self.refused(2, "cannot copy 'notes.txt' into a pack: it is not UTF-8 text", 'B1', 'test-author', commit(self.repo, {}))

    def test_size_limit_drops_only_excerpts_last_listed_first(self):
        def padded(name, size):
            return f'package store\n\n// {name} is long.\nvar {name} = `{"x" * size}`\n'
        self.base = commit(self.repo, {f'store/{name.lower()}.go': padded(name, 9000) for name in ('Aa', 'Bb', 'Cc', 'Dd')})
        beads = two_beads()
        names = ['Aa', 'Bb', 'Cc', 'Dd']
        beads[0]['reads'] = [{'path': f'store/{name.lower()}.go', 'symbols': [name]} for name in names]
        self.save(beads)
        plain = self.render('B1', 'test-author', self.base)[1]
        self.assertEqual([item['symbol'] for item in plain['excerpts']], names[:3])
        self.assertEqual(plain['omitted'], ['store/dd.go: Dd'])
        # The accepted tests are listed first, so they push out reads and are dropped only after all of them.
        red = commit(self.repo, {'store/count_test.go': COUNT_TEST + f'// {"y" * 12000}\n'})
        _, pack = self.render('B1', 'implementer', red)
        self.assertEqual([item['path'] for item in pack['excerpts']], ['store/count_test.go', 'store/aa.go', 'store/bb.go'][:len(pack['excerpts'])])
        self.assertEqual(pack['omitted'], [f'store/{name.lower()}.go: {name}' for name in names[len(pack['excerpts']) - 1:]])
        huge = commit(self.repo, {'store/count_test.go': COUNT_TEST + f'// {"y" * LIMIT}\n'})
        _, pack = self.render('B1', 'implementer', huge)
        self.assertEqual((pack['excerpts'], pack['omitted']), (
            [], ['store/count_test.go: whole file', *(f'store/{name.lower()}.go: {name}' for name in names)]))
        for key in ('requirements', 'criteria', 'keep', 'interfaces'):
            self.assertEqual(pack[key], plain[key])

    def fill(self, beads, size):
        """Save beads with enough `keep` text that B1's first pack takes exactly size bytes."""
        beads[0]['keep'] = ['pad']
        self.save(beads)
        entries, rest = divmod(size - len(self.render('B1', 'test-author', self.base)[0]), 508)
        # An entry of 500 characters takes 508 bytes in the pack.
        beads[0]['keep'] = ['pad' + 'z' * rest] + [f'{number:03}' + 'x' * 497 for number in range(entries)]
        self.save(beads)

    def test_size_boundary_and_a_bead_that_is_too_big(self):
        beads = two_beads()
        self.fill(beads, LIMIT)
        data, pack = self.render('B1', 'test-author', self.base)
        self.assertEqual((len(data), pack['omitted']), (LIMIT, []))
        beads[0]['keep'][-1] += 'x'
        self.save(beads)
        data, pack = self.render('B1', 'test-author', self.base)
        self.assertEqual((pack['omitted'], pack['keep']), (['store/store.go: Store.Add'], beads[0]['keep']))
        beads[0]['reads'] = []
        self.fill(beads, LIMIT)
        self.render('B1', 'test-author', self.base)
        beads[0]['keep'][-1] += 'x'
        self.save(beads)
        self.refused(2, 'B1: test-author context pack exceeds 32 KiB without excerpts', 'B1', 'test-author', self.base)

    def test_refused_inputs(self):
        outside = subprocess.run(['git', '-C', str(self.repo), 'commit-tree', '-m', 'other', f'{self.base}^{{tree}}'],
                                 env=admit.COMMIT_ENV, check=True, capture_output=True, text=True).stdout.strip()
        for reason, arguments in (
            ('--commit must be a full Git commit ID', ('B1', 'test-author', 'HEAD')),
            ("the plan has no bead 'B9'", ('B9', 'test-author', self.base)),
            ('git merge-base failed', ('B1', 'test-author', outside)),
            ('git rev-parse failed', ('B1', 'test-author', 'f' * 40)),
            ('invalid run ID', ('B1', 'test-author', self.base, '--run-id', '../x')),
        ):
            with self.subTest(reason=reason):
                self.refused(2, reason, *arguments)
        later = commit(self.repo, {'main.go': 'package main\n\nfunc main() { println() }\n'})
        self.base, base = later, self.base
        self.save(two_beads())
        self.refused(2, f'commit {base} does not descend from the plan base {later}', 'B1', 'test-author', base)
        self.save([{**two_beads()[0], 'criteria': []}])
        self.refused(2, 'criteria must not be empty', 'B1', 'test-author', later)
        self.save(two_beads())
        (self.work / f'pack-{self.renders + 1}.json').write_text('mine')
        done, output = self.run_render('B1', 'test-author', later)
        self.assertEqual((done.returncode, output.read_text()), (2, 'mine'))


class Declarations(Case):
    # The planned declaration, what the commit declares, whether that matches, and whether it passes the check of
    # produced declarations in the bead judge.
    CASES = (
        ('func A(f func(a, b int) error)', 'func A(g func(int, int) error)', True, True),
        ('func A(f func(a, b int) error)', 'func A(g func(int) error)', False, False),
        ('func A(x any, b []byte)', 'func A(x interface{}, b []uint8)', True, True),
        ('func A(xs ...int)', 'func A(xs []int)', False, False),
        ('func A(c chan<- int)', 'func A(c chan int)', False, False),
        ('func A() int', 'func A() (n int)', True, True),
        ('func (e *E) Get() int', 'func (x E) Get() int', True, True),
        ('func (e E) Get() int', 'func (e *E) Get() int', False, False),
        ('type T interface { M(a int); N() }', 'type T interface {\n\tN()\n\tM(int) // m\n}', True, True),
        ('type T interface { M(a int) }', 'type T interface { M(int); N() }', False, False),
        ('type T struct { A, B int }', 'type T struct { B int; c bool; A int }', True, True),
        ('type T struct { A int }', 'type T struct { A int64 }', False, False),
        ('type T struct { A int }', 'type T struct { A int `json:"a"` }', True, True),
        ('type T struct { E E }', 'type T struct { E }', True, True),
        ('type T struct { *E }', 'type T struct { E }', False, False),
        ('type T struct { _ int; A int }', 'type T struct { A int }', True, True),
        ('const (A K = iota; B; C)', 'const (\n\tA K = iota\n\tB\n\tC\n)', True, True),
        ('const W = 4', 'const (\n\tZ = iota\n\tW = 4\n)', True, True),
        ('const W = 4', 'var W = 4', False, False),
        ('var W int', 'var W int = 3', True, True),
        ('var W int', 'var W = -3', True, True),
        ('var W int', 'var W int64', False, False),
        ('var W rune', "var W = 'x'", True, True),
        ('var W = 4', 'var W = 5', True, True),
        ('var W error', 'var W = errors.New("w")', True, True),
        ('var W = first(xs...)', 'var W = first(xs...)', True, True),
        ('func F[T any](x T) T', 'func F[T any](y T) T', True, True),
        # The judge doesn't compare these, but a caller can see the difference.
        ('func F[T any](x T) T', 'func F[T comparable](y T) T', False, True),
        ('const (A K = iota; B; C)', 'const (\n\tA K = iota\n\tC\n\tB\n)', False, True),
        ('const W = 4', 'const W = 5', False, True),
        ('type T = int', 'type T int', False, True),
        ('type T struct { A int `json:"a"` }', 'type T struct { A int }', False, True),
        ('type T struct { E }', 'type T struct { E E }', False, True),
        ('var W = 4', 'var W = "x"', False, True),
        ('var W = first(xs...)', 'var W = first(xs)', False, True),
        # Only a type checker could show that these are as planned.
        ('var W int', 'var W = first(xs...)', False, True),
        ('type T [4]int', 'type T [1 + 3]int', False, True),
        ('type T struct { A int }', 'type T S', False, True),
    )
    SUPPORT = '''package p

type (
	E struct{ V int }
	K int
	S struct{ A int }
)

var xs []int

func first[T any](xs ...T) T { return xs[0] }
'''

    def test_matches(self):
        results = preflight.parse_go({number: {'Declaration': plan, 'Found': found}
                                      for number, (plan, found, *_) in enumerate(self.CASES)})
        for number, (plan, found, expected, _) in enumerate(self.CASES):
            with self.subTest(plan=plan, found=found):
                self.assertNotIn('error', results[number])
                self.assertEqual(set(results[number]['symbols']) - {'_'} <= set(results[number].get('matches', ())), expected)

    def test_nothing_matches_that_the_bead_judge_refuses(self):
        """Compile the judge's own check of each planned declaration beside what the commit declares."""
        write(self.work, {'go.mod': 'module example.invalid/m\n\ngo 1.27\n'})
        environment = {**os.environ, 'GOENV': 'off', 'GOWORK': 'off', 'GOFLAGS': '', 'GOPROXY': 'off', 'GOTOOLCHAIN': 'local'}
        for number, (plan, found, *_) in enumerate(self.CASES):
            code = 'package p\n' + 'import "errors"\n' * ('errors.' in found) + found + ' { panic(0) }' * found.startswith('func')
            check = subprocess.run(['go', 'run', str(ROOT / 'infra/bead_judge/gosource.go'), 'contract'], check=True, text=True,
                                   capture_output=True, input=json.dumps({'package': 'p', 'declarations': [plan], 'sources': [code]}))
            write(self.work, {f'c{number}/support.go': self.SUPPORT, f'c{number}/code.go': code + '\n',
                              f'c{number}/contract.go': json.loads(check.stdout)})
        built = subprocess.run(['go', 'build', './...'], cwd=self.work, env=environment, capture_output=True, text=True)
        refused = {line.rpartition('/')[2] for line in built.stderr.splitlines() if line.startswith('# ')}
        for number, (plan, found, matches, accepted) in enumerate(self.CASES):
            with self.subTest(plan=plan, found=found):
                self.assertEqual(f'c{number}' not in refused, accepted, built.stderr)
                self.assertTrue(accepted or not matches)

    def test_nested_types_take_little_work(self):
        nested = 'int'
        for _ in range(60):
            nested = f'func(a, b {nested})'
        started = time.monotonic()
        result = preflight.parse_go({0: {'Declaration': 'type T struct { A int }',
                                         'Found': f'type T struct {{ A int; f {nested} }}'}})[0]
        self.assertEqual(result['matches'], ['T'])
        self.assertLess(time.monotonic() - started, 30)

    def test_the_parser_stops_with_the_process_that_started_it(self):
        binary = self.work / 'go_symbols'
        subprocess.run(['go', 'build', '-o', str(binary), 'go_symbols.go'], cwd=PLANNER, check=True,
                       env={**os.environ, 'GO111MODULE': 'off', 'GOFLAGS': ''})
        # A shell stands in for `go run`. The parser waits for input that never ends and holds the output open.
        with subprocess.Popen(['sh', '-c', 'echo started; "$0"; true', str(binary)], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE) as parent:
            self.assertEqual(parent.stdout.readline(), b'started\n')
            time.sleep(2)
            parent.kill()
            ended, _, _ = select.select([parent.stdout], [], [], 10)
            self.assertTrue(ended, 'the parser still runs')
            self.assertEqual(parent.stdout.read(), b'')


class DevPlans(Case):
    TASKS = [f'D{number}' for number in range(1, 10)]

    def seed_repository(self, task):
        """Return a repository whose only commit is the task's seed, made as benchmark/README.md says."""
        repo = self.work / task
        admit.make_tree(repo, [path for path in [DEV / task / 'seed.patch'] if path.exists()])
        new_repository(repo)
        git(repo, 'config', 'core.autocrlf', 'false')
        git(repo, 'config', 'core.filemode', 'false')
        return repo, commit(repo, {}, 'seed')

    def test_only_the_conflict_task_has_no_plan(self):
        self.assertEqual(sorted(path.parent.name for path in DEV.glob('*/plan.json')), self.TASKS)

    def test_plans_pass_preflight_and_render_for_every_bead(self):
        for task in self.TASKS:
            with self.subTest(task=task):
                repo, base = self.seed_repository(task)
                draft, digest = preflight.read_plan(DEV / task / 'plan.json')
                tree = git(repo, 'rev-parse', f'{base}^{{tree}}').decode().strip()
                self.assertEqual(tree, json.loads((DEV / task / 'task.json').read_text())['base_tree'])
                self.assertEqual(draft['base_commit'], base)
                spec = (DEV / task / 'spec.md').read_bytes()
                plan, packs, warnings = preflight.preflight_schema2(draft, repo, spec, plan_sha256=digest)
                self.assertEqual((plan['status'], warnings), ('ready', []))
                self.assertEqual([item['id'] for item in plan['beads']], [f'B{n}' for n in range(1, len(plan['beads']) + 1)])
                tests = [name for item in plan['beads'] for name in item['red']['tests']]
                self.assertEqual(len(set(tests)), len(plan['beads']), 'one new test function per bead')

                for rewritten in (False, True):
                    with self.subTest(rewritten=rewritten):
                        git(repo, 'checkout', '--quiet', base)
                        self.render_every_bead(repo, plan, packs, rewritten)

    def render_every_bead(self, repo, plan, packs, rewritten):
        def omitted(bead_id, role, at):
            source = commit_packs.CommitSource(repo, commit_packs.commit_blobs(repo, at))
            return commit_packs.commit_pack(plan, packs, bead_id, role, 'run-1', at, source)[1]
        for item in plan['beads']:
            self.assertEqual(item['cli_changes'], [])
            self.assertEqual(omitted(item['id'], 'test-author', commit(repo, {})), [])
            red = commit(repo, {path: f'package {Path(path).parent.name}\n' for path in item['test_files']})
            self.assertEqual(omitted(item['id'], 'implementer', red), [])
            if rewritten:
                self.rewrite(repo, red, item)
            # Stand in for the implementation: the declarations as planned, with bodies.
            for number, produced in enumerate(item['produces']):
                body = ' { panic(0) }' if produced['declaration'].startswith('func') else ''
                write(repo, {f'{produced["package"]}/{item["id"].lower()}x{number}.go':
                             f'package {Path(produced["package"]).name}\n\n{produced["declaration"]}{body}\n'})

    def rewrite(self, repo, at, item):
        """Give every declaration in the files a bead may change another name, unless its `keep` protects the name.

        A worker may do that to any private helper, and no later bead's pack may depend on it.
        """
        source = commit_packs.CommitSource(repo, commit_packs.commit_blobs(repo, at))
        paths = [entry['path'] for entry in item['files'] if entry['action'] == 'modify' and source.exists(entry['path'])]
        source.parse(paths)
        for path in paths:
            names = {name.rpartition('.')[2] for _, place in source.declarations(path) for name in place['symbols']}
            names -= {name for name in names if any(name in kept.split() for kept in item['keep'])}
            self.assertTrue(names)
            text = re.sub(r'\w+', lambda word: f'{word[0]}Rewritten' if word[0] in names else word[0], source.data(path).decode())
            write(repo, {path: text})


if __name__ == '__main__':
    unittest.main()
