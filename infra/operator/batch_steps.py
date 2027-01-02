"""Host steps for factory-run. A batch can use either the original or the fix planner's inputs."""
from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from time import monotonic
from typing import Callable, NamedTuple
import uuid

from infra.operator import codex, haiku, worker_evidence
from infra.operator.factory_limits import NoResult, Pause, Stop, reserve
from infra.planner import preflight, runner
from infra.reviewer import fix_planner
from infra.oracle import export_candidate
from infra.lineage import catalog as lineage

ROOT = Path(__file__).resolve().parents[2]
CONTEXT = 'desktop-linux'
IMAGE = 'sha256:e49cbca3fa551da0b6fee92aecad6c6fdb71e2d0f34cba2b51c505b0e5123967'
LOGIN_VOLUME = 'gascity-factory-auto-v5_city-home'
PROFILE = 'auto-pilot-v1'
TOOLS = '/opt/factory/pilot-workflow'


class Route(NamedTuple):
    """What differs between the approved profiles: the worker CLI, the image that holds it and where its login lives."""
    provider: str
    image: str
    check: Callable = None  # Refuses a wrong image, or credentials in the shell.


def routes():
    return {PROFILE: Route('cursor', IMAGE), runner.HAIKU_PROFILE: Route('claude', haiku.IMAGE, haiku.check),
            runner.CODEX_PROFILE: Route('codex', codex.IMAGE, codex.check)}


def login_volume(run):
    """The volume that one-shot model containers mount one file of. The Claude login comes from the Keychain."""
    return {'cursor': LOGIN_VOLUME, 'claude': None, 'codex': codex.VOLUMES.get(run.current.get('account'))}[run.provider]


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def parse(data, reason):
    try:
        value = json.loads(data, object_pairs_hook=preflight.unique_json_object)
        if isinstance(value, dict):
            return value
    except (ValueError, RecursionError):
        pass
    raise Stop(reason)


def command(*args, output=None, data=b'', timeout=120, check=True, image=None):
    env = {k: os.environ[k] for k in ('HOME', 'PATH', 'USER', 'TMPDIR') if k in os.environ}
    env.update(DOCKER_CONTEXT=CONTEXT, GASCITY_FACTORY_IMAGE=image or IMAGE)
    result = subprocess.run(args, cwd=ROOT, env=env, input=data, capture_output=True, timeout=timeout)
    if output:
        output.write_bytes(result.stdout)
        if result.stderr:
            output.with_name(output.name + '.err').write_bytes(result.stderr)
    if check and result.returncode:
        raise NoResult(f'{args[0]} {args[1]} exited {result.returncode}')
    return result


def docker(*args, **kwargs):
    return command('docker', *args, **kwargs).stdout.decode().strip()


def running_since(project):
    result = command('docker', 'inspect', '--format', '{{json .State}}', project + '-city-1', check=False)
    if result.returncode:
        if re.search(rb'\bno such (object|container)\b', result.stderr, re.I):
            return None
        raise NoResult(f'cannot inspect {project}')
    state = parse(result.stdout, 'factory_unhealthy')
    if state.get('Running') is False:
        return None
    if state.get('Running') is not True or not state.get('StartedAt'):
        raise NoResult(f'cannot determine start time of {project}')
    return state['StartedAt']


def stop(project):
    if project and running_since(project):
        docker('stop', '-t', '60', project + '-city-1')


def down(project):
    if project:
        # Remove the city (including its login) and default network, never the volumes.
        docker('compose', '-p', project, '-f', 'compose.yaml', 'down')


def remove_one_shots(record):
    """A planner, reviewer or quota container holds the login. Never settle a run while one may remain."""
    if record['step'] in ('fetch-base', 'seed', 'merge', 'sync-fork'):
        return  # These start no container, and must not wait for Docker.
    # Planner, exporter and lineage run in this process, so their Docker labels all use the recorded PID.
    try:
        for tool in ('planner', 'export', 'lineage', 'publisher', 'review'):
            ids = docker('ps', '-aq', '--filter', f"label=org.gascity.{tool}.pid={record['pid']}").split()
            if ids:
                docker('rm', '-f', *ids)
        if record.get('account'):
            codex.finish_containers(f"org.gascity.codex.pid={record['pid']}")
    except (NoResult, OSError, subprocess.SubprocessError) as exc:
        reason = exc if isinstance(exc, NoResult) else type(exc).__name__
        raise NoResult(f"{record['directory']}: a container that may hold the login could not be removed "
                       f'({reason}); the next resume or tick tries again') from None


def contain(record):
    remove_one_shots(record)
    if not record.get('waiting_for'):
        stop(record.get('project'))


def seed(run):
    spec = (run.path / 'spec.md').read_bytes()
    if runner.sha256(spec) != run.data['spec_sha256']:
        raise Stop('changed spec.md')
    repo, base = run.repo, run.data['base']
    try:
        with tempfile.TemporaryDirectory() as work:
            checkout = Path(work) / 'checkout'
            runner.export_commit(repo, base, checkout)
            if preflight.run_target(spec, base, checkout) != preflight.STOCKROOM:
                raise Stop('unsupported_program')
        run.current['seed'] = fix_planner._seed(repo, base, run.out)
    except (runner.Refused, ValueError) as exc:
        raise Stop(f'unsupported_program: {exc}') from None
    (run.out / 'spec.md').write_bytes(spec)


def exclusive(city=None):
    for name in docker('ps', '--format', '{{.Names}}').splitlines():
        if name != city and re.fullmatch(r'gascity-.*-city-1', name):
            raise Pause(f'waiting for {name}, which is already running')


def claude_quota(run):
    """Use the factory login for the probe, not the account signed in on the host."""
    name = f'gascity-planner-{uuid.uuid4().hex}'
    args = [*runner.cli_arguments(runner.HAIKU_MODEL), 'Reply OK']
    probe = runner.container_command(name, run.image, 'bridge', args, entrypoint=runner.CLAUDE)
    with tempfile.TemporaryDirectory() as temp:
        out = Path(temp) / 'quota.jsonl'
        try:
            status = runner.run_container(probe, name, out, Path(temp) / 'stderr', 60)
            data = out.read_bytes()
            run.observe(data, status)
            stream = runner.read_claude_stream(data)
            limits = stream['limits']
            if not limits:
                raise NoResult('Claude quota check returned no rate_limit_event')
            runner.judge_claude(stream, status)
        except runner.Refused as exc:
            raise NoResult(f'Claude quota check failed: {exc}') from None
    windows = limits[-1].get('unifiedWindows')
    week = windows.get('seven_day') if isinstance(windows, dict) else None
    used = week.get('utilization') if isinstance(week, dict) else None
    if type(used) not in (float, int) or not 0 <= used <= 1:
        raise NoResult('Claude weekly usage is missing or unreadable')
    reserve(run, round(used * 100, 6), week.get('resetsAt'))


def subscription(run, city=None):
    """Check the selected subscription before planning, review or worker dispatch."""
    if run.provider == 'claude':
        return claude_quota(run)
    if run.provider == 'codex':
        return codex.subscription(run, codex.BATCH_SECONDS if city else 900 + codex.MARGIN)
    # The Cursor image has no usage command. Match both logins privately before using host usage.
    def login(*args):
        status = command(*args, check=False)
        accounts = re.findall(rb'(?m)^\s*(?:\xe2\x9c\x93\s*)?Logged in as ([^\s@]+@[^\s@]+)\s*$',
                              status.stdout + b'\n' + status.stderr)
        if status.returncode or len(accounts) != 1:
            raise NoResult('factory_unhealthy: login check failed')
        return accounts[0]

    probe = 'cursor-agent status 2>&1'
    if city:
        args = ['exec', city, 'sh', '-ec', probe]
    else:
        args = ['run', '--rm', '--pull', 'never', '--log-driver', 'none', '--entrypoint', 'sh',
                '--label', f'org.gascity.planner.pid={os.getpid()}', '--mount',
                f'type=volume,src={LOGIN_VOLUME},volume-subpath={runner.LOGIN_FILE},'
                f'dst={runner.CONTAINER_HOME}/{runner.LOGIN_FILE},readonly,volume-nocopy', IMAGE, '-ec', probe]
    if login('docker', *args) != login('cursor-agent', 'status'):
        raise Stop('factory_unhealthy: Cursor logins differ')
    result = command('cursor-agent', 'usage', '--json', check=False)
    if result.returncode:
        raise NoResult('factory_unhealthy: usage check failed')
    usage = parse(result.stdout, 'factory_unhealthy: unreadable usage')
    mode = usage.get('payAsYouGo')
    if not isinstance(mode, dict) or mode.get('mode') != 'disabled':
        raise Stop('factory_unhealthy: pay-as-you-go must be disabled')
    reserve(run, usage.get('usedPercent'), usage.get('resetsAt'))


def plan(run):
    exclusive()
    if docker('image', 'inspect', '--format', '{{.Id}}', run.image) != run.image:
        raise Stop('factory_unhealthy: wrong image')
    subscription(run)
    out = run.out / 'planner'
    spec = run.file('seed', 'spec.md')
    base = run.latest('seed')['seed']
    login = login_volume(run)
    args = ['--run-mode', '--repo', str(spec.parent / 'seed.git'), '--base-commit', base, '--spec', str(spec),
            '--image', run.image, *(['--login-volume', login] if login else []),
            '--timeout-seconds', '900', '--output', str(out)]
    with (run.out / 'planner.log').open('w') as log, redirect_stdout(log), redirect_stderr(log):
        try:
            status = runner.main(args)
        except SystemExit:
            raise NoResult('planner did not start: see planner.log') from None
    record_path = (out / 'planner-run.json').rename(run.out / 'planner-run.json')
    record = parse(record_path.read_bytes(), 'plan_refused')
    if record.get('outcome') == 'refused':
        reason = record.get('reason')
        if reason in ('cli_failed', 'timeout', 'docker_failed', 'setup_failed', 'cleanup_failed', 'no_result',
                      'provider_error', 'interrupted', 'output_limit'):
            raise NoResult(reason)
        raise Stop(f'plan_refused: {reason}')
    path = (out / 'plan.json').rename(run.out / 'plan.json')
    proposal = parse(path.read_bytes(), 'plan_refused')
    if status == 3 and record.get('outcome') == 'blocked':
        raise Stop('plan_blocked: ' + json.dumps(proposal.get('questions')))
    if (status or record.get('outcome') != 'ready' or proposal.get('status') != 'ready'
            or record.get('profile') != run.profile or record.get('requested_model') != run.model
            or record.get('plan_sha256') != digest(path) or proposal.get('base_commit') != base
            or proposal.get('spec_sha256') != digest(spec)):
        raise Stop('plan_refused: planner record does not match the request')


def up(project, run):
    if run.provider == 'claude':
        try:
            result = command('infra/operator/claude-factory-up', project, run.image, timeout=300, check=False)
            failure = f'exited {result.returncode}' if result.returncode else None
        except subprocess.TimeoutExpired as exc:
            result, failure = exc, 'timed out'
        if failure:
            data = (result.stdout or b'') + b'\n' + (result.stderr or b'')
            with (run.out / 'up.log').open('xb') as log:  # factory-run sets umask 077
                log.write(re.sub(rb'sk-ant-[A-Za-z0-9_-]+', b'[masked]', data))
            raise NoResult(f'claude-factory-up {failure}; see up.log')
    else:
        docker('compose', '-p', project, '-f', 'compose.yaml', '-f', 'infra/compose-qualified.yaml', 'up',
               '--no-build', '--no-recreate', '--pull', 'never', '-d', '--wait', '--wait-timeout', '240', 'city',
               timeout=300, output=run.out / 'up.log', image=run.image)
    if docker('inspect', '-f', '{{.Image}}', project + '-city-1') != run.image:
        raise Stop('factory_unhealthy: wrong image')


def launch(seed_step, plan_step, run):
    files = [run.file(seed_step, 'seed.bundle'), run.file(seed_step, 'spec.md'), run.file(plan_step, 'plan.json')]
    exclusive()
    project = 'gascity-frun-' + uuid.uuid4().hex[:16]
    city = project + '-city-1'
    if (any(v.startswith(project + '_') for v in docker('volume', 'ls', '-q').split())
            or docker('ps', '-aq', '--filter', f'label=com.docker.compose.project={project}')):
        raise Stop('factory_unhealthy: project already exists')
    run.current.update(project=project)
    run.save()
    up(project, run)
    inside = ('exec', '-w', '/factory/city', city)
    profile = parse(docker(*inside, 'python3', '-I', TOOLS + '/validate-profile.py', output=run.out / 'profile.json'),
                    'factory_unhealthy: invalid profile')
    if (profile.get('profile'), profile.get('requested_model'), profile.get('provider')) != (
            run.profile, run.model, run.provider):
        raise Stop('factory_unhealthy: wrong profile')
    docker(*inside, 'gc', 'doctor', '--check', 'config-valid,config-refs,config-semantics,controller',
           output=run.out / 'doctor.txt')
    if run.provider == 'cursor':
        docker('run', '--rm', '--pull', 'never', '--network', 'none', '--user', '0', '--entrypoint', 'sh',
               '--label', f'org.gascity.planner.pid={os.getpid()}', '-v', LOGIN_VOLUME + ':/from:ro',
               '-v', project + '_city-home:/to', IMAGE, '-ec', 'umask 077; mkdir -p /to/.config/cursor; '
               'cp /from/.config/cursor/auth.json /to/.config/cursor/auth.json; chown -R 10001:10001 /to/.config')
    upload = docker(*inside, 'sh', '-ec', 'mkdir -p /factory/pilot-runs; mktemp -d /factory/pilot-runs/.seed-XXXXXXXX')
    for path in files:
        docker('exec', '-i', city, 'sh', '-c', 'cat > "$1"', '_', f'{upload}/{path.name}', data=path.read_bytes())
    prepared = command('docker', *inside, 'pilot-run', 'prepare', '--plan', upload + '/plan.json', '--spec',
                       upload + '/spec.md', '--seed', upload + '/seed.bundle', output=run.out / 'prepare.txt',
                       check=False, timeout=600)
    pilot = prepared.stdout.decode().strip()
    if prepared.returncode and b'pilot-run:' not in prepared.stderr:
        raise NoResult('prepare interrupted')
    if prepared.returncode or not re.fullmatch('run-[a-zA-Z0-9]+', pilot):
        raise Stop('prepare_refused')
    exclusive(city)
    subscription(run, city)
    if run.provider == 'codex':
        codex.install_login(run, project)  # After the check, which may have refreshed the login.
    check_guard(city, run)
    since = running_since(project)
    if not since:
        raise NoResult('factory_unhealthy: city stopped before launch')
    run.current.update(pilot=pilot, launched_at=since, dispatched=int(time.time()))
    run.save()
    result = command('docker', *inside, 'pilot-run', 'launch', pilot, output=run.out / 'launch.txt', check=False)
    if result.returncode:
        if b'pilot-run:' in result.stderr:
            raise Stop('factory_unhealthy: launch refused')
        raise NoResult('launch interrupted')


def guard_status(city, run):
    result = command('docker', 'exec', city, f'{TOOLS}/{run.provider}-guard', 'status', check=False, timeout=20)
    if not result.stdout and result.returncode:
        raise NoResult('guard unavailable')
    status = parse(result.stdout, 'guard_held')
    (run.out / 'guard.json').write_text(json.dumps(worker_evidence.guard_summary(status)) + '\n')
    if result.returncode:
        raise Stop('guard_held')
    return status


def check_guard(city, run):
    if guard_status(city, run).get('guard') != 'clear':
        raise Stop('guard_held')


def diagnostics(run, record, *, worker=True):
    launched = run.latest(record['waiting_for'])
    city = launched['project'] + '-city-1'
    directory = run.path / record['directory']
    if worker:
        worker_evidence.worker_log(command, city, directory, run.provider == 'claude',
                                   codex.sessions if run.provider == 'codex' else None)
    try:
        report = command('docker', 'exec', city, 'pilot-run', 'report', launched['pilot'], check=False)
        lines = worker_evidence.report_lines(report.stdout)
        (directory / 'report.txt').write_text('\n'.join(lines) + '\n')
        return report, [line for line in lines if ' attempt ' in line]
    except (OSError, subprocess.SubprocessError):
        return None, []


def batch_failed(result, pilot):
    """pilot-run read the whole batch and says that it failed. Exit 1 alone can also be a lost `docker exec`."""
    return result.returncode == 1 and result.stdout.startswith(f'Run {pilot}:'.encode())


def wait_guard(run, result, settled=False):
    launched = run.latest(run.current['waiting_for'])
    project = launched['project']
    status = guard_status(project + '-city-1', run)
    if run.provider == 'codex':
        codex.check_workers(run, launched, project + '-city-1', status, result.returncode, settled)
    elif status.get('guard') == 'hold' and running_since(project) == launched['launched_at']:
        if limit := worker_evidence.held_limit(status, run.provider, launched):
            run.pause(limit)
    if status.get('guard') not in ('clear', 'inflight'):
        raise Stop('guard_held')
    return status['guard']


def wait(launch_step, run):
    launched = run.latest(launch_step)
    project, pilot = launched['project'], launched['pilot']
    run.file(launch_step, 'launch.txt')
    city = project + '-city-1'
    remaining = 95 * 60
    deadline = monotonic() + remaining
    while True:
        try:
            result = command('docker', 'exec', city, 'pilot-run', 'wait', pilot, '--timeout', f'{min(60, remaining)}s',
                             timeout=180, check=False)
        except subprocess.TimeoutExpired:
            result = subprocess.CompletedProcess((), 3, b'', b'pilot-run: could not read workflow bead')
        (run.out / 'wait.txt').write_text(f'Run {pilot}: wait exit {result.returncode}\n')
        if result.returncode == 3 and re.search(rb'pilot-run: (could not read workflow bead|events watch failed)',
                                                result.stderr):
            result.returncode = 2  # A failed read says nothing about the batch. Ask again until the deadline.
            time.sleep(10)
        remaining = int(deadline - monotonic())
        if result.returncode and b'pilot-run: wait interrupted' in result.stderr:
            raise NoResult('wait interrupted')
        if run.provider == 'codex' and result.returncode == 3:
            # pilot-run found the batch's own records damaged or changed. No session file can explain that.
            guard_error = Stop('batch_failed: see wait.txt and report.txt')
            break
        if run.provider == 'codex' and result.returncode not in (0, 2) and not batch_failed(result, pilot):
            raise NoResult('the result of the batch could not be read')  # Neither a failure nor a limit.
        try:
            guard = wait_guard(run, result, settled=result.returncode != 2 or remaining <= 0)
            if result.returncode == 2 and remaining > 0:
                continue
            guard_error = None if guard == 'clear' else Stop('guard_held')
        except (Stop, NoResult, OSError, subprocess.SubprocessError) as exc:
            if result.returncode == 2 and remaining > 0 and not isinstance(exc, Stop):
                continue
            guard_error = exc
        break
    if run.provider == 'codex' and result.returncode and guard_error and not isinstance(guard_error, Stop):
        raise guard_error  # The evidence of a limit couldn't be read, so this is not a final failure yet.
    failure = None
    if result.returncode == 2 and remaining <= 0:
        failure = 'batch_timeout'
    elif batch_failed(result, pilot):
        failure = 'batch_failed'
    elif isinstance(guard_error, Stop):
        failure = str(guard_error)
    if failure:
        run.finish(run.current, 'fail', failure)  # Diagnostics can fail or be interrupted.
    report, attempts = diagnostics(run, run.current, worker=bool(result.returncode or guard_error))
    if failure:
        if failure == 'batch_failed':
            failure += ': ' + (attempts[-1] if attempts else 'see report.txt')
        raise Stop(failure)
    if guard_error:
        raise guard_error
    if report is None:
        raise NoResult('report unavailable')
    if result.returncode or report.returncode:
        if b'pilot-run:' in result.stderr + report.stderr:
            raise Stop('batch_failed: see wait.txt and report.txt')
        raise NoResult('wait or report failed')


def verify(run, launch_step, plan_path, base):
    launched = run.latest(launch_step)
    project = launched['project']
    city = project + '-city-1'
    text = run.file(launch_step, 'launch.txt').read_bytes().splitlines()
    snapshot = parse(text[-1] if text else b'', 'chain_mismatch')
    if not running_since(project):
        exclusive()
        up(project, run)  # A previous collection may have stopped the factory for the snapshot.
    result = command('docker', 'exec', city, 'pilot-run', 'verify', launched['pilot'],
                     output=run.out / 'chain.json', timeout=4 * 3600, check=False)
    if result.returncode and b'pilot-run:' not in result.stderr:
        raise NoResult('verify interrupted')
    chain = parse(result.stdout, 'chain_mismatch')
    main = docker('exec', city, 'python3', '-I', TOOLS + '/pilot-batch', 'git', '-C', '/factory/pilot',
                  'rev-parse', '--verify', 'refs/heads/main')
    commits = chain.get('commits')
    plan_data = parse(plan_path.read_bytes(), 'chain_mismatch')
    beads = list(preflight.ordered_ancestors({b['id']: b for b in plan_data['beads']}))
    stages = [(bead, stage) for bead in beads for stage in ('red', 'green')]
    bound = dict(base=base, profile=run.profile, config_sha256=snapshot.get('config_sha256'), plan_sha256=digest(plan_path))
    if (result.returncode or 'replay' in snapshot or snapshot.get('run') != launched['pilot']
            or snapshot.get('main') != main or not runner.COMMIT.fullmatch(main)
            or not re.fullmatch('[a-f0-9]{64}', str(bound['config_sha256']))
            or any(snapshot.get(k) != v for k, v in bound.items()) or chain != dict(bound, schema=1, commits=commits)
            or snapshot.get('beads') != beads or not isinstance(commits, list) or not commits
            or any(not isinstance(row, dict) or not runner.COMMIT.fullmatch(str(row.get('commit'))) for row in commits)
            or [(row.get('bead'), row.get('stage')) for row in commits] != stages):
        raise Stop('chain_mismatch')
    return chain


def export(run, base, candidate):
    project = run.current['project']
    stop(project)
    target = run.path.parent.parent / 'backups' / f'{project}-{run.out.name}'
    target.parent.mkdir(exist_ok=True)
    run.current['snapshot'] = str(target)
    run.save()
    command('bash', ROOT / 'infra/operator/volume-snapshot.sh', '--context', CONTEXT, '--project', project,
            '--archive-image', run.image, '--backup-dir', target, timeout=2100, output=run.out / 'snapshot.txt')
    manifest = parse((target / 'manifest.json').read_bytes(), 'snapshot_mismatch')
    archive = target / 'city-data.tar.gz'
    checksum = digest(archive)
    if manifest.get('compose_project') != project or manifest.get('archive_sha256', {}).get('data') != checksum:
        raise Stop('snapshot_mismatch')
    bundle = run.out / 'candidate.bundle'
    receipt = dict(schema=2, image=export_candidate.IMAGE)
    args = Namespace(context=CONTEXT, snapshot=archive, snapshot_sha256=checksum, output=bundle,
                     base=base, candidate=candidate)
    try:
        export_candidate.export(args, receipt)
        receipt['reason'] = 'exported'
    except export_candidate.Refused as exc:
        receipt['reason'] = exc.reason
        if exc.reason in ('infra_error', 'cleanup_failed', 'docker_timeout', 'export_timeout', 'interrupted'):
            raise NoResult(exc.reason) from None
        raise Stop(exc.reason) from None
    finally:
        (run.out / 'export.json').write_text(json.dumps(receipt) + '\n')
    if receipt.get('bundle_sha256') != digest(bundle):
        raise Stop('export_mismatch')
    return bundle


def check_lineage(run, bundle, plan_path, spec, chain):
    candidate = chain['commits'][-1]['commit']
    approved = dict(bundle_sha256=digest(bundle), plan_sha256=chain['plan_sha256'], base=chain['base'],
                    candidate=candidate, judged=len(chain['commits']))
    status, verdict = lineage.run(['--bundle-sha256', approved['bundle_sha256'], '--plan-sha256',
                                   approved['plan_sha256'], '--spec', str(spec), str(bundle), str(plan_path), candidate])
    (run.out / 'lineage.json').write_text(json.dumps(verdict) + '\n')
    if status == 3:
        raise NoResult(verdict['reason'])
    if status or verdict.get('reason') != 'pass':
        raise Stop(verdict['reason'])
    commits = [{k: row.get(k) for k in ('bead', 'stage', 'commit')} for row in verdict.get('commits', [])]
    if any(verdict.get(k) != v for k, v in approved.items()) or commits != chain['commits']:
        raise Stop('chain_mismatch')


def collect(seed_step, plan_step, launch_step, run):
    base = run.latest(seed_step)['seed']
    plan_path = run.file(plan_step, 'plan.json')
    chain = verify(run, launch_step, plan_path, base)
    candidate = run.current['candidate'] = chain['commits'][-1]['commit']
    bundle = export(run, base, candidate)
    check_lineage(run, bundle, plan_path, run.file(seed_step, 'spec.md'), chain)


def steps(seed_step, plan_step, prefix=''):
    """For a fix, both inputs come from the fix-plan try, with prefix='fix-'."""
    name = prefix + 'launch'
    return [(name, partial(launch, seed_step, plan_step)), (prefix + 'wait', partial(wait, name)),
            (prefix + 'collect', partial(collect, seed_step, plan_step, name))]
