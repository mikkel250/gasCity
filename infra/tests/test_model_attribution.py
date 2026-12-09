import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest


TOOL = Path(__file__).resolve().parents[1] / 'pilot-telemetry/model-attribution.py'
RUN = 'run-Example'
ROOT = f'/factory/pilot-runs/{RUN}'
PREPARE = 1_800_000_000_000
RED = PREPARE + 5_000
GREEN = RED + 10_000


class ModelAttributionTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.run = self.root / RUN
        self.artifacts = self.run / 'artifacts'
        self.artifacts.mkdir(parents=True)
        self.db = self.root / 'tracking #1.db'
        self.write('manifest.json', {'run': RUN, 'provider': 'cursor',
                                     'requested_model': 'composer-2.5', 'formula': 'catalog-cli',
                                     'prepared_at': '2027-01-15T08:00:00Z'})
        self.dispatch = {
            'formula': 'catalog-cli', 'mode': 'cook', 'root_id': 'ff-example',
            'workflow_id': 'ff-example', 'pre_launch': {'run': RUN},
            'id_mapping': {'catalog-cli': 'ff-example', 'catalog-cli.write-test.iteration.1': 'ff-red',
                           'catalog-cli.implement.iteration.1': 'ff-green'},
        }
        self.write('dispatch.json', self.dispatch)
        for stage, ms in [('red', RED), ('green', GREEN)]:
            path = self.write(f'artifacts/{stage}.json', {'stage': stage, 'result': 'pass',
                                                           'bead': f'ff-{stage}'})
            os.utime(path, ns=(ms * 1_000_000, ms * 1_000_000))
        with sqlite3.connect(self.db) as db:
            db.execute('''CREATE TABLE ai_code_hashes (
                source TEXT, fileName TEXT, conversationId TEXT, model TEXT, timestamp INTEGER
            )''')

    def write(self, name, record):
        path = self.run / name
        path.write_text(json.dumps(record), encoding='utf-8')
        return path

    def insert(self, *rows):
        with sqlite3.connect(self.db) as db:
            db.executemany('INSERT INTO ai_code_hashes VALUES (?, ?, ?, ?, ?)', rows)

    def report(self, success=True, error=None):
        inputs = [p for p in self.root.rglob('*') if p.is_file()]
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in inputs}
        result = subprocess.run([sys.executable, str(TOOL), '--run-dir', str(self.run),
                                 '--tracking-db', str(self.db)], capture_output=True, text=True)
        after = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.root.rglob('*') if p.is_file()}
        self.assertEqual(before, after)
        if success:
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, '')
            return json.loads(result.stdout)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, '')
        self.assertIn(error, result.stderr)

    def test_attributes_only_cli_rows_for_exact_role_and_window(self):
        self.insert(
            ('cli', f'{ROOT}/tests/main_test.go', 'test-convo', 'composer-2.5', PREPARE + 1),
            ('cli', f'{ROOT}/tests/nested/other_test.go', 'test-convo', 'composer-2.5', RED),
            ('cli', f'{ROOT}/implementation/main.go', 'impl-convo', 'other-model', RED + 1),
            ('cli', f'{ROOT}/tests/noise.go', 'old-convo', 'other-model', PREPARE - 1),
            ('cli', f'{ROOT}/tests/noise.go', 'late-convo', 'other-model', RED + 1),
            ('cli', f'{ROOT}/implementation/noise.go', 'early-convo', 'other-model', RED - 1),
            ('cli', f'{ROOT}/implementation/noise.go', 'late-convo', 'other-model', GREEN + 1),
            ('cli', f'{ROOT}/tests-old/noise.go', 'unrelated', 'other-model', PREPARE + 1),
            ('cli', f'{ROOT}-unrelated/tests/noise.go', 'unrelated', 'other-model', PREPARE + 1),
            ('editor', f'{ROOT}/tests/noise.go', 'unrelated', 'other-model', PREPARE + 1),
        )
        report = self.report()
        self.assertEqual(report['run_id'], RUN)
        self.assertEqual(report['workflow_id'], 'ff-example')
        self.assertEqual(report['requested_model'], 'composer-2.5')
        self.assertIsNone(report['server_served_model'])
        self.assertEqual(report['gate_binding'], 'native_iteration_ids')
        test = report['worktrees']['tests']
        impl = report['worktrees']['implementation']
        self.assertEqual((test['attribution'], test['cli_model'], test['conversation_id'],
                          test['edit_records'], test['gate_bead']),
                         ('cli_tracked', 'composer-2.5', 'test-convo', 2, 'ff-red'))
        self.assertEqual((impl['attribution'], impl['cli_model'], impl['token_usage']),
                         ('cli_tracked', 'other-model', 'unavailable_interactive'))
        self.assertNotIn('fileName', json.dumps(report))
        self.assertNotIn('noise.go', json.dumps(report))

    def test_no_edits_and_incomplete_evidence_are_not_attributed(self):
        self.insert(
            ('cli', f'{ROOT}/tests/main_test.go', 'test-convo', 'composer-2.5', PREPARE + 1),
            ('cli', f'{ROOT}/tests/main_test.go', None, 'composer-2.5', PREPARE + 2),
        )
        worktrees = self.report()['worktrees']
        self.assertEqual(worktrees['tests']['attribution'], 'incomplete')
        self.assertEqual(worktrees['implementation']['attribution'], 'no_evidence')
        for role in worktrees.values():
            self.assertIsNone(role['cli_model'])
            self.assertIsNone(role['conversation_id'])

    def test_conflicting_models_and_cross_run_conversation_are_ambiguous(self):
        self.insert(
            ('cli', f'{ROOT}/tests/main_test.go', 'test-convo', 'composer-2.5', PREPARE + 1),
            ('cli', f'{ROOT}/tests/main_test.go', 'test-convo', 'other-model', PREPARE + 2),
            ('cli', f'{ROOT}/implementation/main.go', 'impl-convo', 'composer-2.5', GREEN),
            ('cli', '/factory/pilot-runs/run-Other/implementation/main.go', 'impl-convo',
             'composer-2.5', GREEN + 100_000),
        )
        for role in self.report()['worktrees'].values():
            self.assertEqual(role['attribution'], 'ambiguous')
            self.assertIsNone(role['cli_model'])
            self.assertIsNone(role['conversation_id'])

    def test_two_conversations_for_same_model_are_ambiguous(self):
        self.insert(
            ('cli', f'{ROOT}/tests/main_test.go', 'test-convo', 'composer-2.5', PREPARE + 1),
            ('cli', f'{ROOT}/tests/main_test.go', 'second-convo', 'composer-2.5', PREPARE + 2),
        )
        role = self.report()['worktrees']['tests']
        self.assertEqual(role['attribution'], 'ambiguous')
        self.assertIsNone(role['conversation_id'])

    def test_missing_timestamp_and_noncanonical_path_are_incomplete(self):
        self.insert(
            ('cli', f'{ROOT}/tests/main_test.go', 'test-convo', 'composer-2.5', None),
            ('cli', f'{ROOT}/implementation/../tests/main.go', 'impl-convo', 'composer-2.5', RED + 1),
        )
        for role in self.report()['worktrees'].values():
            self.assertEqual(role['attribution'], 'incomplete')

    def test_prepare_window_does_not_claim_a_worker_session_match(self):
        self.insert(('cli', f'{ROOT}/tests/main_test.go', 'operator-pre-launch',
                     'composer-2.5', PREPARE + 1))
        report = self.report()
        self.assertEqual(report['evidence_scope'], 'worktree_window_only')
        self.assertNotIn('roles', report)
        self.assertEqual(report['worktrees']['tests']['conversation_id'], 'operator-pre-launch')

    def test_legacy_dispatch_is_observational_only(self):
        self.write('dispatch.json', {'workflow_id': 'ff-legacy'})
        report = self.report()
        self.assertEqual(report['workflow_id'], 'ff-legacy')
        self.assertEqual(report['gate_binding'], 'legacy_unverified')

    def test_refuses_mismatched_dispatch(self):
        self.dispatch['pre_launch']['run'] = 'run-Other'
        self.write('dispatch.json', self.dispatch)
        self.report(success=False, error='dispatch snapshot does not match')

    def test_refuses_gate_copied_from_another_workflow(self):
        for stage, ms in [('red', RED), ('green', GREEN)]:
            path = self.artifacts / f'{stage}.json'
            original = path.read_text(encoding='utf-8')
            self.write(f'artifacts/{stage}.json', {'stage': stage, 'result': 'pass', 'bead': 'ff-foreign'})
            os.utime(path, ns=(ms * 1_000_000, ms * 1_000_000))
            with self.subTest(stage=stage):
                self.report(success=False, error=f'{stage} gate bead disagrees with dispatch')
            path.write_text(original, encoding='utf-8')
            os.utime(path, ns=(ms * 1_000_000, ms * 1_000_000))

    def test_refuses_missing_or_inconsistent_native_mapping(self):
        for mapping in (None, {'catalog-cli': 'ff-example'},
                        {**self.dispatch['id_mapping'], 'catalog-cli': 'ff-other'}):
            with self.subTest(mapping=mapping):
                self.write('dispatch.json', {**self.dispatch, 'id_mapping': mapping})
                self.report(success=False, error='invalid native dispatch mapping')

    def test_refuses_failed_gate(self):
        self.write('artifacts/green.json', {'stage': 'green', 'result': 'fail', 'bead': 'ff-green'})
        self.report(success=False, error='passing green gate artifact')

    def test_refuses_inconsistent_gate_times(self):
        ns = (RED - 1) * 1_000_000
        os.utime(self.artifacts / 'green.json', ns=(ns, ns))
        self.report(success=False, error='gate timestamps are out of order')

    def test_refuses_sqlite_sidecars(self):
        self.db.with_name(self.db.name + '-wal').touch()
        self.report(success=False, error='standalone SQLite snapshot')

    def test_refuses_incompatible_tracking_schema(self):
        with sqlite3.connect(self.db) as db:
            db.execute('DROP TABLE ai_code_hashes')
        self.report(success=False, error='unreadable or incompatible tracking database')


if __name__ == '__main__':
    unittest.main()
