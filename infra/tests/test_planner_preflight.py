import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


PLANNER = Path(__file__).resolve().parents[1] / 'planner'


def bead(id_, *files, needs=()):
    return dict(id=id_, files=list(files), needs=list(needs),
                acceptance='Preserve existing behavior.', context='Read the public tests.')


class PlannerPreflightTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.checkout = root / 'checkout'
        self.checkout.mkdir()
        self.plan = root / 'plan.json'

    def run_plan(self, plan):
        self.plan.write_text(json.dumps(plan), encoding='utf-8')
        return self.run_preflight()

    def run_preflight(self, *args):
        return subprocess.run(
            [sys.executable, str(PLANNER / 'preflight.py'), '--checkout', str(self.checkout), *args, str(self.plan)],
            capture_output=True, text=True, check=False,
        )

    def accept(self, plan):
        result = self.run_plan(plan)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        return result.stdout

    def reject(self, plan, reason):
        result = self.run_plan(plan)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(reason, result.stderr)
        self.assertEqual(result.stdout, '')

    def test_catalog_context_packs_and_stable_order(self):
        plan = json.loads((PLANNER / 'catalog-batch.json').read_text(encoding='utf-8'))
        output = self.accept(plan)
        shuffled = [{**b, 'files': b['files'][::-1], 'needs': b['needs'][::-1]} for b in reversed(plan)]
        self.assertEqual(output, self.accept(shuffled))
        packs = json.loads(output)
        self.assertEqual([p['id'] for p in packs], ['C1', 'C2', 'C3', 'C4', 'C5', 'C6'])
        for source, pack in zip(plan, packs, strict=True):
            self.assertEqual(pack['files'], sorted(source['files']))
            self.assertEqual(pack['needs'], source['needs'])
            self.assertEqual(pack['acceptance'], source['acceptance'])
            self.assertEqual(pack['context'], source['context'])
            self.assertEqual(pack['risk']['tier'], 'complex')
            self.assertIn('shared-files', pack['risk']['flags'])
        self.assertEqual(packs[0]['risk']['flags'], ['multiple-files', 'shared-files'])

    def test_order_respects_dependencies_before_id_tiebreak(self):
        output = self.accept([bead('A', 'a.go', needs=['Z']), bead('Z', 'z.go'), bead('B', 'b.go')])
        self.assertEqual([p['id'] for p in json.loads(output)], ['B', 'Z', 'A'])

    def test_risk_flags_are_informational(self):
        plan = [bead('A', 'app.go'), bead('B', 'auth/session.go', 'ci/workflows/check.yml'),
                bead('C', 'db/migrations/001.sql'), bead('D', 'billing/invoice.go'),
                bead('E', 'security/policy.go')]
        risks = [p['risk'] for p in json.loads(self.accept(plan))]
        self.assertEqual(risks, [
            {'tier': 'routine', 'flags': []},
            {'tier': 'difficult', 'flags': ['auth', 'ci-infra', 'multiple-files']},
            {'tier': 'complex', 'flags': ['migrations']},
            {'tier': 'difficult', 'flags': ['billing']},
            {'tier': 'difficult', 'flags': ['security']},
        ])

    def test_reject_invalid_graphs(self):
        self.reject([bead('A', 'a.go', needs=['B']), bead('B', 'b.go', needs=['A'])], 'cycle')
        self.reject([bead('A', 'a.go', needs=['missing'])], 'unknown dependency')
        self.reject([bead('A', 'a.go'), bead('A', 'b.go')], 'duplicate bead')
        self.reject([bead('A', 'a.go'), bead('B', 'a.go'), bead('C', 'c.go', needs=['A', 'B'])],
                    'unordered overlap')
        self.reject([bead('A', 'README.md'), bead('B', 'readme.md')], 'unordered overlap')
        # Decomposition before casefold is required so these canonically equivalent
        # path spellings share one scope key (plain NFC+casefold treats them as distinct).
        alias_a = 'pkg/\u1fb3\u0304.go'
        alias_b = 'pkg/\u03b1\u0304\u0345.go'
        self.reject([bead('A', alias_a), bead('B', alias_b)], 'unordered overlap')
        self.reject([bead('A', alias_a, alias_b)], 'duplicate file path')

    def test_reject_invalid_scope(self):
        missing = bead('A', 'a.go')
        del missing['files']
        self.reject([missing], 'files')
        self.reject([bead('A')], 'files')
        for path in ('../outside.go', '/outside.go', 'pkg/../a.go', '.git/config', 'a\\b.go', 'pkg/'):
            with self.subTest(path=path):
                self.reject([bead('A', path)], 'invalid file path')
        (self.checkout / 'link').symlink_to(self.checkout.parent, target_is_directory=True)
        self.reject([bead('A', 'link/outside.go')], 'symlink')
        (self.checkout / 'directory').mkdir()
        self.reject([bead('A', 'directory')], 'not a file')
        self.reject([bead('A', 'future', 'future/a.go')], 'file and directory')

    def test_schema1_refuses_schema2_options(self):
        self.accept([bead('A', 'app.go')])
        for flag, value in (('--spec', 'spec.md'), ('--approvals', 'approvals.json'),
                            ('--min-beads', '1'), ('--max-beads', '8')):
            with self.subTest(flag=flag):
                result = self.run_preflight(flag, value)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn('spec, approvals and bead limits apply only to schema 2', result.stderr)
                self.assertEqual(result.stdout, '')

    def test_schema1_implementation_paths_cannot_receive_protected_path_grants(self):
        self.accept([bead('A', 'app.go')])
        for path in ('unit_test.go', 'Go.Mod'):
            with self.subTest(path=path):
                draft = {**bead('A', path), 'protected_path_flags': ['dependencies']}
                reason = 'A: protected path' if path == 'unit_test.go' else 'A: protected path (requires approved dependencies)'
                self.reject([draft], f'{reason}: {path!r}')

    def test_reject_duplicate_json_keys(self):
        for key, original, replacement in [('files', ['a.go'], ['b.go']), ('needs', ['X'], [])]:
            with self.subTest(key=key):
                draft = json.dumps({**bead('A', 'a.go'), key: original})
                self.plan.write_text(f'[{draft[:-1]}, "{key}": {json.dumps(replacement)}}}]',
                                     encoding='utf-8')
                result = self.run_preflight()
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(f'duplicate JSON key: {key!r}', result.stderr)
                self.assertEqual(result.stdout, '')

    def test_reject_missing_context(self):
        self.reject([{**bead('A', 'a.go'), 'context': ' '}], 'context')

    def test_reject_deeply_nested_json(self):
        depth = 300_000
        self.plan.write_text('[' * depth + ']' * depth, encoding='utf-8')
        result = self.run_preflight()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertTrue(result.stderr.startswith('preflight:'), result.stderr)
        self.assertEqual(result.stdout, '')


if __name__ == '__main__':
    unittest.main()
