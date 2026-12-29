import importlib.util
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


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
        self.assertIn('; quota (account-level estimate): 2.5 pp / 5 judged beads; average 0.5 pp/bead', out)
        self.assertIn('quota (account-level estimate): 3.25 pp / 5 judged beads; average 0.65 pp/bead', out)
        self.assertNotIn('usage:', out)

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

    def haiku_manifest(self, run_id='run-haiku'):
        data = json.loads(self.clean.read_text())
        data.update(run_id=run_id, profile='haiku-pilot-v1',
                    tool_versions={'gas_city': '1.5.1', 'claude_code': 'synthetic'},
                    requested_models={'red': 'claude-haiku-5-5', 'green': 'claude-haiku-5-5'})
        for row in data['ledger']:
            row.update(run=run_id, profile='haiku-pilot-v1')
        for name, used in (('before', (10, 40)), ('after', (17.5, 42))):
            data['quota'][name] = {
                'provider': 'claude', 'captured_at': data['quota'][name]['captured_at'],
                'five_hour': {'usedPercent': used[0], 'resetsAt': '2026-12-23T12:00:00Z'},
                'weekly': {'usedPercent': used[1], 'resetsAt': '2026-12-30T01:00:00Z'},
            }
        return data

    def available_usage(self, run_id='run-haiku'):
        total = {'input_tokens': 2, 'output_tokens': 4, 'cache_write_tokens': 11998,
                 'cache_read_tokens': 9682, 'cost_usd': 0.00249862}
        return {'run_id': run_id, 'status': 'available', 'price_table': '2026-12-25',
                'models': {'claude-haiku-5-5': total}, 'cost_usd': 0.00249862}

    def test_validate_accepts_haiku_manifest_with_and_without_usage(self):
        data = self.haiku_manifest()
        self.assertEqual(self.success('validate', self.save(data)), '')
        for usage in (self.available_usage(),
                      {'run_id': 'run-haiku', 'status': 'unavailable', 'reason': 'empty or partial file'}):
            data['usage'] = usage
            self.assertEqual(self.success('validate', self.save(data)), '')
        data['quota'] = {'before': None, 'after': None}
        self.assertEqual(self.success('validate', self.save(data)), '')

    def test_validate_accepts_composer_profile_pin(self):
        data = json.loads(self.clean.read_text())
        data['profile'] = 'composer-pilot-v1'
        for row in data['ledger']:
            row['profile'] = data['profile']
        self.assertEqual(self.success('validate', self.save(data)), '')
        data['requested_models']['green'] = 'claude-haiku-5-5'
        self.refusal(self.cli('validate', self.save(data)), 'requested_models disagree with the profile')

    def test_validate_accepts_composer_v2_auto_and_luna_profile_pins(self):
        for profile, model, other in (('composer-pilot-v2', 'composer-2.5', 'auto'),
                                      ('auto-pilot-v1', 'auto', 'composer-2.5'),
                                      ('luna-pilot-v1', 'gpt-6-luna-medium', 'composer-2.5')):
            data = json.loads(self.clean.read_text())
            data['profile'] = profile
            for row in data['ledger']:
                row['profile'] = profile
            data['requested_models'] = dict.fromkeys(data['requested_models'], model)
            with self.subTest(profile=profile):
                self.assertEqual(self.success('validate', self.save(data)), '')
                data['requested_models']['green'] = other
                self.refusal(self.cli('validate', self.save(data)), 'requested_models disagree with the profile')

    def test_validate_refuses_provider_profile_and_usage_mismatches(self):
        cursor = json.loads(self.clean.read_text())
        haiku = self.haiku_manifest()
        haiku['usage'] = self.available_usage()
        cases = (
            (haiku, ('requested_models', 'red'), 'composer-2.5', 'requested_models disagree with the profile'),
            (haiku, ('tool_versions',), cursor['tool_versions'], 'gas_city and claude_code versions'),
            (haiku, ('quota', 'after'), cursor['quota']['after'], 'quota provider does not match the profile'),
            (cursor, ('quota', 'before'), haiku['quota']['before'], 'quota provider does not match the profile'),
            (haiku, ('quota', 'before', 'provider'), 'cursor', 'unknown quota snapshot provider'),
            (haiku, ('quota', 'before', 'weekly'), None, 'weekly: missing or unexpected fields'),
            (haiku, ('quota', 'before', 'five_hour', 'usedPercent'), 101, 'finite number'),
            (haiku, ('quota', 'before', 'five_hour', 'resetsAt'), '2026-12-23T08:00:00Z', 'must precede its reset'),
            (cursor, ('usage',), self.available_usage('run-clean'), 'omit it for Cursor runs'),
            (haiku, ('usage', 'run_id'), 'run-other', 'usage run_id disagrees'),
            (haiku, ('usage', 'status'), 'partial', 'available or unavailable'),
            (haiku, ('usage', 'models'), {}, 'keyed by exact model'),
            (haiku, ('usage', 'models', 'claude-haiku-5-5', 'input_tokens'), -1, 'nonnegative integers'),
            (haiku, ('usage', 'models', 'claude-haiku-5-5', 'cost_usd'), 0, 'positive finite number'),
            (haiku, ('usage', 'cost_usd'), 1, 'disagrees with its models'),
            (haiku, ('usage', 'transcript'), 'private', 'usage: missing or unexpected fields'),
        )
        for base, path, value, reason in cases:
            with self.subTest(path=path, value=value):
                data = json.loads(json.dumps(base))
                node = data
                for part in path[:-1]:
                    node = node[part]
                node[path[-1]] = value
                self.refusal(self.cli('validate', self.save(data)), reason)

    def test_compare_across_providers_prints_each_quota_separately(self):
        data = self.haiku_manifest()
        data['usage'] = self.available_usage()
        out = self.success('compare', self.clean, self.save(data))
        self.assertIn('cursor quota (account-level estimate): 2.5 pp / 5 judged beads; average 0.5 pp/bead\n', out)
        self.assertIn('claude five_hour quota (account-level estimate): 7.5 pp / 5 judged beads; average 1.5 pp/bead; '
                      'claude weekly quota (account-level estimate): 2 pp / 5 judged beads; average 0.4 pp/bead\n', out)
        self.assertIn('A usage: unavailable (not read for Cursor runs)\n', out)
        self.assertIn('B usage: claude-haiku-5-5 input_tokens=2 output_tokens=4 cache_write_tokens=11998 '
                      'cache_read_tokens=9682 cost_usd=0.002499; total API-equivalent cost_usd=0.002499 '
                      '(price table 2026-12-25)\n', out)
        self.assertIn('quota percentages are not comparable across providers and are not pooled\n', out)
        self.assertIn('C1\tpass\t2\t-\t13.000\tpass\tpass\t2\t-\t13.000\tpass\ttie\n', out)
        self.assertIn('A vs B: 0 wins, 0 losses, 5 ties', out)

    def test_compare_haiku_runs_marks_missing_data_unavailable_per_window(self):
        left = self.haiku_manifest()
        left['quota']['after']['five_hour']['resetsAt'] = '2026-12-23T17:00:00Z'
        path = self.root / 'left.json'
        path.write_text(json.dumps(left), encoding='utf-8')
        right = self.haiku_manifest('run-haiku-2')
        right['quota']['after'] = None
        right['usage'] = {'run_id': 'run-haiku-2', 'status': 'unavailable', 'reason': 'no price\nB: forged'}
        out = self.success('compare', path, self.save(right))
        self.assertIn('claude five_hour quota (account-level estimate): unavailable (reset period changed)', out)
        self.assertIn('claude weekly quota (account-level estimate): 2 pp', out)
        self.assertIn('claude weekly quota (account-level estimate): unavailable (missing before or after snapshot)', out)
        self.assertIn('A usage: unavailable (not recorded)\n', out)
        self.assertIn('B usage: unavailable (no price\\nB: forged)\n', out)
        self.assertNotIn('not comparable', out)

    def rate_limit_info(self):
        return {'status': 'allowed', 'isUsingOverage': False, 'overageStatus': 'rejected',
                'unifiedWindows': {'five_hour': {'utilization': 0.71, 'resetsAt': 4070908800},
                                   'seven_day': {'utilization': 0.48, 'resetsAt': 4071427200}}}

    def claude_stream(self, info, source='none'):
        events = [{'type': 'system', 'subtype': 'init', 'apiKeySource': source, 'cwd': 'private path'},
                  {'type': 'assistant', 'message': {'content': 'private\u2028reply'}}]
        if info is not None:
            events.append({'type': 'rate_limit_event', 'rate_limit_info': info})
        events.append({'type': 'result', 'result': 'private reply'})
        return ''.join(json.dumps(event, ensure_ascii=False) + '\n' for event in events)

    def fake_claude(self, payload, exitcode=0):
        binary = self.root / 'claude'
        binary.write_text('#!/bin/sh\n'
                          '[ "$*" = "-p Reply OK --model claude-haiku-5-5 --output-format stream-json --verbose" ]'
                          ' || exit 91\n'
                          '[ -z "${ANTHROPIC_API_KEY-}${ANTHROPIC_AUTH_TOKEN-}${ANTHROPIC_BASE_URL-}'
                          '${CLAUDE_CODE_USE_BEDROCK-}" ] || exit 92\n'
                          '[ ! -e .git ] && [ ! -e CLAUDE.md ] || exit 93\n'
                          'printf "private diagnostics" >&2\n'
                          f'printf "%s" {shlex.quote(payload)}\nexit {exitcode}\n', encoding='utf-8')
        binary.chmod(0o700)
        return {'PATH': str(self.root), 'HOME': str(self.root), 'ANTHROPIC_API_KEY': 'synthetic-override',
                'ANTHROPIC_AUTH_TOKEN': 'synthetic-override', 'ANTHROPIC_BASE_URL': 'https://example.invalid',
                'CLAUDE_CODE_USE_BEDROCK': '1'}

    def claude_snapshot(self, output, env):
        return self.cli('quota-snapshot', output, '--provider', 'claude', env=env)

    def test_claude_quota_snapshot_writes_only_normalized_fields_from_fake_cli(self):
        output = self.root / 'snapshot.json'
        env = self.fake_claude(self.claude_stream(self.rate_limit_info()))
        result = self.claude_snapshot(output, env)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)
        snapshot = json.loads(output.read_text())
        self.assertRegex(snapshot.pop('captured_at'), r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$')
        self.assertEqual(snapshot, {
            'provider': 'claude',
            'five_hour': {'usedPercent': 71.0, 'resetsAt': '2099-01-01T00:00:00.000Z'},
            'weekly': {'usedPercent': 48.0, 'resetsAt': '2099-01-07T00:00:00.000Z'},
        })
        original = output.read_bytes()
        self.refusal(self.claude_snapshot(output, env), 'File exists')
        self.assertEqual(output.read_bytes(), original)

    def test_claude_quota_snapshot_refuses_unsafe_or_missing_data_without_leaking(self):
        output = self.root / 'snapshot.json'
        good = self.rate_limit_info()
        windows = good['unifiedWindows']

        def with_window(key, **changes):
            return good | {'unifiedWindows': windows | {key: windows[key] | changes}}

        cases = [
            (self.claude_stream(None), 'missing or malformed rate_limit_event'),
            (self.claude_stream('private'), 'missing or malformed rate_limit_event'),
            (self.claude_stream(good | {'isUsingOverage': True}), 'paid overage'),
            (self.claude_stream({key: value for key, value in good.items() if key != 'isUsingOverage'}),
             'paid overage'),
            (self.claude_stream(good | {'unifiedWindows': None}), 'five_hour rate limit window'),
            (self.claude_stream(good | {'unifiedWindows': {'five_hour': windows['five_hour']}}),
             'seven_day rate limit window'),
            (self.claude_stream(with_window('five_hour', utilization='private')), 'five_hour rate limit window'),
            (self.claude_stream(with_window('five_hour', utilization=True)), 'five_hour rate limit window'),
            (self.claude_stream(with_window('seven_day', utilization=1.5)), 'seven_day rate limit window'),
            (self.claude_stream(with_window('seven_day', resetsAt='private')), 'seven_day rate limit window'),
            (self.claude_stream(with_window('seven_day', resetsAt=10 ** 20)), 'seven_day rate limit window'),
            (self.claude_stream(with_window('five_hour', resetsAt=946684800)), 'must precede its reset'),
            (self.claude_stream(good, source='ANTHROPIC_API_KEY'), 'subscription login'),
            ('{"type":"rate_limit_event"}\n', 'subscription login'),
            ('private reply\n', 'failed or did not return valid stream JSON'),
            ('[]\n', 'failed or did not return valid stream JSON'),
        ]
        for payload, reason in cases:
            with self.subTest(reason=reason, payload=payload):
                result = self.claude_snapshot(output, self.fake_claude(payload))
                self.refusal(result, reason)
                self.assertNotIn('private', result.stderr)
                self.assertFalse(output.exists())
        result = self.claude_snapshot(output, self.fake_claude(self.claude_stream(good), exitcode=1))
        self.refusal(result, 'failed or did not return valid stream JSON')
        self.assertFalse(output.exists())

    def test_claude_quota_call_has_a_timeout(self):
        spec = importlib.util.spec_from_file_location('batch', TOOL)
        batch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(batch)
        with mock.patch.object(batch.subprocess, 'run',
                               side_effect=subprocess.TimeoutExpired('claude', 60)) as run:
            with self.assertRaisesRegex(ValueError, 'claude quota call failed'):
                batch.claude_quota()
        self.assertEqual(run.call_args.kwargs['timeout'], 60)

    def reply(self, message_id='msg-1', stop='end_turn', model='claude-haiku-5-5', **usage):
        counts = {'input_tokens': 2, 'output_tokens': 4, 'cache_creation_input_tokens': 11998,
                  'cache_read_input_tokens': 9682,
                  'cache_creation': {'ephemeral_5m_input_tokens': 0, 'ephemeral_1h_input_tokens': 11998},
                  'service_tier': 'standard', 'speed': 'standard', 'inference_geo': 'global'} | usage
        return {'type': 'assistant',
                'message': {'id': message_id, 'model': model, 'stop_reason': stop, 'usage': counts,
                            'content': [{'type': 'text', 'text': 'private\u2028transcript'}]}}

    def session(self, name, *records):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        records = ({'type': 'user', 'message': {'content': 'private prompt'}}, *records)
        path.write_text(''.join(json.dumps(record, ensure_ascii=False) + '\n' for record in records),
                        encoding='utf-8')
        return path

    def usage(self, *paths):
        out = self.success('usage', '--run-id', 'run-haiku', *paths)
        self.assertNotIn('private', out)
        return json.loads(out)

    def test_usage_output_is_a_valid_manifest_field(self):
        usage = self.usage(self.session('session.jsonl', self.reply()))
        self.assertEqual(usage, self.available_usage())
        self.assertEqual(self.success('validate', self.save(self.haiku_manifest() | {'usage': usage})), '')

    def test_usage_counts_each_message_once_across_streams_files_and_subagents(self):
        streamed = self.reply(stop=None, output_tokens=1)
        main = self.session('logs/session.jsonl', streamed, streamed, self.reply(), self.reply())
        self.session('logs/session/subagents/agent-a.jsonl', self.reply('msg-2'), self.reply())
        synthetic = self.reply(model='<synthetic>', input_tokens=0, output_tokens=0, cache_creation=None,
                               cache_creation_input_tokens=0, cache_read_input_tokens=0)
        other = self.session('other.jsonl', self.reply('msg-3'), synthetic)
        for paths in ((main, other), (self.root,), (self.root / 'logs', main, other)):
            with self.subTest(paths=paths):
                total = self.usage(*paths)['models']['claude-haiku-5-5']
                self.assertEqual(total, {'input_tokens': 6, 'output_tokens': 12, 'cache_write_tokens': 35994,
                                         'cache_read_tokens': 29046, 'cost_usd': 0.00749586})

    def test_usage_keeps_the_last_finished_record_of_a_message(self):
        path = self.session('session.jsonl', self.reply(output_tokens=3), self.reply(output_tokens=4),
                            self.reply(stop=None, output_tokens=1))
        self.assertEqual(self.usage(path)['models']['claude-haiku-5-5']['output_tokens'], 4)

    @unittest.skipIf(os.geteuid() == 0, 'root can read any directory')
    def test_usage_is_unavailable_when_subagent_transcripts_cannot_be_read(self):
        main = self.session('logs/session.jsonl', self.reply())
        subagents = self.session('logs/session/subagents/agent-a.jsonl', self.reply('msg-2')).parent
        subagents.chmod(0)
        self.addCleanup(subagents.chmod, 0o700)
        for path in (main, self.root / 'logs'):
            with self.subTest(path=path):
                usage = self.usage(path)
                self.assertEqual((usage['status'], usage['reason']),
                                 ('unavailable', 'cannot read directory subagents'))

    def test_claude_quota_snapshot_refuses_enabled_paid_overage(self):
        output = self.root / 'snapshot.json'
        for status in ('allowed', 'allowed_warning', None):
            with self.subTest(status=status):
                info = self.rate_limit_info() | {'overageStatus': status}
                result = self.claude_snapshot(output, self.fake_claude(self.claude_stream(info)))
                self.refusal(result, 'paid overage must be disabled')
                self.assertFalse(output.exists())

    def test_usage_prices_each_request_by_prompt_length_cache_lifetime_and_geography(self):
        counts = {'output_tokens': 1_000_000, 'cache_read_input_tokens': 0,
                  'cache_creation_input_tokens': 2000,
                  'cache_creation': {'ephemeral_5m_input_tokens': 1000, 'ephemeral_1h_input_tokens': 1000}}
        for changes, cost in (({'input_tokens': 98_000}, 0.510125), ({'input_tokens': 98_001}, 2.5506255),
                              ({'input_tokens': 98_000, 'inference_geo': 'us'}, 0.5611375),
                              ({'input_tokens': 1, 'cache_read_input_tokens': 98_000}, 2.5065255)):
            with self.subTest(changes=changes):
                path = self.session('session.jsonl', self.reply(**counts | changes))
                self.assertAlmostEqual(self.usage(path)['cost_usd'], cost, places=9)

    def test_usage_accepts_no_cache_writes_with_a_zero_or_absent_breakdown(self):
        for split in (None, {'ephemeral_5m_input_tokens': 0, 'ephemeral_1h_input_tokens': 0}):
            with self.subTest(split=split):
                path = self.session('session.jsonl', self.reply(cache_creation_input_tokens=0, cache_creation=split))
                self.assertEqual(self.usage(path)['models']['claude-haiku-5-5']['cache_write_tokens'], 0)

    def test_usage_is_unavailable_with_a_reason_for_unknown_or_partial_data(self):
        def unavailable(reason, *paths):
            with self.subTest(reason=reason):
                usage = self.usage(*paths)
                self.assertEqual(usage.keys(), {'run_id', 'status', 'reason'})
                self.assertEqual(usage['status'], 'unavailable')
                self.assertIn(reason, usage['reason'])

        no_field = self.reply()
        del no_field['message']['usage']['cache_read_input_tokens']
        for reason, records in (
            ('no price for model claude-unknown', (self.reply(model='claude-unknown'),)),
            ('no finished record', (self.reply(stop=None),)),
            ('no assistant usage records', ()),
            ('missing or invalid cache_read_input_tokens', (no_field,)),
            ('missing or invalid output_tokens', (self.reply(output_tokens='private'),)),
            ('cache write lifetimes disagree', (self.reply(cache_creation_input_tokens=5),)),
            ('cache write lifetimes disagree', (self.reply(cache_creation_input_tokens=0),)),
            ('missing or invalid ephemeral_5m_input_tokens', (self.reply(cache_creation=None),)),
            ('unpriced speed', (self.reply(speed='fast'),)),
            ('unpriced inference geography', (self.reply(inference_geo='private'),)),
            ('unpriced server tool use', (self.reply(server_tool_use={'web_search_requests': 1}),)),
            ('unpriced usage iterations', (self.reply(iterations=[{'type': 'advisor_message'}]),)),
            ('two models', (self.reply(), self.reply(model='claude-unknown'))),
            ('synthetic message reports usage', (self.reply(model='<synthetic>'),)),
            ('without an ID', (self.reply(message_id=None),)),
            ('a model reports no tokens', (self.reply(input_tokens=0, output_tokens=0, cache_read_input_tokens=0,
                                                     cache_creation_input_tokens=0, cache_creation=None),)),
        ):
            unavailable(reason, self.session('session.jsonl', *records))
        good = self.session('good.jsonl', self.reply())
        bad = self.root / 'bad.jsonl'
        for reason, content in (('empty or partial file', b''),
                                ('empty or partial file', good.read_bytes()[:-1]),
                                ('invalid or partial JSON', good.read_bytes() + b'{"private\n'),
                                ('not a JSON object', b'[]\n'),
                                ('cannot read bad.jsonl', b'\xff\n')):
            bad.write_bytes(content)
            unavailable(reason, good, bad)
        unavailable('cannot read absent.jsonl', good, self.root / 'absent.jsonl')
        (self.root / 'empty').mkdir()
        unavailable('no JSONL files', good, self.root / 'empty')
        self.refusal(self.cli('usage', '--run-id', 'bad id', good), 'invalid run_id')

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
