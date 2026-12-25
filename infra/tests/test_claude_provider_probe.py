from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
import os
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest
from unittest import mock
from uuid import uuid4

HERE = Path(__file__).resolve().parent


def load(name):
    loader = SourceFileLoader(name.replace('-', '_'), str(HERE / name))
    module = module_from_spec(spec_from_loader(loader.name, loader))
    with mock.patch.object(sys, 'dont_write_bytecode', True):
        loader.exec_module(module)
    return module


probe = load('claude-provider-probe')
fixture = load('claude-provider-fixture')


def passing_evidence():
    session_key, session_id, transcript = str(uuid4()), 'ff-wisp-x', '/home/factory/.claude/t.jsonl'
    argv = ['--dangerously-skip-permissions', '--effort', probe.EFFORT, '--model', probe.MODEL,
            '--settings', '/factory/city/.gc/settings.json', '--session-id', session_key]
    return {
        'observations': [
            {'event': 'launch', 'argv': argv, 'prompt_chars': 10, 'comm': 'claude',
             'parent_comm': 'claude-wrapper'},
            {'event': 'hook', 'hook_event': 'SessionStart', 'returncode': 0},
            {'event': 'hook', 'hook_event': 'UserPromptSubmit', 'returncode': 0},
            {'event': 'claim', 'reply': {'bead_id': 'ff-1', 'assignee': session_id}},
            {'event': 'transcript', 'path': transcript},
            {'event': 'drain', 'reply': {'drain_acknowledged': True}},
        ],
        'bead': {'id': 'ff-1', 'status': 'closed',
                 'metadata': {'gc.outcome': 'pass', 'gc.session_id': session_id}},
        'session': {'id': session_id, 'status': 'closed', 'session_key': session_key},
        'session_logs': {'transcript_path': transcript,
                         'entries': [{'message': {'role': 'user'}},
                                     {'message': {'usage': dict(fixture.USAGE)}}]},
        'cli_processes': [],
    }


class JudgeWorkerTest(unittest.TestCase):
    def test_accepts_one_wrapped_launch_that_drains(self):
        probe.judge_worker(passing_evidence())

    def test_rejects_each_broken_condition(self):
        def relaunch(e):
            e['observations'].append(e['observations'][0])

        def wrong_model(e):
            argv = e['observations'][0]['argv']
            argv[argv.index(probe.MODEL)] = 'claude-sonnet'

        def no_wrapper(e):
            e['observations'][0]['parent_comm'] = 'bash'

        def undrained(e):
            e['observations'].pop()

        def open_bead(e):
            e['bead']['status'] = 'in_progress'

        def other_session_key(e):
            e['session']['session_key'] = str(uuid4())

        def still_running(e):
            e['cli_processes'] = ['7 claude']

        def failed_hook(e):
            e['observations'][1]['returncode'] = 1

        for breakage in (relaunch, wrong_model, no_wrapper, undrained, open_bead, other_session_key,
                         still_running, failed_hook):
            with self.subTest(breakage.__name__):
                evidence = passing_evidence()
                breakage(evidence)
                with self.assertRaises(probe.Failure):
                    probe.judge_worker(evidence)

    def test_transcript_counts_only_when_gc_returns_that_file_and_usage(self):
        self.assertTrue(probe.gc_reads_transcript(passing_evidence()))
        not_found = dict(passing_evidence(), session_logs={'error': 'no exact transcript found'})
        self.assertFalse(probe.gc_reads_transcript(not_found))
        other = passing_evidence()
        other['session_logs']['entries'][1]['message']['usage']['output_tokens'] = 0
        self.assertFalse(probe.gc_reads_transcript(other))


class CityConfigTest(unittest.TestCase):
    def test_wrapped_provider_keeps_claude_base_and_pins_model(self):
        city = tomllib.loads('[providers.cursor]\nbase = "builtin:cursor"\n' + probe.wrapped_block('low'))
        self.assertEqual(city['providers']['claude'],
                         {'base': 'builtin:claude', 'command': probe.WRAPPER,
                          'option_defaults': {'model': probe.MODEL, 'effort': 'low'}})
        unpinned = tomllib.loads(probe.wrapped_block())
        self.assertNotIn('effort', unpinned['providers']['claude']['option_defaults'])

    def test_agent_rewrite_uses_the_committed_agent(self):
        original = (HERE.parents[1] / 'city/agents/pilot-test-author/agent.toml').read_text()
        agent = tomllib.loads(probe.claude_agent(original))
        self.assertEqual((agent['provider'], agent['option_defaults']), ('claude', {'model': probe.MODEL}))

    def test_agent_rewrite_refuses_an_agent_without_a_model(self):
        with self.assertRaises(probe.Inconclusive):
            probe.claude_agent('provider = "cursor"\n')


class SessionHistoryTest(unittest.TestCase):
    def test_keeps_last_metadata_and_every_session_key(self):
        keys = [str(uuid4()), str(uuid4())]
        rows = [{'type': 'bead.updated', 'subject': 's', 'payload': {
                    'status': 'open', 'metadata': {'session_key': keys[0], 'state': 'creating'}}},
                {'type': 'bead.updated', 'subject': 'other', 'payload': {'metadata': {'state': 'x'}}},
                {'type': 'bead.closed', 'subject': 's', 'payload': {
                    'status': 'closed', 'metadata': {'session_key': keys[1], 'state': 'drained'}}}]
        history = probe.session_history('\n'.join(map(json.dumps, rows)), 's')
        self.assertEqual((history['status'], history['state'], history['session_key'], history['session_keys']),
                         ('closed', 'drained', keys[1], keys))


class FixtureTest(unittest.TestCase):
    def test_records_names_not_values_and_writes_the_documented_transcript(self):
        session_id, secret = str(uuid4()), 'value-that-must-not-be-recorded'
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            settings = root / 'settings.json'
            settings.write_text(json.dumps({'hooks': {'SessionStart': [{'hooks': [
                {'command': 'cat >/dev/null; printf \'{"hookSpecificOutput":{}}\''}]}]}}))
            replies = {'hook': [{'action': 'work', 'bead_id': 'ff-1'}, {'drain_acknowledged': True}]}

            def fake_gc(*args):
                return json.dumps(replies['hook'].pop(0)) if args[0] == 'hook' else ''

            argv = ['--model', 'm', '--settings', str(settings), '--session-id', session_id, 'the prompt']
            env = {'HOME': scratch, 'ANTHROPIC_API_KEY': secret, 'PATH': os.environ['PATH']}
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(fixture, 'STATE', root), \
                    mock.patch.object(fixture, 'gc', fake_gc), mock.patch('builtins.print'):
                fixture.launch(argv)
                fixture.work(argv)
                cwd = os.getcwd()
            recorded = (root / 'observations.jsonl').read_text()
            transcript = root / '.claude/projects' / fixture.project_slug(cwd) / f'{session_id}.jsonl'
            entries = [json.loads(line) for line in transcript.read_text().splitlines()]
        self.assertNotIn(secret, recorded)
        self.assertNotIn('the prompt', recorded)
        rows = [json.loads(line) for line in recorded.splitlines()]
        self.assertEqual(rows[0]['env_names'], ['ANTHROPIC_API_KEY'])
        self.assertEqual([row['event'] for row in rows], ['launch', 'hook', 'claim', 'transcript', 'drain'])
        self.assertEqual(rows[1]['stdout_json_keys'], ['hookSpecificOutput'])
        self.assertEqual({entry['sessionId'] for entry in entries}, {session_id})
        self.assertEqual(entries[1]['message']['usage'], fixture.USAGE)

    def test_project_slug_replaces_every_non_alphanumeric(self):
        self.assertEqual(fixture.project_slug('/factory/pilot-seats/a_b.c'), '-factory-pilot-seats-a-b-c')


class CleanupTest(unittest.TestCase):
    def test_removes_by_owner_label_even_when_docker_run_returned_no_id(self):
        with tempfile.TemporaryDirectory() as scratch:
            run = probe.Probe('worker', Path(scratch))
            removed = mock.Mock(returncode=0, stderr='')
            # The container appears only on the second look.
            with mock.patch.object(probe, 'command', side_effect=['', 'abc']) as listed, \
                    mock.patch.object(probe.subprocess, 'run', return_value=removed) as removal, \
                    mock.patch.object(probe, 'sleep'):
                run.remove()
        self.assertIn(f'label={probe.OWNER_LABEL}={run.run_id}', listed.call_args.args)
        self.assertEqual(removal.call_args.args[0], ['docker', 'rm', '-f', 'abc'])

    def test_cleanup_failure_makes_a_passing_run_inconclusive(self):
        with tempfile.TemporaryDirectory() as scratch:
            run = probe.Probe('resolve', Path(scratch))
            with mock.patch.object(run, 'start'), mock.patch.object(run, 'resolve', return_value='ok'), \
                    mock.patch.object(run, 'remove', side_effect=probe.Inconclusive('stuck')), \
                    mock.patch('builtins.print'):
                self.assertEqual(run.run('sha256:x'), 'inconclusive')


class WorkerPolling(unittest.TestCase):
    def test_a_fixture_error_ends_the_run_at_once(self):
        fake = mock.Mock(show_bead=mock.Mock(return_value={'status': 'open'}),
                         observations=mock.Mock(return_value=[{'event': 'error', 'reason': 'hook failed'}]))
        with mock.patch.object(probe, 'sleep', side_effect=AssertionError('kept polling')), \
                self.assertRaisesRegex(probe.Failure, 'fixture error: .*hook failed'):
            probe.Probe.worker(fake)


if __name__ == '__main__':
    unittest.main()
