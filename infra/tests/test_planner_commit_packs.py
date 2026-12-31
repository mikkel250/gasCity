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
import unittest.mock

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

    def render(self, bead_id, role, at, more=(), **options):
        done, output = self.run_render(bead_id, role, at, *more, **options)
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

    def test_preflight_lets_no_file_stand_in_that_the_renderer_refuses(self):
        named, moved = 'package q\n', 'package q\n\nfunc Moved() {}\n'
        for name, files, renders in (
            ('ordinary', {}, True),
            ('comment that is no constraint', {'q/moved.go': '// go:build is not set here.\n\n' + moved}, True),
            ('constraint after the package clause', {'q/moved.go': moved + '\n//go:build windows\n'}, True),
            ('ignored', {'q/moved.go': '//go:build ignore\n\n' + moved}, False),
            ('after a comment', {'q/moved.go': '/* License. */\n\n// More.\n\n//go:build windows\n\n' + moved}, False),
            ('old constraint', {'q/moved.go': '// +build windows\n\n' + moved}, False),
            ('cgo', {'q/moved.go': 'package q\n\nimport "C"\n\nfunc Moved() {}\n'}, False),
            ('cgo in a raw string', {'q/moved.go': 'package q\n\nimport `C`\n\nfunc Moved() {}\n'}, False),
            ('documentation', {path: text.replace('package q', 'package documentation')
                               for path, text in (('q/named.go', named), ('q/moved.go', moved))}, False),
            ('another package', {'q/moved.go': moved.replace('package q', 'package main')}, False),
            ('a third file of another package', {'q/tool.go': 'package main\n'}, False),
            ('a third file that does not parse', {'q/broken.go': 'package q\nfunc (\n'}, False),
            ('nested module', {'q/go.mod': 'module example.invalid/q\n'}, False),
        ):
            for prefix in ('', 'testdata/') if name == 'ordinary' else ('',):
                with self.subTest(name, prefix=prefix):
                    git(self.repo, 'rm', '-r', '--quiet', '--ignore-unmatch', 'q')
                    tree = {'q/named.go': named, 'q/moved.go': moved, **files}
                    self.base = commit(self.repo, {prefix + path: text for path, text in tree.items()})
                    beads = two_beads()
                    beads[0]['reads'] = [{'path': f'{prefix}q/named.go', 'symbols': ['Moved']}]
                    self.save(beads)
                    if renders and not prefix:
                        _, pack = self.render('B1', 'test-author', self.base)
                        self.assertEqual([item['path'] for item in pack['excerpts']], ['q/moved.go'])
                        continue
                    self.refused(2, f"B1: unknown reads symbol 'Moved' in '{prefix}q/named.go'", 'B1', 'test-author', self.base)
                    # The refusal is needed: the renderer doesn't find the symbol in the same tree either.
                    export = self.work / f'export-{self.renders}'
                    commit_packs.export_commit(self.repo, self.base, export)
                    source = commit_packs.CommitSource(export, commit_packs.commit_blobs(self.repo, self.base))
                    if name in ('another package', 'a third file of another package', 'a third file that does not parse'):
                        with self.assertRaisesRegex(ValueError, 'files of several packages|cannot parse'):
                            commit_packs.read_excerpts(beads[0], source)
                    else:
                        self.assertEqual(commit_packs.read_excerpts(beads[0], source),
                                         ([], [f'{prefix}q/named.go: Moved (gone at this commit)']))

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

    def available(self, code, at=None):
        """Return B2's interfaces when the package's new file holds this code."""
        at = at or commit(self.repo, {'store/count.go': 'package store\n' + code})
        return self.render('B2', 'test-author', at)[1]['interfaces']['available']

    def test_a_consumed_name_that_is_not_declared_is_drift(self):
        without_totals = COUNT[:COUNT.index('// Totals')]
        red, _ = self.finish_first_bead()
        for case, code, reason in (
            ('no type', without_totals, "type 'Totals'"),
            ('a function, not a type', without_totals + 'func Totals() {}\n', "type 'Totals'"),
            ('a variable, not a type', without_totals + 'var Totals struct{ Events, Kinds int }\n', "type 'Totals'"),
            ('a function, not a method', COUNT.replace('(s *Store) Count', 'Count'), "func 'Store.Count'"),
            ('a method of another type', COUNT.replace('(s *Store)', '(s *Totals)'), "func 'Store.Count'"),
            ('a variable of that name', COUNT.replace('func (s *Store) Count', 'var Count = func'), "func 'Store.Count'"),
        ):
            with self.subTest(case=case):
                self.assertNotEqual(code, COUNT)
                self.refused(3, f"commit packs: interface_drift: B2: package 'store' does not declare {reason} in a file that "
                             'workers build, but B1 was to produce', 'B2', 'test-author',
                             commit(self.repo, {'store/count.go': 'package store\n' + code}))
        self.refused(3, "does not declare func 'Store.Count'", 'B2', 'test-author', red)

    def consume(self, *declarations):
        """Save a plan in which B2 consumes these declarations of B1, and return to the plan's base."""
        items = [{'package': 'store', 'declaration': text} for text in declarations]
        beads = two_beads()
        beads[0].update(produces=items, red={'tests': ['TestCount'], 'missing_symbols': []})
        beads[1].update(consumes=[{'from': 'B1', **item} for item in items], reads=[])
        self.save(beads)
        git(self.repo, 'checkout', '--quiet', self.base)

    def test_constants_and_variables_are_not_interchangeable(self):
        self.consume('const (\n\tOne = 1\n\tTwo = 2\n)', 'var Limit int')
        found = self.available('const One = 1\n\nvar Limit int\n\nconst Two = 2\n')
        self.assertEqual([(item['declaration'], item.get('planned_declaration')) for item in found], [
            ('const One = 1', 'const (\n\tOne = 1\n\tTwo = 2\n)'), ('const Two = 2', 'const (\n\tOne = 1\n\tTwo = 2\n)'),
            ('var Limit int', None)])
        for code, reason in (('const One = 1\nvar Two = 2\nvar Limit int\n', "const 'Two'"),
                             ('const One, Two, Limit = 1, 2, 3\n', "var 'Limit'")):
            with self.subTest(code=code):
                self.refused(3, f'does not declare {reason}', 'B2', 'test-author',
                             commit(self.repo, {'store/count.go': 'package store\n' + code}))

    def test_a_blank_name_in_a_consumed_group_need_not_be_declared(self):
        self.consume('const (\n\t_ = 0\n\tOne = 1\n)')
        item, = self.available('const One = 1\n')
        self.assertEqual(item['declaration'], 'const One = 1')

    def test_a_declaration_that_differs_is_shown_beside_the_plan(self):
        """The bead judge decides types. The pack always copies the commit, and adds the plan's text if it differs."""
        self.finish_first_bead()
        for case, code, differs in (
            ('as planned', COUNT, []),
            ('comments and layout', COUNT.replace('\tEvents int // all kinds\n', '\t/* n */ Events   int\n\n\t// Kinds counts.\n')
             .replace('(kind Kind, since int)', '(\n\tkind Kind, // one\n\n\tsince int,\n)'), []),
            ('another body', COUNT.replace('len(s.seen)', 'func() int { return 0 }()'), []),
            ('another parameter type', COUNT.replace('since int)', 'since int64)'), [COUNT_DECLARATION]),
            ('another parameter name', COUNT.replace('since int)', 'after int)'), [COUNT_DECLARATION]),
            ('a value receiver', COUNT.replace('(s *Store)', '(s Store)'), [COUNT_DECLARATION]),
            ('one more field', COUNT.replace('\tKinds  int\n', '\tKinds  int\n\tMore   bool\n'), [TOTALS_DECLARATION]),
            ('another kind of type', COUNT[:COUNT.index('type Totals')] + 'type Totals map[string]int\n', [TOTALS_DECLARATION]),
            ('both', COUNT.replace('since int)', 'since int64)').replace('Kinds  int\n', 'Kinds  int8\n'),
             [COUNT_DECLARATION, TOTALS_DECLARATION]),
        ):
            with self.subTest(case=case):
                found = self.available(code)
                self.assertEqual([item['planned_declaration'] for item in found if 'planned_declaration' in item], differs)
                for item, start in zip(found, ('func ', 'type '), strict=True):
                    self.assertTrue(item['declaration'].startswith(start))
                    self.assertIn(item['declaration'], code)

    def test_types_that_syntax_cannot_compare_are_shown_not_judged(self):
        for planned, code in (
            ('func F(x struct{ byte })', 'func F(x struct{ uint8 }) {}\n'),
            ('type T struct {\n\tatomic.Pointer[int]\n\tsql.Null[int]\n}', 'type T struct {\n\tsql.Null[int]\n}\n'),
            ('type T struct {\n\tPointer atomic.Pointer[int]\n}', 'type T struct {\n\tatomic.Pointer[int]\n}\n'),
            ('var W error', 'import errors "container/list"\n\nvar W = errors.New()\n'),
            ('func F[T any](x T) T', 'func F(x int) int { return x }\n'),
        ):
            with self.subTest(planned=planned):
                self.consume(planned)
                item, = self.available(code)
                self.assertEqual(item['planned_declaration'], planned)
                self.assertIn(item['declaration'], code)

    def test_nested_code_takes_little_time(self):
        """Without a limit, Go's printer needs from 20 seconds to minutes for each of these, and comparing types took as long."""
        self.consume('var W = false', 'type T struct{ A int }')
        for case, code in (
            ('operators', 'var W = ' + '!' * 30000 + 'false\n\ntype T struct{ A int }\n'),
            ('calls', 'var W = ' + 'f(' * 10000 + '1' + ')' * 10000 + '\n\ntype T struct{ A int }\n'),
            ('literals', 'var W = ' + 'func() { _ = ' * 1200 + '1' + ' }' * 1200 + '\n\ntype T struct{ A int }\n'),
            ('structs', 'var W = false\n\ntype T ' + 'struct{ A ' * 2000 + 'int' + ' }' * 2000 + '\n'),
            ('below the limit', 'var W = ' + 'func() { _ = ' * 250 + '1' + ' }' * 250 + '\n\ntype T struct{ A int }\n'),
        ):
            with self.subTest(case=case):
                source = commit_packs.CommitSource(self.repo, commit_packs.commit_blobs(self.repo, commit(
                    self.repo, {'store/count.go': 'package store\n\n' + code})))
                started = time.monotonic()
                found = commit_packs.available_interfaces(json.loads(self.plan.read_text())['beads'][1], source)
                self.assertLess(time.monotonic() - started, 10)
                self.assertEqual([len(item['declaration']) > 1000 for item in found],
                                 ['planned_declaration' in item for item in found])
                self.assertTrue(any('planned_declaration' in item for item in found))

    def test_only_files_that_workers_build_provide_a_declaration(self):
        for path, header in (
            ('store/fake_test.go', 'package store\n'),
            ('store/_count.go', 'package store\n'),
            ('store/count_windows.go', 'package store\n'),
            ('store/count_arm64.go', 'package store\n'),
            ('store/count_amd64.go', 'package store\n'),
            ('store/count.go', '//go:build ignore\n\npackage store\n'),
            ('store/count.go', '//go:build cgo\n\npackage store\n'),
            ('store/count.go', '//go:build !linux\n\npackage store\n'),
            ('store/count.go', 'package store\n\nimport "C"\n'),
            ('store/count.go', '//go:build !amd64.v1 && !arm64.v8.0\n\npackage store\n'),
            ('store/count.go', '//go:build amd64.v2 || arm64.v8.1\n\npackage store\n'),
            ('store/count.go', 'package documentation\n'),
            ('other/count.go', 'package store\n'),
        ):
            with self.subTest(path=path, header=header):
                git(self.repo, 'checkout', '--quiet', self.base)
                self.refused(3, "does not declare func 'Store.Count' in a file that workers build", 'B2', 'test-author',
                             commit(self.repo, {path: header + COUNT}))
        for header in ('//go:build linux && !cgo && go1.27', '//go:build amd64.v1 || arm64.v8.0', '//go:build !windows'):
            with self.subTest(header=header):
                git(self.repo, 'checkout', '--quiet', self.base)
                self.assertEqual(len(self.available('', commit(self.repo, {
                    'store/count.go': f'{header}\n\npackage store\n{COUNT}'}))), 2)
        _, green = self.finish_first_bead()
        # Go never compiles the first file here, the second, a generator, belongs to another package, and the third
        # is for another platform, whatever it declares.
        found = self.available('', commit(self.repo, {
            'store/_old.go': 'package store\n\ntype Totals int\n',
            'store/gen.go': '//go:build ignore\n\npackage main\n\ntype Totals int\n\nfunc main() {}\n',
            'store/count_windows.go': 'package store\n\ntype Totals int\n'}))
        self.assertEqual([item['path'] for item in found], ['store/count.go'] * 2)
        git(self.repo, 'checkout', '--quiet', green)
        self.refused(2, "directory 'store' has files of several packages: other, store", 'B2', 'test-author',
                     commit(self.repo, {'store/other.go': 'package other\n'}))
        for broken in ('package store\n\nfunc (\n', 'not Go\n'):
            with self.subTest(broken=broken):
                git(self.repo, 'checkout', '--quiet', green)
                self.refused(2, "cannot parse 'store/broken.go'", 'B2', 'test-author',
                             commit(self.repo, {'store/broken.go': broken}))

    def test_a_package_that_go_could_not_inspect_is_no_drift(self):
        """go list -e exits 0 and leaves out what it could not read, so a declaration there would seem to be missing."""
        _, green = self.finish_first_bead()
        go, tools = preflight.go_tool()[0], self.work / 'tools'
        tools.mkdir()
        denied = {'Incomplete': True, 'Error': {'Err': 'permission denied'}}
        for found in (denied, {**denied, 'GoFiles': ['store.go'], 'TestGoFiles': ['store_test.go', 'count_test.go'],
                               'InvalidGoFiles': ['count.go']},
                      {**denied, 'GoFiles': ['store.go', 'count.go'], 'TestGoFiles': ['store_test.go', 'count_test.go']}):
            for builds in ('amd64', 'arm64', 'amd64|arm64'):
                (tools / 'go').write_text(f'#!/bin/sh\nif [ "$1" = list ]; then case "$GOARCH" in {builds}) '
                                          f"echo '{json.dumps(found)}'; exit;; esac; fi\nexec {go} \"$@\"\n")
                (tools / 'go').chmod(0o755)
                with self.subTest(found=found, builds=builds), \
                        unittest.mock.patch.dict(os.environ, PATH=f'{tools}:{os.environ["PATH"]}'):
                    self.refused(2, 'commit packs: go list did not inspect', 'B2', 'test-author', green)

    def test_what_go_leaves_out_on_purpose_is_inspected(self):
        """Go sets Error for these too. Each file is in one of its lists, so the answer counts."""
        for name, files in {
            'all excluded': {'a.go': '//go:build windows\n\npackage p\n', 'b_darwin.go': 'package p\n'},
            'cgo': {'a.go': 'package p\n\nimport "C"\n'}, 'documentation': {'a.go': 'package documentation\n'},
            'only tests': {'a_test.go': 'package p\n', 'b_test.go': 'package p_test\n'}, 'only hidden': {'_a.go': 'package p\n'},
            'no Go files': {'a.txt': 'text\n'},
        }.items():
            with self.subTest(name):
                directory = self.work / name.replace(' ', '-')
                write(directory, files)
                packages = preflight.GoPackages(directory, set(files))
                planned = preflight.parse_go({0: {'Declaration': 'func F()'}})[0]
                self.assertEqual(packages.declares('.', planned), ([], {'F'}))

    def test_neither_the_module_nor_the_environment_picks_the_files(self):
        _, green = self.finish_first_bead()
        data, _ = self.render('B2', 'test-author', green)
        # Each of these files is built only if one of the settings below gets through.
        write(self.repo, {f'store/{name}.go': f'//go:build {tag}\n\npackage store\n' for name, tag in (
            ('foreign', 'cgo'), ('feature', 'amd64.v2 || arm64.v8.1'), ('tagged', 'mine'), ('system', 'windows'),
            ('validated', 'fips140v1.26'), ('experiment', 'goexperiment.fieldtrack'))})
        for name, value in {
            'GOOS': 'windows', 'GOARCH': 'arm', 'CGO_ENABLED': '1', 'GOFLAGS': '-tags=mine', 'GOARM64': 'v9.0', 'GOAMD64': 'v3',
            'GOEXPERIMENT': 'fieldtrack', 'GOFIPS140': 'v1.26.0', 'GOROOT': str(self.work), 'GOCACHE': 'relative',
        }.items():
            with self.subTest(setting=name), unittest.mock.patch.dict(os.environ, {name: value}):
                self.assertEqual(preflight.worker_files(self.repo / 'store', ['store.go', 'count.go']), {'store.go', 'count.go'})
                self.assertEqual(preflight.parse_go({0: {'Declaration': 'var W int'}})[0]['symbols'], ['W'])
        git(self.repo, 'clean', '--quiet', '--force')
        # Go would refuse to work in a module for a later version.
        self.assertEqual(self.render('B2', 'test-author', commit(self.repo, {
            'go.mod': FILES['go.mod'].replace('go 1.27.3', 'go 1.999')}))[1]['interfaces'], json.loads(data)['interfaces'])

    def test_no_go_command_of_the_commit_runs(self):
        _, green = self.finish_first_bead()
        data, _ = self.render('B2', 'test-author', green)
        write(self.repo, {'store/go': f'#!/bin/sh\ntouch {self.work}/ran\n'})
        git(self.repo, 'add', '--all')
        git(self.repo, 'update-index', '--chmod=+x', 'store/go')
        git(self.repo, 'commit', '--quiet', '-m', 'go')
        at = git(self.repo, 'rev-parse', 'HEAD').decode().strip()
        for entries in ('.', '', '../store', 'bin:.:'):
            with self.subTest(entries=entries):
                with unittest.mock.patch.dict(os.environ, PATH=f'{entries}:{os.environ["PATH"]}'):
                    self.assertEqual(json.loads(self.render('B2', 'test-author', at)[0])['interfaces'],
                                     json.loads(data)['interfaces'])
                self.assertFalse((self.work / 'ran').exists())
        # Every Go call gets the same absolute path, and Go itself gets no relative entry to search either.
        (self.repo / 'store/go').chmod(0o755)
        source, calls, run = commit_packs.CommitSource(self.repo, commit_packs.commit_blobs(self.repo, at)), [], subprocess.run
        with unittest.mock.patch.dict(os.environ, PATH=f'.::{os.environ["PATH"]}'), unittest.mock.patch.object(
                subprocess, 'run', side_effect=lambda command, **options: calls.append((command, options)) or run(command, **options)):
            commit_packs.available_interfaces(json.loads(self.plan.read_text())['beads'][1], source)
        self.assertEqual({command[1] for command, _ in calls}, {'run', 'list'})
        for command, options in calls:
            self.assertTrue(os.path.isabs(command[0]), command)
            self.assertTrue(all(map(os.path.isabs, options['env']['PATH'].split(':'))), options['env']['PATH'])
        with unittest.mock.patch.dict(os.environ, PATH=f'.::{self.work / "none"}'), \
                self.assertRaisesRegex(preflight.CheckUnavailable, 'no go command in an absolute PATH directory'):
            preflight.worker_files(self.repo / 'store', ['store.go'])
        self.assertFalse((self.work / 'ran').exists())

    def test_go_is_named_without_links(self):
        # A link such as /proc/self/cwd names another directory once the command runs elsewhere.
        # Go gets a fixed PATH, so nothing in the host's PATH can lead back into the commit.
        real, link = self.work / 'real:bin', self.work / 'link'
        real.mkdir()
        (real / 'go').write_text('#!/bin/sh\n', encoding='utf-8')
        (real / 'go').chmod(0o755)
        link.symlink_to(real)
        with unittest.mock.patch.dict(os.environ, PATH=str(link)):
            go, env = preflight.go_tool()
        self.assertEqual((go, env['PATH']), (os.path.realpath(real / 'go'), '/usr/bin:/bin'))

    def test_a_directory_that_go_test_skips_provides_nothing(self):
        directories = ('.', 'store', 'a/deep/er', '_a', '.a', 'a/_b/c', 'a/.b', 'testdata', 'a/testdata/b', 'vendor', 'vendor/b',
                       'a/vendor', 'a/vendor/b', 'nested', 'nested/deep')
        at = commit(self.repo, {**{f'{name}/every.go': 'package p\n' for name in directories if name not in ('.', 'store')},
                                'nested/go.mod': 'module example.invalid/n\n\ngo 1.27.3\n'})
        source = commit_packs.CommitSource(self.repo, commit_packs.commit_blobs(self.repo, at))
        go, env = preflight.go_tool()
        listed = subprocess.run([go, 'list', '-find', '-f', '{{.Dir}}', './...'], cwd=self.repo, check=True, capture_output=True,
                                text=True, env={**env, 'GO111MODULE': 'on'}).stdout.split()
        found = {name for name in directories if source.package_files(name)}
        self.assertEqual(found, {Path(path).resolve().relative_to(self.repo).as_posix() for path in listed} & set(directories))
        self.assertEqual(found, {'.', 'store', 'a/deep/er', 'vendor', 'a/vendor'})
        for package, more in (('_store', {}), ('sub/store', {'sub/go.mod': 'module example.invalid/n\n'})):
            with self.subTest(package=package):
                git(self.repo, 'checkout', '--quiet', self.base)
                item = {'package': package, 'declaration': 'func Count() int'}
                beads = two_beads()
                beads[0].update(files=[{'path': f'{package}/count.go', 'action': 'create'}], produces=[item], reads=[],
                                red={'tests': ['TestCount'], 'missing_symbols': []})
                beads[1].update(consumes=[{'from': 'B1', **item}], reads=[])
                self.save(beads)
                code = {f'{package}/count.go': 'package store\n\nfunc Count() int { return 0 }\n'}
                self.refused(3, f"package '{package}' does not declare func 'Count' in a file that workers build", 'B2',
                             'test-author', commit(self.repo, {**code, **more}))
        # Without the go.mod, or with one that only a host that ignores case would find, the last package counts.
        git(self.repo, 'checkout', '--quiet', self.base)
        for files in (code, {'sub/Go.mod': 'module example.invalid/n\n'}):
            self.assertEqual(len(self.available('', commit(self.repo, files))), 1)

    def test_a_read_that_left_the_commit_is_named_and_stops_nothing(self):
        """An accepted commit may rename or remove what no plan entry protects. Only a consumed name must be there."""
        _, green = self.finish_first_bead()
        _, whole = self.render('B2', 'test-author', green)
        self.assertEqual(whole['omitted'], [])

        def lacks(at, *names):
            """Only these reads are missing, and the rest of the pack is as before."""
            _, pack = self.render('B2', 'test-author', at)
            self.assertEqual(pack['omitted'], [f'{name} (gone at this commit)' for name in names])
            paths = {name.partition(': ')[::2] for name in names}
            self.assertEqual([(item['symbol'], item['text']) for item in pack['excerpts']], [
                (item['symbol'], item['text']) for item in whole['excerpts']
                if (item['path'], item['symbol'] or 'whole file') not in paths])
            self.assertEqual(pack['interfaces'], whole['interfaces'])
        # Neither test package may stand in for the other, and tests don't move between files.
        for helper in ('package store_test\n\nfunc newStore() int { return 0 }\n',
                       'package store\n\nfunc newStore() *Store { return nil }\n'):
            with self.subTest(helper=helper):
                lacks(commit(self.repo, {'store/store_test.go': 'package store\n', 'store/other_test.go': helper}),
                      'store/store_test.go: newStore')
        git(self.repo, 'rm', '--quiet', 'store/store_test.go')
        lacks(commit(self.repo, {'store/new.go': 'package store\n\nfunc newStore() *Store { return nil }\n'}),
              'store/store_test.go: newStore')
        git(self.repo, 'rm', '--quiet', 'go.mod')
        lacks(commit(self.repo, {}), 'go.mod: whole file', 'store/store_test.go: newStore')
        # Code that workers don't build can't stand in for a symbol either.
        git(self.repo, 'checkout', '--quiet', green)
        store = STORE.replace('type Store struct', 'type Shop struct').replace('*Store', '*Shop')
        lacks(commit(self.repo, {'store/store.go': store, 'store/store_windows.go': 'package store\n\ntype Store struct{}\n'}),
              'store/store.go: Store')
        # What is gone is named before what the size rule drops, and a consumed name is still required.
        big = commit(self.repo, {'go.mod': FILES['go.mod'] + f'// {"x" * LIMIT}\n'})
        self.assertEqual(self.render('B2', 'test-author', big)[1]['omitted'], [
            'store/store.go: Store (gone at this commit)', 'go.mod: whole file', 'store/store_test.go: newStore'])
        self.refused(3, "does not declare type 'Totals'", 'B2', 'test-author',
                     commit(self.repo, {'store/count.go': 'package store\n' + COUNT.replace('type Totals', 'type Sums')}))

    def test_a_symbol_that_moved_out_of_a_file_that_is_no_longer_built(self):
        self.finish_first_bead()
        moved = commit(self.repo, {'store/store.go': '//go:build ignore\n\npackage store\n',
                                   'store/kept.go': STORE.replace('type Kind int', 'type Kind int // moved')})
        _, pack = self.render('B2', 'test-author', moved)
        self.assertEqual([(item['path'], item['symbol']) for item in pack['excerpts']][:2],
                         [('store/count.go', 'Store.Count'), ('store/kept.go', 'Store')])

    def test_code_of_the_package_does_not_replace_a_generator_beside_it(self):
        generator = '//go:build ignore\n\npackage main\n\nfunc main() {}\n'
        self.base = commit(self.repo, {'store/gen.go': generator + '\nfunc render() {}\n'})
        beads = two_beads()[:1]
        beads[0]['criteria'][0]['requirements'] = ['R1', 'R2']
        beads[0]['reads'] = [{'path': 'store/gen.go', 'symbols': ['render']}]
        self.save(beads)
        self.render('B1', 'test-author', self.base)
        _, pack = self.render('B1', 'test-author', commit(self.repo, {
            'store/gen.go': generator, 'store/render.go': 'package store\n\nfunc render() {}\n'}))
        self.assertEqual((pack['excerpts'], pack['omitted']), ([], ['store/gen.go: render (gone at this commit)']))

    def test_a_rename_that_changes_only_case(self):
        """The host may find a file by its old name, but the commit has no such path."""
        _, green = self.finish_first_bead()
        git(self.repo, 'mv', 'store/store.go', 'store/Store.go')
        _, pack = self.render('B2', 'test-author', commit(self.repo, {}))
        self.assertIn(('store/Store.go', 'Store'), [(item['path'], item['symbol']) for item in pack['excerpts']])
        git(self.repo, 'checkout', '--quiet', green)
        git(self.repo, 'mv', 'go.mod', 'Go.mod')
        _, pack = self.render('B2', 'test-author', commit(self.repo, {}))
        self.assertEqual(pack['omitted'], ['go.mod: whole file (gone at this commit)'])
        git(self.repo, 'checkout', '--quiet', green)
        git(self.repo, 'mv', 'store', 'moved')
        git(self.repo, 'mv', 'moved', 'Store')
        self.refused(3, "package 'store' does not declare func 'Store.Count'", 'B2', 'test-author', commit(self.repo, {}))

    def commit_paths(self, parent, files):
        """Commit files on top of parent without the working tree, which may not hold paths that differ only by case."""
        lines = git(self.repo, 'ls-tree', '-r', parent).decode()
        for path, text in files.items():
            blob = git(self.repo, 'hash-object', '-w', '--stdin', stdin=text.encode()).decode().strip()
            lines += f'100644 blob {blob}\t{path}\n'

        def tree(entries):
            made, inner = '', {}
            for meta, path in entries:
                name, _, rest = path.partition('/')
                if rest:
                    inner.setdefault(name, []).append((meta, rest))
                else:
                    made += f'{meta}\t{name}\n'
            made += ''.join(f'040000 tree {tree(below)}\t{name}\n' for name, below in inner.items())
            return git(self.repo, 'mktree', stdin=made.encode()).decode().strip()
        root = tree([tuple(line.split('\t')) for line in lines.splitlines()])
        return git(self.repo, 'commit-tree', '-p', parent, '-m', 'paths', root).decode().strip()

    def test_paths_that_differ_only_by_case_stay_apart(self):
        red, green = self.finish_first_bead()
        _, pack = self.render('B2', 'test-author', green)
        other = self.commit_paths(green, {'Store/other.go': 'package store\n\ntype Totals int\n'})
        _, beside = self.render('B2', 'test-author', other)
        self.assertEqual((beside['interfaces'], beside['excerpts']), (pack['interfaces'], pack['excerpts']))
        self.refused(3, "package 'store' does not declare func 'Store.Count'", 'B2', 'test-author',
                     self.commit_paths(red, {'Store/count.go': 'package store\n' + COUNT}))
        # The host may be unable to write both paths. Otherwise the second one is just another file.
        ignores_case = (self.work / 'REPO').exists()
        for paths in (['store/Count.go'], ['Store'], ['Main.go/x.go'], ['DOCS', 'docs/x.go'], ['DOCS', 'docs/deep/x.go']):
            with self.subTest(paths=paths):
                at = self.commit_paths(green, dict.fromkeys(paths, 'package store\n'))
                if ignores_case:
                    self.refused(2, 'beside another path of the base commit that differs only in case or Unicode form', 'B2',
                                 'test-author', at)
                else:
                    self.assertEqual(self.render('B2', 'test-author', at)[1]['interfaces'], pack['interfaces'])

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

    def retry(self, output, check='red:scope', **more):
        """Options for a pack that tells of a failed attempt."""
        path = self.work / 'previous.json'
        path.write_text(json.dumps({'check': check, 'output': output, **more}), encoding='utf-8')
        return '--previous-attempt', str(path)

    def test_a_retry_drops_excerpts_first_and_then_the_middle_of_the_output(self):
        output = 'the first line\n' + ''.join(chr(33 + number % 90) for number in range(4060)) + '\nthe last line'
        told = {'check': 'red:scope', 'output': output}
        red = commit(self.repo, {'store/count_test.go': COUNT_TEST + f'// {"y" * 24000}\n'})
        plain = self.render('B1', 'implementer', red)[1]
        self.assertEqual((plain['omitted'], 'previous_attempt' in plain), ([], False))
        # A large accepted test with all of the output: only a pack without this test holds the output whole.
        huge = commit(self.repo, {'store/count_test.go': COUNT_TEST + f'// {"y" * 28000}\n'})
        self.assertEqual(self.render('B1', 'implementer', huge)[1]['omitted'], [])
        data, pack = self.render('B1', 'implementer', huge, more=self.retry(output))
        self.assertEqual((pack['previous_attempt'], pack['excerpts'][:1], pack['omitted'][0]),
                         (told, [], 'store/count_test.go: whole file'))
        # With room for it, the pack only gains the text.
        _, pack = self.render('B1', 'implementer', red, more=self.retry('short'))
        self.assertEqual(pack, {**plain, 'previous_attempt': {'check': 'red:scope', 'output': 'short'}})

        # A pack that is full without any excerpt. The check and the task stay, and the output keeps both ends.
        beads = two_beads()
        beads[0]['reads'] = []
        room = 3000  # More than half of the output.
        self.fill(beads, LIMIT - room)
        data, pack = self.render('B1', 'test-author', self.base, more=self.retry(output))
        cut = pack['previous_attempt'].pop('output')
        self.assertLessEqual(LIMIT - 2, len(data))  # A quote or a backslash takes two bytes.
        self.assertEqual(pack.pop('previous_attempt'), {'check': 'red:scope'})
        self.assertEqual(pack, self.render('B1', 'test-author', self.base)[1])
        head, tail = cut.split('\n[...]\n')
        self.assertTrue(output.startswith(head) and output.endswith(tail) and 0 <= len(head) - len(tail) <= 1, cut)
        self.assertIn('the first line', head)
        # The same with an accepted test, which every implementer's pack has: it goes before any of the output does.
        _, pack = self.render('B1', 'implementer', red, more=self.retry(output))
        self.assertEqual((pack['excerpts'], pack['omitted']), ([], ['store/count_test.go: whole file']))
        head, tail = pack['previous_attempt']['output'].split('\n[...]\n')
        self.assertTrue(output.startswith(head) and output.endswith(tail) and len(head) + len(tail) > 2000, len(head))
        # Control characters take six bytes each, so 4 KiB of them can be most of a pack.
        data, pack = self.render('B1', 'test-author', self.base, more=self.retry('\x01' * 4096))
        self.assertLess(LIMIT - 6, len(data))
        # The check fits with no output, and the mark of a cut would not.
        room = len(self.render('B1', 'test-author', self.base, more=self.retry(''))[0]) - len(
            self.render('B1', 'test-author', self.base)[0])
        for spare, told in ((0, ''), (8, ''), (9, '\n[...]\n')):  # A line end takes two bytes.
            self.fill(beads, LIMIT - room - spare)
            _, pack = self.render('B1', 'test-author', self.base, more=self.retry(output))
            self.assertEqual(pack['previous_attempt'], {'check': 'red:scope', 'output': told})
        # Not even the name of the check fits: the bead is too big for a retry, and nothing is written.
        self.fill(beads, LIMIT)
        self.render('B1', 'test-author', self.base)
        self.refused(2, 'B1: test-author context pack exceeds 32 KiB without excerpts', 'B1', 'test-author', self.base,
                     *self.retry(output))

    def test_a_retry_is_the_name_of_a_check_and_a_text(self):
        for name, arguments, fields in (('an extra field', ('x',), {'diff': '+x'}), ('no check', ('x', ''), {}),
                                        ('no text', (None,), {})):
            with self.subTest(name):
                self.refused(2, 'the previous attempt must be a JSON object', 'B1', 'test-author', self.base,
                             *self.retry(*arguments, **fields))
        self.render('B1', 'test-author', self.base, more=self.retry(''))

    def test_a_missing_object_is_not_fetched(self):
        """The repository's configuration, which workers can write, names the command that a fetch would run."""
        marker = self.work / 'fetched'
        for name, value in (('core.repositoryFormatVersion', '1'), ('extensions.partialClone', 'o'),
                            ('remote.o.promisor', 'true'), ('remote.o.url', str(self.repo)),
                            ('remote.o.uploadpack', f'touch {marker}; false')):
            git(self.repo, 'config', name, value)
        self.render('B1', 'test-author', self.base)
        blob = git(self.repo, 'rev-parse', f'{self.base}:main.go').decode().strip()
        (self.repo / '.git/objects' / blob[:2] / blob[2:]).unlink()
        self.refused(2, "commit packs: invalid_base: cannot read 'main.go' from the base commit", 'B1', 'test-author', self.base)
        self.assertFalse(marker.exists())
        environment = {key: value for key, value in os.environ.items() if key != 'GIT_NO_LAZY_FETCH'}
        subprocess.run(['git', '-C', str(self.repo), 'cat-file', 'blob', blob], env=environment, capture_output=True)
        self.assertTrue(marker.exists(), 'the control fetched nothing')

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


class Parser(Case):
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
            # A `reads` symbol that is gone would be named as omitted too.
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
