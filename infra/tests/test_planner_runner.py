"""Planner runner tests. No test calls a model.

The Docker scenarios run a fake CLI in real containers. They need PLANNER_RUNNER_DOCKER=1 and the pinned
Go image, and create only resources with generated names, which they remove.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import uuid

from infra.oracle.catalog import IMAGE as GO_IMAGE
from infra.planner import preflight, runner

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / 'infra' / 'planner' / 'runner.py'
FIXTURE = ROOT / 'infra' / 'tests' / 'cursor-agent-planner-fixture'
SPEC = preflight.CATALOG_SPEC
USAGE = {'inputTokens': 900, 'outputTokens': 300, 'cacheReadTokens': 50, 'cacheWriteTokens': 10}
IMAGE = 'sha256:' + '0' * 64
QUESTION = {'requirements': ['R5'], 'question': 'Which stream reports a failed write?', 'choices': ['stderr', 'none']}


def catalog_plan(beads=5):
    """A plan for the approved Catalog spec, written for these tests rather than copied from a fixture."""
    parts = [('code.go', 'create', ['R1', 'R2', 'R8'], []), ('records.go', 'create', ['R3'], []),
             ('batch.go', 'create', ['R4', 'R5'], []), ('main.go', 'modify', ['R6'], [['--batch']]),
             ('main.go', 'modify', ['R7'], [['--help']])]
    return {
        'schema': 2, 'status': 'ready', 'spec_sha256': 'filled and checked by the runner',
        'base_commit': 'filled and checked by the runner', 'questions': [], 'decisions': ['One file per concern.'],
        'beads': [{
            'id': f'P{number}', 'title': f'Deliver part {number}', 'needs': [f'P{number - 1}'] if number > 1 else [],
            'files': [{'path': path, 'action': action}], 'test_files': [f'part{number}_test.go'],
            'cli_changes': changes,
            'criteria': [{'id': f'P{number}.1', 'requirements': requirements, 'given': 'the input AA-123',
                          'expect': 'stdout is AA-123 and a newline; exit status 0'}],
            'red': {'tests': [f'TestPart{number}'], 'missing_symbols': []},
            'consumes': [], 'produces': [], 'reads': [], 'keep': [], 'traps': [],
        } for number, (path, action, requirements, changes) in enumerate(parts[:beads], 1)],
    }


def blocked_plan():
    return {**catalog_plan(0), 'status': 'blocked', 'questions': [QUESTION]}


def seed_repo(directory):
    """Commit the Catalog seed files to a new repository and return its head."""
    directory.mkdir()
    for name in preflight.CATALOG_SEED_FILES:
        shutil.copyfile(ROOT / 'pilot' / name, directory / name)
    env = {'PATH': os.environ['PATH'], 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull}
    for command in (['init', '-q', '-b', 'main'], ['add', '-A'],
                    ['-c', 'user.name=Planner test', '-c', 'user.email=planner@example.invalid',
                     'commit', '-q', '-m', 'Seed']):
        subprocess.run(['git', '-C', str(directory), *command], check=True, env=env, timeout=60)
    return subprocess.check_output(['git', '-C', str(directory), 'rev-parse', 'HEAD'], text=True, env=env,
                                   timeout=60).strip()


def stream(text, *, model='Composer 2.5', source='login', preamble=None, usage=USAGE):
    events = [{'type': 'system', 'subtype': 'init', 'apiKeySource': source, 'model': model}]
    texts = [item for item in (preamble, text) if item is not None]
    events += [{'type': 'assistant', 'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': item}]}}
               for item in texts]
    events.append({'type': 'result', 'subtype': 'success', 'is_error': False, 'duration_ms': 1200,
                   'result': ''.join(texts), 'usage': usage})
    return ''.join(json.dumps(event) + '\n' for event in events).encode('utf-8')


class PlannerRunnerTests(unittest.TestCase):
    """The runner's own rules, with Docker replaced by canned streams."""

    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.work / 'repo'
        self.head = seed_repo(self.repo)
        self.output = self.work / 'output'
        self.commands, self.staged, self.modes = [], [], []

    def plan(self, streams, *extra, spec=SPEC, effect=None):
        """Run the runner in-process. Each model call gets the next canned stream."""
        streams = iter(streams)

        def run_container(command, name, stdout_path, stderr_path, timeout):
            self.commands.append(command)
            stderr_path.write_bytes(b'')
            if command[-1] == '--version':
                stdout_path.write_text('offline-test\n', encoding='utf-8')
                return 0
            staging = Path(next(part for part in command if part.startswith('type=bind,src=')).split('=', 2)[2]
                           .split(',')[0]).parent
            self.staged.append(sorted(path.relative_to(staging).as_posix() for path in staging.rglob('*')))
            self.modes.append([path.stat().st_mode & 0o777 for path in (staging, staging / 'checkout')])
            if effect:
                effect(staging)
            stdout_path.write_bytes(next(streams))
            return 0

        arguments = ['--repo', str(self.repo), '--base-commit', self.head, '--spec', str(spec), '--image', IMAGE,
                     '--login-volume', 'test-home', '--output', str(self.output), *extra]
        with mock.patch.object(runner, 'run_container', run_container), \
                contextlib.redirect_stdout(io.StringIO()) as stdout, contextlib.redirect_stderr(io.StringIO()):
            status = runner.main(arguments)
        record = json.loads(stdout.getvalue())
        self.assertEqual(record, json.loads((self.output / 'planner-run.json').read_text(encoding='utf-8')))
        return status, record

    def test_accepts_the_last_message_and_records_the_call(self):
        status, record = self.plan([stream(json.dumps(catalog_plan()), preamble='I will read main.go first.')])
        self.assertEqual((status, record['outcome'], record['reason']), (0, 'ready', None))
        self.assertEqual(record['requested_model'], 'composer-2.5')
        self.assertEqual(record['cli_version'], 'offline-test')
        self.assertEqual(record['limits'], {'min_beads': 5, 'max_beads': 8})
        self.assertEqual(record['tokens'], USAGE)
        attempt, = record['attempts']
        self.assertEqual((attempt['reported_model'], attempt['tokens'], attempt['duration_ms'], attempt['outcome']),
                         ('Composer 2.5', USAGE, 1200, 'accepted'))
        self.assertEqual(record['duration_ms'], attempt['wall_ms'])
        data = (self.output / 'plan.json').read_bytes()
        self.assertEqual(record['plan_sha256'], runner.sha256(data))
        plan = json.loads(data)
        self.assertEqual((plan['base_commit'], plan['spec_sha256']), (self.head, runner.sha256(SPEC.read_bytes())))
        checked = subprocess.run([sys.executable, '-B', str(ROOT / 'infra/planner/preflight.py'), '--checkout',
                                  str(ROOT / 'pilot'), '--spec', str(SPEC), str(self.output / 'plan.json')],
                                 capture_output=True, text=True, check=False, timeout=120)
        self.assertEqual(checked.returncode, 0, checked.stderr)

    def test_container_gets_only_the_export_spec_schema_and_login(self):
        status, _ = self.plan([stream(json.dumps(catalog_plan()))])
        self.assertEqual(status, 0)
        self.assertEqual(self.staged, [['checkout', 'checkout/go.mod', 'checkout/main.go', 'checkout/main_test.go',
                                        'plan-schema.json', 'spec.md']])
        # The container user reads the export; other host users are stopped at the staging directory.
        self.assertEqual(self.modes, [[0o700, 0o755]])
        version, call = self.commands
        self.assertNotIn('--mount', version)
        self.assertEqual(version[version.index('--network') + 1], 'none')
        mounts = [call[index + 1] for index, part in enumerate(call) if part == '--mount']
        staging = mounts[0].split('=', 2)[2].split(',')[0].removesuffix('/checkout')
        self.assertEqual(mounts, [
            f'type=bind,src={staging}/checkout,dst=/planner/checkout,readonly',
            f'type=bind,src={staging}/spec.md,dst=/planner/spec.md,readonly',
            f'type=bind,src={staging}/plan-schema.json,dst=/planner/plan-schema.json,readonly',
            'type=volume,src=test-home,volume-subpath=.config/cursor/auth.json,'
            'dst=/home/factory/.config/cursor/auth.json,readonly,volume-nocopy',
        ])
        for option in ('-v', '--volume', '--volumes-from', '--privileged', '--env-file', '--device'):
            self.assertNotIn(option, call)
        self.assertEqual([call[index + 1] for index, part in enumerate(call) if part == '--env'],
                         ['HOME=/home/factory'])
        for option in ('--read-only', '--pull', '--cap-drop', '--security-opt'):
            self.assertIn(option, call)
        image = call.index(IMAGE)
        self.assertEqual(call[image + 1:-1], ['--print', '--mode', 'ask', '--model', 'composer-2.5',
                                              '--output-format', 'stream-json', '--trust'])
        self.assertEqual(call[call.index('--entrypoint') + 1], '/opt/cursor-agent/cursor-agent')
        prompt = call[-1]
        self.assertEqual(prompt, (self.output / 'attempt-1.prompt.txt').read_text(encoding='utf-8'))
        # Nothing from the hand-written plan or the rehearsal fixtures reaches the prompt.
        for marker in ('catalog_c1_test.go', 'TestCatalogC1', 'Extract the shared code validator'):
            self.assertNotIn(marker, prompt)

    def test_prompt_states_the_catalog_limits_and_inputs(self):
        self.plan([stream(json.dumps(catalog_plan()))])
        prompt = (self.output / 'attempt-1.prompt.txt').read_text(encoding='utf-8')
        for text in ('- Between 5 and 8 beads. Prefer fewer.', 'exactly one test file: a new *_test.go file',
                     '- 5 to 8 beads.', SPEC.read_text(encoding='utf-8').strip(),
                     runner.PLAN_SCHEMA.read_text(encoding='utf-8').strip(), f'exported from commit {self.head}',
                     'Files:\ngo.mod\nmain.go\nmain_test.go\n', 'main.go (package main): ', 'TestRun'):
            self.assertIn(text, prompt)
        for text in ('{BEAD_LIMITS}', '{SCHEMA}', 'At most 6 beads'):
            self.assertNotIn(text, prompt)

    def test_other_specs_keep_the_phase_2_limit(self):
        spec = self.work / 'spec.md'
        spec.write_text('# Other\n\n- **R1.** Print `record`.\n', encoding='utf-8')
        status, record = self.plan([stream('{}'), stream('{}')], spec=spec)
        self.assertEqual((status, record['reason'], record['limits']),
                         (2, 'invalid_plan', {'min_beads': 1, 'max_beads': 6}))
        self.assertIn('- At most 6 beads. Prefer fewer. One bead is a good plan for a small\n  change.',
                      (self.output / 'attempt-1.prompt.txt').read_text(encoding='utf-8'))

    def test_schema_file_names_the_fields_preflight_accepts(self):
        schema = json.loads(runner.PLAN_SCHEMA.read_text(encoding='utf-8'))
        approved = json.loads((ROOT / 'infra/planner/catalog-batch-v2.json').read_text(encoding='utf-8'))
        self.assertEqual(schema.keys(), approved.keys())
        self.assertEqual(schema['beads'][0].keys(), set().union(*approved['beads']))
        self.assertEqual(schema['questions'][0].keys(), QUESTION.keys())

    def test_retries_once_with_the_exact_error(self):
        status, record = self.plan([stream('Here is the plan.'), stream(json.dumps(catalog_plan()))])
        self.assertEqual((status, record['outcome']), (0, 'ready'))
        first, second = record['attempts']
        self.assertEqual((first['outcome'], second['outcome']), ('invalid_plan', 'accepted'))
        self.assertIn('answer is not one JSON object', first['error'])
        retry = (self.output / 'attempt-2.prompt.txt').read_text(encoding='utf-8')
        self.assertTrue(retry.startswith((self.output / 'attempt-1.prompt.txt').read_text(encoding='utf-8')))
        self.assertIn(f'{runner.RETRY_NOTICE}\n{first["error"]}\n', retry)
        self.assertEqual(record['tokens'], {key: 2 * value for key, value in USAGE.items()})

    def test_second_invalid_answer_refuses_the_plan(self):
        status, record = self.plan([stream(json.dumps(catalog_plan(4))), stream('{"schema": 2, "schema": 2}'),
                                    stream(json.dumps(catalog_plan()))])
        self.assertEqual((status, record['outcome'], record['reason']), (2, 'refused', 'invalid_plan'))
        first, second = record['attempts']
        self.assertEqual(first['error'], 'ready plan requires 5 to 8 beads')
        self.assertIn('duplicate JSON key', second['error'])
        self.assertIn(second['error'], record['detail'])
        self.assertFalse((self.output / 'plan.json').exists())

    def test_blocked_plan_is_kept_without_a_retry(self):
        status, record = self.plan([stream(json.dumps(blocked_plan())), stream(json.dumps(catalog_plan()))])
        self.assertEqual((status, record['outcome'], len(record['attempts'])), (3, 'blocked', 1))
        self.assertEqual(json.loads((self.output / 'plan.json').read_bytes())['questions'], [QUESTION])

    def test_untrusted_calls_are_refused_without_a_retry(self):
        good = json.dumps(catalog_plan())
        no_result = b''.join(stream(good).splitlines(keepends=True)[:-1])
        for name, first, reason in (
            ('wrong model', stream(good, model='GPT-6.2 Sol'), 'model_mismatch'),
            ('slug with a suffix', stream(good, model='composer-2.5-fast'), 'model_mismatch'),
            ('no model', stream(good, model=None), 'model_mismatch'),
            ('no init event', b''.join(stream(good).splitlines(keepends=True)[1:]), 'model_mismatch'),
            ('two models', stream(good, model='GPT-6.2 Sol') + stream(good), 'model_mismatch'),
            ('API key', stream(good, source='env'), 'api_key_route'),
            ('no result', no_result, 'no_result'),
        ):
            with self.subTest(name):
                shutil.rmtree(self.output, ignore_errors=True)
                status, record = self.plan([first, stream(good)])
                self.assertEqual((status, record['reason'], len(record['attempts'])), (2, reason, 1))
                self.assertEqual(record['attempts'][0]['outcome'], reason)
                self.assertFalse((self.output / 'plan.json').exists())
        shutil.rmtree(self.output)
        status, record = self.plan([stream(good, model='composer-2.5', usage=None)])
        self.assertEqual((status, record['tokens']), (0, None))

    def test_changed_checkout_is_refused(self):
        def edit(staging):
            (staging / 'checkout' / 'main.go').write_text('package main\n', encoding='utf-8')

        status, record = self.plan([stream(json.dumps(catalog_plan()))], effect=edit)
        self.assertEqual((status, record['reason']), (2, 'checkout_modified'))
        self.assertFalse((self.output / 'plan.json').exists())

    def test_export_matches_the_commit_and_refuses_links(self):
        target = self.work / 'export'
        self.assertEqual(runner.export_commit(self.repo, self.head, target), ['go.mod', 'main.go', 'main_test.go'])
        for name in ('go.mod', 'main.go', 'main_test.go'):
            self.assertEqual((target / name).read_bytes(), (ROOT / 'pilot' / name).read_bytes())
        # Uncommitted edits and ignored files in the operator's clone are not exported.
        (self.repo / 'notes.txt').write_text('local\n', encoding='utf-8')
        self.assertEqual(runner.export_commit(self.repo, self.head, self.work / 'again'),
                         ['go.mod', 'main.go', 'main_test.go'])
        with self.assertRaisesRegex(runner.Refused, 'does not name a commit'):
            runner.export_commit(self.repo, 'main', self.work / 'branch')
        with self.assertRaisesRegex(runner.Refused, 'invalid_base'):
            runner.export_commit(self.repo, 'f' * 40, self.work / 'missing')
        os.symlink('/etc/passwd', self.repo / 'link.go')
        env = {'PATH': os.environ['PATH'], 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull}
        for command in (['add', 'link.go'], ['-c', 'user.name=Planner test',
                                             '-c', 'user.email=planner@example.invalid', 'commit', '-q', '-m', 'Link']):
            subprocess.run(['git', '-C', str(self.repo), *command], check=True, env=env, timeout=60)
        linked = subprocess.check_output(['git', '-C', str(self.repo), 'rev-parse', 'HEAD'], text=True, env=env,
                                         timeout=60).strip()
        with self.assertRaisesRegex(runner.Refused, 'symlink or submodule'):
            runner.export_commit(self.repo, linked, self.work / 'linked')

    def test_arguments_and_output_directory_fail_closed(self):
        self.output.mkdir()
        base = ['--repo', str(self.repo), '--base-commit', self.head, '--spec', str(SPEC), '--image', IMAGE,
                '--login-volume', 'test-home', '--output', str(self.output)]
        for changed in ([], ['--image', 'gascity-factory-city:latest'], ['--base-commit', 'main'],
                        ['--login-volume', '/var/run/docker.sock'], ['--timeout-seconds', '0'],
                        ['--network', 'host']):
            with self.subTest(changed), contextlib.redirect_stderr(io.StringIO()), \
                    mock.patch.object(runner, 'run_container', side_effect=AssertionError('no container')):
                with self.assertRaises(SystemExit) as stopped:
                    runner.main([*base, *changed])
                self.assertEqual(stopped.exception.code, 2)
        self.assertEqual(list(self.output.iterdir()), [])


@unittest.skipUnless(os.getenv('PLANNER_RUNNER_DOCKER') == '1', 'opt-in Docker scenarios')
class PlannerRunnerDockerTests(unittest.TestCase):
    """The eight acceptance scenarios, with the fake CLI in real containers and the network off."""

    @classmethod
    def setUpClass(cls):
        cls.tag = f'gascity-planner-fixture:{uuid.uuid4().hex}'
        cls.volume = f'gascity-planner-test-{uuid.uuid4().hex}'
        cls.addClassCleanup(subprocess.run, ['docker', 'image', 'rm', '-f', cls.tag], capture_output=True,
                            timeout=120, check=False)
        cls.addClassCleanup(subprocess.run, ['docker', 'volume', 'rm', '-f', cls.volume], capture_output=True,
                            timeout=120, check=False)
        # Baked-in copies stand in for the factory files and tools the runner must hide.
        dockerfile = (f'FROM {GO_IMAGE}\n'
                      'COPY --chmod=755 cursor-agent /opt/cursor-agent/cursor-agent\n'
                      'COPY cursor-agent /opt/factory/baked-file\n'
                      'COPY --chmod=755 cursor-agent /usr/local/bin/baked-tool\n')
        with tempfile.TemporaryDirectory() as context:
            shutil.copyfile(FIXTURE, Path(context) / 'cursor-agent')
            subprocess.run(['docker', 'build', '--quiet', '--pull=false', '--network', 'none', '--tag', cls.tag,
                            '--file', '-', context], input=dockerfile.encode('ascii'), check=True,
                           capture_output=True, timeout=180)
        cls.image = subprocess.check_output(['docker', 'image', 'inspect', '--format', '{{.Id}}', cls.tag],
                                            text=True, timeout=60).strip()
        subprocess.run(['docker', 'volume', 'create', cls.volume], check=True, capture_output=True, timeout=60)

    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.work / 'repo'
        self.head = seed_repo(self.repo)
        self.output = self.work / 'output'

    def plan(self, *steps, timeout=60):
        """Store the fake's script as the login file, run the runner and return its status, record and PID."""
        store = ('mkdir -p /home/.config/cursor && cat > /home/.config/cursor/auth.json && '
                 'chown -R 10001:10001 /home && chmod 600 /home/.config/cursor/auth.json')
        subprocess.run(['docker', 'run', '--rm', '-i', '--pull', 'never', '--network', 'none', '--mount',
                        f'type=volume,src={self.volume},dst=/home', '--entrypoint', '/bin/sh', self.image,
                        '-c', store], input=json.dumps({'attempts': steps}).encode('utf-8'), check=True,
                       capture_output=True, timeout=120)
        child = subprocess.Popen(
            [sys.executable, '-B', str(RUNNER), '--repo', str(self.repo), '--base-commit', self.head,
             '--spec', str(SPEC), '--image', self.image, '--login-volume', self.volume, '--output', str(self.output),
             '--network', 'none', '--timeout-seconds', str(timeout)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        stdout, stderr = child.communicate(timeout=200)
        left = subprocess.check_output(['docker', 'ps', '-aq', '--filter',
                                        f'label=org.gascity.planner.pid={child.pid}'], text=True, timeout=60)
        self.assertEqual(left, '', 'the runner left a container behind')
        self.stderr = stderr
        return child.returncode, json.loads(stdout)

    def seen(self, number=1):
        """What the fake CLI observed inside the container during one call."""
        lines = (self.output / f'attempt-{number}.stream.jsonl').read_text(encoding='utf-8').splitlines()
        return next(event for event in map(json.loads, lines) if event['type'] == 'fixture')

    def assert_no_plan(self):
        self.assertFalse((self.output / 'plan.json').exists())

    def test_valid_plan(self):
        status, record = self.plan({'text': json.dumps(catalog_plan()), 'usage': USAGE,
                                    'preamble': 'I will read main.go first.'})
        self.assertEqual((status, record['outcome']), (0, 'ready'), self.stderr)
        self.assertEqual((record['requested_model'], record['cli_version']),
                         ('composer-2.5', 'offline-planner-fixture'))
        attempt, = record['attempts']
        self.assertEqual((attempt['reported_model'], attempt['tokens'], attempt['duration_ms']),
                         ('Composer 2.5', USAGE, 1200))
        self.assertEqual((record['tokens'], record['duration_ms']), (USAGE, attempt['wall_ms']))
        plan = json.loads((self.output / 'plan.json').read_bytes())
        self.assertEqual((plan['base_commit'], plan['spec_sha256'], len(plan['beads'])),
                         (self.head, runner.sha256(SPEC.read_bytes()), 5))
        checked = subprocess.run([sys.executable, '-B', str(ROOT / 'infra/planner/preflight.py'), '--checkout',
                                  str(ROOT / 'pilot'), '--spec', str(SPEC), str(self.output / 'plan.json')],
                                 capture_output=True, text=True, check=False, timeout=120)
        self.assertEqual(checked.returncode, 0, checked.stderr)
        seen = self.seen()
        self.assertEqual(seen['arguments'], ['--print', '--mode', 'ask', '--model', 'composer-2.5',
                                             '--output-format', 'stream-json', '--trust'])
        self.assertEqual((seen['cwd'], seen['uid'], seen['prompt_sha256']),
                         ('/planner/checkout', 10001, attempt['prompt_sha256']))
        # Besides Docker's own mounts, the container has the four inputs and the four tmpfs mounts.
        own = {path: mode for path, mode in seen['mounts'].items()
               if not path.startswith(('/proc', '/dev', '/sys', '/etc/'))}
        self.assertEqual(own, {
            '/': 'ro', '/planner/checkout': 'ro', '/planner/spec.md': 'ro', '/planner/plan-schema.json': 'ro',
            '/home/factory/.config/cursor/auth.json': 'ro', '/opt/factory': 'ro', '/usr/local/bin': 'ro',
            '/tmp': 'rw', '/home/factory': 'rw',
        })
        self.assertEqual({path for path in seen['mounts'] if path.startswith('/etc/')},
                         {'/etc/resolv.conf', '/etc/hostname', '/etc/hosts'})
        self.assertEqual((seen['planner'], seen['opt_factory'], seen['usr_local_bin']),
                         (['checkout', 'plan-schema.json', 'spec.md'], [], []))

    def test_blocked_plan(self):
        status, record = self.plan({'text': json.dumps(blocked_plan())}, {'text': json.dumps(catalog_plan())})
        self.assertEqual((status, record['outcome'], len(record['attempts'])), (3, 'blocked', 1), self.stderr)
        self.assertEqual(json.loads((self.output / 'plan.json').read_bytes())['questions'], [QUESTION])
        self.assertIn('questions for the owner', self.stderr)

    def test_invalid_json_then_valid_retry(self):
        status, record = self.plan({'text': 'Here is the plan.', 'usage': USAGE},
                                   {'text': json.dumps(catalog_plan()), 'usage': USAGE})
        self.assertEqual((status, record['outcome']), (0, 'ready'), self.stderr)
        first, second = record['attempts']
        self.assertEqual((first['outcome'], second['outcome']), ('invalid_plan', 'accepted'))
        self.assertIn('answer is not one JSON object', first['error'])
        self.assertIn(first['error'], (self.output / 'attempt-2.prompt.txt').read_text(encoding='utf-8'))
        self.assertEqual(self.seen(2)['prompt_sha256'], second['prompt_sha256'])
        self.assertEqual(record['tokens'], {key: 2 * value for key, value in USAGE.items()})

    def test_two_invalid_outputs(self):
        fenced = f'```json\n{json.dumps(catalog_plan())}\n```'
        status, record = self.plan({'text': json.dumps(catalog_plan(4))}, {'text': fenced})
        self.assertEqual((status, record['outcome'], record['reason']), (2, 'refused', 'invalid_plan'), self.stderr)
        first, second = record['attempts']
        self.assertEqual(first['error'], 'ready plan requires 5 to 8 beads')
        self.assertIn('answer is not one JSON object', second['error'])
        self.assertIn('planner: refused: invalid_plan', self.stderr)
        self.assert_no_plan()

    def test_timeout(self):
        started = time.monotonic()
        status, record = self.plan({'sleep': 120, 'text': json.dumps(catalog_plan())},
                                   {'text': json.dumps(catalog_plan())}, timeout=3)
        self.assertLess(time.monotonic() - started, 60)
        self.assertEqual((status, record['reason'], len(record['attempts'])), (2, 'timeout', 1), self.stderr)
        self.assertEqual(record['attempts'][0]['reported_model'], 'Composer 2.5')
        self.assert_no_plan()

    def test_wrong_reported_model(self):
        status, record = self.plan({'model': 'GPT-6.2 Sol', 'text': json.dumps(catalog_plan())},
                                   {'text': json.dumps(catalog_plan())})
        self.assertEqual((status, record['reason'], len(record['attempts'])), (2, 'model_mismatch', 1), self.stderr)
        self.assertEqual(record['attempts'][0]['reported_model'], 'GPT-6.2 Sol')
        self.assert_no_plan()

    def test_quota_error_is_not_retried(self):
        message = 'Error: usage limit reached for this billing period.'
        status, record = self.plan({'exit': 1, 'stderr': message}, {'text': json.dumps(catalog_plan())})
        self.assertEqual((status, record['reason'], len(record['attempts'])), (2, 'cli_failed', 1), self.stderr)
        self.assertEqual(record['attempts'][0]['exit_status'], 1)
        self.assertEqual((self.output / 'attempt-1.stderr').read_text(encoding='utf-8').strip(), message)
        self.assert_no_plan()

    def test_write_to_the_read_only_checkout_fails(self):
        status, record = self.plan({'write': True, 'text': json.dumps(catalog_plan())})
        self.assertEqual((status, record['outcome']), (0, 'ready'), self.stderr)
        writes = self.seen()['writes']
        self.assertEqual(set(writes), {'/planner/checkout/planner-fixture-write', '/planner/checkout/main.go',
                                       '/planner/spec.md', '/planner/plan-schema.json',
                                       '/home/factory/.config/cursor/auth.json'})
        self.assertEqual(set(writes.values()), {'EROFS'})
        clean = subprocess.check_output(['git', '-C', str(self.repo), 'status', '--porcelain'], text=True,
                                        timeout=60)
        self.assertEqual(clean, '')


if __name__ == '__main__':
    unittest.main()
