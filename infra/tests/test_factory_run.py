"""Exercise the host command with real Git and no Docker, Cursor, or model calls."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
PROFILE = dict(profile='auto-pilot-v1', requested_model='auto', provider='cursor')
COMMITS = [dict(bead='B1', stage=stage, commit=digit * 40) for stage, digit in [('red', '1'), ('green', '2')]]
FIX_COMMITS = [dict(row, commit=digit * 40) for row, digit in zip(COMMITS, '34')]
BATCH = ['seed', 'plan', 'launch', 'wait', 'collect']
STEPS = BATCH + ['review', 'check-publish']
FIX = ['fix-plan', 'fix-launch', 'fix-wait', 'fix-collect', 'recheck']
URL = 'https://github.com/mikkel250/gascity-stockroom-pilot/pull/7'
FAKE_COMMAND = 'import sys; sys.path.insert(0, "."); from infra.tests.test_factory_run import fake_command; fake_command()'


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fake_command():
    """Called in a child so a SIGKILL really loses all in-memory state, including the lock."""
    from infra.operator import batch_steps as batch
    from infra.publisher import stockroom
    from infra.reviewer import review_steps

    home = Path.home()
    if 'CLOCK' in os.environ:
        time.time = lambda: int(os.environ['CLOCK'])
    if mode_clock := os.environ.get('POLL_SECONDS'):
        clock = iter(range(0, 100000, int(mode_clock)))
        batch.monotonic = lambda: next(clock)

    mode = os.environ['SCENARIO']
    is_haiku = 'TEST_HAIKU' in os.environ
    batch.haiku.IMAGE = None if mode == 'unpinned' else 'sha256:' + 'd' * 64
    profile = (dict(profile='haiku-pilot-v1', requested_model='claude-haiku-5-5', provider='claude')
               if is_haiku else PROFILE)
    image_id = batch.haiku.IMAGE if is_haiku else batch.IMAGE
    running = home / 'running'
    city = home / 'city'
    git = subprocess.run
    if 'FAKE_MERGE' in os.environ:
        merged_sha, head_sha, tree_sha = os.environ['FAKE_MERGE'].split()
    else:
        merged_sha, head_sha, tree_sha = 'e' * 40, '9' * 40, 'a' * 40
    replace = os.replace

    def journal(src, dest, *args, **kwargs):
        path = Path(dest)
        if path.name == 'queue.json' and mode == 'kill-before-queued':
            event('before-queued')
        if path.name == 'run.json' and mode == 'kill-before-registered' and not path.exists():
            event('before-registered')
        replace(src, dest, *args, **kwargs)
        if path.name == 'queue.json':
            event('queued')
        if path.name == 'run.json':
            state = json.loads(path.read_bytes())
            if not state['tries']:
                event('registered')
            elif 'limit' in state['tries'][-1]:
                event('pause-summary' if 'summary' in state else 'pause-' + state['tries'][-1]['outcome'])
            elif 'billing_stop' in state['tries'][-1]:
                event('billing-' + state['tries'][-1]['outcome'])
            elif mode == 'kill-completed' and state.get('summary', {}).get('outcome') == 'merged':
                event('completed')

    seed = batch.fix_planner._seed

    def event(step, detail=''):
        with (home / 'calls').open('a') as log:
            print(step, detail, file=log)
        if mode == 'kill-' + step or os.environ.get('KILL_AT') == step:
            os.kill(os.getpid(), signal.SIGKILL)

    def make_seed(*args):
        base = seed(*args)
        event('seed')
        return base

    def check_options(image, login_volume, model):
        assert (image, login_volume, model) == (image_id, None if is_haiku else batch.LOGIN_VOLUME,
                                                profile['requested_model'])

    def review(bundle, base, candidate, spec, plan, output, *, run, image, login_volume, model='auto'):
        assert bundle.read_bytes() == b'candidate' and candidate == '2' * 40
        assert json.loads(plan.read_bytes())['base_commit'] == base
        assert spec.read_bytes() == (ROOT / 'benchmark/dev/D1/spec.md').read_bytes()
        check_options(image, login_volume, model)
        event('review')
        if mode in ('review-limit', 'review-overage'):
            from infra.tests.test_planner_runner import claude_stream
            try:
                batch.haiku.observe_call.get()(claude_stream('error', limits=rejection(), is_error=True,
                                                             paid=mode == 'review-overage'), 1)
            except Exception:  # The reviewer translates unexpected exceptions into internal_error.
                return dict(outcome='no_result', reason='internal_error')
        if mode in ('SIGHUP', 'SIGTERM'):
            with patch.object(subprocess, 'Popen') as popen:
                child = popen.return_value.__enter__.return_value
                child.wait.side_effect = lambda **kwargs: signal.raise_signal(getattr(signal, mode))
                review_steps.reviewer.run_container(['docker', 'run'], 'fake-review', None, None, 10)
        outcome = {'bad-review': 'review_failed', 'partial': 'no_result', 'no-repro': 'needs_person',
                   'kill-refusal': 'needs_person', 'interrupt-refusal': 'needs_person'}.get(
            mode, 'fix_needed' if mode in ('fix', 'recheck-refused', 'kill-fix-launch', 'kill-recheck-answer',
                                           'fix-plan-limit', 'recheck-limit') else 'clean')
        reason = {'no_result': 'missing_packet', 'needs_person': 'no_command'}.get(outcome, '')
        receipt = dict(schema=1, run=run, base=base, candidate=candidate, outcome=outcome, fix=None,
                       **review_steps._inputs(bundle, spec, plan))
        if reason:
            receipt['reason'] = reason
        (output / 'outcome.json').write_text(json.dumps(receipt))
        event('refusal' if outcome == 'needs_person' else 'review-answer')
        if mode == 'interrupt-refusal':
            raise KeyboardInterrupt
        return dict(outcome=outcome, reason=reason)

    def fix_plan(review_dir, bundle, spec, output, *, image, login_volume, model='auto'):
        check_options(image, login_volume, model)
        assert json.loads((review_dir / 'outcome.json').read_bytes())['outcome'] == 'fix_needed'
        assert bundle.read_bytes() == b'candidate' and spec.name == 'spec.md'
        event('fix-plan')
        if mode == 'fix-plan-limit':
            from infra.tests.test_planner_runner import claude_stream
            batch.haiku.observe_call.get()(claude_stream('error', limits=rejection(), is_error=True), 1)
        (output / 'spec.md').write_bytes(b'fix spec')
        (output / 'seed.bundle').write_bytes(b'fix seed')
        (output / 'plan.json').write_text(json.dumps(dict(base_commit='c' * 40, beads=[dict(id='B1', needs=[])])))
        (output / 'planner-run.json').write_text('{}')
        return dict(outcome='ready', reason='', seed='c' * 40)

    def recheck(review_dir, fix_dir, bundle, spec, fix_bundle, candidate, output, *, run, image, login_volume,
                model='auto'):
        check_options(image, login_volume, model)
        assert bundle.read_bytes() == b'candidate' and fix_bundle.read_bytes() == b'fixed' and candidate == '4' * 40
        assert spec.read_bytes() != (fix_dir / 'spec.md').read_bytes()
        event('recheck')
        if mode == 'recheck-limit':
            from infra.tests.test_planner_runner import claude_stream
            batch.haiku.observe_call.get()(claude_stream('error', limits=rejection(), is_error=True), 1)
        receipt = json.loads((review_dir / 'outcome.json').read_bytes())
        outcome = 'returned_to_planner' if mode in ('recheck-refused', 'kill-recheck-answer') else 'fixed'
        fix = dict(run=run, seed='c' * 40, candidate=candidate,
                   **review_steps._inputs(fix_bundle, fix_dir / 'spec.md', fix_dir / 'plan.json'))
        (output / 'outcome.json').write_text(json.dumps(dict(receipt, outcome=outcome, fix=fix)))
        event('recheck-answer')
        return dict(outcome=outcome, reason='', gaps=[dict(id='F1')] if mode == 'recheck-refused' else [])

    def publisher(argv):
        def arg(name):
            return argv[argv.index('--' + name) + 1]
        assert arg('base') == (home / 'base').read_text()
        if arg('base') == merged_sha:
            repo = Path(arg('repo'))
            assert repo.name == 'base.git' and repo.parent.name.startswith('fetch-base.')
        else:
            assert arg('repo') == str(home)
        assert arg('target') == 'mikkel250/gascity-stockroom-pilot'
        receipt = json.loads(Path(arg('review')).read_bytes())
        fixed = receipt['outcome'] == 'fixed'
        assert fixed or receipt['outcome'] == 'clean'
        assert fixed == ('--fix-run-id' in argv)
        for prefix in (['', 'fix-'] if fixed else ['']):
            assert arg(prefix + 'run-id') == (receipt['fix'] if prefix else receipt)['run']
            verdict = json.loads(Path(arg(prefix + 'lineage')).read_bytes())
            assert verdict['reason'] == 'pass' and verdict['bundle_sha256'] == digest(Path(arg(prefix + 'bundle')))
            assert verdict['plan_sha256'] == digest(Path(arg(prefix + 'plan')))
            assert verdict['commits'] == json.loads(Path(arg(prefix + 'chain')).read_bytes())['commits']
        if '--check-only' in argv:
            assert '--publish' not in argv
            event('check-publish')
            return dict(reason='pass', state='checked', candidate='9' * 40)
        assert '--publish' in argv
        if mode == 'drift':
            return dict(reason='base_drift', state='not_published')
        pr = home / 'pr'
        if pr.exists():
            assert json.loads(pr.read_bytes()) == argv
        else:
            pr.write_text(json.dumps(argv))
            event('create')
        event('publish')  # Lose the receipt after the PR has been opened.
        return dict(reason='pass', state='open_pr', candidate=head_sha, url=URL, number=7, base=arg('base'),
                    tree=tree_sha, branch='stockroom-' + head_sha, upstream=arg('target'),
                    fork='mikkel250-alt/gascity-stockroom-pilot')

    def merge(target, receipt, *, recover, before_request):
        assert target.base == receipt['base'] == (home / 'base').read_text()
        assert target.upstream == receipt['upstream'] and receipt['candidate'] == head_sha
        assert receipt['url'] == URL and receipt['reason'] == 'pass'
        event('read-pr')
        if recover:
            event('recover')
        if mode == 'offline':
            raise stockroom.Refused('transport_error')
        if mode == 'checks-pending':
            raise stockroom.Refused('checks_pending')
        if mode == 'merge-drift':
            raise stockroom.Refused('base_drift')
        if (home / 'merged').exists():
            assert recover
        else:
            before_request()
            if mode == 'lost-request':
                event('merge')
                raise stockroom.Refused('transport_error')
            (home / 'merged').touch()
            event('merge')
            if mode == 'lost-response':
                raise stockroom.Refused('transport_error')
            if mode == 'unreadable-response':
                raise KeyError('sha')
            if mode == 'wrong-parents':
                raise stockroom.MergedUnverified('e' * 40)
        return merged_sha

    def sync_fork(target, commit):
        assert (home / 'merged').exists() and commit == merged_sha
        event('sync-fork')
        if mode == 'fork-failure':
            raise stockroom.Refused('transport_error')

    def planner(argv):
        assert '--run-mode' in argv and argv[argv.index('--image') + 1] == image_id
        assert ('--login-volume' in argv) == (not is_haiku)
        out = Path(argv[argv.index('--output') + 1])
        out.mkdir()
        base = argv[argv.index('--base-commit') + 1]
        spec = Path(argv[argv.index('--spec') + 1])
        event('plan')
        if mode in ('plan-limit', 'plan-paid'):
            from infra.tests.test_planner_runner import claude_stream
            data = claude_stream('NOT_FOR_LOGS', limits=rejection(), paid=mode == 'plan-paid', is_error=True)
            (home / 'login-container').write_text(str(os.getpid()))  # Killed, or docker rm failed.
            batch.haiku.observe_call.get()(data, 1)
            (out / 'planner-run.json').write_text(json.dumps(dict(profile, outcome='refused', reason='provider_error')))
            return 2
        plan = dict(status='ready', base_commit=base, spec_sha256=digest(spec), beads=[dict(id='B1', needs=[])])
        if mode == 'blocked':
            plan.update(status='blocked', questions=[{'question': 'Which records?'}])
        (out / 'plan.json').write_text(json.dumps(plan))
        record = dict(profile, outcome=plan['status'], plan_sha256=digest(out / 'plan.json'))
        if mode == 'provider':
            record.update(outcome='refused', reason='cli_failed')
        (out / 'planner-run.json').write_text(json.dumps(record))
        return {'blocked': 3, 'provider': 2}.get(mode, 0)

    def rejection():
        return dict(status='rejected', rateLimitType='five_hour', resetsAt=int(time.time()) + 600,
                    isUsingOverage=False, overageStatus='allowed' if mode in ('plan-paid', 'review-overage') else 'rejected',
                    detail='NOT_FOR_LOGS')

    def quota(command, name, stdout, stderr, timeout):
        from infra.tests.test_planner_runner import claude_stream
        assert is_haiku and image_id in command and '/opt/claude/claude' in command
        assert command[command.index('--model') + 1] == 'claude-haiku-5-5'
        assert command[command.index('--tools') + 1] == ''
        assert command[-1] == 'Reply OK' and 'CLAUDE_CODE_OAUTH_TOKEN' in command
        event('quota')
        paid = mode == 'paid' or (mode == 'paid-launch' and running.exists())
        high = mode == 'weekly' or (mode == 'weekly-launch' and running.exists())
        limits = {'using-overage': dict(isUsingOverage=True), 'rejected': dict(status='rejected'),
                  'missing-week': dict(unifiedWindows={})}.get(mode)
        if mode == 'exactly-29':
            limits = dict(unifiedWindows=dict(seven_day=dict(utilization=0.29, resetsAt=int(time.time()) + 600)))
        if high:
            limits = dict(unifiedWindows=dict(seven_day=dict(utilization=0.85, resetsAt=int(time.time()) + 600)))
        if mode in ('limit', 'limit-launch', 'success-rejected', 'held-on-wake') and (mode != 'limit-launch' or running.exists()):
            limits = rejection()
        failed = (limits or {}).get('status') == 'rejected' and mode != 'success-rejected'
        data = claude_stream('OK', paid=paid, is_error=mode == 'error' or failed, limits=limits)
        if mode == 'missing-event':
            data = b'\n'.join(line for line in data.splitlines() if b'rate_limit_event' not in line)
        stdout.write_bytes(data)
        return 0

    def tool(argv, **kwargs):
        args = list(map(str, argv))
        if args[0] == 'git':
            if 'fetch' in args:
                assert args[-2] == 'https://github.com/mikkel250/gascity-stockroom-pilot.git'
                assert args[-1] == merged_sha
                event('fetch', args[-1])
                args[-2] = str(home / 'upstream.git')
                kwargs['env']['GIT_ALLOW_PROTOCOL'] = 'file'
                return git(args, **kwargs)
            return git(argv, **kwargs)

        def reply(value='', code=0):
            text = value if isinstance(value, str) else json.dumps(value)
            return subprocess.CompletedProcess(args, code, text.encode(), b'')

        if args[0] == 'osascript':
            event('notify')
            return reply(code=int('NOTIFY_FAILS' in os.environ))
        if args[0] == 'open':
            assert args == ['open', '-g', '-a', 'Docker']
            event('open')
            return reply()
        if args[:2] == ['docker', 'info']:
            event('info')
            if mode == 'hold-tick':
                print('locked', flush=True)
                assert input() == 'continue'
            return reply(code=int(mode == 'docker-down'))
        if args[0] == 'infra/operator/claude-factory-up':
            assert is_haiku and args[2] == image_id and not running.exists()
            event('haiku-up')
            if mode == 'up-failed':
                return subprocess.CompletedProcess(args, 2, b'starting sk-ant-fake_1-abc\n',
                                                   b'no address pools sk-ant-fake2\n')
            city.write_text(args[1] + '-city-1')
            running.write_text(city.read_text())
            return reply('NOT_FOR_LOGS')
        if args[0] == 'cursor-agent':
            assert not is_haiku
            if args[1:] == ['status']:
                return reply('✓ Logged in as NOT_FOR_LOGS@example.invalid\n')
            assert args[1:] == ['usage', '--json']
            event('usage')
            paid = (mode == 'paid' or (mode == 'paid-launch' and running.exists())
                    or (mode == 'paid-review' and (home / 'snapshot').exists() and not running.exists()))
            return reply(dict(payAsYouGo=dict(mode='enabled' if paid else 'disabled'), login='NOT_FOR_LOGS',
                              usedPercent=100, resetsAt='2027-01-08T00:00:00Z'))
        if args[0] == 'bash':
            assert args[1].endswith('/volume-snapshot.sh') and not running.exists()
            snapshot = Path(args[args.index('--backup-dir') + 1])
            snapshot.mkdir()
            archive = snapshot / 'city-data.tar.gz'
            archive.write_bytes(b'archive')
            manifest = dict(compose_project=args[args.index('--project') + 1], archive_sha256={'data': digest(archive)})
            (snapshot / 'manifest.json').write_text(json.dumps(manifest))
            return reply()
        assert args[0] == 'docker', args
        if args[1] == '--context':
            args = args[3:]
        else:
            args = args[1:]
        if args[0] == 'ps':
            if '--filter' in args:
                event('filter', args[-1])
                left = home / 'login-container'
                return reply('login-1' if left.exists() and args[-1].endswith('planner.pid=' + left.read_text()) else '')
            return reply('gascity-dev-other-city-1' if mode == 'busy' else running.read_text() if running.exists() else '')
        if args[0] == 'volume':
            return reply(batch.LOGIN_VOLUME)
        if args[0] == 'image':
            return reply(image_id)
        if args[0] == 'compose':
            project = args[args.index('-p') + 1]
            assert project.startswith('gascity-frun-')
            if 'down' in args:
                assert '--volumes' not in args and '-v' not in args
                assert not city.exists() or city.read_text() == project + '-city-1'
                running.unlink(missing_ok=True)
                city.unlink(missing_ok=True)
                event('down', project)
                return reply()
            assert not is_haiku and not running.exists()
            assert '--wait' in args and '--no-build' in args and 'never' in args
            city.write_text(project + '-city-1')
            running.write_text(city.read_text())
            return reply()
        if args[0] == 'inspect':
            if not city.exists():
                return subprocess.CompletedProcess(args, 1, b'', f'error: no such object: {args[-1]}'.encode())
            if '{{.Image}}' in args:
                return reply('other' if mode == 'image' else image_id)
            return reply(dict(Running=running.exists(), StartedAt=(home / 'start').read_text()))
        if args[0] == 'stop':
            event('stop', args[-1])
            running.unlink(missing_ok=True)
            return reply()
        if args == ['rm', '-f', 'login-1']:
            if 'RM_FAILS' in os.environ:
                return reply(code=1)
            (home / 'login-container').unlink()
            event('login-removed')
            return reply()
        if args[0] == 'rm':
            assert args[1:] == ['-f', 'fake-review']
            event('removed')
            return reply()
        if 'cursor-agent status' in args[-1]:
            assert 'usage' not in args[-1]  # The image's CLI doesn't have that command.
            if mode == 'unknown-login':
                return reply('✓ Logged in')
            if mode == 'wrong-login' and args[0] == 'exec':
                return reply('✓ Logged in as OTHER_NOT_FOR_LOGS@example.invalid')
            return reply('✓ Logged in as NOT_FOR_LOGS@example.invalid')
        if args[0] == 'run':
            assert not is_haiku
            return reply()
        assert args[0] == 'exec' and running.read_text() in args, args
        if 'pilot-run' in args:
            action = args[args.index('pilot-run') + 1]
            if action == 'prepare':
                base = json.loads((home / 'plan.json').read_bytes())['base_commit']
                return reply('run-fix' if base == 'c' * 40 else 'run-1234')
            if action == 'launch':
                event('launch', running.read_text())
                plan = home / 'plan.json'
                if args[-1] == 'run-fix':
                    event('fix-launch')
                snapshot = dict(profile, run=args[-1], base=json.loads(plan.read_bytes())['base_commit'],
                                plan_sha256=digest(plan), config_sha256='a' * 64, main='b' * 40, beads=['B1'])
                if mode == 'wrong-beads':
                    snapshot['beads'] = ['B2']
                (home / 'snapshot').write_text(json.dumps(snapshot))
                return reply('Workflow bead: w1\nLaunch snapshot:\n' + json.dumps(snapshot) + '\n')
            if action == 'wait':
                assert args[-1].endswith('s') and 0 < int(args[-1][:-1]) <= 60
                event('wait')
                if mode == 'unreadable' or (home / 'calls').read_text().count('wait ') == 1:
                    if mode == 'slow-read':
                        raise subprocess.TimeoutExpired(args, 180)
                    if mode in ('failed-read', 'failed-events', 'damaged', 'unreadable'):
                        return subprocess.CompletedProcess(args, 3, b'', {
                            'failed-events': b'pilot-run: events watch failed: timeout',
                            'damaged': b'pilot-run: malformed events cursor for run-1234'}.get(
                            mode, b'pilot-run: could not read workflow bead w1'))
                    if mode in ('failed-guard', 'open-hold'):
                        return reply(code=2)
                if 'batch-limit' in mode or mode in ('batch-hold', 'poll-twice', 'stale-hold', 'mixed-hold'):
                    if mode != 'poll-twice' or (home / 'calls').read_text().count('wait ') < 2:
                        return reply(code=2)
                if mode == 'interrupt-wait':
                    raise KeyboardInterrupt
                if mode == 'lost-wait':
                    return reply(code=1)
                if mode == 'remote-interrupt':
                    return subprocess.CompletedProcess(args, 3, b'', b'pilot-run: wait interrupted')
                if mode == 'timeout-guard':
                    return reply(code=2)
                if mode in ('fail', 'fail-report', 'fail-killed-report', 'fail-signal-report'):
                    return reply('Run run-1234: fail (workflow w1)', 1)
                return reply('Run run-1234: pass (workflow w1)')
            if action == 'report':
                event('report')
                if 'batch-limit' in mode:
                    return reply('B1 green attempt 1: no verdict, 1 launch\nNOT_FOR_LOGS\n')
                if mode == 'fail-report':
                    raise subprocess.TimeoutExpired(args, 120)
                if mode == 'fail-signal-report':
                    signal.raise_signal(signal.SIGTERM)
                if mode == 'fail-killed-report':
                    os.kill(os.getpid(), signal.SIGKILL)
                return reply('B1 green attempt 2: quality (bad test)\nAccepted 1 of 2 stages')
            assert action == 'verify'
            event('collect')
            snap = json.loads((home / 'snapshot').read_bytes())
            if mode == 'mismatch':
                snap['config_sha256'] = 'f' * 64
            commits = FIX_COMMITS if snap['run'] == 'run-fix' else COMMITS
            return reply(dict(schema=1, commits=commits, **{k: snap[k] for k in
                              ('base', 'profile', 'config_sha256', 'plan_sha256')}))
        if args[-1].endswith('validate-profile.py'):
            return reply(profile)
        if args[-1].endswith('/last-cli'):
            event('worker-log')
            return reply('start 123\nreturned 1\nNOT_FOR_LOGS\n')
        if 'status' in args:
            if (home / 'snapshot').exists() and (home / 'calls').read_text().splitlines()[-1] == 'wait ' and (
                    'batch-limit' in mode or mode in ('batch-hold', 'stale-hold', 'mixed-hold')):
                marker = dict(guard='hold', id='abc-123', phase='worker', cli='claude', provider='claude',
                              exit_code=1, cli_exit_code=1,
                              reaped_all=True, at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time())), **{'class': 'cli_exit_failure'})
                if mode != 'batch-hold':
                    marker['rate_limit_event'] = dict(type='rate_limit_event', rate_limit_info=rejection())
                if mode == 'stale-hold':
                    marker['at'] = '2027-01-01T22:00:00Z'
                return reply(dict(marker, detail='NOT_FOR_LOGS', markers=[marker] * (2 if mode == 'mixed-hold' else 1)))
            assert args[-2].endswith('/' + profile['provider'] + '-guard')
            if mode == 'timeout-guard' and (home / 'snapshot').exists():
                return reply(code=1)
            polled = (home / 'calls').read_text().count('wait ') if (home / 'calls').exists() else 0
            if mode == 'failed-guard' and polled == 1:
                return reply(code=1)
            held = (mode == 'open-hold' and polled == 1
                    or mode in ('held', 'held-on-wake') and (home / 'snapshot').exists())
            return reply(dict(guard='hold' if held or mode == 'prehold' else 'clear'))
        if 'mktemp' in args[-1]:
            return reply('/factory/pilot-runs/.seed-12345678')
        if args[-1].endswith(('/spec.md', '/seed.bundle')) and kwargs['input'].startswith(b'fix '):
            event('upload', kwargs['input'].decode())
        if args[-1].endswith('/plan.json'):
            (home / 'plan.json').write_bytes(kwargs['input'])
        if 'refs/heads/main' in args:
            return reply('b' * 40)
        return reply()

    def export(args, receipt):
        assert not running.exists() and digest(args.snapshot) == args.snapshot_sha256
        args.output.write_bytes(b'fixed' if args.base == 'c' * 40 else b'candidate')
        receipt.update(base=args.base, candidate=args.candidate, bundle_sha256=digest(args.output),
                       snapshot_sha256=args.snapshot_sha256)
        event('export')

    def lineage(argv):
        assert '--spec' in argv and not running.exists()
        bundle, plan, candidate = argv[-3:]
        event('lineage')
        commits = FIX_COMMITS if Path(bundle).read_bytes() == b'fixed' else COMMITS
        result = dict(base=json.loads(Path(plan).read_bytes())['base_commit'], candidate=candidate, commits=commits,
                      beads=1, judged=2, plan_sha256=digest(Path(plan)), bundle_sha256=digest(Path(bundle)))
        if mode == 'bad-bundle':
            return 3, dict(result, reason='invalid_bundle')
        if mode == 'lineage':
            return 1, dict(result, reason='green_failed')
        return 0, dict(result, reason='pass')

    with (patch.object(os, 'replace', journal), patch.object(time, 'sleep'),
          patch.object(subprocess, 'run', tool), patch.object(batch.fix_planner, '_seed', make_seed),
          patch.object(batch.runner, 'run_container', quota), patch.object(batch.runner, 'main', planner),
          patch.object(batch.export_candidate, 'export', export),
          patch.object(batch.lineage, 'run', lineage), patch.object(review_steps, 'review', review),
          patch.object(review_steps, 'plan_fix', fix_plan), patch.object(review_steps, 'recheck', recheck),
          patch.object(stockroom, 'run', publisher), patch.object(stockroom, 'merge', merge),
          patch.object(stockroom, 'sync_fork', sync_fork)):
        runpy.run_path(str(ROOT / 'infra/operator/factory-run'), run_name='__main__')


class FactoryRunTests(unittest.TestCase):
    def prepare(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (self.home / '.gitconfig').write_text('[init]\n defaultObjectFormat = sha256\n')
        (self.home / 'start').write_text('2027-01-01T00:00:00Z')
        self.env = dict(HOME=str(self.home), PATH=os.environ['PATH'])
        self.git('init', '--object-format=sha1', '-q')
        (self.home / 'go.mod').write_bytes((ROOT / 'benchmark/stockroom/go.mod').read_bytes())
        self.git('add', 'go.mod')
        self.git('-c', 'user.name=Tester', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'base')
        self.new = ['new', '--repo', str(self.home), '--spec', str(ROOT / 'benchmark/dev/D1/spec.md'),
                    '--base', self.git('rev-parse', 'HEAD')]
        (self.home / 'base').write_text(self.new[-1])
        self.root = self.home / '.local/state/gascity/factory-runs'

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.home, env=self.env, text=True).strip()

    def command(self, mode='', *, resume=False, status=0, publish=False, merge=False):
        args = ['resume', self.directory.name] if resume else self.new
        if publish:
            args = [*args, '--publish']
        if merge:
            args = [*args, '--merge']
        p = subprocess.run([sys.executable, '-IBc', FAKE_COMMAND, *args], env=dict(self.env, SCENARIO=mode), cwd=ROOT,
                           text=True, capture_output=True, timeout=10)
        self.assertEqual(p.returncode, status, p.stdout + p.stderr)
        state, = self.root.glob('*/run.json')
        self.directory = state.parent
        self.data = json.loads(state.read_bytes())
        self.tries = self.data['tries']
        self.calls = (self.home / 'calls').read_text().splitlines()
        self.assertNotIn('NOT_FOR_LOGS', p.stdout + p.stderr)
        return p.stdout + p.stderr

    def test_clean_run_with_sha256_global_default(self):
        self.prepare()
        screen = self.command()
        self.assertIn('ready to publish', screen)
        self.assertIn(f'resume {self.directory.name} --publish', screen)
        self.assertFalse(self.data['publish'])
        self.assertEqual([t['step'] for t in self.tries], STEPS)
        for t in self.tries:
            self.assertEqual(t['outcome'], 'pass')
            self.assertTrue(t['start'] and t['end'] and t['pid'] and t['hashes'])
            self.assertEqual((t['profile'], t['requested_model']), ('auto-pilot-v1', 'auto'))
            self.assertEqual(t['model_reason'], 'only approved profile with quota')
        seed = self.tries[0]['seed']
        self.assertEqual(len(seed), 40)
        bundle, = self.directory.glob('*/seed.bundle')
        self.git('fetch', '-q', str(bundle), 'refs/heads/seed')
        self.assertEqual(self.git('rev-list', '--parents', '-1', seed), seed)
        self.assertEqual(self.git('rev-parse', seed + '^{tree}'), self.git('rev-parse', 'HEAD^{tree}'))
        self.assertFalse((self.home / 'running').exists())
        for path in self.directory.rglob('*'):
            if path.is_file():
                self.assertNotIn(b'NOT_FOR_LOGS', path.read_bytes())
        self.command(resume=True)
        self.assertEqual(len(self.tries), len(STEPS))
        self.assertNotIn('create ', self.calls)
        self.assertIn(URL, self.command(resume=True, publish=True))
        self.assertTrue(self.data['publish'])
        summary = self.data['summary']
        self.assertEqual((summary['url'], summary['outcome'], summary['review']), (URL, 'open_pr', 'clean'))
        self.assertEqual((summary['original'], summary['candidate']), ('2' * 40, '9' * 40))
        self.assertGreater(summary['total_seconds'], 0)
        self.assertEqual(self.calls.count('review '), 1)
        self.assertEqual(self.calls.count('create '), 1)

    def test_merge_after_publish_only_and_resume_once(self):
        for start in ('new', 'ready to publish', 'open_pr'):
            with self.subTest(start=start):
                self.prepare()
                if start != 'new':
                    self.command(publish=start == 'open_pr')
                    self.assertEqual(self.data['summary']['outcome'], start)
                    self.data.pop('merge', None)  # Runs saved before --merge existed.
                    (self.directory / 'run.json').write_text(json.dumps(self.data))
                    self.command(resume=True)
                    self.assertNotIn('read-pr ', self.calls)
                self.command(merge=True, resume=start != 'new')
                self.assertTrue(self.data['publish'] and self.data['merge'])
                self.assertEqual([t['step'] for t in self.tries[-3:]], ['publish', 'merge', 'sync-fork'])
                self.assertEqual(self.calls[-4:], ['publish ', 'read-pr ', 'merge ', 'sync-fork '])
                summary = self.data['summary']
                self.assertEqual((summary['outcome'], summary['url'], summary['merge_commit'], summary['candidate']),
                                 ('merged', URL, 'e' * 40, '9' * 40))
                self.command(resume=True, merge=True)
                for event in ('review', 'publish', 'merge', 'sync-fork'):
                    self.assertEqual(self.calls.count(event + ' '), 1)

    def test_merge_refuses_other_targets_before_start(self):
        for target in ('mikkel250/gasCity', 'mikkel250/gascity-catalog-pilot', 'other/gascity-stockroom-pilot'):
            with self.subTest(target=target):
                self.prepare()
                result = subprocess.run([sys.executable, '-IBc', FAKE_COMMAND, *self.new, '--merge', '--target', target],
                                        env=dict(self.env, SCENARIO=''), cwd=ROOT, text=True, capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn('wrong_target', result.stderr)
                self.assertFalse(list(self.root.glob('*/run.json')))
                self.assertFalse((self.home / 'calls').exists())

    def test_merge_requires_unchanged_passing_publisher_receipt(self):
        self.prepare()
        self.command('drift', merge=True, status=1)
        self.assertEqual(self.tries[-1]['step'], 'publish')
        self.assertNotIn('read-pr ', self.calls)
        self.prepare()
        self.command(publish=True)
        (self.directory / 'publish.1/publisher.json').write_text('{}')
        self.assertIn('changed', self.command(resume=True, merge=True, status=1))
        self.assertNotIn('read-pr ', self.calls)

    def test_merge_requires_receipt_matching_publish_record(self):
        for field, value in (('head', '5' * 40), ('url', URL + '0')):
            with self.subTest(field=field):
                self.prepare()
                self.command(publish=True)
                self.tries[-1][field] = value
                (self.directory / 'run.json').write_text(json.dumps(self.data))
                self.command(resume=True, merge=True, status=1)
                self.assertEqual(self.data['summary']['reason'], 'pr_mismatch')
                self.assertNotIn('read-pr ', self.calls)
        # A non-passing publish would normally be caught before entering the merge step.
        factory = runpy.run_path(str(ROOT / 'infra/operator/factory-run'))
        self.prepare()
        self.command(publish=True)
        self.tries[-1]['outcome'] = 'no_result'
        run = factory['Run'](self.directory, self.data)
        with patch.object(factory['stockroom'], 'merge') as request:
            with self.assertRaisesRegex(factory['batch'].Stop, 'pr_mismatch'):
                factory['merge'](run)
        request.assert_not_called()

    def test_merge_resumes_after_lost_response_or_interrupted_read(self):
        for mode in ('lost-response', 'unreadable-response', 'kill-read-pr'):
            with self.subTest(mode=mode):
                self.prepare()
                self.command(mode, merge=True, status=-signal.SIGKILL if mode == 'kill-read-pr' else 1)
                if mode != 'kill-read-pr':
                    self.assertEqual(self.data['summary']['outcome'], 'no_result')
                self.command(resume=True)
                self.assertEqual(self.data['summary']['outcome'], 'merged')
                self.assertEqual(self.calls.count('recover '), 1)
                self.assertEqual(self.calls.count('merge '), 1)

    def test_merge_only_spends_requests_and_recovers_after_second_interruption(self):
        self.prepare()
        self.command('offline', merge=True, status=1)
        self.command('offline', resume=True, status=1)
        self.assertEqual(self.data['summary']['outcome'], 'no_result')
        self.command('lost-request', resume=True, status=1)
        self.assertEqual(self.data['summary']['outcome'], 'no_result')
        self.command('kill-merge', resume=True, status=-signal.SIGKILL)
        self.assertTrue(self.tries[-1]['merge_requested'])
        self.command(resume=True)
        self.assertEqual(self.data['summary']['outcome'], 'merged')
        self.assertEqual(self.calls.count('merge '), 2)
        self.assertEqual(self.calls.count('sync-fork '), 1)

    def test_merge_never_sends_a_third_request(self):
        self.prepare()
        self.command('lost-request', merge=True, status=1)
        self.command('lost-request', resume=True, status=1)
        self.assertEqual(self.data['summary']['outcome'], 'no_result')
        self.command(resume=True, status=1)
        self.assertEqual(self.data['summary']['outcome'], 'needs_person')
        self.assertEqual(self.calls.count('read-pr '), 3)
        self.assertEqual(self.calls.count('merge '), 2)

    def test_merge_pauses_without_spending_try_or_repeating_publish_or_cleanup(self):
        self.prepare()
        self.command(publish=True)
        published = self.tries[-1]
        start = len(self.calls)
        for _ in range(2):
            self.command('checks-pending', resume=True, merge=True, status=75)
            summary = self.data['summary']
            self.assertEqual((summary['outcome'], summary['reason'], summary['url']), ('paused', 'checks_pending', URL))
        self.assertEqual(self.calls[start:], ['read-pr '] * 2)
        self.command(resume=True)
        self.assertEqual(self.data['summary']['outcome'], 'merged')
        self.assertEqual([t for t in self.tries if t['step'] == 'publish'], [published])
        self.assertEqual(self.calls[start + 2:], ['read-pr ', 'merge ', 'sync-fork '])

    def test_merge_unverified_records_commit_and_stops_before_sync(self):
        self.prepare()
        self.command('wrong-parents', merge=True, status=1)
        self.command(resume=True, status=1)
        for record in (self.tries[-1], self.data['summary']):
            self.assertEqual((record['outcome'], record['reason']), ('fail', 'merged_unverified'))
            self.assertEqual((record['merge_commit'], record['url']), ('e' * 40, URL))
        self.assertEqual(self.calls.count('merge '), 1)
        self.assertNotIn('sync-fork ', self.calls)

    def test_merge_drift_is_final_and_keeps_url(self):
        self.prepare()
        self.command('merge-drift', merge=True, status=1)
        self.command(resume=True, status=1)
        summary = self.data['summary']
        self.assertEqual((summary['outcome'], summary['reason'], summary['url']), ('fail', 'base_drift', URL))
        self.assertEqual(self.calls.count('read-pr '), 1)
        self.assertNotIn('sync-fork ', self.calls)

    def test_interrupted_merge_and_failed_sync_recover_separately(self):
        self.prepare()
        self.command('kill-merge', merge=True, status=-signal.SIGKILL)
        self.command('fork-failure', resume=True, status=1)
        self.assertEqual(self.tries[-2]['outcome'], 'pass')
        self.assertEqual(self.tries[-1]['step'], 'sync-fork')
        summary = self.data['summary']
        self.assertEqual((summary['outcome'], summary['url'], summary['merge_commit']), ('no_result', URL, 'e' * 40))
        self.assertIn('fork', summary['reason'])
        self.command(resume=True)
        self.assertEqual(self.data['summary']['outcome'], 'merged')
        self.assertEqual(self.calls.count('publish '), 1)
        self.assertEqual(self.calls.count('read-pr '), 2)
        self.assertEqual(self.calls.count('merge '), 1)
        self.assertEqual(self.calls.count('sync-fork '), 2)

    def haiku(self):
        self.prepare()
        self.env['TEST_HAIKU'] = '1'
        self.new.extend(['--profile', 'haiku-pilot-v1'])
        self.env['CLOCK'] = '1798848000'  # 2027-01-02T00:00:00Z

    def advance(self, seconds=601):
        self.env['CLOCK'] = str(int(self.env['CLOCK']) + seconds)

    def reserve(self, settings='{"claude":85}'):
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / 'stop-percent.json').write_text(settings)

    def test_limit_no_early_wake_and_no_try_spent(self):
        for mode in ('limit', 'plan-limit', 'limit-launch', 'review-limit', 'fix-plan-limit', 'recheck-limit'):
            with self.subTest(mode=mode):
                self.haiku()
                self.command(mode, status=75)
                last = self.tries[-1]
                self.assertEqual(last['outcome'], 'paused')
                self.assertEqual(last['limit']['provider'], 'claude')
                self.assertEqual(last['limit']['window'], 'five_hour')
                self.assertEqual(last['limit']['record']['resetsAt'], int(self.env['CLOCK']) + 600)
                self.assertEqual(last['until'], '2027-01-02T00:10:00Z')
                self.assertNotIn('NOT_FOR_LOGS', json.dumps(last))
                calls = self.calls
                self.command(resume=True, status=75)
                self.assertEqual(calls, self.calls)
                self.advance()
                self.command(resume=True)
                self.assertEqual(self.data['summary']['outcome'], 'ready to publish')

    def test_every_model_step_checks_the_subscription_first(self):
        self.haiku()
        self.command('fix')
        steps = [c.split()[0] for c in self.calls if c.split()[0] in
                 ('quota', 'plan', 'launch', 'review', 'fix-plan', 'recheck')]
        self.assertEqual(steps[::2], ['quota'] * 6)
        self.assertEqual(steps[1::2], ['plan', 'launch', 'review', 'fix-plan', 'launch', 'recheck'])

    def test_finished_batch_survives_wake_with_quota_spent_or_billing_changed(self):
        for mode in ('limit', 'weekly', 'paid'):
            with self.subTest(mode=mode):
                self.haiku()
                self.reserve()
                self.command('remote-interrupt', status=1)
                self.command(mode, resume=True, status=1 if mode == 'paid' else 75)
                # The review needs the model, so the check stops it there. The batch is already collected.
                self.assertEqual([(t['step'], t['outcome']) for t in self.tries[2:]],
                                 [('launch', 'pass'), ('wait', 'no_result'), ('wait', 'pass'), ('collect', 'pass'),
                                  ('review', 'fail' if mode == 'paid' else 'paused')])
                self.assertNotIn('review ', self.calls)
                if mode != 'paid':
                    self.advance()
                    self.command(resume=True)
                    self.assertEqual(sum(c.startswith('launch ') for c in self.calls), 1)

    def test_lost_merge_reply_and_fork_sync_finish_without_quota_or_billing(self):
        for haiku, mode in ((False, 'paid'), (True, 'paid'), (True, 'limit')):
            for first in ('lost-response', 'fork-failure'):
                with self.subTest(haiku=haiku, mode=mode, first=first):
                    self.haiku() if haiku else self.prepare()
                    self.command(first, merge=True, status=1)
                    checks = self.calls.count('quota ') + self.calls.count('usage ')
                    self.command(mode, resume=True)
                    self.assertEqual(self.data['summary']['outcome'], 'merged')
                    self.assertEqual(self.data['summary']['merge_commit'], 'e' * 40)
                    self.assertEqual(self.calls.count('merge '), 1)
                    self.assertEqual(self.calls.count('quota ') + self.calls.count('usage '), checks)

    def test_login_container_goes_before_a_limit_or_billing_stop_settles(self):
        for mode, kill, outcome in (('plan-limit', 'pause-running', 'paused'), ('plan-limit', 'pause-paused', 'paused'),
                                    ('plan-paid', 'billing-running', 'fail'), ('plan-paid', 'billing-fail', 'fail')):
            for how in ('kill', 'failed rm'):
                with self.subTest(mode=mode, kill=kill, how=how):
                    self.haiku()
                    if how == 'kill':
                        self.env['KILL_AT'] = kill
                        self.command(mode, status=-signal.SIGKILL)
                        del self.env['KILL_AT']
                    self.env['RM_FAILS'] = '1'
                    for resume in ((True, True) if how == 'kill' else (False, True)):
                        self.assertIn('may hold the login could not be removed', self.command(mode, resume=resume, status=1))
                        self.assertNotIn('summary', self.data)
                        self.assertTrue((self.home / 'login-container').exists())
                    del self.env['RM_FAILS']
                    self.command(resume=True, status=75 if outcome == 'paused' else 1)
                    self.assertFalse((self.home / 'login-container').exists())
                    self.assertEqual(self.data['summary']['outcome'], outcome)
                    self.assertIn('overage' if outcome == 'fail' else 'refusal', self.data['summary']['reason'])
                    self.assertEqual(self.calls.count('plan '), 1)

    def test_login_container_is_removed_when_the_pause_is_already_due(self):
        self.haiku()
        self.env['KILL_AT'] = 'pause-paused'
        self.command('plan-limit', status=-signal.SIGKILL)
        del self.env['KILL_AT']
        self.advance()
        self.command(resume=True)
        self.assertLess(self.calls.index('login-removed '), len(self.calls) - 1 - self.calls[::-1].index('plan '))

    def test_overage_hidden_by_the_reviewer_is_still_final(self):
        self.haiku()
        self.assertIn('overage', self.command('review-overage', status=1))
        self.assertEqual(self.tries[-1]['outcome'], 'fail')
        self.assertIn('overage', self.command(resume=True, status=1))
        self.assertEqual(self.calls.count('review '), 1)

    def test_reserve_pause_stays_idle_until_reset_or_a_higher_setting(self):
        for change, wakes in (('{"claude":85}', False), ('{"claude":84}', False), ('{"claude":86}', True), ('{}', True)):
            with self.subTest(change=change):
                self.haiku()
                self.reserve()
                self.command('weekly', status=75)
                calls = self.calls
                self.reserve(change)
                self.command(resume=True, status=0 if wakes else 75)
                self.assertEqual(self.calls == calls, not wakes)

    def test_reserve_at_the_exact_percentage_pauses_and_stays_paused(self):
        self.haiku()
        self.reserve('{"claude":29}')
        self.command('exactly-29', status=75)
        self.assertEqual(self.tries[-1]['limit']['record']['usedPercent'], 29)
        calls = self.calls
        self.command(resume=True, status=75)
        self.assertEqual(calls, self.calls)

    def test_another_factory_pauses_the_run_without_spending_a_try(self):
        self.prepare()
        for resume in (False, True, True):
            self.assertIn('waiting for gascity-dev-other-city-1', self.command('busy', resume=resume, status=75))
            self.assertEqual(self.data['summary']['outcome'], 'paused')
        self.assertNotIn('plan ', self.calls)
        self.command(resume=True)
        self.assertEqual([t['outcome'] for t in self.tries if t['step'] == 'plan'], ['paused'] * 3 + ['pass'])

    def test_factory_starting_while_ours_starts_or_collects_loses_no_work(self):
        for kill, mode in (('haiku-up', 'busy'), ('kill-export', 'busy')):
            with self.subTest(kill=kill):
                self.haiku()
                self.command(kill if kill.startswith('kill') else 'kill-' + kill, status=-signal.SIGKILL)
                self.command(mode, resume=True, status=75)
                self.assertFalse((self.home / 'city').exists())
                self.command(resume=True)
                self.assertEqual(sum(c.startswith('launch ') for c in self.calls), 1)

    def test_failed_read_while_polling_asks_again(self):
        for mode in ('slow-read', 'failed-read', 'failed-events', 'failed-guard'):
            with self.subTest(mode=mode):
                self.prepare()
                self.command(mode)
                self.assertEqual(self.calls.count('wait '), 2)
                self.assertEqual([t['outcome'] for t in self.tries if t['step'] == 'wait'], ['pass'])
        for mode, reason in (('damaged', 'batch_failed'), ('open-hold', 'guard_held')):
            with self.subTest(mode=mode):
                self.prepare()
                self.assertIn(reason, self.command(mode, status=1))
                self.assertEqual(self.calls.count('wait '), 1)
                self.assertEqual(self.tries[-1]['outcome'], 'fail')

    def test_reads_that_keep_failing_end_at_the_batch_deadline(self):
        self.prepare()
        self.env['POLL_SECONDS'] = '1900'
        self.assertIn('batch_timeout', self.command('unreadable', status=1))
        self.assertEqual(self.calls.count('wait '), 3)
        self.assertEqual(self.tries[-1]['outcome'], 'fail')

    def test_signal_during_diagnostics_keeps_the_recorded_failure(self):
        self.prepare()
        self.assertIn('batch_failed', self.command('fail-signal-report', status=1))
        self.assertEqual((self.tries[-1]['step'], self.tries[-1]['outcome']), ('wait', 'fail'))
        self.assertFalse((self.home / 'city').exists())
        self.command(resume=True, status=1)
        self.assertEqual(self.calls.count('wait '), 1)

    def test_checks_pending_for_an_hour_needs_a_person_who_can_still_resume(self):
        self.prepare()
        self.command('checks-pending', merge=True, status=75)
        self.tries[-1]['start'] = (datetime.now(timezone.utc) - timedelta(minutes=59)).isoformat()
        (self.directory / 'run.json').write_text(json.dumps(self.data))
        self.command('checks-pending', resume=True, status=75)
        self.tries[-2]['start'] = (datetime.now(timezone.utc) - timedelta(minutes=61)).isoformat()
        (self.directory / 'run.json').write_text(json.dumps(self.data))
        self.command('checks-pending', resume=True, status=1)
        self.assertEqual(self.data['summary']['outcome'], 'needs_person')
        self.assertEqual(self.data['summary']['url'], URL)
        self.command(resume=True)
        self.assertEqual(self.data['summary']['outcome'], 'merged')

    def test_repeated_limit_needs_person_only_without_progress(self):
        self.haiku()
        self.command('limit', status=75)
        self.advance()
        self.command('limit-launch', status=75, resume=True)
        self.advance()
        self.command('limit-launch', status=1, resume=True)
        self.assertEqual(self.data['summary']['outcome'], 'needs_person')
        self.advance()
        self.command(resume=True, status=1)
        self.assertNotIn('review ', self.calls)

    def test_overage_on_failed_call_is_final(self):
        self.haiku()
        self.assertIn('overage', self.command('plan-paid', status=1))
        self.assertEqual(self.tries[-1]['outcome'], 'fail')

    def test_no_builtin_reserve_and_cursor_setting(self):
        self.haiku()
        self.command('weekly')
        self.prepare()
        self.env['CLOCK'] = '1798848000'
        self.reserve('{"cursor":90,"codex-1":85,"codex-2":85}')
        self.command(status=75)
        self.assertEqual(self.tries[-1]['limit']['window'], 'allowance')
        self.assertEqual(self.tries[-1]['until'], '2027-01-08T00:00:00Z')
        self.assertNotIn('plan ', self.calls)
        self.reserve('{}')
        self.command(resume=True)

    def test_bad_settings_rejected_before_work(self):
        for value in ('missing', '[]', '{"claude":-1}', '{"claude":true}', '{"claude":101}',
                      '{"claude":5,"claude":10}', '{"codex":85}'):
            self.prepare()
            self.reserve(value)
            done = subprocess.run([sys.executable, '-IBc', FAKE_COMMAND, *self.new], cwd=ROOT, capture_output=True,
                                  text=True, env=dict(self.env, SCENARIO=''), timeout=10)
            self.assertEqual(done.returncode, 1)
            self.assertIn('stop-percent.json', done.stderr)
            self.assertFalse((self.home / 'calls').exists())


    def test_haiku_survives_resume_and_runs_both_batches_without_cursor(self):
        self.haiku()
        self.command('kill-plan', status=-signal.SIGKILL)
        self.assertEqual(self.data['profile'], 'haiku-pilot-v1')
        self.assertIn('ready to publish', self.command('fix', resume=True))
        self.assertEqual([t['step'] for t in self.tries], ['seed', 'plan'] + BATCH[1:] + ['review'] + FIX + ['check-publish'])
        self.assertEqual(self.calls.count('haiku-up '), 2)
        self.assertEqual(self.calls.count('quota '), 7)
        for attempt in self.tries:
            self.assertEqual((attempt['profile'], attempt['requested_model']), ('haiku-pilot-v1', 'claude-haiku-5-5'))
        for path in self.directory.rglob('*'):
            if path.is_file():
                self.assertNotIn(b'NOT_FOR_LOGS', path.read_bytes())

    def test_old_run_resumes_on_auto_only(self):
        self.prepare()
        self.command('kill-plan', status=-signal.SIGKILL)
        self.assertEqual(self.data.pop('profile'), 'auto-pilot-v1')
        (self.directory / 'run.json').write_text(json.dumps(self.data))
        self.assertIn('ready to publish', self.command(resume=True))
        self.assertTrue(all(t['profile'] == 'auto-pilot-v1' for t in self.tries))

    def test_haiku_refuses_overage_weekly_limit_and_provider_errors(self):
        for mode, reason in [('paid', 'overage'), ('paid-launch', 'overage'), ('weekly', '85%'),
                             ('weekly-launch', '85%'), ('error', 'provider_error')]:
            with self.subTest(mode=mode):
                self.haiku()
                self.reserve()
                self.assertIn(reason, self.command(mode, status=75 if 'weekly' in mode else 1))
                self.assertEqual(self.tries[-1]['step'], 'launch' if 'launch' in mode else 'plan')
                self.assertNotIn('check-publish ', self.calls)
                self.assertFalse(any(call.startswith('launch ') for call in self.calls))

    def test_haiku_paid_overage_is_final_and_missing_quota_never_dispatches(self):
        for mode, reason in [('using-overage', 'overage'), ('paid', 'overage'), ('missing-week', 'weekly usage'),
                             ('missing-event', 'no rate_limit_event'), ('rejected', 'provider_error')]:
            with self.subTest(mode):
                self.haiku()
                self.assertIn(reason, self.command(mode, status=1))
                if reason == 'overage':
                    self.assertIn(reason, self.command(resume=True, status=1))
                    self.assertEqual(self.calls.count('quota '), 1)
                else:
                    self.assertEqual(self.tries[-1]['outcome'], 'no_result')
                self.assertNotIn('plan ', self.calls)
                self.assertNotIn('haiku-up ', self.calls)

    def test_weekly_pauses_do_not_spend_retries(self):
        for mode in ('weekly', 'weekly-launch'):
            with self.subTest(mode):
                self.haiku()
                self.reserve()
                for resume in (False, True):
                    self.assertIn('85%', self.command(mode, status=75, resume=resume))
                    self.advance()
                    self.assertEqual(self.tries[-1]['outcome'], 'paused')
                    self.assertFalse((self.home / 'city').exists())
                if mode == 'weekly':
                    self.assertIn('cli_failed', self.command('provider', status=1, resume=True))
                self.assertIn('ready to publish', self.command(resume=True))
                self.assertEqual(sum(call.startswith('launch ') for call in self.calls), 1)
                self.assertEqual(len({t['directory'] for t in self.tries}), len(self.tries))

    def test_failed_haiku_up_logs_both_streams_privately_without_tokens(self):
        self.haiku()
        screen = self.command('up-failed', status=1)
        log = self.directory / 'launch.1/up.log'
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)
        self.assertIn('starting', log.read_text())
        self.assertIn('no address pools', log.read_text())
        self.assertNotIn('sk-ant-', log.read_text() + screen)
        self.assertIn('ready to publish', self.command(resume=True))

    def test_running_since_distinguishes_missing_city_from_daemon_failure(self):
        from infra.operator import batch_steps as batch
        for message in (b'error: no such object: city', b'No such container: city', b'No such file or directory'):
            result = subprocess.CompletedProcess([], 1, b'', message)
            with self.subTest(message=message), patch.object(batch, 'command', return_value=result):
                if b'file' in message:
                    with self.assertRaises(batch.NoResult):
                        batch.running_since('project')
                else:
                    self.assertIsNone(batch.running_since('project'))

    def test_collect_and_fix_collect_remove_their_projects_before_review(self):
        self.haiku()
        self.command('fix')
        for step, next_step in [('collect', 'review'), ('fix-collect', 'recheck')]:
            project = next(t['project'] for t in self.tries if t['step'] == step)
            self.assertLess(self.calls.index('down ' + project), self.calls.index(next_step + ' '))
        self.assertFalse((self.home / 'city').exists())

    def test_final_failure_removes_city_without_causing_another_launch(self):
        for mode in ('fail', 'mismatch', 'lost-wait'):
            with self.subTest(mode):
                self.prepare()
                self.command(mode, status=1)
                if mode == 'lost-wait':
                    self.assertTrue((self.home / 'city').exists())
                    self.assertIn('needs_person', self.command(mode, status=1, resume=True))
                self.assertFalse((self.home / 'city').exists())
                self.command(resume=True, status=1)
                self.assertEqual(sum(call.startswith('launch ') for call in self.calls), 1)

    def test_retryable_collect_keeps_stopped_city_until_success(self):
        self.prepare()
        self.command('bad-bundle', status=1)
        self.assertEqual(self.tries[-1]['outcome'], 'no_result')
        self.assertTrue((self.home / 'city').exists())
        self.command(resume=True)
        self.assertFalse((self.home / 'city').exists())
        self.assertEqual(sum(call.startswith('launch ') for call in self.calls), 1)

    def test_interruption_during_project_removal_cannot_invalidate_collection(self):
        self.prepare()
        self.command('kill-down', status=-signal.SIGKILL)
        self.assertEqual((self.tries[-1]['step'], self.tries[-1]['outcome']), ('collect', 'pass'))
        self.command(resume=True)
        self.assertEqual(self.calls.count('collect '), 1)
        self.assertEqual(sum(call.startswith('launch ') for call in self.calls), 1)

    def test_haiku_refuses_shell_credentials_even_when_empty_and_unpinned_image(self):
        self.haiku()
        for key in ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDE_CODE_OAUTH_TOKEN', None):
            with self.subTest(key=key):
                env = dict(self.env)
                if key:
                    env[key] = ''
                done = subprocess.run([sys.executable, '-IBc', FAKE_COMMAND, *self.new], cwd=ROOT, capture_output=True,
                                      text=True, env=dict(env, SCENARIO='unpinned'), timeout=10)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(key or 'qualified Haiku image ID', done.stderr)
                self.assertFalse(list(self.root.glob('*/run.json')))

    def test_kill_and_resume_once_at_every_step(self):
        for index, step in enumerate(STEPS):
            with self.subTest(step=step):
                self.prepare()
                self.command('kill-' + step, status=-signal.SIGKILL)
                pid = self.tries[-1]['pid']
                self.command(resume=True)
                self.assertEqual([t['step'] for t in self.tries], STEPS[:index] + [step] + STEPS[index:])
                self.assertEqual([t['outcome'] for t in self.tries], ['pass'] * index + ['no_result'] + ['pass'] * (len(STEPS)-index))
                projects = [x for x in self.calls if x.startswith('launch ')]
                self.assertEqual(len(set(projects)), 2 if step == 'launch' else 1)
                self.assertEqual(len(set(projects)), len(projects))
                if step == 'plan':
                    self.assertIn(f'label=org.gascity.planner.pid={pid}', '\n'.join(self.calls))

    def test_lost_wait_resumes_the_running_launch(self):
        for mode in ('interrupt-wait', 'lost-wait', 'remote-interrupt'):
            with self.subTest(mode):
                self.prepare()
                self.command(mode, status=1)
                self.assertTrue((self.home / 'running').exists())
                self.command(resume=True)
                self.assertEqual(self.calls.count('wait '), 2)
                self.assertEqual(sum(x.startswith('launch ') for x in self.calls), 1)

    def test_batch_limit_journals_before_redo(self):
        self.haiku()
        self.command('batch-limit', status=75)
        self.assertEqual(self.tries[-2]['outcome'], 'invalidated')
        self.assertEqual(self.tries[-1]['outcome'], 'paused')
        self.assertEqual(self.tries[-1]['limit']['incident'], 'abc-123')
        self.assertEqual(self.calls.count('wait '), 1)
        self.assertFalse((self.home / 'city').exists())
        for name in ('report.txt', 'guard.json', 'worker.log'):
            data = (self.directory / 'wait.1' / name).read_text()
            self.assertNotIn('NOT_FOR_LOGS', data)
            self.assertTrue(data.strip())
        self.assertIn('returned 1', (self.directory / 'wait.1/worker.log').read_text())
        self.advance()
        self.command(resume=True)
        self.assertEqual(self.calls.count('plan '), 1)
        self.assertEqual(len(set(x for x in self.calls if x.startswith('launch '))), 2)
        self.assertEqual(self.calls.count('collect '), 1)

    def test_wake_never_explains_an_existing_guard_hold(self):
        self.haiku()
        self.command('kill-wait', status=-signal.SIGKILL)
        self.assertIn('guard_held', self.command('held-on-wake', resume=True, status=1))
        self.assertEqual(self.tries[-1]['outcome'], 'fail')
        self.assertNotIn('limit', self.tries[-1])
        self.assertIn('worker-log ', self.calls)

    def test_last_poll_limit_outranks_batch_timeout(self):
        self.haiku()
        self.env['POLL_SECONDS'] = '5700'
        self.command('batch-limit', status=75)
        self.assertEqual(self.tries[-1]['outcome'], 'paused')
        self.assertEqual(self.tries[-2]['outcome'], 'invalidated')

    def test_second_limit_in_same_batch_stops_even_after_new_launch(self):
        self.haiku()
        self.command('batch-limit', status=75)
        self.advance()
        self.command('batch-limit', resume=True, status=1)
        self.assertEqual(self.data['summary']['outcome'], 'needs_person')
        self.assertEqual([t['outcome'] for t in self.tries if t['step'] == 'launch'], ['invalidated'] * 2)
        self.assertFalse((self.home / 'city').exists())

    def test_batch_uses_short_polls_and_only_matching_holds(self):
        self.prepare()
        self.command('poll-twice')
        self.assertEqual(self.calls.count('wait '), 2)
        for mode in ('batch-hold', 'mixed-hold', 'stale-hold'):
            self.haiku()
            self.assertIn('guard_held', self.command(mode, status=1))
            self.assertEqual(self.tries[-1]['outcome'], 'fail')
            self.assertNotIn('limit', self.tries[-1])
            self.assertIn('worker-log ', self.calls)

    def test_wait_failure_is_final_before_report_and_guard(self):
        for mode, reason in [('fail-report', 'batch_failed'), ('fail-killed-report', 'batch_failed'),
                             ('timeout-guard', 'batch_timeout')]:
            with self.subTest(mode):
                self.prepare()
                self.env['POLL_SECONDS'] = '5700'
                self.command(mode, status=-signal.SIGKILL if mode == 'fail-killed-report' else 1)
                self.assertIn(reason, self.command(resume=True, status=1))
                self.assertFalse((self.home / 'running').exists())
                self.assertEqual(self.calls.count('wait '), 1)
                self.assertEqual(sum(x.startswith('launch ') for x in self.calls), 1)

    def test_allowance_requires_one_matching_private_login(self):
        for mode in ('wrong-login', 'unknown-login'):
            with self.subTest(mode):
                self.prepare()
                self.assertIn('factory_unhealthy', self.command(mode, status=1))
                self.assertFalse(any(x.startswith('launch ') for x in self.calls))
                for path in self.directory.rglob('*'):
                    if path.is_file():
                        self.assertNotIn(b'NOT_FOR_LOGS', path.read_bytes())

    def test_stop_signals_remove_review_container(self):
        for mode in ('SIGHUP', 'SIGTERM'):
            with self.subTest(mode):
                self.prepare()
                self.command(mode, status=1)
                self.assertIn('removed ', self.calls)
                self.assertEqual(self.tries[-1]['outcome'], 'no_result')

    def test_restart_during_wait_loses_launch_not_plan(self):
        self.prepare()
        self.command('kill-wait', status=-signal.SIGKILL)
        (self.home / 'start').write_text('2027-01-02T00:00:00Z')
        self.command(resume=True)
        self.assertEqual([t['step'] for t in self.tries], STEPS[:4] + STEPS[2:])
        self.assertEqual(len({x for x in self.calls if x.startswith('launch ')}), 2)

    def test_no_third_try_after_provider_failure_and_kill(self):
        self.prepare()
        self.assertIn('cli_failed', self.command('provider', status=1))
        self.command('kill-plan', resume=True, status=-signal.SIGKILL)
        self.assertIn('needs_person', self.command(resume=True, status=1))
        self.assertEqual(len(self.tries), 3)

    def test_terminal_failures_stay_stopped(self):
        for mode, reason in [('fail', 'B1 green attempt 2'), ('held', 'guard_held'), ('mismatch', 'chain_mismatch'),
                             ('prehold', 'guard_held'), ('wrong-beads', 'chain_mismatch'),
                             ('lineage', 'green_failed'), ('blocked', 'Which records?'), ('paid', 'pay-as-you-go'),
                             ('paid-launch', 'pay-as-you-go'), ('paid-review', 'pay-as-you-go'),
                             ('image', 'factory_unhealthy')]:
            with self.subTest(mode=mode):
                self.prepare()
                self.assertIn(reason, self.command(mode, status=1))
                before = self.tries
                self.assertIn(reason, self.command(resume=True, status=1))
                self.assertEqual(before, self.tries)
                self.assertFalse((self.home / 'running').exists())
                if mode == 'paid-review':
                    self.assertNotIn('review ', self.calls)
                if mode == 'paid':
                    self.assertNotIn('plan ', self.calls)
                if mode in ('paid-launch', 'image', 'prehold'):
                    self.assertFalse(any(x.startswith('launch ') for x in self.calls))

    def test_changed_launch_text_stops_even_when_json_is_identical(self):
        self.prepare()
        self.command('kill-wait', status=-signal.SIGKILL)
        launch, = self.directory.glob('*/launch.txt')
        launch.write_bytes(b'changed\n' + launch.read_bytes())
        (self.home / 'start').write_text('2027-01-02T00:00:00Z')
        self.assertIn('launch.txt', self.command(resume=True, status=1))
        self.assertFalse((self.home / 'running').exists())
        self.assertNotIn('export ', self.calls)

    def test_second_interruption_in_wait_never_buys_another_launch(self):
        self.prepare()
        for resume in (False, True):
            self.command('kill-wait', resume=resume, status=-signal.SIGKILL)
        (self.home / 'start').write_text('2027-01-02T00:00:00Z')
        self.assertIn('needs_person', self.command(resume=True, status=1))
        self.assertFalse((self.home / 'running').exists())
        self.assertEqual(len([x for x in self.calls if x.startswith('launch ')]), 1)

    def test_collection_can_restart_after_snapshot_without_dispatching(self):
        self.prepare()
        self.command('kill-export', status=-signal.SIGKILL)
        self.assertFalse((self.home / 'running').exists())
        self.command(resume=True)
        self.assertEqual([t['step'] for t in self.tries], BATCH + STEPS[4:])
        self.assertEqual(len([x for x in self.calls if x.startswith('launch ')]), 1)

    def test_second_batch_uses_fix_inputs_and_a_new_project(self):
        self.prepare()
        screen = self.command('fix', publish=True)
        self.assertIn(URL, screen)
        self.assertIn('fixed', screen)
        self.assertEqual([t['step'] for t in self.tries], BATCH + ['review'] + FIX + ['publish'])
        self.assertEqual(self.calls.count('usage '), 6)
        self.assertEqual(self.calls.count('create '), 1)
        self.assertEqual(len({x for x in self.calls if x.startswith('launch ')}), 2)
        self.assertIn('upload fix spec', self.calls)
        self.assertIn('upload fix seed', self.calls)
        chain = json.loads((self.directory / 'fix-collect.1/chain.json').read_bytes())
        self.assertEqual(chain['base'], 'c' * 40)
        self.assertEqual(chain['plan_sha256'], digest(self.directory / 'fix-plan.1/plan.json'))

    def test_refusals_never_publish_or_retry(self):
        for mode, reason in [('recheck-refused', 'returned_to_planner'), ('bad-review', 'review_failed'),
                             ('no-repro', 'needs_person'), ('drift', 'base_drift')]:
            with self.subTest(mode=mode):
                self.prepare()
                screen = self.command(mode, status=1, publish=True)
                self.assertIn(reason, screen)
                if mode == 'recheck-refused':
                    for value in ('2' * 40, '4' * 40, 'F1'):
                        self.assertIn(value, screen)
                before = self.tries
                self.assertIn(reason, self.command(resume=True, status=1))
                self.assertEqual(before, self.tries)
                self.assertNotIn('create ', self.calls)

    def test_resume_uses_completed_review_receipt_without_another_call(self):
        for mode, step, expected in [('kill-review-answer', 'review', 'clean'),
                                     ('kill-refusal', 'review', 'needs_person'),
                                     ('interrupt-refusal', 'review', 'needs_person'),
                                     ('kill-recheck-answer', 'recheck', 'returned_to_planner')]:
            with self.subTest(mode):
                self.prepare()
                self.command(mode, status=1 if mode == 'interrupt-refusal' else -signal.SIGKILL)
                screen = self.command(resume=True, status=0 if expected == 'clean' else 1)
                self.assertIn(expected, screen)
                self.assertEqual(self.calls.count(step + ' '), 1)
                self.assertEqual(sum(t['step'] == step for t in self.tries), 1)
                if expected == 'needs_person':
                    self.assertIn('no_command', screen)

    def test_resume_rejects_receipt_for_different_inputs(self):
        for mode in ('kill-review-answer', 'kill-recheck-answer'):
            with self.subTest(mode):
                self.prepare()
                self.command(mode, status=-signal.SIGKILL)
                step = self.tries[-1]['step']
                path = self.directory / self.tries[-1]['directory'] / 'outcome.json'
                receipt = json.loads(path.read_bytes())
                (receipt['fix'] or receipt)['bundle_sha256'] = '0' * 64
                path.write_text(json.dumps(receipt))
                self.assertIn('review_mismatch', self.command(resume=True, status=1))
                self.assertEqual(self.calls.count(step + ' '), 1)
                self.assertNotIn('check-publish ', self.calls)

    def test_incomplete_review_stops_after_one_new_try(self):
        self.prepare()
        self.assertIn('missing_packet', self.command('partial', publish=True, status=1))
        self.assertIn('needs_person', self.command('partial', resume=True, status=1))
        self.command(resume=True, status=1)
        self.assertEqual(self.calls.count('review '), 2)
        self.assertNotIn('create ', self.calls)

    def test_kill_fix_launch_or_publish_recovers_one_pr(self):
        for step in ('fix-launch', 'publish'):
            with self.subTest(step=step):
                self.prepare()
                self.command('kill-' + step, publish=True, status=-signal.SIGKILL)
                pid = self.tries[-1]['pid']
                self.assertIn(URL, self.command(resume=True))
                self.assertIn(URL, self.command(resume=True))
                self.assertEqual([t['outcome'] for t in self.tries if t['step'] == step], ['no_result', 'pass'])
                self.assertIn(f'filter label=org.gascity.publisher.pid={pid}', self.calls)
                self.assertEqual(self.calls.count('review '), 1)
                self.assertEqual(self.calls.count('create '), 1)
                projects = [x for x in self.calls if x.startswith('launch ')]
                self.assertEqual(len(projects), len(set(projects)))

    def test_candidate_rechecks_lineage_before_review(self):
        for mode, reason in [('', ''), ('wrong-chain', 'chain_mismatch'), ('bad-bundle', 'invalid_bundle')]:
            with self.subTest(mode=mode):
                self.prepare()
                source = self.home / 'candidate'
                source.mkdir()
                (source / 'spec.md').write_bytes(Path(self.new[4]).read_bytes())
                (source / 'candidate.bundle').write_bytes(b'candidate')
                (source / 'lineage.json').write_text('{"reason":"pass"}')
                bead = dict(id='B1', needs=[], files=[dict(path='a.go')], test_files=['a_test.go'], red=dict(tests=['T']))
                plan = dict(schema=2, base_commit='e' * 40, status='ready', beads=[bead],
                            spec_sha256=digest(source / 'spec.md'))
                (source / 'plan.json').write_text(json.dumps(plan))
                chain = dict(schema=1, base=plan['base_commit'], profile=PROFILE['profile'], config_sha256='1' * 64,
                             plan_sha256=digest(source / 'plan.json'),
                             commits=FIX_COMMITS if mode == 'wrong-chain' else COMMITS)
                (source / 'chain.json').write_text(json.dumps(chain))
                self.new[3:5] = ['--candidate', str(source)]
                screen = self.command(mode, publish=True, status=int(bool(reason)))
                self.assertIn('lineage ', self.calls)
                if reason:
                    self.assertIn(reason, screen)
                    self.assertIn(reason, self.command(resume=True, status=1))
                    self.assertEqual(self.calls.count('lineage '), 1)
                    self.assertNotIn('review ', self.calls)
                    self.assertNotIn('create ', self.calls)
                else:
                    self.assertIn(URL, screen)
                    self.assertEqual([t['step'] for t in self.tries], ['lineage', 'review', 'publish'])

    def test_preview_cannot_publish_changed_evidence(self):
        self.prepare()
        self.command()
        (self.directory / 'review.1/outcome.json').write_text('{}')
        self.assertIn('changed', self.command(resume=True, publish=True, status=1))
        self.assertNotIn('create ', self.calls)
