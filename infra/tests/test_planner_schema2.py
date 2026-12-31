import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from benchmark import admit
from infra.planner import preflight, render_packs, runner, scope

ROOT = Path(__file__).resolve().parents[2]
PLANNER = ROOT / 'infra' / 'planner'
BASE = 'a' * 40
DEV = ROOT / 'benchmark' / 'dev'


def bead(id_='B1', path='new.go', **fields):
    return {
        'id': id_, 'title': 'Make records available', 'needs': [],
        'files': [{'path': path, 'action': 'create'}], 'test_files': [f'{id_.lower()}_test.go'],
        'criteria': [{'id': f'{id_}.1', 'requirements': ['R1'], 'given': 'a record', 'expect': 'one line'}],
        'red': {'tests': [f'TestRecord{id_}'], 'missing_symbols': []},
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

    def run_plan(self, draft, *args, script='preflight.py', checkout=None, include_spec=True, env=None, timeout=None):
        self.plan.write_text(json.dumps(draft), encoding='utf-8')
        spec_args = ['--spec', str(self.spec)] if include_spec else []
        return subprocess.run(
            [sys.executable, '-B', str(PLANNER / script), '--checkout', str(checkout or self.checkout),
             *spec_args, *args, str(self.plan)], capture_output=True, text=True, check=False, env=env,
            timeout=timeout,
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
        for changes, reason in (({'question': ' '}, 'question must be nonblank text'),
                                ({'choices': []}, 'question choices must not be empty'),
                                ({'answer': 'first'}, 'question: unknown fields: answer')):
            with self.subTest(changes=changes):
                self.reject({**blocked, 'questions': [{**blocked['questions'][0], **changes}]}, reason)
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
                     '  - **R2.** Nested list item.', '2) R2. Ordered list item.', '- **R2.**   ',
                     '- [ ] **R2.** Unchecked.', '**R2.** No bullet.', '### R2. Heading.',
                     'R2. No markers.', '> **R2.** Quoted.', '  - [x] **R2.** Indented checkbox.'):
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
        for line in ('Exit 3 when input is empty.', ' Exit 3 when input is empty.', '```text'):
            with self.subTest(line=line):
                self.spec.write_text(f'- **R1.** One.\n{line}\n', encoding='utf-8')
                self.reject(self.draft(bead()), 'spec line 2', 'R1', 'contiguous continuation lines')
        self.spec.write_text('- **R1.** One.\n- A note.\n# Appendix\n', encoding='utf-8')
        self.accept(self.draft(bead()))

    def test_spec_refuses_requirements_it_would_otherwise_drop(self):
        for line in ('- [R2] Two.', '- (R2) Two.', '| **R2.** | Two |', '- ~~R2.~~ Two.', '- <b>R2.</b> Two.',
                     '- \u200b**R2.** Two.', '- **r2.** Two.', '<a title="x>y"> R2 Two.', '<!-- a > b --> R2 Two.',
                     "- < <a title = 'x>y' id=\"<\"><b>R2.</b> Two.", '<a title="x> R2 Two.'):
            with self.subTest(line=line):
                self.spec.write_text(f'- **R1.** One.\n\n{line}\n', encoding='utf-8')
                self.reject(self.draft(bead()), 'spec line 3', 'malformed requirement')
        self.spec.write_bytes(b'# Spec\r- **R2.** Two.\n- **R1.** One.\n')
        self.reject(self.draft(bead()), 'spec line 1', 'bare CR line ending')
        self.spec.write_text('\ufeff- **R1.** One.\n- **R2.** Two.\n', encoding='utf-8')
        self.reject(self.draft(bead()), 'uncovered requirements: R2')
        second = bead('B2', 'other.go')
        second['criteria'][0]['requirements'] = ['R2']
        self.reject(self.draft(second), 'uncovered requirements: R1')
        self.accept(self.draft(bead(), second))
        self.spec.write_text('- **R1.** One.\r\n\r\nSee R1 and (R2).\r\n', encoding='utf-8', newline='')
        self.accept(self.draft(bead()))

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

    def test_schema2_refuses_case_aliases_and_duplicate_criteria(self):
        (self.checkout / 'base.go').write_text('package p\n', encoding='utf-8')
        first = bead()
        second = bead('B2', 'other.go')
        self.accept(self.draft(first, second))
        self.reject(self.draft(first, bead('b1', 'other.go', test_files=['other_test.go'])),
                    'duplicate bead ID (case alias): b1')
        self.reject(self.draft(bead(path='Base.go')), 'file path aliases base entry', 'Base.go')
        self.reject(self.draft(first, {**second, 'needs': ['B1'], 'files': [
            {'path': 'New.go', 'action': 'modify'},
        ]}), 'file path spelling differs from another bead', 'New.go')
        self.accept(self.draft(first, {**second, 'needs': ['B1'], 'test_files': ['b1_test.go']}))
        self.reject(self.draft(first, {**second, 'needs': ['B1'], 'test_files': ['B1_test.go']}),
                    'B2: file path spelling differs from another bead', 'B1_test.go')
        self.reject(self.draft({**first, 'criteria': first['criteria'] * 2}), 'duplicate criterion B1.1')

    def test_operator_inputs_are_not_in_implementation_scope(self):
        inputs = self.checkout / 'docs'
        inputs.mkdir()
        self.spec = Path(shutil.copy(self.spec, inputs / 'spec.md'))
        self.plan = inputs / 'plan.json'
        self.plan.write_text('{}', encoding='utf-8')
        approvals = inputs / 'approvals.json'
        approvals.write_text('{}', encoding='utf-8')
        output = self.work / 'packs'

        def draft(path):
            result = self.draft(bead(files=[{'path': path, 'action': 'modify'}]))
            body = {'plan_sha256': hashlib.sha256(json.dumps(result).encode('utf-8')).hexdigest()}
            approvals.write_text(json.dumps(body), encoding='utf-8')
            return result

        (self.checkout / 'spec.md').write_text('An unrelated file.\n', encoding='utf-8')
        args = ('--approvals', str(approvals))
        self.accept(draft('spec.md'), *args)
        for path in ('docs/spec.md', 'docs/plan.json', 'docs/approvals.json'):
            with self.subTest(path=path):
                reason = 'B1: file is an input to this check'
                self.reject(draft(path), reason, path, args=args)
                self.reject(draft(path), reason, path, script='render_packs.py',
                            args=(*args, '--output', str(output)))
                self.assertFalse(output.exists())
        link = self.work / 'link.md'
        link.symlink_to(self.spec)
        self.spec = link
        self.reject(draft('docs/spec.md'), 'B1: file is an input to this check')

    def test_copies_of_operator_inputs_are_not_in_implementation_scope(self):
        export = self.work / 'export'
        (self.checkout / 'spec.md').write_bytes(self.spec.read_bytes())
        (self.checkout / 'other.md').write_bytes(self.spec.read_bytes() + b'\n')
        shutil.copytree(self.checkout, export)
        self.spec = self.checkout / 'spec.md'
        modify = {path: self.draft(bead(files=[{'path': path, 'action': 'modify'}]))
                  for path in ('other.md', 'spec.md', 'plan.json')}
        (export / 'plan.json').write_text(json.dumps(modify['plan.json']), encoding='utf-8')
        self.accept(modify['other.md'], checkout=export)
        for path in ('spec.md', 'plan.json'):
            with self.subTest(path=path):
                self.reject(modify[path], 'B1: file is an input to this check', path, checkout=export)

    def test_schema2_commands_require_spec_and_new_output_directory(self):
        draft = self.draft(bead())
        self.accept(draft)
        self.reject(draft, 'schema 2 requires --spec', include_spec=False)
        output = self.work / 'packs'
        self.reject(draft, 'schema 2 requires --spec', include_spec=False,
                    script='render_packs.py', args=('--output', str(output)))
        self.assertFalse(output.exists())
        output.mkdir()
        existing = output / 'B1.implementer.json'
        existing.write_bytes(b'original')
        self.reject(draft, 'File exists', script='render_packs.py', args=('--output', str(output)))
        self.assertEqual(list(output.iterdir()), [existing])
        self.assertEqual(existing.read_bytes(), b'original')

    def test_protected_paths_always_refused(self):
        self.accept(self.draft(bead(path='pkg/agent.go')))
        for path in ('main_TEST.GO', 'pkg/testdata/notes.txt', '.GITATTRIBUTES', '.gitmodules',
                     '.gitignore', 'pkg/go.work.sum', 'vendor/example.go', '.cursor/rules/x.mdc',
                     '.cursorrules', 'pkg/.CURSORIGNORE', 'CLAUDE.local.md', '.agents/skills/x/SKILL.md',
                     'pkg/.Claude/skills/x/SKILL.md', '.codex/skills/x/SKILL.md', '.grok/skills/x/SKILL.md',
                     '.pi/agents/x.md', '.beads/config.yaml', '.gc/config.toml', 'AGENTS.md', 'CLAUDE.md', 'City/x.toml',
                     'profiles/x.json', 'proﬁles/x.json'):
            with self.subTest(path=path):
                self.reject(self.draft(bead(path=path)), 'B1', 'protected path', path)

    def test_test_files_under_protected_directories_are_refused(self):
        self.accept(self.draft(bead(test_files=['pkg/x_test.go'])))
        for path in ('pkg/CiTy/x_test.go', 'vendor/x_test.go', 'proﬁles/x_test.go', 'AGENTS.md/x_test.go',
                     'CLAUDE.local.md/x_test.go', 'pkg/GO.WORK.extra/x_test.go'):
            with self.subTest(path=path):
                self.reject(self.draft(bead(test_files=[path])), 'B1: protected path', path)
        granted = {'path': 'go.mod', 'protected_path_flags': ['dependencies']}
        for path in ('pkg/x_test.go', 'vendor/x_test.go'):
            with self.subTest(path=path, granted=True):
                draft = self.draft(bead(**granted, test_files=[path]))
                args = ('--approvals', str(self.approvals_path({'B1': ['dependencies']}, draft)))
                if path.startswith('vendor/'):
                    self.reject(draft, 'B1: protected path', path, args=args)
                else:
                    self.accept(draft, *args)

    def test_protected_test_path_reason_covers_agent_directories(self):
        # Preflight refuses dot directories earlier, because Go ignores them.
        for path in ('x_test.go', 'pkg/x_test.go', 'claude/x_test.go'):
            with self.subTest(path=path):
                self.assertIsNone(scope.protected_test_path_reason(path))
        for directory in ('.claude', 'pkg/.Claude', '.agents', '.codex', '.cursor', '.grok', '.pi'):
            with self.subTest(directory=directory):
                self.assertEqual(scope.protected_test_path_reason(f'{directory}/x_test.go'), 'protected path')

    def test_protected_paths_require_declared_and_approved_flags(self):
        for path in ('composer.yaml', 'decompose.yaml', 'gitleaks.toml', 'dockerignore'):
            self.accept(self.draft(bead(path=path)))
        for path, flag in (('GO.MOD', 'dependencies'), ('go.sum', 'dependencies'),
                           ('.GitHub/settings.yml', 'ci-infra'), ('.env.local', 'secrets-env'),
                           ('ops/compose.dev.yaml', 'ci-infra'), ('Dockerfile.dev', 'ci-infra'),
                           ('build/test.Dockerfile', 'ci-infra'), ('compose-dev.yaml', 'ci-infra'),
                           ('docker-compose-prod.yml', 'ci-infra'), ('rehearsal-compose.yaml', 'ci-infra'),
                           ('ops/compose_qualified.yaml', 'ci-infra'), ('Dockerfile-dev', 'ci-infra'),
                           ('Containerfile', 'ci-infra'), ('.dockerignore', 'ci-infra'),
                           ('build/api.dockerignore', 'ci-infra'), ('.semgrepignore', 'ci-infra'),
                           ('.trivyignore', 'ci-infra'), ('.TrivyIgnore.yaml', 'ci-infra'),
                           ('.gitleaks.toml', 'ci-infra'), ('.gitleaksignore', 'ci-infra'),
                           ('.coderabbit.yaml', 'ci-infra'), ('.shellcheckrc', 'ci-infra'),
                           ('Trivy.yaml', 'ci-infra'), ('trivy-secret.yaml', 'ci-infra')):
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

    def test_schema_example_passes_preflight(self):
        # The planner copies the example's shape, so it must not pair fields that preflight refuses together.
        example = json.loads((PLANNER / 'plan-schema.json').read_text(encoding='utf-8'))['beads']
        self.assertTrue(any(item['cli_changes'] for item in example))
        self.assertTrue(any(item['red']['missing_symbols'] for item in example))
        self.spec.write_text('# Spec\n\n- **R3.** Print `record`.\n', encoding='utf-8')
        (self.checkout / 'main.go').write_text('package main\n\nfunc main() {}\n', encoding='utf-8')
        first = bead(path='dir/name.go', criteria=[{**bead()['criteria'][0], 'requirements': ['R3']}], produces=[
            {'package': 'dir', 'declaration': declaration}
            for declaration in ('type Type struct{}', 'type Result struct{}', 'func Name(value Type) Result')])
        for item in example:  # The example names both actions, and its files exist by then.
            item['files'] = [{**entry, 'action': 'modify'} for entry in item['files']]
        self.assertEqual([item['id'] for item in self.accept(self.draft(first, *example))['beads']], ['B1', 'B2', 'B3'])

    def test_limits_and_exact_cli_changes(self):
        for field, good, bad, reason in (
            ('files', [{'path': f'{i}.go', 'action': 'create'} for i in range(3)], [], 'files must not be empty'),
            ('files', [{'path': f'{i}.go', 'action': 'create'} for i in range(3)],
             [{'path': f'{i}.go', 'action': 'create'} for i in range(4)], 'at most 3 files'),
            ('criteria', [{**bead()['criteria'][0], 'id': f'B1.{i}'} for i in range(8)],
             [{**bead()['criteria'][0], 'id': f'B1.{i}'} for i in range(9)], 'at most 8 criteria'),
            ('traps', ['a', 'b', 'c'], ['a', 'b', 'c', 'd'], 'at most 3 traps'),
            ('test_files', ['b1_test.go'], [], 'B1: test_files must not be empty'),
            ('red', {'tests': ['TestRecord'], 'missing_symbols': []}, {'tests': [], 'missing_symbols': []},
             'B1: red.tests must not be empty'),
            ('title', 'x' * 600, 'x' * 601, 'at most 600 characters'),
            ('title', '\U0001f600', '\ud83d', 'B1: title must be Unicode text'),
            ('cli_changes', [['two words', '']], ['--flag'], 'argument lists'),
            ('cli_changes', [[]], [['--flag'], []], 'B1: cli_changes allows one changed argument list per bead'),
            ('cli_changes', [['--flag']], [['--flag'], ['--flag']], 'one changed argument list per bead'),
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
        seven = [bead(f'B{i}', f'file{i}.go') for i in range(7)]
        self.accept(self.draft(*seven[:6]))
        self.reject(self.draft(*seven), 'requires 1 to 6 beads')

    def test_cli_change_and_missing_symbols_need_separate_beads(self):
        # The bead judge stubs a missing symbol at red, so the planned test fails whatever the command answers.
        produces = [{'package': '.', 'declaration': 'func newRecord()'}]
        red = {'tests': ['TestRecord'], 'missing_symbols': ['newRecord']}
        reason = 'a bead with cli_changes cannot have red.missing_symbols; put the command change in its own bead'
        self.accept(self.draft(bead(produces=produces, red=red)))
        self.accept(self.draft(bead(produces=produces, cli_changes=[['--record']])))
        self.reject(self.draft(bead(produces=produces, red=red, cli_changes=[['--record']])), f'B1: {reason}')
        # The Catalog plan with --batch folded into the bead that adds runBatch.
        folded = self.catalog_draft()
        records_bead, _, cli_bead, help_bead = folded['beads'][2:]
        records_bead['criteria'].extend(cli_bead['criteria'])
        records_bead['files'].extend(cli_bead['files'])
        records_bead['cli_changes'] = cli_bead['cli_changes']
        help_bead['needs'] = cli_bead['needs']
        folded['beads'].remove(cli_bead)
        self.reject(folded, f'C3: {reason}', checkout=ROOT / 'pilot')
        records_bead['red']['missing_symbols'] = []
        self.accept(folded, checkout=ROOT / 'pilot')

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
        self.reject(self.draft(first, middle, {**last, 'consumes': [{**last['consumes'][0],
                    'declaration': signature + ' { return true }'}]}), 'B3', 'must not have a body')
        self.reject(self.draft({**first, 'produces': [{**first['produces'][0], 'package': '../pkg'}]}),
                    'B1: produces.package must be a checkout-relative directory')
        (self.checkout / 'base.go').write_text('package p\nfunc (', encoding='utf-8')
        self.reject(self.draft(first, middle, last), 'B3: cannot parse reads path', 'base.go')

    def test_go_syntax_checker_failure_diagnostics(self):
        draft = self.draft(bead(produces=[{'package': '.', 'declaration': 'func Read()'}]))
        self.accept(draft)
        self.reject(draft, 'Go syntax checker unavailable', env={**os.environ, 'PATH': ''})
        requests = {'declaration': {'Declaration': 'func Read()'}}
        for error in (subprocess.TimeoutExpired('go', 60), subprocess.CalledProcessError(1, 'go')):
            with self.subTest(error=error), patch.object(preflight.subprocess, 'run', side_effect=error):
                # A host fault, not a fault in the plan: the planner runner must not spend its retry on it.
                with self.assertRaisesRegex(preflight.CheckUnavailable, 'Go syntax checker unavailable'):
                    preflight.parse_go(requests)
        failed = subprocess.CalledProcessError(1, 'go', stderr='failed to initialize build cache\n')
        with patch.object(preflight.subprocess, 'run', side_effect=failed):
            with self.assertRaisesRegex(preflight.CheckUnavailable,
                                        'exit status 1.*: failed to initialize build cache$'):
                preflight.parse_go(requests)
        malformed = subprocess.CompletedProcess(['go'], 0, stdout='not JSON')
        with patch.object(preflight.subprocess, 'run', return_value=malformed):
            with self.assertRaisesRegex(ValueError, 'Expecting value'):
                preflight.parse_go(requests)

    def test_produces_package_has_a_writable_go_file(self):
        item = {'package': 'internal/model', 'declaration': 'type Entry struct{}'}
        second = bead('B2', 'other.go', needs=['B1'], consumes=[{'from': 'B1', **item}])
        first = bead(produces=[item], files=[{'path': f'internal/model/{name}.go', 'action': 'create'}
                                             for name in ('entry', 'other')])
        self.accept(self.draft(first, second))
        first['files'][1]['path'] = 'internal/model/entry_windows.go'
        self.accept(self.draft(first, second))
        self.accept(self.draft(bead(path='internal/model/windows.go', produces=[item]), second))
        for path in ('new.go', 'internal/model/notes.txt', 'internal/model/_new.go', 'internal/model/.new.go',
                     'internal/model/a_windows.go', 'internal/model/a_linux_amd64.go'):
            with self.subTest(path=path):
                self.reject(self.draft(bead(path=path, produces=[item]), second),
                            'B1: produces package', 'internal/model', 'writable .go file')
        self.reject(self.draft(bead(produces=[{**item, 'package': 'internal\\model'}])),
                    'B1: produces package', 'writable .go file')

    def test_red_missing_symbols_must_be_produced_by_the_same_bead(self):
        (self.checkout / 'base.go').write_text('package p\nfunc Existing() {}\n', encoding='utf-8')
        first = bead(produces=[{'package': '.', 'declaration': 'func ProvidedByB1()'}])
        second = bead('B2', 'other.go', needs=['B1'], consumes=[{'from': 'B1', **first['produces'][0]}],
                      produces=[{'package': '.', 'declaration': 'func (*Entry) Show()'},
                                {'package': '.', 'declaration': 'var First, Second int'}],
                      red={'tests': ['TestShow'], 'missing_symbols': ['Entry.Show', 'First', 'Second']})
        self.accept(self.draft(first, second))
        for symbol in ('Entry.Sho', 'not an ident!', 'Existing', 'ProvidedByB1'):
            with self.subTest(symbol=symbol):
                changed = {**second, 'red': {**second['red'], 'missing_symbols': [symbol]}}
                self.reject(self.draft(first, changed), 'B2: red.missing_symbols', symbol, 'not produced')

    def test_produced_symbols_already_in_base_require_owning_the_file(self):
        (self.checkout / 'base.go').write_text(
            'package p\ntype Entry struct{}\nfunc (*Entry) Show() {}\nfunc Read() bool { return true }\n', encoding='utf-8')
        (self.checkout / 'base_test.go').write_text('package p\nfunc Helper() {}\n', encoding='utf-8')
        (self.checkout / '_ignored.go').write_text('not Go\n', encoding='utf-8')
        item = {'package': '.', 'declaration': 'func Read() error'}
        modify = [{'path': 'base.go', 'action': 'modify'}]
        consumer = bead('B2', 'other.go', needs=['B1'], consumes=[{'from': 'B1', **item}])
        self.accept(self.draft(bead(files=modify, produces=[item]), consumer))
        self.accept(self.draft(bead(path='pkg/new.go', produces=[{**item, 'package': 'pkg'}])))
        for symbol, declaration in (('Read', item['declaration']), ('Entry.Show', 'func (Entry) Show()')):
            with self.subTest(symbol=symbol):
                self.reject(self.draft(bead(produces=[{**item, 'declaration': declaration}])),
                            f"B1: produced symbol '{symbol}' is already declared in 'base.go'")
        red = {'tests': ['TestRead'], 'missing_symbols': ['Read']}
        self.reject(self.draft(bead(files=modify, produces=[item], red=red)),
                    "B1: red.missing_symbols names 'Read', which already exists in base")
        (self.checkout / 'base_windows.go').write_text('package p\nfunc Read() bool\n', encoding='utf-8')
        self.reject(self.draft(bead(files=modify, produces=[item])), "already declared in 'base_windows.go'")
        (self.checkout / 'base_windows.go').write_text('package p\nfunc (', encoding='utf-8')
        self.reject(self.draft(bead(files=modify, produces=[item])), "cannot parse base file 'base_windows.go'")

    def test_repeatable_go_names_do_not_collide(self):
        (self.checkout / 'base.go').write_text(
            'package p\ntype Entry struct{}\nfunc init() {}\nvar _ = 1\nfunc (Entry) init() {}\n', encoding='utf-8')
        items = [{'package': '.', 'declaration': declaration}
                 for declaration in ('func init()', 'var _ Reader', 'func (Entry) _()')]
        first = bead(produces=items + items[:1])
        self.accept(self.draft(first, bead('B2', 'other.go', produces=items)))
        self.reject(self.draft(bead(produces=[{'package': '.', 'declaration': 'func (Entry) init()'}])),
                    "B1: produced symbol 'Entry.init' is already declared in 'base.go'")
        self.reject(self.draft({**first, 'red': {'tests': ['TestInit'], 'missing_symbols': ['init']}}),
                    "B1: red.missing_symbols names 'init'")

    def test_red_missing_symbols_compare_base_symbols_per_package(self):
        (self.checkout / 'base.go').write_text('package p\nfunc Read() bool { return true }\n', encoding='utf-8')
        modify, create = {'path': 'base.go', 'action': 'modify'}, {'path': 'a/new.go', 'action': 'create'}
        existing = {'package': '.', 'declaration': 'func Read() error'}
        new = {**existing, 'package': 'a'}
        red = {'tests': ['TestRead'], 'missing_symbols': ['Read']}
        self.accept(self.draft(bead(files=[create], produces=[new], red=red)))
        for produces in ([existing, new], [new, existing]):
            with self.subTest(produces=produces):
                self.accept(self.draft(bead(files=[modify, create], produces=produces, red=red)))
        self.reject(self.draft(bead(files=[modify, create], produces=[existing], red=red)),
                    "B1: red.missing_symbols names 'Read', which already exists in base")

    def test_produced_symbols_in_base_tests_of_the_same_package_are_refused(self):
        (self.checkout / 'pkg').mkdir()
        base_test = self.checkout / 'pkg' / 'base_test.go'
        draft = self.draft(bead(path='pkg/new.go', produces=[{'package': 'pkg', 'declaration': 'func Helper()'}]))
        for package, source in (('p_test', 'func Helper() {}'), ('p', 'func Other() {}')):
            with self.subTest(package=package):
                base_test.write_text(f'package {package}\n{source}\n', encoding='utf-8')
                self.accept(draft)
        base_test.write_text('package p\nfunc Helper() {}\n', encoding='utf-8')
        self.reject(draft, "B1: produced symbol 'Helper' is already declared in 'pkg/base_test.go'")

    def test_reads_of_a_produced_symbol_require_an_ancestor_that_owns_the_file(self):
        (self.checkout / 'base.go').write_text('package p\n', encoding='utf-8')
        first = bead(produces=[{'package': '.', 'declaration': 'func Read()'}])
        second = bead('B2', 'other.go', needs=['B1'], reads=[{'path': 'new.go', 'symbols': ['Read']}])
        self.accept(self.draft(first, second))
        # B1 declares Read in this package but cannot write base.go.
        self.reject(self.draft(first, {**second, 'reads': [{'path': 'base.go', 'symbols': ['Read']}]}),
                    "B2: unknown reads symbol 'Read' in 'base.go'")

    def write_base(self, files):
        for path, text in files.items():
            (self.checkout / path).parent.mkdir(parents=True, exist_ok=True)
            (self.checkout / path).write_text(text, encoding='utf-8')

    def test_reads_may_name_another_file_of_the_same_package(self):
        self.write_base({'base.go': 'package p\ntype Entry int\n', 'other.go': 'package p\nfunc Moved() {}\n',
                         'other_windows.go': 'package p\nfunc Windows() {}\n',
                         'base_test.go': 'package p\nfunc helper() {}\n', 'pkg/far.go': 'package p\nfunc Far() {}\n'})

        def plan(path, symbol):
            return self.draft(bead(reads=[{'path': path, 'symbols': [symbol]}]))
        for path, symbol in (('base.go', 'Entry'), ('base.go', 'Moved'), ('base_test.go', 'helper'),
                             ('other_windows.go', 'Windows')):
            self.accept(plan(path, symbol))
        # Another platform or test file can't stand in, and a test symbol must be in its file.
        for path, symbol in (('base.go', 'Windows'), ('base.go', 'helper'), ('base_test.go', 'Moved')):
            with self.subTest(path=path, symbol=symbol):
                self.reject(plan(path, symbol), f"B1: unknown reads symbol '{symbol}' in '{path}'")
        # Nor can another directory, also when the plan reads files there.
        self.reject(self.draft(bead(reads=[{'path': 'pkg/far.go', 'symbols': ['Far']}, {'path': 'base.go', 'symbols': ['Far']}])),
                    "B1: unknown reads symbol 'Far' in 'base.go'")

    def test_each_reads_symbol_needs_its_own_owner(self):
        self.write_base({'base.go': 'package p\n', 'other.go': 'package p\nfunc Moved() {}\n'})
        first = bead(files=[{'path': 'other.go', 'action': 'modify'}],
                     produces=[{'package': '.', 'declaration': 'func Read()'}, {'package': '.', 'declaration': 'func Moved() error'}])

        def plan(*symbols):
            return self.draft(first, bead('B2', 'last.go', needs=['B1'], reads=[{'path': 'base.go', 'symbols': list(symbols)}]))
        # B1 owns other.go, where Moved is, but Read is new, so only B1's own file can be named for it.
        for symbols in (['Read'], ['Read', 'Moved'], ['Moved', 'Read']):
            with self.subTest(symbols=symbols):
                self.reject(plan(*symbols), "B2: unknown reads symbol 'Read' in 'base.go'")
        draft = plan('Moved')
        _, packs, _ = preflight.preflight_schema2(draft, self.checkout, self.spec.read_bytes(), plan_sha256='0' * 64)
        self.assertIn('public-interface', json.loads(packs['B1.implementer.json'])['risk']['flags'])

    def test_every_unknown_reads_symbol_is_reported_at_once(self):
        self.write_base({
            'base.go': 'package p\ntype Entry struct{ Field, Kind int }\nfunc (Entry) Show() {}\n',
            'pkg/moved.go': 'package pkg\nfunc Moved() {}\nfunc (T) Moved() {}\ntype T int\ntype Kind int\ntype Entry int\n',
            'testdata/hidden.go': 'package hidden\nfunc Hidden() {}\n',
            **{f'q{number}/many.go': 'package q\nfunc Many() {}\n' for number in range(4)}})
        first = bead(files=[{'path': path, 'action': 'create'} for path in ('new.go', 'pkg/new.go')],
                     produces=[{'package': '.', 'declaration': 'func Read()'}],
                     reads=[{'path': 'base.go', 'symbols': ['Entry.Kind', 'Entry', 'Show']},
                            {'path': 'pkg/moved.go', 'symbols': ['Show']}, {'path': 'base.go', 'symbols': ['Read', 'Many']}])
        second = bead('B2', 'other.go', needs=['B1'],
                      reads=[{'path': 'base.go', 'symbols': ['Moved', 'Hidden', 'Show']}, {'path': 'pkg/moved.go', 'symbols': ['Read']}])
        nowhere = 'no base file or needed bead declares it; for a struct field, name the struct that has it'
        result = self.run_plan(self.draft(first, second))
        self.assertEqual((result.returncode, result.stderr), (2, (
            "preflight: B1: unknown reads symbols 'Entry.Kind', 'Show', 'Read', 'Many' in 'base.go'; "
            "B1: unknown reads symbol 'Show' in 'pkg/moved.go'; "
            "B2: unknown reads symbols 'Moved', 'Hidden', 'Show' in 'base.go'; "
            "B2: unknown reads symbol 'Read' in 'pkg/moved.go'. Hints: "
            "'Entry.Kind': for a struct field, name the struct: the base declares 'Entry' in 'base.go'; "
            "'Show': the base declares 'Entry.Show' in 'base.go'; "
            # B1 doesn't need itself, so its own symbol is unknown to it.
            f"'Read': {nowhere}; "
            "'Many': the base declares 'Many' in 'q0/many.go', the base declares 'Many' in 'q1/many.go', "
            "the base declares 'Many' in 'q2/many.go'; "
            "'Moved': the base declares 'Moved' in 'pkg/moved.go'; "
            f"'Hidden': {nowhere}; "
            # B1's file in pkg can't hold it, because B1 produces it in the root package.
            "'Read': B1 produces 'Read' in 'new.go'\n")))

    def test_hint_for_a_produced_symbol_names_a_file_that_can_hold_it(self):
        self.write_base({'base.go': 'package p\n'})
        first = bead(files=[{'path': path, 'action': 'create'} for path in ('new.go', 'new_linux.go', 'notes.txt')],
                     produces=[{'package': '.', 'declaration': 'func Read()'}])

        def plan(path):
            return self.draft(first, bead('B2', 'other.go', needs=['B1'], reads=[{'path': path, 'symbols': ['Read']}]))
        self.reject(plan('base.go'), "in 'base.go'. Hints: 'Read': B1 produces 'Read' in 'new.go'\n")
        self.accept(plan('new.go'))

    def test_unknown_reads_fit_the_retry(self):
        def message(count, length):
            unknown = {(f'B{number}', f'store/file{number}.go'):
                       [f'Name{number}{index}'.ljust(length, 'x') for index in range(count)] for number in range(5)}
            return unknown, preflight.unknown_reads_error(unknown, {f'B{number}': [] for number in range(5)})
        for count, length, hints in ((2, 8, 10), (8, 8, None), (8, 88, 0)):
            with self.subTest(count=count, length=length):
                unknown, text = message(count, length)
                self.assertLessEqual(len(text), runner.RETRY_ERROR_LIMIT)
                listed = text.split('. Hints: ')[0]
                for (bead_id, path), symbols in unknown.items():
                    self.assertIn(f'{bead_id}: unknown reads symbols {", ".join(map(repr, symbols))} in {path!r}', listed)
                # Hints fill what is left, and none is cut short.
                self.assertTrue(text.endswith(' in ' + repr('store/file4.go') if hints == 0 else 'name the struct that has it'))
                if hints is None:
                    self.assertTrue(0 < text.count('no base file') < 40)
                else:
                    self.assertEqual(text.count('no base file'), hints)
        _, text = message(8, 120)
        self.assertLessEqual(len(text), runner.RETRY_ERROR_LIMIT)
        self.assertTrue(text.startswith('40 unknown reads symbols, too many to list in full: check every one. B0: unknown'))

    def test_catalog_refuses_redeclaring_a_seed_symbol(self):
        draft = self.catalog_draft()
        self.accept(draft, checkout=ROOT / 'pilot')
        draft['beads'][1]['produces'].append(
            {'package': '.', 'declaration': 'func run(args []string, out, errOut io.Writer) int'})
        self.reject(draft, "C2: produced symbol 'run' is already declared in 'main.go', which this bead does not own",
                    checkout=ROOT / 'pilot')
        # Owning the file does not help a Catalog bead: the seed's tests call run as declared, whatever the new shape.
        for declaration in ('func run(args []string, out, errOut io.Writer) int',
                            'func run(args []string, input io.Reader, out, errOut io.Writer) int'):
            with self.subTest(declaration=declaration):
                draft = self.catalog_draft()
                draft['beads'][4]['produces'].append({'package': '.', 'declaration': declaration})
                self.reject(draft, "C5: produced symbol 'run' is already declared in 'main.go'; a Catalog bead cannot "
                            'declare it again, so name it under reads', checkout=ROOT / 'pilot')

    def test_catalog_missing_symbols_need_a_package_that_exists_before_the_bead(self):
        # Go reports a missing import and never the missing name, so the bead judge could pass no test of such a bead.
        # Other plans keep the rule they had: their tests may sit in the new package and import nothing.
        item = {'package': 'new', 'declaration': 'func Count() int'}
        self.accept(self.draft(bead(path='new/count.go', produces=[item],
                                    red={'tests': ['TestCount'], 'missing_symbols': ['Count']})))

        def plan(creator, path='internal/tally/tally.go', missing=('Count',)):
            draft = self.catalog_draft()
            second = draft['beads'][1]
            draft['beads'][creator]['files'].append({'path': path, 'action': 'create'})
            if creator != 1:
                second['needs'].append(draft['beads'][creator]['id'])
                second['files'].append({'path': 'internal/tally/tally.go', 'action': 'modify' if path.endswith('/tally.go') else 'create'})
            second['produces'].append({'package': 'internal/tally', 'declaration': 'func Count() int'})
            second['red']['missing_symbols'] += missing
            return draft
        reason = ("C2: red.missing_symbols names a symbol of package 'internal/tally', which has no Go file before "
                  'this bead; create the package in an earlier bead')
        self.reject(plan(1), reason, checkout=ROOT / 'pilot')
        # A file of an ancestor that is no Go file does not make the package.
        self.reject(plan(0, 'internal/tally/notes.txt'), reason, checkout=ROOT / 'pilot')
        # Catalog now keeps all code in the root package, so the plans this rule used to accept are refused too.
        outside = "Catalog code stays in the root package, so the plan cannot have 'internal/tally/tally.go'"
        self.reject(plan(0), f'C1: {outside}', checkout=ROOT / 'pilot')
        self.reject(plan(1, missing=()), f'C2: {outside}', checkout=ROOT / 'pilot')

    def test_catalog_refuses_the_beads_its_judge_cannot_judge(self):
        # Other plans keep every one of these shapes: the judge reads only Catalog plans.
        (self.checkout / 'pkg').mkdir()
        self.accept(self.draft(bead(path='pkg/caf\u00e9 new.go', produces=[
            {'package': 'pkg', 'declaration': item} for item in ('func init()', 'var _ int', 'const Size = 1 << 20',
                                                                 'func caf\u00e9()', 'func Count() int', 'const Width int = 4',
                                                                 'type TestCaf\u00e9 struct{}')],
            red={'tests': ['TestCaf\u00e9', 'TestCount'], 'missing_symbols': ['Count']})))
        self.accept(self.draft(bead(path='pkg/_new.go')))

        # Each of these plans was accepted, and then no commit for the bead could pass red or green.
        def plan(produces=(), missing=(), tests=None, test_file=None, path=None, bead=1):
            draft = self.catalog_draft()
            changed = draft['beads'][bead]
            changed['produces'] += [{'package': '.', 'declaration': item} for item in produces]
            changed['red']['missing_symbols'] += missing
            if tests:
                changed['red']['tests'] = tests
            if test_file:
                changed['test_files'] = [test_file]
            if path:
                changed['files'].append({'path': path, 'action': 'create'})
            return draft
        plain = ' is not printable ASCII without spaces, as a Catalog path, test name or produced name must be'
        outside = 'C2: Catalog code stays in the root package, so the plan cannot have '
        unchecked = ', which the bead judge has no way to check'
        zero = '; state the type of a variable, and give a constant a literal value'
        ignored = 'C2: Go ignores a file whose name begins with "_" or ".", so the plan cannot have '
        typed = ' from an untyped one; plan the constant without a type'
        test = ', which is the name of a planned test'
        for name, draft, reason in (
            ('directory', plan(path='internal/record-parser/parser.go'), f"{outside}'internal/record-parser/parser.go'"),
            ('directory-go-skips', plan(path='_extra/count.go'), f"{outside}'_extra/count.go'"),
            ('space-in-a-path', plan(path='record parser.go'), f"C2: 'record parser.go'{plain}"),
            ('space-in-the-test-path', plan(test_file='catalog c2_test.go'), f"C2: 'catalog c2_test.go'{plain}"),
            ('accent-in-a-path', plan(path='caf\u00e9.go'), f"C2: 'caf\u00e9.go'{plain}"),
            # Red needs every planned test to fail, and one that covers only existing behavior passes.
            ('two-red-tests', plan(tests=['TestCatalogC2', 'TestRunUnchangedSingleCode']),
             'C2: red.tests must name exactly one test function in a Catalog bead, not 2. Name one test, and make every '
             'criterion a subtest of it, unchanged behavior included, so that it fails while any new behavior is missing'),
            ('accent-in-a-test-name', plan(tests=['TestCaf\u00e9']), f"C2: 'TestCaf\u00e9'{plain}"),
            ('accent-in-a-produced-name', plan(['func caf\u00e9() int'], ['caf\u00e9']), f"C2: 'caf\u00e9'{plain}"),
            ('init', plan(['func init()']), f"C2: produces cannot declare 'init'{unchecked}"),
            ('blank-function', plan(['func _()']), f"C2: produces cannot declare '_'{unchecked}"),
            ('blank-variable', plan(['var _ int'], bead=3), f"C4: produces cannot declare '_'{unchecked}"),
            ('blank-method', plan(['func (t Tally) _()']), f"C2: produces cannot declare 'Tally._'{unchecked}"),
            ('computed-constant', plan(['const MaxRecordSize = 1 << 20'], ['MaxRecordSize']),
             f"C2: the bead judge can write no zero value of 'const MaxRecordSize = 1 << 20'{zero}"),
            ('computed-variable', plan(['var errStream = errors.New("stream failed")'], ['errStream']),
             'C2: the bead judge can write no zero value of'),
            ('constant-without-a-value', plan(['const (\n\tFirst = 0\n\tSecond\n)'], ['First', 'Second']),
             'C2: the bead judge can write no zero value of'),
            ('unlisted-type', plan(['type Tally struct { Count int }', 'func (t *Tally) Add(code string) int'], ['Tally.Add']),
             "C2: red.missing_symbols must list every new produced symbol or none, and it omits 'Tally'"),
            ('file-go-ignores', plan(path='_a.go'), f"{ignored}'_a.go'"),
            ('hidden-file-go-ignores', plan(path='.a.go'), f"{ignored}'.a.go'"),
            # With an untyped Width, n := Width + 0.0 is a float64, so var _ int = n compiles only with the typed one.
            ('typed-constant', plan(['const Width int = 4'], ['Width']),
             f"C2: the bead judge cannot tell the typed constant in 'const Width int = 4'{typed}"),
            ('typed-constant-in-a-group', plan(['const (\n\tWidth = 4\n\tDepth int = 2\n)'], ['Width', 'Depth']),
             'C2: the bead judge cannot tell the typed constant in'),
            ('typed-constant-that-follows-iota', plan(['const (\n\tFirst int = iota\n\tSecond\n)'], ['First', 'Second']),
             'C2: the bead judge cannot tell the typed constant in'),
            # C1 passed with its test, and then the parent of C2 held the name that C2 was to declare.
            ('test-name-of-an-earlier-bead', plan(['type TestCatalogC1 struct{}'], ['TestCatalogC1']),
             f"C2: produces cannot declare 'TestCatalogC1'{test}"),
            ('test-name-of-a-later-bead', plan(['type TestCatalogC3 struct{}'], ['TestCatalogC3']),
             f"C2: produces cannot declare 'TestCatalogC3'{test}"),
            ('test-name-of-the-bead', plan(['var TestCatalogC4 int'], bead=3), f"C4: produces cannot declare 'TestCatalogC4'{test}"),
        ):
            with self.subTest(name):
                self.reject(draft, reason, checkout=ROOT / 'pilot')
        for name, draft in (
            ('file-that-is-not-go', plan(path='notes/records.txt')),
            ('stated-type-and-literals', plan(['var errStream error = errors.New("stream failed")', 'const Limit = 8',
                                               'const Floor = -(1)', 'var Strict = !false', 'var Width int = 4'],
                                              ['errStream', 'Limit', 'Floor', 'Strict', 'Width'])),
            ('file-go-builds', plan(path='a_.go')),
            ('file-that-is-not-go-and-begins-like-one-go-ignores', plan(path='_notes.txt')),
            ('name-like-a-test-name', plan(['type TestCatalogC9 struct{}'], ['TestCatalogC9'])),
            ('every-new-symbol-listed', plan(['type Tally struct { Count int }', 'func (t *Tally) Add(code string) int'],
                                             ['Tally', 'Tally.Add'])),
            ('no-symbol-listed', plan(['type Tally struct { Count int }'], bead=3)),
        ):
            with self.subTest(name):
                self.accept(draft, checkout=ROOT / 'pilot')

    def test_produces_refuses_duplicate_symbols_in_a_package(self):
        item = {'package': '.', 'declaration': 'func Read() bool'}
        other = {**item, 'declaration': 'func Read() error'}
        first = bead(produces=[item])
        second = bead('B2', 'other.go', produces=[other])
        consumer = bead('B3', 'consumer.go', needs=['B2'], consumes=[{'from': 'B1', **item}])
        self.accept(self.draft(first, {**second, 'produces': [], 'needs': ['B1']}, consumer))
        self.accept(self.draft(first, bead('B2', 'pkg/other.go', produces=[{**other, 'package': 'pkg'}])))
        self.reject(self.draft(first, second), 'B2: duplicate produced symbol', 'Read', 'B1')
        self.reject(self.draft(first, {**second, 'needs': ['B1']}, consumer),
                    'B2: duplicate produced symbol', 'Read', 'B1')
        self.reject(self.draft({**first, 'produces': [item, item]}), 'B1: duplicate produced symbol', 'Read')
        for one, two in (('Pkg', 'pkg'), ('caf\u00e9', 'cafe\u0301')):
            with self.subTest(directories=(one, two)):
                first = bead(path=f'{one}/a.go', produces=[{**item, 'package': one}])
                second = bead('B2', f'{two}/b.go', produces=[{**other, 'package': two}])
                self.accept(self.draft(first, {**second, 'produces': [
                    {'package': two, 'declaration': 'func Write()'}]}))
                self.reject(self.draft(first, second), 'B2: duplicate produced symbol', 'Read', 'B1')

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

    def test_pack_marks_changed_base_symbols_used_by_a_descendant_read(self):
        (self.checkout / 'base.go').write_text('package p\nfunc Read() bool { return true }\nfunc Other() {}\n',
                                               encoding='utf-8')
        first = bead(files=[{'path': 'base.go', 'action': 'modify'}],
                     produces=[{'package': '.', 'declaration': 'func Read() error'}])
        for symbol, flags in (('Read', ['public-interface']), ('Other', [])):
            with self.subTest(symbol=symbol):
                second = bead('B2', 'other.go', needs=['B1'], reads=[{'path': 'base.go', 'symbols': [symbol]}])
                output = self.work / symbol
                result = self.run_plan(self.draft(first, second), '--output', str(output), script='render_packs.py')
                self.assertEqual(result.returncode, 0, result.stderr)
                pack = json.loads((output / 'B1.implementer.json').read_text(encoding='utf-8'))
                self.assertEqual(pack['risk']['flags'], flags)

    def test_pack_roles_verbatim_requirements_and_approved_flags(self):
        first = bead(files=[{'path': name, 'action': 'create'} for name in ('go.mod', 'record.go')],
                     protected_path_flags=['dependencies'],
                     red={'tests': ['TestRecord'], 'missing_symbols': ['newRecord']},
                     produces=[{'package': '.', 'declaration': 'func newRecord()'}])
        second = bead('B2', 'src.go', needs=['B1'], cli_changes=[['--record']],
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
        for role, editable in (('implementer', ['go.mod', 'record.go']), ('test-author', ['b1_test.go'])):
            pack = json.loads((output / f'B1.{role}.json').read_text(encoding='utf-8'))
            self.assertEqual(pack['role'], role)
            self.assertEqual(pack['plan_sha256'], hashlib.sha256(self.plan.read_bytes()).hexdigest())
            self.assertEqual(pack['requirements'], [{'id': 'R1', 'text': 'Print `record`.\r\n  This is verbatim.'}])
            self.assertEqual(pack['criteria'], first['criteria'])
            self.assertEqual(pack['may_edit'], editable)
            self.assertEqual(pack['red'], first['red'])
            self.assertEqual(pack['interfaces']['must_provide'], first['produces'])
            self.assertEqual(pack['cli_changes'], [])
            self.assertEqual(pack['protected_path_flags'], ['dependencies'])
            self.assertIn('public-interface', pack['risk']['flags'])
            self.assertIn('dependencies', pack['risk']['flags'])
            self.assertNotIn('excerpts', pack)
        pack = json.loads((output / 'B2.implementer.json').read_text(encoding='utf-8'))
        self.assertEqual(pack['interfaces']['available'], second['consumes'])
        self.assertEqual(pack['cli_changes'], [['--record']])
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

    def test_render_pack_write_failure_leaves_no_output_and_allows_retry(self):
        output = self.work / 'packs'
        packs = {'first.json': b'first', 'second.json': b'second'}
        original_open = Path.open

        def fail_second_write(path, *args, **kwargs):
            if path.name == 'second.json':
                self.assertEqual((path.parent / 'first.json').read_bytes(), packs['first.json'])
                self.assertFalse(output.exists())
                raise OSError('simulated write failure')
            return original_open(path, *args, **kwargs)

        original_entries = set(self.work.iterdir())
        with patch.object(Path, 'open', fail_second_write):
            with self.assertRaisesRegex(OSError, 'simulated write failure'):
                render_packs.write_packs(output, packs)
        self.assertEqual(set(self.work.iterdir()), original_entries)
        with patch.object(Path, 'replace', side_effect=OSError('simulated publish failure')):
            with self.assertRaisesRegex(OSError, 'simulated publish failure'):
                render_packs.write_packs(output, packs)
        self.assertEqual(set(self.work.iterdir()), original_entries)
        render_packs.write_packs(output, packs)
        self.assertEqual({path.name: path.read_bytes() for path in output.iterdir()}, packs)

    def test_pack_filename_bounds_are_checked_before_writing(self):
        longest = 'B' + 'x' * 127
        output = self.work / 'packs'
        draft = self.draft(bead(longest))
        self.accept(draft)
        result = self.run_plan(draft, '--output', str(output), script='render_packs.py')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(path.name for path in output.iterdir()),
                         [f'{longest}.implementer.json', f'{longest}.test-author.json'])
        for length in (129, 239):
            with self.subTest(length=length):
                draft = self.draft(bead('B' + 'x' * (length - 1), test_files=['b1_test.go']))
                output = self.work / 'invalid-packs'
                self.reject(draft, 'bead ID must be at most 128 characters')
                self.reject(draft, 'bead ID must be at most 128 characters',
                            args=('--output', str(output)), script='render_packs.py')
                self.assertFalse(output.exists())

    def catalog_draft(self):
        self.spec = PLANNER / 'specs' / 'catalog-batch-v1.md'
        return json.loads((PLANNER / 'catalog-batch-v2.json').read_text(encoding='utf-8'))

    def test_the_live_hand_written_plan_is_accepted(self):
        self.spec = PLANNER / 'specs' / 'catalog-batch-v1.md'
        draft = json.loads((PLANNER / 'catalog-batch-v3.json').read_text(encoding='utf-8'))
        self.assertEqual([bead['id'] for bead in draft['beads']], ['C1', 'C2', 'C3', 'C4', 'C5'])
        self.accept(draft, checkout=ROOT / 'pilot')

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

    def test_catalog_seed_requires_frozen_spec_even_without_a_catalog_heading(self):
        draft = self.catalog_draft()
        spec = self.spec.read_bytes()
        self.spec = self.work / 'changed.md'
        checkout = ROOT / 'pilot'
        output = self.work / 'packs'
        for heading in (b'', b'# Other workload', b'## Catalog CLI batch v1'):
            with self.subTest(heading=heading):
                changed = spec.replace(b'# Catalog CLI batch v1', heading).replace(
                    b'Standard library only. `go.mod` is unchanged.', b'Any modules. `go.mod` may change.')
                self.spec.write_bytes(changed)
                modified = {**draft, 'spec_sha256': hashlib.sha256(changed).hexdigest()}
                reason = 'Catalog spec does not match the approved version'
                self.reject(modified, reason, checkout=checkout)
                self.reject(modified, reason, checkout=checkout, script='render_packs.py',
                            args=('--output', str(output)))
                self.assertFalse(output.exists())

    def test_catalog_seed_checkout_requires_frozen_spec_whatever_base_commit_says(self):
        draft = self.catalog_draft()
        changed = self.spec.read_bytes().replace(b'# Catalog CLI batch v1', b'# Other workload').replace(
            b'Standard library only. `go.mod` is unchanged.', b'Any modules. `go.mod` may change.')
        self.spec = self.work / 'changed.md'
        self.spec.write_bytes(changed)
        draft = {**draft, 'base_commit': BASE, 'spec_sha256': hashlib.sha256(changed).hexdigest()}
        for name in ('go.mod', 'main.go', 'main_test.go'):
            shutil.copy(ROOT / 'pilot' / name, self.checkout / name)
        (self.checkout / 'README.md').write_text('An extra file.\n', encoding='utf-8')
        output = self.work / 'packs'
        reason = 'Catalog spec does not match the approved version'
        for checkout in (ROOT / 'pilot', self.checkout):
            with self.subTest(checkout=checkout):
                self.reject(draft, reason, checkout=checkout)
                self.reject(draft, reason, checkout=checkout, script='render_packs.py',
                            args=('--output', str(output)))
                self.assertFalse(output.exists())
        with (self.checkout / 'main.go').open('a', encoding='utf-8') as source:
            source.write('// A different program.\n')
        self.accept(draft)

    def test_catalog_seed_check_precedes_requirement_and_blocked_checks(self):
        reason = 'Catalog spec does not match the approved version'
        self.spec.write_text('- **R1:** Colon.\n', encoding='utf-8')
        self.reject(self.draft(bead()), 'malformed requirement')
        self.reject(self.draft(bead(), base_commit=preflight.CATALOG_BASE), reason)
        self.spec.write_text('- **R1.** Print.\n', encoding='utf-8')
        blocked = self.draft(status='blocked', questions=[{
            'requirements': ['R1'], 'question': 'Which line?', 'choices': ['first', 'last'],
        }])
        self.accept(blocked)
        self.reject({**blocked, 'base_commit': preflight.CATALOG_BASE}, reason)

    def test_approved_catalog_spec_is_accepted_on_another_base(self):
        draft = self.catalog_draft()
        self.assertEqual(draft['base_commit'], preflight.CATALOG_BASE)
        self.accept({**draft, 'base_commit': BASE}, checkout=ROOT / 'pilot')

    def test_catalog_text_outside_headings_is_accepted(self):
        for text in ('# Catalog CLI batching', '# **Catalog CLI** batching', 'Catalog CLI batching\n===',
                     'Catalog CLI batch is a reference.', 'Catalog CLI batch\nv1 is a reference.',
                     '# ![](logo.png) Other workload', '<pre># Catalog CLI batching\n</pre>\n'):
            # The requirement bullet follows with no blank line.
            with self.subTest(text=text):
                self.spec.write_text(f'{text}\n- **R1.** Print.\n', encoding='utf-8')
                self.accept(self.draft(bead()))

    def test_catalog_headings_require_frozen_spec_on_other_bases(self):
        self.spec.write_text('# Other workload\n\nCatalog CLI batch is a reference.\n\n- **R1.** Print.\n',
                             encoding='utf-8')
        self.accept(self.draft(bead()))
        for heading in ('# Catalog CLI batch', '## Catalog CLI batch v1', '###### Catalog CLI batch',
                        '<!-- notes -->\n# Catalog CLI batch', '\ufeff# Catalog CLI batch',
                        'Catalog CLI batch v1\n====', 'catalog CLI batch\r\n----',
                        '# **Catalog CLI** batch v1', '## _Catalog_ `CLI` **batch**_v1_', '# Catalog CLI batch_v1',
                        '**Catalog CLI** batch\n---', 'Catalog CLI batch\nv1\n===', 'Catalog\nCLI batch\n===',
                        'Notes\r\r# Catalog CLI batch\r', 'Notes\r\rCatalog CLI batch\rv1\r===\r',
                        '```md\nexample\n```\n# Catalog CLI batch', '```md\n# Catalog CLI batch',
                        '- ```md\n  example\n  ```\n\n# Catalog CLI batch\n\n```\nexample\n```',
                        # Fail closed: a fenced heading still gets its requirements parsed.
                        '```md\n# Catalog CLI batch\n```', '~~~~md\n~~~\nCatalog CLI batch\n===\n~~~~',
                        '- ```md\n  # Catalog CLI batch\n  ```', '~~~md\n```md\n# Catalog CLI batch\n```\n~~~',
                        '# [Catalog](./catalog.md) CLI batch v1', '# Catalog <em>CLI</em> batch',
                        '> # Catalog CLI batch', '- # Catalog CLI batch', '> Catalog CLI batch\n> ===',
                        '>' * 25 + ' # Catalog CLI batch', '# [Catalog][c] CLI batch\n\n[c]: ./catalog.md',
                        '# [Catalog CLI batch][]\n\n[Catalog CLI batch]: ./catalog.md',
                        '# [Catalog] CLI batch\n\n[catalog]: ./catalog.md',
                        '# &#67;atalog CLI batch', '# Catalog&nbsp;CLI batch', '# Ｃatalog CLI batch',
                        '# ![Catalog *CLI*](./catalog.png) batch', '# ~~Catalog~~ CLI batch',
                        '# Catalog<br>CLI batch', 'Catalog\\\nCLI batch\n===',
                        '<div>\n# Catalog CLI batch\n</div>',
                        '<div>\n<section>\n```md\n# Catalog CLI batch\n```\n</section>\n</div>',
                        '<pre># Catalog CLI batch\n</pre>', '<pre>Catalog CLI batch\n===\n</pre>',
                        '<div title="a > b"><span>    # Catalog CLI batch</span></div>',
                        '<div>\nNotes\n<span># Catalog<br>CLI batch</span>\n</div>',
                        '<!-- # Catalog CLI batch -->', '<div>Notes\nCatalog CLI batch\n===\n</div>',
                        '# ![](logo.png) Catalog CLI batch',
                        '# Catalog\u200b CLI batch v1', '# Cat\u200dalog CLI\ufeff ba\u00adtch v1', '# \u2060Catalog CLI batch'):
            with self.subTest(heading=heading):
                self.spec.write_text(f'{heading}\n\n- **R1.** Print.\n', encoding='utf-8')
                self.reject(self.draft(bead()), 'Catalog spec does not match the approved version')

    def test_raw_html_headings_are_refused(self):
        for text in ('<header>Catalog CLI batch</header>', 'Use `<h1>` for titles.', 'Use <hr> or <h1x>.'):
            with self.subTest(text=text):
                self.spec.write_text(f'{text}\n\n- **R1.** Print.\n', encoding='utf-8')
                self.accept(self.draft(bead()))
        for text in ('<h1>Catalog</h1>\n<h1>CLI batch</h1>', '<h1>\n\nCatalog CLI batch\n\n</h1>',
                     '<div>\n<H2 class="title">Notes</H2>\n</div>', 'Notes <h6>here</h6>',
                     '```html\n<h1>Catalog CLI batch</h1>\n```'):
            with self.subTest(text=text):
                self.spec.write_text(f'{text}\n\n- **R1.** Print.\n', encoding='utf-8')
                self.reject(self.draft(bead()), 'spec must not contain raw HTML headings')

    def test_spec_is_refused_when_markdown_cannot_be_parsed(self):
        self.assertFalse(preflight.has_catalog_heading(b'# Other workload\n'))
        with patch.dict(sys.modules, {'markdown_it': None}):
            with self.assertRaisesRegex(ValueError, 'install infra/planner/requirements.txt'):
                preflight.has_catalog_heading(b'# Other workload\n')
        self.spec.write_text('>' * 5000 + ' Notes\n\n- **R1.** Print.\n', encoding='utf-8')
        self.reject(self.draft(bead()), 'spec Markdown is nested too deeply to check')

    def test_spec_is_refused_when_heading_scan_exceeds_its_budget(self):
        self.assertFalse(preflight.has_catalog_heading(b'<div>\n' * 100))
        self.assertFalse(preflight.has_catalog_heading(b'An ordinary line of prose.\n' * 10_000))
        self.spec.write_text('<div>\n' * 8000 + '\n- **R1.** Print.\n', encoding='utf-8')
        self.reject(self.draft(bead()), 'spec Markdown takes too much work to check')

    def test_red_tests_refuse_test_main(self):
        first = bead(red={'tests': ['TestMainHelp'], 'missing_symbols': []})
        self.accept(self.draft(first))
        first['red']['tests'] = ['TestMain']
        self.reject(self.draft(first), 'B1: red.tests must not name TestMain')

    def test_red_tests_follow_go_test_name_rules(self):
        self.accept(self.draft(bead(red={'tests': ['Test', 'Testʰ'], 'missing_symbols': []})))
        for name in ('Testrecord', 'Testé', 'TestA\u0301', 'notTest', 'Test/bad'):
            with self.subTest(name=name):
                self.reject(self.draft(bead(red={'tests': [name], 'missing_symbols': []})),
                            'B1: red.tests must name Go test functions')

    def test_red_test_names_are_new_and_unique_per_directory(self):
        (self.checkout / 'pkg').mkdir()
        (self.checkout / 'pkg' / 'base_test.go').write_text(
            'package p\nimport "testing"\nfunc TestExisting(t *testing.T) {}\n', encoding='utf-8')
        red = {'tests': ['TestShared'], 'missing_symbols': []}
        first = bead(red=red, test_files=['pkg/b1_test.go'])
        second = bead('B2', 'other.go', red=red, test_files=['other/b2_test.go'])
        self.accept(self.draft(first, second))
        self.reject(self.draft(first, {**second, 'test_files': ['other/b2_test.go', 'pkg/b2_test.go']}),
                    'B2: red test name is shared', 'TestShared')
        existing = {**red, 'tests': ['TestExisting']}
        self.accept(self.draft({**second, 'red': existing}))
        self.reject(self.draft({**first, 'red': existing}),
                    'B1: red test name already exists in base', 'TestExisting')

    def test_red_test_names_are_unique_across_directory_aliases(self):
        red = {'tests': ['TestRecord'], 'missing_symbols': []}
        for one, two in (('Pkg', 'pkg'), ('caf\u00e9', 'cafe\u0301')):
            with self.subTest(directories=(one, two)):
                first = bead(red=red, test_files=[f'{one}/a_test.go'])
                second = bead('B2', 'other.go', red=red, test_files=[f'{two}/b_test.go'])
                self.accept(self.draft(first, {**second, 'red': {**red, 'tests': ['TestOther']}}))
                self.reject(self.draft(first, second), 'B2: red test name is shared', 'TestRecord')
        self.accept(self.draft(bead(red=red, test_files=['Pkg/a_test.go', 'pkg/b_test.go'])))
        (self.checkout / 'pkg').mkdir()
        self.reject(self.draft(bead(test_files=['Pkg/a_test.go'])), 'B1: file path aliases base entry', 'Pkg/a_test.go')

    def test_test_filenames_are_not_ignored_by_go(self):
        self.accept(self.draft(bead(test_files=['pkg/record_test.go'])))
        for path in ('_hidden_test.go', '.hidden_test.go', 'pkg/testdata/record_test.go',
                     '_hidden/record_test.go', '.hidden/record_test.go'):
            with self.subTest(path=path):
                self.reject(self.draft(bead(test_files=[path])), 'Go ignores test path', path)

    def test_test_filenames_are_portable(self):
        self.accept(self.draft(bead(test_files=['pkg/windows_test.go'])))
        for path in ('a_windows_test.go', 'pkg/a_linux_amd64_test.go'):
            with self.subTest(path=path):
                self.reject(self.draft(bead(test_files=[path])), 'B1: test filename must be portable', path)

    def test_approvals_bind_to_plan_sha256(self):
        draft = self.draft(bead(path='go.mod', protected_path_flags=['dependencies']))
        approvals = self.approvals_path({'B1': ['dependencies']}, draft)
        self.accept(draft, '--approvals', str(approvals))
        changed = self.draft(bead(path='go.sum', protected_path_flags=['dependencies']))
        reordered = dict(reversed(draft.items()))
        output = self.work / 'packs'
        for other in (changed, reordered):
            with self.subTest(paths=other['beads'][0]['files']):
                reason = 'approvals plan_sha256 does not match the plan'
                args = ('--approvals', str(approvals))
                self.reject(other, reason, args=args)
                self.reject(other, reason, args=(*args, '--output', str(output)), script='render_packs.py')
                self.assertFalse(output.exists())
        bare = self.work / 'bare.json'
        bare.write_text('{"B1":["dependencies"]}', encoding='utf-8')
        self.reject(draft, 'approvals must include plan_sha256', args=('--approvals', str(bare)))

    def test_bead_id_cannot_be_the_approvals_digest_key(self):
        self.accept(self.draft(bead('plan_sha', test_files=['b1_test.go'])))
        self.reject(self.draft(bead('plan_sha256', test_files=['b1_test.go'])),
                    "bead ID 'plan_sha256' is reserved for the approvals digest")

    def test_approvals_refuse_invalid_objects_digests_and_blocked_plans(self):
        ready = self.draft(bead())
        blocked = self.draft(status='blocked', questions=[{
            'requirements': ['R1'], 'question': 'Which line?', 'choices': ['first', 'last'],
        }])
        approvals = self.approvals_path({}, ready)
        args = ('--approvals', str(approvals))
        self.accept(ready, *args)
        for body, reason in (([], 'approvals must be an object'),
                             ({'plan_sha256': 'wrong'}, 'plan_sha256 must be a 64-character lowercase hex digest')):
            with self.subTest(body=body):
                approvals.write_text(json.dumps(body), encoding='utf-8')
                self.reject(ready, reason, args=args)
        self.approvals_path({}, blocked)
        self.accept(blocked, *args)
        self.approvals_path({'B1': ['dependencies']}, blocked)
        self.reject(blocked, 'blocked plan must have at least one question, no beads and no approvals', args=args)

    def test_catalog_schema2_bounds_and_new_unique_root_tests(self):
        draft = self.catalog_draft()
        checkout = ROOT / 'pilot'
        checked = self.accept(draft, checkout=checkout)
        self.assertEqual([item['cli_changes'] for item in checked['beads']],
                         [[], [], [], [], [['--batch']], [['--help']]])
        self.accept(draft, '--min-beads', '6', '--max-beads', '6', checkout=checkout)
        for flag, limit in (('--min-beads', '4'), ('--max-beads', '9')):
            with self.subTest(flag=flag):
                self.reject(draft, 'Catalog limits must stay within 5 to 8', args=(flag, limit), checkout=checkout)
        five = copy.deepcopy(draft)
        errors_bead = five['beads'].pop(3)
        records_bead = five['beads'][2]
        records_bead['title'] = 'Validate batch records and report reader or writer errors'
        records_bead['criteria'].extend(errors_bead['criteria'])
        five['beads'][3]['needs'] = [records_bead['id']]
        self.assertEqual(len(self.accept(five, checkout=checkout)['beads']), 5)
        self.reject({**five, 'beads': five['beads'][1:]}, 'requires 5 to 8 beads', checkout=checkout)
        two_lists = copy.deepcopy(draft)
        help_bead = two_lists['beads'].pop()
        cli_bead = two_lists['beads'][-1]
        cli_bead['criteria'].extend(help_bead['criteria'])
        cli_bead['red']['tests'].extend(help_bead['red']['tests'])
        cli_bead['cli_changes'].extend(help_bead['cli_changes'])
        self.reject(two_lists, 'C5: cli_changes allows one changed argument list per bead', checkout=checkout)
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
        approvals = self.approvals_path({}, draft)
        self.accept(draft, '--approvals', str(approvals), checkout=checkout)
        draft['beads'][0]['files'].append({'path': 'Dockerfile', 'action': 'create'})
        draft['beads'][0]['protected_path_flags'] = ['ci-infra']
        approvals = self.approvals_path({'C1': ['ci-infra']}, draft)
        self.reject(draft, 'Catalog does not allow protected path approvals',
                    args=('--approvals', str(approvals)), checkout=checkout)

    def test_catalog_refuses_unparseable_base_test_file(self):
        draft = self.catalog_draft()
        for path in (ROOT / 'pilot').glob('*.go'):
            (self.checkout / path.name).write_bytes(path.read_bytes())
        self.accept(draft)
        (self.checkout / 'broken_test.go').write_text('package main\nfunc (', encoding='utf-8')
        self.reject(draft, "cannot parse base test file 'broken_test.go'")

    def test_catalog_refuses_symlinked_base_tests_that_go_ignores(self):
        draft = self.catalog_draft()
        for path in (ROOT / 'pilot').glob('*.go'):
            (self.checkout / path.name).write_bytes(path.read_bytes())
        outside = self.work / 'outside.go'
        outside.write_text('package main\n', encoding='utf-8')
        for name in ('_hidden_test.go', '.hidden_test.go'):
            with self.subTest(name=name):
                entry = self.checkout / name
                entry.write_text('Go does not parse this file.\n', encoding='utf-8')
                self.accept(draft)
                entry.unlink()
                entry.symlink_to(outside)
                self.reject(draft, 'base tests: symlink in file path', name)
                entry.unlink()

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

    def test_catalog_cli_changes_cover_requirements_on_the_declaring_bead(self):
        draft = self.catalog_draft()
        checkout = ROOT / 'pilot'
        self.accept(draft, checkout=checkout)
        for index, flag, requirement in ((4, '--batch', 'R6'), (5, '--help', 'R7')):
            with self.subTest(flag=flag):
                changed = copy.deepcopy(draft)
                changed['beads'][index].pop('cli_changes')
                self.reject(changed, 'Catalog cli_changes must declare', flag, checkout=checkout)
                changed = copy.deepcopy(draft)
                changed['beads'][0]['cli_changes'] = [[flag]]
                self.reject(changed, f'C1: Catalog cli_changes for {flag} must cover {requirement}', checkout=checkout)

    # From the plan of batch run-mKAHFUBk, whose --batch bead no implementation could pass.
    TEMPORARY = {'id': 'B4.6', 'requirements': ['R1', 'R6'], 'given': 'run is called with args ["--batch"]',
                 'expect': 'status 1, stdout empty, stderr invalid catalog code: expected AA-123 followed by a newline'}
    TEMPORARY_KEEP = '--batch as the only argument is still treated as a catalog code until the next bead.'

    def test_catalog_refuses_naming_a_later_option(self):
        checkout = ROOT / 'pilot'
        draft = self.catalog_draft()
        self.accept(draft, checkout=checkout)
        draft['beads'][3]['criteria'].append(self.TEMPORARY)
        draft['beads'][3]['keep'].append(self.TEMPORARY_KEEP)
        number = len(draft['beads'][3]['keep'])
        draft['beads'][0]['keep'] = ['Standalone --help is a catalog code.']
        # The planner gets one retry, so the refusal starts with the repair and names every entry.
        self.reject(draft, 'remove every mention of an argument list that a later bead changes from the beads before it',
                    '["--help"], which later bead C6 changes, is in C1 keep entry 1; '
                    f'["--batch"], which later bead C5 changes, is in C4 criterion B4.6, C4 keep entry {number}',
                    checkout=checkout)
        draft = self.catalog_draft()  # The bead that changes --batch, and the one after it, may state what it does.
        for item in draft['beads'][4:]:
            item['criteria'].append({**self.TEMPORARY, 'id': f'{item["id"]}.9'})
            item['keep'].append(self.TEMPORARY_KEEP)
        self.accept(draft, checkout=checkout)

    def test_later_option_wording(self):
        def refused(text, args, field):
            first = {'id': 'B1', 'cli_changes': [], 'keep': [], 'criteria': []}
            if field == 'keep':
                first['keep'] = [text]
            else:
                first['criteria'] = [{'id': 'B1.1', 'given': 'input', 'expect': 'result', field: text}]
            try:
                preflight.check_later_options([first, {'id': 'B2', 'cli_changes': [args], 'keep': [], 'criteria': []}])
            except ValueError as exc:
                self.assertIn('later bead B2', str(exc))
                return True
            return False

        batch, help_ = ['--batch'], ['--help']
        anywhere, named = {'given', 'expect', 'keep'}, {'given', 'keep'}  # The fields in which the text is refused.
        for text, args, fields in (
            # The exact list is refused in every field, whatever the sentence says about it.
            ('run(["--batch"]) exits 1', batch, anywhere), ('run([]string{ "--batch", }) exits 1', batch, anywhere),
            ("args ['--batch']", batch, anywhere), ('args [`--batch`]', batch, anywhere),
            ('args [“--batch”]', batch, anywhere), ('args [‘--batch’]', batch, anywhere),
            ('args ["list", "a b"]', ['list', 'a b'], anywhere), ('args ["say \\"hi\\""]', ['say "hi"'], anywhere),
            ('Any argument list other than []string{"--help"} or []string{"--batch"} behaves as today.', batch, anywhere),
            ('Any argument list other than []string{"--help"} or []string{"--batch"} behaves as today.', help_, anywhere),
            ('Every call is unchanged except run(["--batch"])', batch, anywhere),
            ('Any list other than the exact list ["--batch"] is a code', batch, anywhere),
            ('Any argument list other than ["--batch"] is a code', batch, anywhere),
            ('Every list exits 0 other than []string{"--batch"}, which exits 1', batch, anywhere),
            ('run is called with no arguments other than ["--batch"] and exits 1', batch, anywhere),
            ('run with nothing except ["--batch"] exits 1', batch, anywhere),
            ('No arguments other than ["--help"], ["--batch"] exits 1', batch, anywhere),
            ('Unless invoked with --help, run(["--batch"]) exits 1', batch, anywhere),
            ('Compare an invalid code other than ["--batch"] with ["--help"]', help_, anywhere),
            ('args ["--batch"] plus any extra argument prints usage and exits 2', batch, anywhere),
            ('except when args is ["--batch"]', batch, anywhere), ('args is not exactly ["--batch"]', batch, anywhere),
            ('neither ["--help"] nor ["--batch"]', batch, anywhere), ('other than ["--help"]/["--batch"]', batch, anywhere),
            ('args ["--batch","X"] or ["--batch"]', batch, anywhere),
            # Also inside another quoted text.
            ("args ['run([\"--batch\"])', 'run([\"X\"])']", batch, anywhere),
            ('args [`run([]string{"--batch"})`, "X"]', batch, anywhere),
            # The option by itself is refused in given and keep.
            ('args ["run(--batch)", "X"]', batch, named),
            ('["run(\'--batch\') exits 1", "run(\'X\') exits 0"]', batch, named),
            ('--batch as the only argument is still treated as a catalog code until the next bead.', batch, named),
            ('--batch and --help as the only argument still return 1', batch, named),
            ('As the only argument, --batch and --help still take the invalid-code path', help_, named),
            ('All invocations are unchanged except when --batch is the only argument', batch, named),
            ('For every flag other than --help, --batch alone exits 1', batch, named),
            ('Keep all argument lists other than the exact standalone --batch unchanged.', batch, named),
            ('Invoke with only --batch and --help', batch, named),
            ('Invoke with only --batch and one extra argument', batch, named), ('run is called with `--batch`.', batch, named),
            ('Extra arguments after --batch or --help exit 2', batch, named), ('usage: catalog-check [--batch]', batch, named),
            ('usage: catalog-check CODE\n       catalog-check --batch\n', batch, named), ('--batch/--help', batch, named),
            ('args ["--batch", CODE]', batch, named), ('args ["--batch","X"], then --batch', batch, named),
            ('args ["--batch extra"]', batch, named),
            # Longer quoted lists and other arguments are accepted.
            ('args ["--batch","AA-111"]', batch, set()), ('args []string{"X", "--batch"}', batch, set()),
            ('args ["--batch"]', ['--batch', 'X'], set()), ('--batch X exits 2', ['--batch', 'X'], set()),
            ('Invoking with only --batch.txt returns status 1.', batch, set()),
            ('--Batch, --batch-size, --batches, --batch=x, ---batch or -batch', batch, set()),
            ('args ["--Batch"] or ["--batch=1"] or ["-batch"] or ["--batches"]', batch, set()),
            ('list the records', ['list'], set()), ('a - b -- c', ['-'], set()), ('returns []', [], set()),
            ('Every single argument is a code', batch, set()),
        ):
            with self.subTest(text=text, args=args):
                self.assertEqual({field for field in anywhere if refused(text, args, field)}, fields)

    def test_later_option_check_is_fast_on_unfinished_lists(self):
        text = '["--batch"' + ' ' * 30_000  # Far over the length limit, to tell linear from quadratic time.
        started = time.monotonic()
        self.assertTrue(preflight.names_arguments(text, ['--batch'], True))
        self.assertFalse(preflight.names_arguments(text, ['--help'], True))
        self.assertLess(time.monotonic() - started, 1)

    def test_later_option_follows_dispatch_order(self):
        keep = ['args ["--flag"] exit 1']
        first, second = bead(keep=keep), bead('B2', 'other.go', cli_changes=[['--flag']])
        reason = '["--flag"], which later bead B2 changes, is in B1 keep entry 1'
        self.reject(self.draft(first, second), reason)
        self.reject(self.draft(second, first), reason)  # Unordered beads run by ID, not by their place in the plan.
        self.accept(self.draft({**first, 'needs': ['B2']}, second))
        self.accept(self.draft({**first, 'cli_changes': [['--flag']]}, second))
        self.accept(self.draft(first, {**second, 'cli_changes': [['--other']]}))

    def test_later_option_refusal_fits_the_retry(self):
        long = '\ud800' * preflight.MAX_TEXT  # The runner escapes each of these to six characters.
        flag = f'--{long}'[:preflight.MAX_TEXT]
        beads = [{'id': f'B{number}{"x" * preflight.MAX_TEXT}', 'cli_changes': [], 'keep': [flag] * 50,
                  'criteria': [{'id': long, 'given': flag, 'expect': ''}] * preflight.MAX_CRITERIA} for number in range(8)]
        beads.append({'id': 'C' * preflight.MAX_TEXT, 'cli_changes': [[flag]], 'criteria': [], 'keep': []})
        with self.assertRaises(ValueError) as caught:
            preflight.check_later_options(beads)
        sent = runner.UNSENDABLE.sub(lambda found: ascii(found[0])[1:-1], str(caught.exception))[:runner.RETRY_ERROR_LIMIT]
        self.assertTrue(sent.startswith('remove every mention'))
        self.assertIn('which later bead CCC', sent)
        self.assertIn(' criterion \\ud800', sent)
        self.assertLess(len(str(caught.exception)), 2000)

    # Run mode: a Catalog plan as before, or a stockroom plan that keeps to Catalog's bead rules.

    def make_stockroom(self):
        self.stockroom = self.work / 'stockroom'
        admit.make_tree(self.stockroom, [])

    def stockroom_draft(self, **fields):
        """A copy of D1's plan and spec, whose first bead has the given fields."""
        self.spec.write_bytes((DEV / 'D1' / 'spec.md').read_bytes())
        draft = json.loads((DEV / 'D1' / 'plan.json').read_text(encoding='utf-8'))
        draft['beads'][0].update(fields)
        return draft

    def test_run_mode_accepts_every_dev_plan_without_the_markdown_parser(self):
        for number in range(1, 10):
            task = DEV / f'D{number}'
            with self.subTest(task.name), patch.dict(sys.modules, {'markdown_it': None}):
                checkout = self.work / task.name
                admit.make_tree(checkout, [path for path in [task / 'seed.patch'] if path.exists()])
                draft, digest = preflight.read_plan(task / 'plan.json')
                spec = (task / 'spec.md').read_bytes()
                plan, packs, warnings = preflight.preflight_schema2(draft, checkout, spec, plan_sha256=digest, run_mode=True)
                self.assertEqual((len(packs), warnings), (2 * len(draft['beads']), []))
                with self.assertRaises(preflight.CheckUnavailable):
                    preflight.preflight_schema2(draft, checkout, spec, plan_sha256=digest)

    def test_run_mode_checks_catalog_plans_as_before(self):
        draft, checkout = self.catalog_draft(), ROOT / 'pilot'
        self.assertEqual(self.accept(draft, '--run-mode', checkout=checkout), self.accept(draft, checkout=checkout))
        self.reject({**draft, 'beads': draft['beads'][:4]}, 'requires 5 to 8 beads', args=('--run-mode',), checkout=checkout)
        draft['beads'][0]['red']['tests'].append('TestMore')
        self.reject(draft, 'exactly one test function in a Catalog bead', args=('--run-mode',), checkout=checkout)

    def test_run_mode_refuses_every_other_program(self):
        self.make_stockroom()

        def refused(reason, checkout, spec, **fields):
            self.spec.write_bytes(spec)
            self.reject(self.draft(bead(path='internal/cli/more.go'), **fields), reason, args=('--run-mode',), checkout=checkout)
        plain, titled = b'- **R1.** Print.\n', b'# Catalog CLI batch v1\n\n- **R1.** Print.\n'
        approved = 'Catalog spec does not match the approved version'
        other = "a run may change only Catalog or stockroom, and the base's go.mod is not stockroom's"
        for spec in (plain, titled):
            refused(approved, ROOT / 'pilot', spec)
            refused(approved, self.stockroom, spec, base_commit=preflight.CATALOG_BASE)
        # One changed seed file makes it another program.
        changed = self.work / 'changed'
        shutil.copytree(ROOT / 'pilot', changed)
        with (changed / 'main.go').open('a', encoding='utf-8') as source:
            source.write('// Changed.\n')
        refused(other, changed, titled)
        refused(other, changed, plain)
        refused(other, self.checkout, plain)  # There is no go.mod.
        module = self.stockroom / 'go.mod'
        content = module.read_bytes()
        module.write_bytes(content + b'\n')
        refused(other, self.stockroom, plain)
        module.unlink()
        outside = self.work / 'go.mod'
        outside.write_bytes(content)
        module.symlink_to(outside)
        refused(other, self.stockroom, plain)
        module.unlink()
        module.write_bytes(content)
        refused('a stockroom spec must not say "catalog"', self.stockroom, titled)
        # Outside run mode such a plan keeps the checks it had.
        self.spec.write_bytes(plain)
        self.accept(self.draft(bead(path='internal/cli/more.go')), checkout=changed)

    def test_catalog_is_found_in_any_disguise(self):
        for text in ('Catalog', 'the CATALOG program', 'pre-catalogue', '**Cata**log', 'Cat_a_log', 'cat a log', 'Cata\nlog',
                     '&#67;atalog', '&#x63;atalog', '\uff23atalog', 'Cat\u200balog', 'Cat\u00adalog', 'C\u00e1talog', 'Ca\u0301talog',
                     'Cat<b>al</b>og', 'Cat<br>alog', 'Cat<!-- x -->alog', '&lt;b&gt;Cat&lt;/b&gt;alog', '[Catalog](x)',
                     'Cat<span title="2 > 1">alog</span>', "Cat<i title='a>b>c'>alog", 'Cat<!-- a > b -->alog', 'Cat<a <b> c>alog',
                     '1 < 2, Catalog and 3 > 2', '<catalog>', '```\ncatalog\n```', '<!-- catalog -->'):
            with self.subTest(text):
                self.assertTrue(preflight.mentions_catalog(text.encode('utf-8')))
        for text in ('', 'Catalyst log', 'cat the log', 'catlog', 'A log of cats', 'Data < log > file', 'cat <b>the</b> log',
                     'cat 1 > alog', 'cat > 1 < alog'):
            with self.subTest(text):
                self.assertFalse(preflight.mentions_catalog(text.encode('utf-8')))
        for number in range(1, 11):
            self.assertFalse(preflight.mentions_catalog((DEV / f'D{number}' / 'spec.md').read_bytes()))
        with self.assertRaises(ValueError):
            preflight.mentions_catalog('Catalog'.encode('utf-16'))

    def test_stockroom_beads_keep_to_what_the_judge_can_judge(self):
        self.make_stockroom()

        def files(*paths):
            return [{'path': path, 'action': 'modify' if (self.stockroom / path).exists() else 'create'} for path in paths]

        def produce(path, declaration, missing=()):
            return {'files': files(path), 'reads': [], 'produces': [{'package': str(Path(path).parent), 'declaration': declaration}],
                    'red': {'tests': ['TestBalanceNonzero'], 'missing_symbols': list(missing)}}
        red = {'tests': ['TestBalanceNonzero'], 'missing_symbols': []}
        outside = 'B1: stockroom code stays in the packages it has, so the plan cannot have '
        for directory, source in (('tools', '//go:build ignore\n\npackage tools\n'), ('mixed', 'package mixed\n')):
            (self.stockroom / directory).mkdir()
            (self.stockroom / directory / 'a.go').write_text(source, encoding='utf-8')
        (self.stockroom / 'mixed' / 'b.go').write_text('package other\n', encoding='utf-8')
        in_test_package = {'test_files': ['internal/render/more_test.go']}
        for name, fields, reason in (
            ('no-test-file', {'test_files': []}, 'B1: stockroom requires exactly one new test file'),
            ('two-test-files', {'test_files': ['internal/cli/a_test.go', 'internal/cli/b_test.go']},
             'B1: stockroom requires exactly one new test file'),
            ('existing-test-file', {'test_files': ['internal/cli/cli_test.go']}, 'B1: test file exists in base'),
            ('test-file-go-ignores', {'test_files': ['internal/cli/_a_test.go']}, 'B1: Go ignores test path'),
            ('test-file-for-one-platform', {'test_files': ['internal/cli/a_windows_test.go']},
             'B1: stockroom test filename must be portable'),
            ('two-red-tests', {'red': {**red, 'tests': ['TestBalanceNonzero', 'TestMore']}},
             'B1: red.tests must name exactly one test function in a stockroom bead, not 2'),
            ('changed-command', {'cli_changes': [['balance', '--nonzero']]}, 'B1: cli_changes must be empty in a stockroom plan'),
            ('new-package', {'files': files('internal/more/more.go')}, f"{outside}'internal/more/more.go'"),
            ('test-in-a-new-package', {'test_files': ['internal/more/more_test.go']}, f"{outside}'internal/more/more_test.go'"),
            ('directory-without-go-code', {'files': files('internal/more.go')}, f"{outside}'internal/more.go'"),
            ('package-no-build-includes', {'files': files('tools/more.go')}, f"{outside}'tools/more.go'"),
            ('directory-with-two-packages', {'files': files('mixed/more.go')}, f"{outside}'mixed/more.go'"),
            ('missing-symbol-in-a-new-package', produce('internal/more/more.go', 'func More() int', ['More']),
             "B1: red.missing_symbols names a symbol of package 'internal/more', which has no Go file before this bead"),
            ('unexported-missing-symbol-of-another-package', produce('internal/render/more.go', 'func more() int', ['more']),
             "B1: red.missing_symbols names 'more' of package 'internal/render', but the test file is 'internal/cli/nonzero_test.go'"),
            ('exported-missing-symbol-of-another-package', produce('internal/render/more.go', 'func More() int', ['More']),
             "B1: red.missing_symbols names 'More' of package 'internal/render'"),
            ('missing-symbols-of-two-packages', {**produce('internal/render/more.go', 'func More() int', ['More', 'Less']),
                                                 'files': files('internal/render/more.go', 'internal/cli/less.go'),
                                                 'produces': [{'package': 'internal/render', 'declaration': 'func More() int'},
                                                              {'package': 'internal/cli', 'declaration': 'func Less() int'}]},
             "B1: red.missing_symbols names 'More' of package 'internal/render'"),
            ('missing-symbol-of-main', {**produce('main.go', 'func more() int', ['more']), 'files': files('main.go')},
             "B1: red.missing_symbols names 'more' of package '.'"),
            ('file-go-ignores', {'files': files('internal/cli/_more.go')}, 'B1: Go ignores a file whose name begins with'),
            ('accent-in-a-path', {'files': files('internal/cli/caf\u00e9.go')},
             'is not printable ASCII without spaces, as a stockroom path, test name or produced name must be'),
            ('symbol-of-the-base', produce('internal/cli/cli.go', 'func Run(args []string) int'),
             "produced symbol 'Run' is already declared in 'internal/cli/cli.go'; a stockroom bead cannot declare it again"),
            ('unlisted-symbol', {**produce('internal/cli/cli.go', 'type More struct{ Count int }'), 'files': files('internal/cli/more.go'),
                                 'produces': [{'package': 'internal/cli', 'declaration': item} for item in ('func More() int', 'func Less() int')],
                                 'red': {**red, 'missing_symbols': ['More']}},
             "B1: red.missing_symbols must list every new produced symbol or none, and it omits 'Less'"),
            ('typed-constant', produce('internal/cli/more.go', 'const Width int = 4', ['Width']), 'cannot tell the typed constant'),
            ('computed-constant', produce('internal/cli/more.go', 'const Width = 1 << 4', ['Width']), 'can write no zero value'),
        ):
            with self.subTest(name):
                self.reject(self.stockroom_draft(**fields), reason, args=('--run-mode',), checkout=self.stockroom)
        shared = self.stockroom_draft()
        second = copy.deepcopy(shared['beads'][0])
        second.update(id='B2', needs=['B1'], red={**red, 'tests': ['TestMore']})
        shared['beads'].append(second)
        self.reject(shared, 'B2: test file is shared with B1', args=('--run-mode',), checkout=self.stockroom)
        second['test_files'] = ['internal/render/more_test.go']
        self.accept(shared, '--run-mode', checkout=self.stockroom)
        for name, fields in (
            ('new-file-in-a-package-of-the-base', {**produce('internal/render/more.go', 'func More() int', ['More']), **in_test_package}),
            ('unexported-missing-symbol-of-the-tested-package', {**produce('internal/render/more.go', 'func more() int', ['more']),
                                                                 **in_test_package}),
            ('missing-symbol-of-the-tested-main', {**produce('main.go', 'func more() int', ['more']), 'test_files': ['main_test.go']}),
            ('new-symbol-of-another-package-that-is-not-missing', produce('internal/render/more.go', 'func More() int')),
            ('root-package', {'files': files('main.go'), 'test_files': ['main_test.go']}),
            ('file-that-is-not-go', {'files': files('internal/cli/args.go', 'internal/cli/cli.go', 'docs/notes.md')}),
        ):
            with self.subTest(name):
                self.accept(self.stockroom_draft(**fields), '--run-mode', checkout=self.stockroom)

    def test_stockroom_bead_limits_never_exceed_the_judges(self):
        # The judge passes no limits, so a plan accepted under wider ones would have every commit refused.
        self.make_stockroom()
        draft = self.stockroom_draft()
        first = draft['beads'][0]
        draft['beads'] = [{**copy.deepcopy(first), 'id': f'B{number}', 'needs': [f'B{number - 1}'] if number > 1 else [],
                           'test_files': [f'internal/cli/more{number}_test.go'],
                           'red': {'tests': [f'TestMore{number}'], 'missing_symbols': []}} for number in range(1, 8)]
        limits = 'invalid bead limits (stockroom limits must stay within 1 to 6)'
        self.reject(draft, 'ready plan requires 1 to 6 beads', args=('--run-mode',), checkout=self.stockroom)
        for bounds in (('--max-beads', '7'), ('--min-beads', '7', '--max-beads', '8')):
            self.reject(draft, limits, args=('--run-mode', *bounds), checkout=self.stockroom)
        self.accept(draft, '--max-beads', '7', checkout=self.stockroom)
        draft['beads'].pop()
        self.accept(draft, '--run-mode', checkout=self.stockroom)
        self.accept(draft, '--run-mode', '--max-beads', '6', checkout=self.stockroom)
        self.reject(draft, 'ready plan requires 1 to 5 beads', args=('--run-mode', '--max-beads', '5'), checkout=self.stockroom)

    def test_stockroom_gets_no_protected_path_grant(self):
        self.make_stockroom()
        draft = self.stockroom_draft(protected_path_flags=['ci-infra'])
        draft['beads'][0]['files'].append({'path': 'Dockerfile', 'action': 'create'})
        approvals = str(self.approvals_path({'B1': ['ci-infra']}, draft))
        self.reject(draft, 'stockroom does not allow protected path approvals', args=('--run-mode', '--approvals', approvals),
                    checkout=self.stockroom)
        self.accept(draft, '--approvals', approvals, checkout=self.stockroom)

    def test_run_mode_reads_the_spec_once_as_a_regular_file(self):
        self.make_stockroom()
        draft, output = self.stockroom_draft(), self.work / 'packs'
        content = self.spec.read_bytes()
        self.accept(draft, '--run-mode', checkout=self.stockroom)
        copied = copy.deepcopy(draft)
        copied['beads'][0]['files'].append({'path': 'task.md', 'action': 'modify'})
        (self.stockroom / 'task.md').write_bytes(content)
        self.reject(copied, "file is an input to this check (spec, plan or approvals): 'task.md'", args=('--run-mode',),
                    checkout=self.stockroom)
        self.spec.write_bytes(content + b'\n')
        self.reject(draft, 'spec_sha256 does not match the spec', args=('--run-mode',), checkout=self.stockroom)
        self.spec.unlink()
        os.mkfifo(self.spec)
        for script, args in (('preflight.py', ()), ('render_packs.py', ('--output', str(output)))):
            self.reject(draft, 'the spec is not a regular file', args=('--run-mode', *args), script=script, checkout=self.stockroom,
                        timeout=60)  # Without the guard the script waits for a writer.
        self.spec.unlink()
        target = self.work / 'target.md'
        target.write_bytes(content)
        self.spec.symlink_to(target)
        self.reject(draft, 'symbolic links', args=('--run-mode',), checkout=self.stockroom)
        self.spec.unlink()
        self.spec.write_bytes(content + b' ' * preflight.SPEC_LIMIT)
        self.reject(draft, 'the spec is over 65536 bytes', args=('--run-mode',), checkout=self.stockroom)
        self.spec.write_bytes(content)
        self.reject(self.stockroom_draft(red={'tests': ['TestA', 'TestB'], 'missing_symbols': []}), 'exactly one test function',
                    args=('--run-mode', '--output', str(output)), script='render_packs.py', checkout=self.stockroom)
        self.assertFalse(output.exists())

    def test_run_mode_applies_only_to_schema_2(self):
        self.reject([], 'run mode, spec, approvals and bead limits apply only to schema 2', args=('--run-mode',), include_spec=False)


if __name__ == '__main__':
    unittest.main()
