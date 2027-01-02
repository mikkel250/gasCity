"""Subscription rejection evidence, not provider error wording or a subsequent quota reading."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from infra.operator import factory_limits as limits, haiku, worker_evidence
from infra.tests.test_planner_runner import claude_stream

NOW = 1798848000


class LimitTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(limits.time, 'time', return_value=NOW))
        self.event = dict(status='rejected', rateLimitType='five_hour', resetsAt=NOW + 18000,
                          isUsingOverage=False, overageStatus='rejected')

    def test_bad_windows_and_resets_never_explain_a_failure(self):
        for change in (dict(rateLimitType='unknown'), dict(rateLimitType=[]), dict(resetsAt=NOW),
                       dict(resetsAt=NOW - 1), dict(resetsAt=NOW + 18001), dict(resetsAt=None),
                       dict(resetsAt=str(NOW + 1)), dict(resetsAt=NOW + 0.1), dict(resetsAt=True),
                       dict(status='allowed'), dict(status='allowed_warning')):
            with self.subTest(change=change):
                event = dict(self.event, **change)
                data = claude_stream('Rate limit reached', limits=event, is_error=True)
                self.assertIsNone(limits.claude_call(data, 1))
        del self.event['resetsAt']
        self.assertIsNone(limits.refusal('claude', [self.event]))

    def test_success_wrong_account_wrong_model_and_cursor_percentage_are_not_refusals(self):
        for change in ({}, dict(source='api', is_error=True), dict(model='other', is_error=True)):
            self.assertIsNone(limits.claude_call(claude_stream('quota', limits=self.event, **change), 0))
        self.assertIsNone(limits.refusal('cursor', [dict(self.event, usedPercent=100)]))
        self.assertIsNone(limits.claude_call(claude_stream('rate limit', is_error=True, used=1), 1))

    def test_malformed_or_conflicting_stream_is_not_a_refusal(self):
        data = claude_stream('quota', limits=self.event, is_error=True)
        for stream in (data + b'{', data.replace(b'"type": "assistant"', b'"type": "assistant", "apiKeySource": "api"'),
                       data + data, claude_stream('OK', limits=self.event)):
            with self.subTest(stream=stream):
                self.assertIsNone(limits.claude_call(stream, 1))

    def test_structurally_wrong_stream_is_not_a_refusal(self):
        good = claude_stream('quota', limits=self.event, is_error=True)
        self.assertEqual(limits.claude_call(good, 1)['window'], 'five_hour')
        init, event, answer, result = good.splitlines()
        self.assertIsNotNone(limits.claude_call(b'\n'.join((init, event, answer)), 1))  # Claude never finished.
        for name, rows in {
                'result with bad modelUsage': (init, event, answer, b'{"type":"result","is_error":false,"modelUsage":[]}'),
                'assistant without content': (init, event, b'{"type":"assistant","message":{"content":"x"}}', result),
                'assistant without content, no result': (init, event, b'{"type":"assistant","message":{}}'),
                'row that is not an object': (init, event, answer, b'[]', result),
                'bad second limit': (init, event, b'{"type":"rate_limit_event"}'),
                'row after the result': (init, event, answer, result, answer),
                'another model': (init, event, answer.replace(b'claude-haiku-5-5', b'claude-opus-5-6'), result),
                'another model in the result': (init, event, answer, result.replace(b'claude-haiku-5-5', b'claude-opus-5-6')),
                'no login row': (event, answer, result),
                'started without a real model': (init.replace(b'claude-haiku-5-5', b'<synthetic>'), event, result),
                'no error': (init, event, answer, result.replace(b'"is_error": true', b'"is_error": false')),
                'later allowed': (init, event, answer, event.replace(b'"rejected", "isU', b'"allowed", "isU'), result),
        }.items():
            with self.subTest(name):
                self.assertIsNone(limits.claude_call(b'\n'.join(rows), 1))

    def test_rejection_record_is_independent_of_the_reset_read(self):
        evidence = {'status': 'refused'}
        limit = limits.checked_refusal('test', evidence, 'short', NOW + 60, {'short': 60})
        self.assertEqual(limit['record'], evidence)
        self.assertEqual(limit['reset'], NOW + 60)
        self.assertIsNone(limits.checked_refusal('test', evidence, 'short', None, {'short': 60}))
        self.assertIsNone(limits.checked_refusal('test', evidence, 'other', NOW + 1, {'short': 60}))

    def test_latest_rejected_window_and_paid_stop(self):
        week = dict(self.event, rateLimitType='seven_day', resetsAt=NOW + 604800, message='not evidence')
        limit = limits.refusal('claude', [week, self.event])
        self.assertEqual(limit['window'], 'seven_day')
        self.assertNotIn('message', limit['record'])
        self.assertFalse(limits.due({'limit': limit}, {}))
        with self.assertRaisesRegex(limits.Stop, 'overage'):
            limits.refusal('claude', [dict(week, isUsingOverage=True), self.event])

    def test_real_capture_observes_failed_stream_only_after_credential_check(self):
        data = claude_stream('error', assistant='<synthetic>', limits=self.event, is_error=True)
        seen = []
        token = haiku.observe_call.set(lambda data, status: seen.append(limits.claude_call(data, status)))
        self.addCleanup(haiku.observe_call.reset, token)
        for login in (b'not-in-stream', b'error'):
            with subprocess.Popen([sys.executable, '-c', 'import sys; sys.stdout.buffer.write(sys.stdin.buffer.read()); sys.exit(1)'],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
                child.stdin.write(data)
                child.stdin.close()
                if login == b'error':
                    with self.assertRaisesRegex(ValueError, 'discarded'):
                        haiku.capture(child, login, 5, (4096, 4096))
                else:
                    haiku.capture(child, login, 5, (4096, 4096))
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]['record'], self.event)

    def test_only_complete_matching_worker_exit_can_pause(self):
        event = dict(type='rate_limit_event', rate_limit_info=self.event)
        marker = dict(guard='hold', id='abc-123', phase='worker', cli='claude', provider='claude',
                      reaped_all=True, at=limits.utc(NOW), exit_code=1, cli_exit_code=1,
                      rate_limit_event=event, **{'class': 'cli_exit_failure'})
        launch = dict(dispatched=NOW)
        status = dict(marker, markers=[marker])
        self.assertEqual(worker_evidence.held_limit(status, 'claude', launch)['incident'], marker['id'])
        self.assertIsNone(worker_evidence.held_limit(status, 'cursor', launch))
        for change in (dict(phase='prepare'), dict(reaped_all=False), dict(exit_code=0), dict(cli_exit_code=None),
                       dict(provider='cursor'), dict(at=limits.utc(NOW + 1)), dict(at='2027-01-02 00:00:00Z'),
                       dict(cli_exit_code=2), dict(id='not an id'), dict(cli='cursor'), dict(at=limits.utc(NOW - 1)),
                       dict(rate_limit_event=None), {'class': 'gate_failure'}):
            with self.subTest(change=change):
                modified = dict(marker, **change)
                self.assertIsNone(worker_evidence.held_limit(dict(modified, markers=[modified]), 'claude', launch))
                self.assertIsNone(worker_evidence.held_limit(dict(modified, markers=[marker]), 'claude', launch))

    def test_worker_time_limit_can_pause_only_with_its_own_rejection(self):
        event = dict(type='rate_limit_event', rate_limit_info=self.event)
        marker = dict(guard='hold', id='abc-123', phase='worker', cli='claude', reaped_all=True, at=limits.utc(NOW),
                      exit_code=124, rate_limit_event=event, **{'class': 'worker_wall_time_exceeded'})
        launch = dict(dispatched=NOW)
        self.assertEqual(worker_evidence.held_limit(dict(marker, markers=[marker]), 'claude', launch)['window'], 'five_hour')
        for change in (dict(exit_code=1), dict(provider='claude'), dict(rate_limit_event=None),
                       {'class': 'gate_failure'}):
            with self.subTest(change=change):
                modified = dict(marker, **change)
                self.assertIsNone(worker_evidence.held_limit(dict(modified, markers=[modified]), 'claude', launch))

    def test_guard_diagnostics_drop_unrecognized_values(self):
        status = dict(guard='hold', provider='NOT_FOR_LOGS', phase='NOT_FOR_LOGS', cli='NOT_FOR_LOGS',
                      at='NOT_FOR_LOGS', id='NOT_FOR_LOGS', **{'class': 'NOT_FOR_LOGS'})
        saved = worker_evidence.guard_summary(dict(status, markers=[status]))
        self.assertNotIn('NOT_FOR_LOGS', json.dumps(saved))
        self.assertEqual(saved['markers'][0]['guard'], 'hold')

    def test_worker_session_tail_is_diagnostic_and_does_not_save_messages(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        directory = home / '.claude/projects/worker'
        directory.mkdir(parents=True)
        row = dict(type='assistant', isApiErrorMessage=True, error='rate_limit', timestamp='2027-01-02T00:00:00Z',
                   sessionId='a' * 36, message=dict(model='<synthetic>', content='NOT_FOR_LOGS'))
        (directory / 'test.jsonl').write_text(json.dumps(row))

        def command(*args, **kwargs):
            if args[-1].endswith('last-cli'):
                return subprocess.CompletedProcess(args, 0, b'start 12\nNOT_FOR_LOGS\n')
            result = subprocess.run([sys.executable, '-I', '-c', args[-1]], env=dict(HOME=str(home)),
                                    check=True, capture_output=True, timeout=5)
            self.assertNotIn(b'NOT_FOR_LOGS', result.stdout)
            return result

        worker_evidence.worker_log(command, 'city', home, True)
        log = (home / 'worker.log').read_text()
        self.assertNotIn('NOT_FOR_LOGS', log)
        self.assertIn('rate_limit', log)
        self.assertNotIn('NOT_FOR_LOGS', ''.join(worker_evidence.report_lines(
            b'B1 green attempt 1: quality (NOT_FOR_LOGS)\nAccepted 1 of 2 stages; NOT_FOR_LOGS')))
