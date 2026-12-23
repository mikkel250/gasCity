import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
PLANNER = ROOT / 'infra' / 'planner'
BASE = 'a' * 40


def bead(id_='B1', path='new.go', **fields):
    return {
        'id': id_, 'title': 'Make records available', 'needs': [],
        'files': [{'path': path, 'action': 'create'}], 'test_files': [f'{id_.lower()}_test.go'],
        'criteria': [{'id': f'{id_}.1', 'requirements': ['R1'], 'given': 'a record', 'expect': 'one line'}],
        'red': {'tests': ['TestRecord'], 'missing_symbols': []},
        'consumes': [], 'produces': [], 'reads': [], 'keep': [], 'traps': [], **fields,
    }


class PlannerSchema2Tests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.checkout = self.work / 'checkout'
        self.checkout.mkdir()
        self.spec = self.work / 'spec.md'
        self.spec.write_text('# Spec\n\n- **R1.** Print `record`.\n  This is verbatim.\n', encoding='utf-8')
        self.plan = self.work / 'plan.json'

    def draft(self, *beads, **fields):
        return {'schema': 2, 'status': 'ready', 'questions': [], 'decisions': [],
                'spec_sha256': hashlib.sha256(self.spec.read_bytes()).hexdigest(),
                'base_commit': BASE, 'beads': list(beads), **fields}

    def approvals_path(self, grants, draft):
        path = self.work / 'approvals.json'
        body = {'plan_sha256': hashlib.sha256(json.dumps(draft).encode('utf-8')).hexdigest(), **grants}
        path.write_text(json.dumps(body), encoding='utf-8')
        return path

    def run_plan(self, draft, *args, script='preflight.py', checkout=None):
        self.plan.write_text(json.dumps(draft), encoding='utf-8')
        return subprocess.run(
            [sys.executable, '-B', str(PLANNER / script), '--checkout', str(checkout or self.checkout),
             '--spec', str(self.spec), *args, str(self.plan)], capture_output=True, text=True, check=False,
        )

    def accept(self, draft, *args, **kwargs):
        result = self.run_plan(draft, *args, **kwargs)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        return json.loads(result.stdout)

    def reject(self, draft, *reasons, args=(), **kwargs):
        result = self.run_plan(draft, *args, **kwargs)
        self.assertEqual(result.returncode, 2, result)
        self.assertEqual(result.stdout, '')
        for reason in reasons:
            self.assertIn(reason, result.stderr)

    def test_status_spec_and_base(self):
        ready = self.draft(bead())
        self.accept(ready)
        blocked = self.draft(status='blocked', questions=[{
            'requirements': ['R1'], 'question': 'Which line?', 'choices': ['first', 'last'],
        }])
        self.accept(blocked)
        self.reject({**blocked, 'questions': []}, 'blocked plan must have at least one question')
        output = self.work / 'packs'
        self.reject(blocked, 'only ready plans have context packs',
                    args=('--output', str(output)), script='render_packs.py')
        self.assertFalse(output.exists())
        result = self.run_plan(ready, '--output', str(output), script='render_packs.py')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((output / 'B1.test-author.json').is_file())
        for changes, reason in (
            ({'schema': 3}, 'schema must be 2'), ({'status': 'unknown'}, 'status'),
            ({'base_commit': 'foo'}, 'base_commit'), ({'spec_sha256': '0' * 64}, 'spec_sha256'),
            ({'questions': blocked['questions']}, 'ready plan must have no questions'),
            ({'status': 'blocked'}, 'blocked plan'),
            ({'status': 'blocked', 'questions': blocked['questions']}, 'blocked plan'),
        ):
            with self.subTest(changes=changes):
                self.reject({**ready, **changes}, reason)
        self.reject({**blocked, 'questions': [{**blocked['questions'][0], 'requirements': ['R2']}]},
                    'unknown requirement R2')
        self.spec.write_text('- **R1.** One.\n- **R1.** Two.\n', encoding='utf-8')
        self.reject(self.draft(bead()), 'duplicate spec requirement R1')
        self.spec.write_text('# No requirements\n', encoding='utf-8')
        self.reject(self.draft(bead()), 'no requirement IDs')

    def test_requirement_coverage_and_vague_warning(self):
        self.spec.write_text('- **R1.** One.\n- **R2.** Two.\n', encoding='utf-8')
        first = bead()
        second = bead('B2', 'other.go')
        second['criteria'][0]['requirements'] = ['R2']
        self.accept(self.draft(first, second))
        self.reject(self.draft(first), 'uncovered requirements: R2')
        second['criteria'][0]['requirements'] = ['R3']
        self.reject(self.draft(first, second), 'unknown requirement R3')
        second['criteria'][0]['requirements'] = ['R2']
        second['criteria'][0]['expect'] = 'Handled correctly.'
        result = self.run_plan(self.draft(first, second))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('warning: B2.1: vague criterion (correctly)', result.stderr)

    def test_spec_refuses_malformed_requirements_and_separate_paragraphs(self):
        for line in ('- **R2:** Colon.', '- **R2**. Misplaced period.', '* **R2.** Star bullet.',
                     '  - **R2.** Nested list item.', '2) R2. Ordered list item.', '- **R2.**   '):
            with self.subTest(line=line):
                self.spec.write_text(f'- **R1.** One.\n{line}\n', encoding='utf-8')
                self.reject(self.draft(bead()), 'spec line 2', 'malformed requirement')
        self.spec.write_text('- **R1.** One.\n  This continues R1.\n\n- **R2.** Two.\n', encoding='utf-8')
        first = bead()
        first['criteria'][0]['requirements'].append('R2')
        self.accept(self.draft(first))
        for blank in ('', '  '):
            with self.subTest(blank=blank):
                self.spec.write_text(f'- **R1.** One.\n{blank}\n  Second paragraph.\n', encoding='utf-8')
                self.reject(self.draft(bead()), 'spec line 3', 'R1', 'separate paragraph')

    def test_scope_and_ordered_actions(self):
        (self.checkout / 'base.go').write_text('package base\n', encoding='utf-8')
        first = bead()
        second = bead('B2', needs=['B1'], files=[{'path': 'new.go', 'action': 'modify'},
                                                {'path': 'base.go', 'action': 'modify'}])
        self.assertEqual([b['id'] for b in self.accept(self.draft(second, first))['beads']], ['B1', 'B2'])
        for fields, reason in (
            ({'files': [{'path': 'base.go', 'action': 'create'}]}, 'create path exists in base'),
            ({'files': [{'path': 'absent.go', 'action': 'modify'}]}, 'modify path does not exist'),
            ({'files': [{'path': 'new.go', 'action': 'replace'}]}, 'action must be create or modify'),
            ({'files': first['files']}, 'create path already created by B1'),
            ({'needs': []}, 'unordered overlap'),
            ({'needs': ['missing']}, 'unknown dependency'),
            ({'test_files': ['test.go']}, 'test_files must end in _test.go'),
            ({'test_files': ['b2_test.go', 'B2_test.go']}, 'duplicate file path'),
            ({'files': [{'path': 'pkg', 'action': 'create'}, {'path': 'pkg/x.go', 'action': 'create'}]},
             'scope uses a path as both file and directory'),
            ({'files': [{'path': '../x.go', 'action': 'create'}]}, 'invalid file path'),
        ):
            with self.subTest(fields=fields):
                self.reject(self.draft(first, {**second, **fields}), 'B2' if 'both file and directory' not in reason else 'pkg', reason)
        self.reject(self.draft({**first, 'needs': ['B2']}, second), 'dependency cycle')
        self.reject(self.draft(first, first), 'duplicate bead')

    def test_protected_paths_always_refused(self):
        self.accept(self.draft(bead(path='pkg/agent.go')))
        for path in ('main_TEST.GO', 'pkg/testdata/notes.txt', '.GITATTRIBUTES', '.gitmodules',
                     '.gitignore', 'pkg/go.work.sum', 'vendor/example.go', '.cursor/rules/x.mdc',
                     '.beads/config.yaml', '.gc/config.toml', 'AGENTS.md', 'CLAUDE.md', 'City/x.toml',
                     'profiles/x.json', 'proﬁles/x.json'):
            with self.subTest(path=path):
                self.reject(self.draft(bead(path=path)), 'B1', 'protected path', path)

    def test_protected_paths_require_declared_and_approved_flags(self):
        for path in ('composer.yaml', 'decompose.yaml'):
            self.accept(self.draft(bead(path=path)))
        for path, flag in (('GO.MOD', 'dependencies'), ('go.sum', 'dependencies'),
                           ('.GitHub/settings.yml', 'ci-infra'), ('.env.local', 'secrets-env'),
                           ('ops/compose.dev.yaml', 'ci-infra'), ('Dockerfile.dev', 'ci-infra'),
                           ('build/test.Dockerfile', 'ci-infra'), ('compose-dev.yaml', 'ci-infra'),
                           ('docker-compose-prod.yml', 'ci-infra'), ('rehearsal-compose.yaml', 'ci-infra'),
                           ('ops/compose_qualified.yaml', 'ci-infra'), ('Dockerfile-dev', 'ci-infra'),
                           ('Containerfile', 'ci-infra')):
            with self.subTest(path=path):
                draft = self.draft(bead(path=path, protected_path_flags=[flag]))
                approvals = self.approvals_path({'B1': [flag]}, draft)
                approved = ['--approvals', str(approvals)]
                self.accept(draft, *approved)
                self.reject(draft, 'B1', 'protected path', path, flag)
                self.reject(self.draft(bead(path=path)), 'B1', 'protected path', path, flag)
        first = bead(path='go.mod', protected_path_flags=['dependencies'])
        second = bead('B2', 'other.go')
        approved_draft = self.draft(first, second)
        approvals = self.approvals_path({'B2': ['dependencies']}, approved_draft)
        approved = ['--approvals', str(approvals)]
        self.reject(approved_draft, 'B1', 'protected path', 'go.mod', args=approved)
        lone = self.draft(bead())
        orphan_approvals = self.approvals_path({'B2': ['dependencies']}, lone)
        self.reject(lone, 'approvals name unknown beads: B2', args=('--approvals', str(orphan_approvals)))
        self.reject(self.draft(bead(protected_path_flags=['dependencies'])), 'unapproved protected_path_flags')
        self.reject(self.draft(bead(protected_path_flags=['made-up'])), 'unknown protected_path_flags')

    def test_limits_and_exact_cli_changes(self):
        for field, good, bad, reason in (
            ('files', [{'path': f'{i}.go', 'action': 'create'} for i in range(3)], [], 'files must not be empty'),
            ('files', [{'path': f'{i}.go', 'action': 'create'} for i in range(3)],
             [{'path': f'{i}.go', 'action': 'create'} for i in range(4)], 'at most 3 files'),
            ('criteria', [{**bead()['criteria'][0], 'id': f'B1.{i}'} for i in range(8)],
             [{**bead()['criteria'][0], 'id': f'B1.{i}'} for i in range(9)], 'at most 8 criteria'),
            ('traps', ['a', 'b', 'c'], ['a', 'b', 'c', 'd'], 'at most 3 traps'),
            ('title', 'x' * 600, 'x' * 601, 'at most 600 characters'),
            ('cli_changes', [['--flag'], [], ['two words', '']], ['--flag'], 'argument lists'),
            ('cli_changes', [['--flag']], [['--flag'], ['--flag']], 'duplicate cli_changes'),
            ('cli_changes', [['--flag']], [[1]], 'argument lists'),
            ('cli_changes', [['']], [['\x00']], 'NUL'),
        ):
            with self.subTest(field=field, reason=reason):
                checked = self.accept(self.draft(bead(**{field: good})))
                if field == 'cli_changes':
                    self.assertEqual(checked['beads'][0][field], good)
                self.reject(self.draft(bead(**{field: bad})), reason)
        default = self.accept(self.draft(bead()))
        self.assertEqual(default['beads'][0]['cli_changes'], [])
        self.reject(self.draft(bead(), bead('B2', 'b.go')), 'requires 1 to 1 beads', args=('--max-beads', '1'))
        self.accept(self.draft(bead(), bead('B2', 'b.go')), '--max-beads', '2')

    def test_reads_and_exact_ancestor_interfaces(self):
        (self.checkout / 'base.go').write_text('package p\ntype Entry struct{}\nfunc (*Entry) Show() {}\n',
                                               encoding='utf-8')
        signature = 'func read() bool'
        first = bead(files=[{'path': path, 'action': 'create'} for path in
                            ('pkg/new.go', 'other/no_read.go', 'pkg/notes.txt')],
                     produces=[{'package': 'pkg', 'declaration': signature}])
        middle = bead('B2', 'middle.go', needs=['B1'])
        last = bead('B3', 'last.go', needs=['B2'], consumes=[{'from': 'B1', 'package': 'pkg', 'declaration': signature}],
                    reads=[{'path': 'base.go', 'symbols': ['Entry', 'Entry.Show']},
                           {'path': 'pkg/new.go', 'symbols': ['read']},
                           {'path': 'pkg/notes.txt', 'symbols': []}])
        self.accept(self.draft(last, middle, first))
        for change, reason in (
            ({'needs': [], 'reads': []}, 'B1 is not an ancestor'),
            ({'needs': [], 'consumes': []}, 'reads path does not exist in base or an ancestor'),
            ({'consumes': [{**last['consumes'][0], 'declaration': 'func read( ) bool'}]}, 'does not match produces'),
            ({'consumes': [{**last['consumes'][0], 'package': 'other'}]}, 'does not match produces'),
            ({'reads': [{'path': 'other/no_read.go', 'symbols': ['read']}]}, 'unknown reads symbol'),
            ({'reads': [{'path': 'pkg/notes.txt', 'symbols': ['read']}]}, 'reads symbols require a .go path'),
            ({'reads': [{'path': 'base.go', 'symbols': ['Entry.Missing']}]}, 'unknown reads symbol'),
            ({'reads': [{'path': 'base.go', 'symbols': ['read']}]}, 'unknown reads symbol'),
            ({'reads': [{'path': 'absent.go', 'symbols': []}]}, 'reads path does not exist'),
        ):
            with self.subTest(change=change):
                self.reject(self.draft(first, middle, {**last, **change}), 'B3', reason)
        self.reject(self.draft({**first, 'produces': [{'package': '.', 'declaration': 'func ()'}]}),
                    'B1', 'invalid Go declaration')
        self.reject(self.draft(first, middle, {**last, 'consumes': [{**last['consumes'][0],
                    'declaration': signature + '\nfunc extra()'}]}), 'B3', 'invalid Go declaration')

    def test_pack_marks_produced_symbols_used_by_an_ancestor_read(self):
        first = bead(produces=[{'package': '.', 'declaration': 'func read() bool'}])
        second = bead('B2', 'other.go', needs=['B1'], reads=[{'path': 'new.go', 'symbols': ['read']}])
        output = self.work / 'packs'
        self.accept(self.draft(first, second))
        result = self.run_plan(self.draft(first, second), '--output', str(output), script='render_packs.py')
        self.assertEqual(result.returncode, 0, result.stderr)
        pack = json.loads((output / 'B1.implementer.json').read_text(encoding='utf-8'))
        self.assertIn('public-interface', pack['risk']['flags'])

    def test_f11_risk_flags(self):
        sys.path.insert(0, str(PLANNER))
        self.addCleanup(sys.path.remove, str(PLANNER))
        from scope import risk

        for path, flag in (('.env', 'secrets-env'), ('compose.yaml', 'ci-infra'),
                           ('compose-dev.yaml', 'ci-infra'), ('Makefile', 'ci-infra'),
                           ('go.mod', 'dependencies'), ('token.go', 'secrets-env'),
                           ('password.go', 'secrets-env'), ('oauth.go', 'auth'), ('userAuth.go', 'auth'),
                           ('ratelimit.go', 'rate-limiting'), ('rateLimiter.go', 'rate-limiting'),
                           ('securityHeaders.go', 'security'), ('db/schema.go', 'migrations'),
                           ('cursor-guard', 'factory-controls'), ('.unknown', 'top-level-dotfile')):
            with self.subTest(path=path):
                checked = risk([path], False)
                self.assertIn(flag, checked['flags'])
                self.assertNotEqual(checked['tier'], 'routine')
        self.assertEqual(risk(['package/tokenizer.go'], False), {'tier': 'routine', 'flags': []})

    def test_pack_roles_verbatim_requirements_and_approved_flags(self):
        first = bead(path='go.mod', protected_path_flags=['dependencies'],
                     red={'tests': ['TestRecord'], 'missing_symbols': ['newRecord']}, cli_changes=[['--record']],
                     produces=[{'package': '.', 'declaration': 'func newRecord()'}])
        second = bead('B2', 'src.go', needs=['B1'],
                      consumes=[{'from': 'B1', **first['produces'][0]}])
        self.spec.write_bytes(b'- **R1.** Print `record`.\r\n  This is verbatim.\r\n')
        output = self.work / 'packs'
        self.reject(self.draft(first, second), 'B1', 'protected path', 'go.mod',
                    args=('--output', str(output)), script='render_packs.py')
        self.assertFalse(output.exists())
        ordered = self.draft(second, first)
        approvals = self.approvals_path({'B1': ['dependencies']}, ordered)
        result = self.run_plan(ordered, '--approvals', str(approvals), '--output', str(output),
                               script='render_packs.py')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(p.name for p in output.iterdir()), [
            'B1.implementer.json', 'B1.test-author.json', 'B2.implementer.json', 'B2.test-author.json'])
        for role, editable in (('implementer', ['go.mod']), ('test-author', ['b1_test.go'])):
            pack = json.loads((output / f'B1.{role}.json').read_text(encoding='utf-8'))
            self.assertEqual(pack['role'], role)
            self.assertEqual(pack['plan_sha256'], hashlib.sha256(self.plan.read_bytes()).hexdigest())
            self.assertEqual(pack['requirements'], [{'id': 'R1', 'text': 'Print `record`.\r\n  This is verbatim.'}])
            self.assertEqual(pack['criteria'], first['criteria'])
            self.assertEqual(pack['may_edit'], editable)
            self.assertEqual(pack['red'], first['red'])
            self.assertEqual(pack['interfaces']['must_provide'], first['produces'])
            self.assertEqual(pack['cli_changes'], [['--record']])
            self.assertEqual(pack['protected_path_flags'], ['dependencies'])
            self.assertIn('public-interface', pack['risk']['flags'])
            self.assertNotIn('excerpts', pack)
        pack = json.loads((output / 'B2.implementer.json').read_text(encoding='utf-8'))
        self.assertEqual(pack['interfaces']['available'], second['consumes'])
        self.assertEqual(pack['protected_path_flags'], [])
        self.assertNotIn('public-interface', pack['risk']['flags'])

    def test_pack_size_at_limit_and_over_by_one_byte(self):
        for role, files, test_files in (
            ('implementer', [{'path': 'long_implementation.go', 'action': 'create'}], ['b1_test.go']),
            ('test-author', [{'path': 'new.go', 'action': 'create'}], ['long_test_author_test.go']),
        ):
            with self.subTest(role=role):
                limit = 32 * 1024
                first = bead(files=files, test_files=test_files,
                             keep=[f'{i:02} é' + 'x' * 596 for i in range(52)] + ['pad'])
                output = self.work / role
                result = self.run_plan(self.draft(first), '--output', str(output), script='render_packs.py')
                self.assertEqual(result.returncode, 0, result.stderr)
                path = output / f'B1.{role}.json'
                padding = limit - path.stat().st_size
                self.assertGreater(padding, 0)
                self.assertLessEqual(len(first['keep'][-1]) + padding + 1, 600)
                first['keep'][-1] += 'x' * padding
                self.accept(self.draft(first))
                output = self.work / f'{role}-limit'
                result = self.run_plan(self.draft(first), '--output', str(output), script='render_packs.py')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((output / path.name).stat().st_size, limit)
                first['keep'][-1] += 'x'
                self.reject(self.draft(first), f'B1: {role} context pack exceeds 32 KiB')
                output = self.work / f'{role}-over'
                self.reject(self.draft(first), f'B1: {role} context pack exceeds 32 KiB',
                            args=('--output', str(output)), script='render_packs.py')
                self.assertFalse(output.exists())

    def catalog_draft(self):
        self.spec = PLANNER / 'specs' / 'catalog-batch-v1.md'
        return json.loads((PLANNER / 'catalog-batch-v2.json').read_text(encoding='utf-8'))

    def test_catalog_requires_approved_spec_bytes(self):
        draft = self.catalog_draft()
        spec = self.spec.read_bytes()
        self.spec = self.work / 'copied-spec.md'
        self.spec.write_bytes(spec)
        checkout = ROOT / 'pilot'
        self.accept(draft, checkout=checkout)
        for changed in (spec + b'\n', spec.replace(b'\n', b'\r\n'), spec.replace(b'v1\n', b'v2\n', 1)):
            with self.subTest(heading=changed.splitlines(keepends=True)[0], size=len(changed)):
                self.spec.write_bytes(changed)
                self.reject({**draft, 'spec_sha256': hashlib.sha256(changed).hexdigest()},
                            'Catalog spec does not match the approved version', checkout=checkout)

    def test_red_tests_refuse_test_main(self):
        first = bead(red={'tests': ['TestMainHelp'], 'missing_symbols': []})
        self.accept(self.draft(first))
        first['red']['tests'] = ['TestMain']
        self.reject(self.draft(first), 'B1: red.tests must not name TestMain')

    def test_red_tests_follow_go_test_name_rules(self):
        self.accept(self.draft(bead(red={'tests': ['Testʰ'], 'missing_symbols': []})))
        for name in ('Test', 'Testrecord', 'TestA\u0301', 'notTest', 'Test/bad'):
            with self.subTest(name=name):
                self.reject(self.draft(bead(red={'tests': [name], 'missing_symbols': []})),
                            'B1: red.tests must name Go test functions')

    def test_approvals_bind_to_plan_sha256(self):
        draft = self.draft(bead(path='go.mod', protected_path_flags=['dependencies']))
        approvals = self.approvals_path({'B1': ['dependencies']}, draft)
        self.accept(draft, '--approvals', str(approvals))
        changed = self.draft(bead(path='go.sum', protected_path_flags=['dependencies']))
        self.reject(changed, 'approvals plan_sha256 does not match the plan', args=('--approvals', str(approvals)))
        bare = self.work / 'bare.json'
        bare.write_text('{"B1":["dependencies"]}', encoding='utf-8')
        self.reject(draft, 'approvals must include plan_sha256', args=('--approvals', str(bare)))

    def test_catalog_schema2_bounds_and_new_unique_root_tests(self):
        draft = self.catalog_draft()
        checkout = ROOT / 'pilot'
        checked = self.accept(draft, checkout=checkout)
        self.assertEqual([item['cli_changes'] for item in checked['beads']],
                         [[], [], [], [], [['--batch']], [['--help']]])
        five = copy.deepcopy(draft)
        help_bead = five['beads'].pop()
        cli_bead = five['beads'][-1]
        cli_bead['title'] = 'Route batch and help invocations'
        cli_bead['criteria'].extend(help_bead['criteria'])
        cli_bead['red']['tests'].extend(help_bead['red']['tests'])
        cli_bead['cli_changes'].extend(help_bead['cli_changes'])
        self.assertEqual(len(self.accept(five, checkout=checkout)['beads']), 5)
        self.reject({**five, 'beads': five['beads'][1:]}, 'requires 5 to 8 beads', checkout=checkout)
        extra = [bead(f'C{i}', f'file{i}.go', red={'tests': [f'TestExtra{i}'], 'missing_symbols': []})
                 for i in range(7, 10)]
        self.accept({**draft, 'beads': draft['beads'] + extra[:2]}, checkout=checkout)
        self.reject({**draft, 'beads': draft['beads'] + extra}, 'requires 5 to 8 beads', checkout=checkout)
        for tests, reason in (([], 'exactly one new root-level'), (['x_test.go', 'y_test.go'], 'exactly one new root-level'),
                              (['pkg/x_test.go'], 'exactly one new root-level'), (['main_test.go'], 'test file exists in base'),
                              (['CATALOG_C2_test.go'], 'test file is shared')):
            with self.subTest(tests=tests):
                changed = copy.deepcopy(draft)
                changed['beads'][0]['test_files'] = tests
                self.reject(changed, reason, checkout=checkout)
        for name, reason in (('TestRun', 'red test name already exists in base'),
                             ('TestCatalogC2', 'red test name is shared')):
            with self.subTest(name=name):
                changed = copy.deepcopy(draft)
                changed['beads'][0]['red']['tests'] = [name]
                self.reject(changed, reason, checkout=checkout)
        approvals = self.approvals_path({'C1': ['dependencies']}, draft)
        self.reject(draft, 'Catalog does not allow protected path approvals',
                    args=('--approvals', str(approvals)), checkout=checkout)

    def test_catalog_requires_portable_test_filenames(self):
        draft = self.catalog_draft()
        checkout = ROOT / 'pilot'
        self.accept(draft, checkout=checkout)
        for name in ('_c1_test.go', '.c1_test.go', 'c1_windows_test.go', 'c1_wasm_test.go',
                     'c1_linux_amd64_test.go', 'c1_windows.extra_test.go'):
            with self.subTest(name=name):
                draft['beads'][0]['test_files'] = [name]
                self.reject(draft, 'C1: Catalog test filename must be portable', name, checkout=checkout)

    def test_catalog_cli_changes_only_exempt_standalone_batch_and_help(self):
        draft = self.catalog_draft()
        checkout = ROOT / 'pilot'
        self.accept(draft, checkout=checkout)
        for argv in (['AA-123'], [], ['--batch', 'extra'], ['--help', 'extra']):
            with self.subTest(argv=argv):
                draft['beads'][0]['cli_changes'] = [argv]
                self.reject(draft, 'C1: Catalog cli_changes allows only standalone --batch or --help',
                            checkout=checkout)


if __name__ == '__main__':
    unittest.main()
