import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest


INFRA = Path(__file__).resolve().parents[1]
TOOL = INFRA / 'pilot-telemetry' / 'batch.py'
FIXTURES = INFRA / 'tests' / 'pilot-telemetry'


class BatchTelemetryTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.clean = FIXTURES / 'clean.json'
        self.retries = FIXTURES / 'retries.json'
        self.blocked = FIXTURES / 'blocked.json'

    def cli(self, *args, env=None):
        return subprocess.run([sys.executable, '-I', str(TOOL), *map(str, args)],
                              capture_output=True, text=True, env=env, timeout=5)

    def success(self, *args):
        result = self.cli(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        return result.stdout

    def refusal(self, result, message):
        self.assertEqual(result.returncode, 2, result)
        self.assertEqual(result.stdout, '')
        self.assertIn(message, result.stderr)

    def save(self, data):
        path = self.root / 'manifest.json'
        path.write_text(json.dumps(data), encoding='utf-8')
        return path

    def test_validate_three_fixtures(self):
        for path in (self.clean, self.retries, self.blocked):
            with self.subTest(path=path):
                self.assertEqual(self.success('validate', path), '')

    def test_compare_pairs_first_pass_retry_wall_time_oracle_and_quota(self):
        out = self.success('compare', self.clean, self.retries)
        self.assertIn('C1\tpass\t2\t-\t13.000\tpass\tfail\t3\tred:scope\t23.000\tpass\twin\n', out)
        self.assertIn('C2\tpass\t2\t-\t13.000\tnot_run\tfail\t3\tgreen:test:TestCatalog\t23.000\tnot_run\twin\n', out)
        self.assertIn('C3\tpass\t2\t-\t13.000\tnot_run\tpass\t2\t-\t13.000\tpass\ttie\n', out)
        self.assertIn('batch oracle: pass', out)
        self.assertIn('A vs B: 2 wins, 0 losses, 3 ties', out)
        self.assertIn('quota (account-level estimate): 2.5 pp / 5 judged beads; average 0.5 pp/bead', out)
        self.assertIn('quota (account-level estimate): 3.25 pp / 5 judged beads; average 0.65 pp/bead', out)

    def test_compare_blocked_and_unreached_without_oracle_inference(self):
        out = self.success('compare', self.clean, self.blocked)
        self.assertIn('B: run-blocked (catalog-fixture-v1, blocked); batch oracle: not_run', out)
        self.assertIn('C1\tpass\t2\t-\t13.000\tpass\tpass\t2\t-\t13.000\tnot_run\ttie\n', out)
        self.assertIn('C2\tpass\t2\t-\t13.000\tnot_run\tfail\t3\tgreen:test:TestCatalog,green:test:TestCatalog'
                      '\t23.000\tnot_run\twin\n', out)
        self.assertIn('C3\tpass\t2\t-\t13.000\tnot_run\tunreached\t0\t-\t-\tnot_run\twin\n', out)
        self.assertIn('unavailable (missing before or after snapshot); 2 judged beads; average unavailable', out)

    def test_compare_does_not_rank_a_failing_oracle_as_success(self):
        data = json.loads(self.clean.read_text())
        data['run_id'] = 'run-oracle-failure'
        for row in data['ledger']:
            row['run'] = data['run_id']
        data['oracle']['batch'] = 'fail'
        data['oracle']['beads']['C2'] = 'fail'
        self.assertIn('C2\tpass\t2\t-\t13.000\tnot_run\tpass\t2\t-\t13.000\tfail\twin\n',
                      self.success('compare', self.clean, self.save(data)))
        data['oracle']['beads'].clear()
        out = self.success('compare', self.save(data), self.retries)
        self.assertIn('A vs B: 0 wins, 5 losses, 0 ties', out)
        self.assertIn('C2\tpass\t2\t-\t13.000\tnot_run\tfail\t3\tgreen:test:TestCatalog\t23.000\tnot_run\tloss\n', out)

    def test_compare_refuses_different_plans_bases_and_inconsistent_bead_lists(self):
        for key, value in (('plan_sha256', 'e' * 64), ('base_commit', 'e' * 40), ('spec_sha256', 'e' * 64),
                           ('beads', ['C1', 'C2', 'C4', 'C3', 'C5'])):
            with self.subTest(key=key):
                data = json.loads(self.blocked.read_text())
                data[key] = value
                for row in data['ledger']:
                    if key == 'plan_sha256':
                        row[key] = value
                    elif key == 'base_commit' and row['bead'] == 'C1' and row['stage'] == 'red':
                        row['parent'] = value
                self.refusal(self.cli('compare', self.clean, self.save(data)), f'mismatched {key}')
        data = json.loads(self.blocked.read_text())
        data['oracle']['suite_sha256'] = 'e' * 64
        self.refusal(self.cli('compare', self.clean, self.save(data)), 'mismatched oracle suite_sha256')
        self.refusal(self.cli('compare', self.clean, self.clean), 'distinct run IDs')

    def test_compare_counts_only_judged_attempts_and_does_not_rank_by_wall_time(self):
        data = json.loads(self.retries.read_text())
        red_c4 = next(row for row in data['ledger'] if row['bead'] == 'C4' and row['stage'] == 'red')
        red_c4['started_at'] = '2026-12-24T09:01:28Z'
        red_c5 = next(row for row in data['ledger'] if row['bead'] == 'C5' and row['stage'] == 'red')
        red_c5['iteration'] = 2
        out = self.success('compare', self.clean, self.save(data))
        self.assertIn('C4\tpass\t2\t-\t13.000\tnot_run\tpass\t2\t-\t15.000\tnot_run\ttie\n', out)
        self.assertIn('C5\tpass\t2\t-\t13.000\tnot_run\tfail\t2\t-\t13.000\tnot_run\ttie\n', out)

    def test_compare_quota_does_not_estimate_across_reset_or_after_usage_falls(self):
        for changes, reason in (({'resetsAt': '2027-02-06T20:26:00Z'}, 'reset period changed'),
                                ({'usedPercent': 59}, 'usage fell')):
            with self.subTest(reason=reason):
                data = json.loads(self.retries.read_text())
                data['quota']['after'].update(changes)
                self.assertIn(f'unavailable ({reason}); 5 judged beads; average unavailable',
                              self.success('compare', self.clean, self.save(data)))

    def test_compare_quota_uses_only_distinct_judged_beads_as_denominator(self):
        data = json.loads(self.blocked.read_text())
        data['quota']['after'] = dict(data['quota']['before'], captured_at='2026-12-25T09:05:00Z',
                                     usedPercent=67)
        self.assertIn('0.5 pp / 2 judged beads; average 0.25 pp/bead',
                      self.success('compare', self.clean, self.save(data)))
        data['ledger'].clear()
        self.assertIn('0.5 pp / 0 judged beads; average unavailable (no judged beads)',
                      self.success('compare', self.clean, self.save(data)))

    def test_validate_refuses_ambiguous_evidence(self):
        cases = (
            (('unexpected',), True, 'missing or unexpected fields'),
            (('schema_version',), 2, 'unsupported batch manifest schema_version'),
            (('tool_versions',), {}, 'tool_versions must include'),
            (('pr',), 'https://example.com/pull/1', 'GitHub pull request URL'),
            (('beads', 1), 'C1', 'unique bead IDs'),
            (('ledger', 1, 'attempt_bead'), 'ff-clean-1', 'duplicate attempt bead ID'),
            (('ledger', 1, 'bead'), 'C2', 'bead or stage out of order'),
            (('ledger', 1, 'iteration'), True, 'iterations must be positive'),
            (('ledger', 1, 'class'), 'gate_infrastructure', 'not a judged attempt'),
            (('ledger', 1, 'parent'), '0' * 40, 'last accepted commit or base'),
            (('ledger', 1, 'run'), 'run-other', 'run identity disagrees'),
            (('ledger', 1, 'config_sha256'), 'e' * 64, 'run identity disagrees'),
            (('ledger', 1, 'commit'), None, 'invalid commit'),
            (('ledger', 1, 'check'), 'unexpected', 'invalid failed check identifier'),
            (('ledger', 1, 'reason'), ' ', 'missing reason'),
            (('quota', 'before', 'captured_at'), '2026-12-23T09:00:11Z', 'before snapshot follows ledger start'),
            (('ledger', 1, 'started_at'), '2026-12-23T09:00:11Z', 'attempt timestamps out of order'),
            (('ledger', 1, 'started_at'), '2026-12-23T09:00:11', 'expected an ISO 8601 UTC timestamp'),
            (('quota', 'after', 'captured_at'), '2026-12-23T08:00:00Z', 'quota snapshots out of order'),
            (('quota', 'after', 'captured_at'), '2026-12-23T09:00:01Z', 'after snapshot precedes ledger end'),
            (('quota', 'before', 'payAsYouGo', 'mode'), 'enabled', 'must be disabled'),
            (('quota', 'before', 'resetsAt'), '2026-12-20T08:00:00Z', 'must precede its reset'),
            (('quota', 'before', 'usedPercent'), True, 'finite number'),
            (('quota', 'before', 'usedPercent'), float('nan'), 'non-finite JSON number'),
        )
        for path, value, reason in cases:
            with self.subTest(path=path, value=value):
                data = json.loads(self.clean.read_text())
                node = data
                for part in path[:-1]:
                    node = node[part]
                node[path[-1]] = value
                self.refusal(self.cli('validate', self.save(data)), reason)

    def test_validate_refuses_unsubstantiated_outcome_or_oracle(self):
        for path, keys, value, reason in (
            (self.clean, ('ledger',), [], 'outcome disagrees with ledger'),
            (self.blocked, ('block_reason',), ' ', 'outcome disagrees with ledger'),
            (self.blocked, ('oracle', 'batch'), 'pass', 'batch oracle pass requires completed gates'),
            (self.blocked, ('oracle', 'beads'), {'C5': 'pass'}, 'require an accepted green attempt'),
        ):
            with self.subTest(path=path, keys=keys):
                data = json.loads(path.read_text())
                node = data if len(keys) == 1 else data[keys[0]]
                node[keys[-1]] = value
                self.refusal(self.cli('validate', self.save(data)), reason)

    def test_validate_refuses_duplicate_json_keys(self):
        path = self.root / 'duplicate.json'
        path.write_text('{"schema_version": 0, ' + self.clean.read_text().lstrip()[1:], encoding='utf-8')
        self.refusal(self.cli('validate', path), 'duplicate JSON key')

    def fake_usage(self, payload, exitcode=0):
        binary = self.root / 'cursor-agent'
        binary.write_text('#!/bin/sh\n'
                          '[ "$#" = 2 ] && [ "$1" = usage ] && [ "$2" = --json ] || exit 91\n'
                          '[ -z "${CURSOR_API_KEY-}" ] || exit 92\n'
                          'printf "private diagnostics" >&2\n'
                          f'printf "%s" {shlex.quote(payload)}\nexit {exitcode}\n', encoding='utf-8')
        binary.chmod(0o700)
        return {'PATH': str(self.root), 'HOME': str(self.root), 'CURSOR_API_KEY': 'synthetic-override'}

    def test_quota_snapshot_writes_only_allowed_fields_from_fake_cli(self):
        output = self.root / 'snapshot.json'
        env = self.fake_usage('''{"usedPercent": 64.77, "resetsAt": "2099-01-06T20:26:00.002Z",
                                "payAsYouGo": {"mode": "disabled", "spend": 100},
                                "account": "private account", "email": "private email"}''')
        result = self.cli('quota-snapshot', output, env=env)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)
        snapshot = json.loads(output.read_text())
        self.assertRegex(snapshot.pop('captured_at'), r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$')
        self.assertEqual(snapshot, {'usedPercent': 64.77, 'resetsAt': '2099-01-06T20:26:00.002Z',
                                    'payAsYouGo': {'mode': 'disabled'}})
        original = output.read_bytes()
        self.refusal(self.cli('quota-snapshot', output, env=env), 'File exists')
        self.assertEqual(output.read_bytes(), original)

    def test_quota_snapshot_refuses_missing_or_unsafe_usage_without_leaking(self):
        output = self.root / 'snapshot.json'
        usage = {'usedPercent': 64.77, 'resetsAt': '2099-01-06T20:26:00Z',
                 'payAsYouGo': {'mode': 'disabled'}, 'account': 'private account'}
        cases = (
            ({'payAsYouGo': {'mode': 'enabled'}}, 'must be disabled'),
            ({'payAsYouGo': {'mode': False}}, 'must be disabled'),
            ({'payAsYouGo': {}}, 'must be disabled'),
            ({'resetsAt': 'private account'}, 'expected an ISO 8601 UTC timestamp'),
            ({'resetsAt': '2000-01-06T20:26:00Z'}, 'must precede its reset'),
            ({'usedPercent': '64.77'}, 'finite number'),
            ({'usedPercent': -1}, 'finite number'),
            ({'usedPercent': 101}, 'finite number'),
        )
        for changes, reason in cases:
            with self.subTest(changes=changes):
                result = self.cli('quota-snapshot', output, env=self.fake_usage(json.dumps(usage | changes)))
                self.refusal(result, reason)
                self.assertNotIn('private', result.stderr)
                self.assertFalse(output.exists())
        for payload, exitcode in ((json.dumps(usage), 7), ('private account', 0),
                                  ('{"usedPercent":NaN}', 0), ('{"payAsYouGo": {}, "payAsYouGo": {}}', 0)):
            with self.subTest(exitcode=exitcode, payload=payload):
                result = self.cli('quota-snapshot', output, env=self.fake_usage(payload, exitcode))
                self.refusal(result, 'failed or did not return valid JSON')
                self.assertNotIn('private', result.stderr)
                self.assertFalse(output.exists())


if __name__ == '__main__':
    unittest.main()
