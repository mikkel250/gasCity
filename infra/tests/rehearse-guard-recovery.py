#!/usr/bin/env python3
"""Time how Gas City claims ready work again after a cursor-guard hold is cleared.

Offline: each run starts one disposable, network-none city with the guard from this
checkout and a fake CLI, stops the test author, recovers, and waits for the original
bead to be claimed and closed.

--stop refusal  a gate hold is already in place, so the guard refuses the launch (Lane B P6)
--stop exit     the fake CLI exits 1 with a rate-limit message before claiming

--recover reload          cursor-guard clear, gc resume, gc reload
--recover resume          the control: cursor-guard clear, gc resume. It must reproduce the delay.
--recover restart-script  infra/operator/restart-after-rate-limit.py itself, with fake quota
                          readings and a clock moved past the reset (needs --stop exit).
                          It reloads after its resume, so it has the reload's time limit

Evidence: docs/evidence/2026-12-27-guard-refusal-recovery.md.
"""
import argparse
from datetime import datetime
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from time import monotonic, sleep, time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
TESTS = ROOT / 'infra/tests'
WORKFLOW = '/opt/factory/pilot-workflow'
GUARD = f'{WORKFLOW}/cursor-guard'
CITY = '/factory/city'
STATE = f'{CITY}/.gc/runtime/cursor-guard'
PROBE = '/factory/provider-error-probe'
AUTHOR = 'pilot-test-author'
# A reload rebuilds demand at once; the rest is session start-up.
PROMPT_SECONDS = 60
# Gas City 1.5.1 keeps a cached demand result for 5 minutes, then waits for the next 30 s patrol.
CACHED_SECONDS = 5 * 60 + 30 + 30
MAX_GUARD_STARTS = 4
MOUNTS = {
    TESTS / 'cursor-guard/batch-stage': f'{WORKFLOW}/batch-stage',
    TESTS / 'cursor-agent-error-fixture': '/opt/cursor-agent/cursor-agent',
    ROOT / 'infra/experimental/cursor-guard': GUARD,
    TESTS / 'cursor-agent-pilot-fixture': '/opt/guard-fixtures/cursor-agent-pilot-fixture',
}
CONFIGURE = r'''
test "$(grep -c '^base = "builtin:cursor"$' /factory/city/city.toml)" -eq 1
sed -i "/^base = \"builtin:cursor\"\$/a command = \"$1\"" /factory/city/city.toml
gc --city /factory/city reload --timeout 45s >/dev/null
mkdir "$2"
echo "$3" > "$2/mode"
: > "$2/calls.jsonl"
gc --city /factory/city trace start --template "$4" --for 30m >/dev/null
'''
# Published the way lane-b-design.md has a gate do it: built aside, then renamed into place.
PUBLISH_HOLD = r'''
mkdir -p "$1"
mkdir "$1/gate-$2"
printf '{"id":"%s","class":"gate_infrastructure","at":"%s","provider":null}\n' \
    "$2" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$1/gate-$2/incident.json"
mv -T "$1/gate-$2" "$1/hold"
'''


class Failure(Exception):
    """A recovery that broke a pass condition or never finished."""


RUN_ERRORS = (Failure, subprocess.SubprocessError, OSError, ValueError, KeyError)


def require(condition, reason):
    if not condition:
        raise Failure(reason)


def wait(label, observe, seconds):
    until = monotonic() + seconds
    while not (result := observe()):
        require(monotonic() < until, f'timed out after {seconds}s waiting for {label}')
        sleep(1)
    return result


def epoch(stamp):
    # Gas City writes nanoseconds, which older Python versions reject.
    whole, _, fraction = stamp.removesuffix('Z').partition('.')
    return datetime.fromisoformat(whole + '+00:00').timestamp() + float(f'0.{fraction or 0}')


def rows(text):
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def require_no_quarantine(health):
    require(not any(h.get('startup_health_quarantined_until') for h in health),
            'the session was quarantined')


class City:
    """One disposable city and what happened in it."""

    def __init__(self, image, stop, hold_seconds):
        self.name = f'gascity-guard-recovery-{uuid4().hex[:8]}'
        self.image, self.stop, self.hold_seconds = image, stop, hold_seconds
        self.container_id = self.bead_id = self.guard_starts = None

    def docker(self, *args, timeout=60, **kwargs):
        result = subprocess.run(['docker', *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=timeout, **kwargs)
        require(result.returncode == 0,
                f'docker {args[0]} exited {result.returncode}: '
                f'{(result.stderr or result.stdout).decode(errors="replace")[-400:]}')
        return result.stdout.decode()

    def x(self, *args, **kwargs):
        return self.docker('exec', '-w', CITY, self.container_id, *args, **kwargs)

    def gc(self, *args):
        return self.x('gc', *args, '--json')

    def start(self):
        mounts = [arg for source, target in MOUNTS.items()
                  for arg in ('--mount', f'type=bind,source={source},target={target},readonly')]
        self.container_id = self.docker(
            'create', '--pull', 'never', '--init', '--name', self.name, '--network', 'none',
            '--security-opt', 'no-new-privileges:true', '--cap-drop', 'ALL', *mounts, self.image).strip()
        require(self.container_id, 'docker create returned no container ID')
        profile = subprocess.run([sys.executable, '-I', TESTS / 'cursor-guard/profile.py'],
                                 check=True, stdout=subprocess.PIPE).stdout
        self.docker('cp', '-', f'{self.container_id}:/opt/factory/', input=profile)
        self.docker('start', self.container_id)
        # The city directory does not exist until the city has started, so no working directory here.
        self.docker('exec', self.container_id, 'curl', '-fsS', '--retry', '90', '--retry-all-errors', '--retry-delay', '1',
                    '--max-time', '2', 'http://127.0.0.1:8372/v0/city/first-factory/status', timeout=150)
        require('1.5.1' in self.x('gc', 'version'), 'expected Gas City 1.5.1')
        mode = 'recovery' if self.stop == 'refusal' else 'rate-limit'
        self.x('bash', '-euc', CONFIGURE, '_', GUARD, PROBE, mode, AUTHOR, timeout=90)

    def suspended(self):
        return json.loads(self.x('cat', f'{CITY}/.gc/runtime/suspension-state.json'))['city']['suspended']

    def calls(self):
        return [call for call in rows(self.x('cat', f'{PROBE}/calls.jsonl')) if call['role'] == AUTHOR]

    def guard(self):
        return json.loads(self.x(GUARD, 'status'))

    def observe_guard_starts(self, incident=None):
        # A refusal logs a native suspend even when the CLI never starts. Clear moves
        # this log into history and writes its own suspension to a different file.
        marker = f'history/{incident}' if incident else 'hold'
        self.guard_starts = int(self.x('sh', '-ec',
                                      'if [ -f "$1" ]; then wc -l < "$1"; else echo 0; fi',
                                      '_', f'{STATE}/{marker}/native-suspend.log'))
        require(self.guard_starts <= MAX_GUARD_STARTS,
                f'{self.guard_starts} guard starts exceeded the limit of {MAX_GUARD_STARTS}')
        return self.guard_starts

    def events(self, kind):
        return [event for event in rows(self.x('gc', 'events', '--since', '30m')) if event['type'] == kind]

    def author_bead(self):
        """The one work bead for the test author. The workflow root is routed there too."""
        found = [bead for bead in json.loads(self.gc('bd', 'list', '--all', '--limit', '0'))
                 if (bead.get('metadata') or {}).get('gc.routed_to') == AUTHOR
                 and bead['metadata'].get('gc.iteration')]
        require(len(found) == 1, f'expected one test-author bead, found {len(found)}')
        return found[0]

    def health(self):
        return [bead['metadata'] for bead in json.loads(self.gc('bd', 'list', '--all', '--limit', '0'))
                if bead['issue_type'] == 'startup-health-episode']

    def stop_author(self):
        """Dispatch one pilot and return the incident that stopped it, with its city suspended."""
        run = self.x('pilot-run', 'prepare').strip()
        self.x('sh', '-c', 'echo good > "/factory/pilot-runs/$1/rehearsal-case"', '_', run)
        if self.stop == 'refusal':
            self.x('bash', '-euc', PUBLISH_HOLD, '_', STATE, str(uuid4()))
        self.x('pilot-run', 'launch', run)
        suspended_at = None

        def suspension_logged():
            nonlocal suspended_at
            if suspended_at is None and (events := self.events('city.suspended')):
                suspended_at = events[0]['ts']
            # Gas City can emit the event before the guard appends its own log.
            return self.observe_guard_starts() and suspended_at

        suspended_at = wait('the suspension event and guard log', suspension_logged, 120)
        incident = self.guard()
        expected = 'gate_infrastructure' if self.stop == 'refusal' else 'cli_exit_failure'
        require(incident['guard'] == 'hold' and incident['class'] == expected, f'unexpected guard state {incident}')
        require(len(self.calls()) == (self.stop == 'exit'), 'the CLI was not called as this stop expects')
        bead = self.author_bead()
        self.bead_id = bead['id']
        require(bead['status'] == 'open' and not bead.get('assignee'), 'the stopped launch claimed the bead')
        return incident['id'], self.bead_id, suspended_at

    def stay_held(self):
        """Hold for the chosen time. No launch may reach the CLI meanwhile."""
        calls = len(self.calls())
        until = monotonic() + self.hold_seconds
        while True:
            require(self.observe_guard_starts() >= 1, 'missing guard starts under the hold')
            require_no_quarantine(self.health())
            remaining = until - monotonic()
            if remaining <= 0:
                break
            sleep(min(5, remaining))
        require(self.suspended(), 'the city did not stay suspended')
        require(len(self.calls()) == calls, 'the CLI was called under the hold')

    def ticks(self):
        """Every controller tick with the pool demand it acted on."""
        records = json.loads(self.gc('trace', 'show', '--since', '30m'))
        records = records if isinstance(records, list) else next(v for v in records.values() if isinstance(v, list))
        triggers = {r['tick_id']: r.get('tick_trigger') for r in records if r['record_type'] == 'cycle_start'}
        return [{'at': r['ts'], 'trigger': triggers.get(r['tick_id']), 'demand': r['fields']['pool_desired']}
                for r in records if r['record_type'] == 'cycle_input_snapshot']

    def diagnostics(self):
        bead = ('show', self.bead_id) if self.bead_id else ('list', '--all', '--limit', '10')
        commands = {'guard': (GUARD, 'status'), 'calls': ('cat', f'{PROBE}/calls.jsonl'),
                    'bead': ('gc', 'bd', *bead, '--json'),
                    'trace': ('gc', 'trace', 'show', '--since', '30m', '--json')}
        evidence = {}
        for name, command in commands.items():
            try:
                evidence[name] = self.x('bash', '-o', 'pipefail', '-c', '"$@" 2>&1 | tail -c 8192',
                                        '_', *command, timeout=10)
            except RUN_ERRORS as error:
                evidence[name] = {'error': f'diagnostic capture failed: {error}'}
        return evidence

    def remove(self):
        if self.container_id:
            self.docker('rm', '--force', self.container_id)


def clear(city, incident):
    city.x(GUARD, 'clear', incident, '--reason', 'offline recovery rehearsal')
    require(city.guard()['guard'] == 'clear', 'markers remain after clear')
    require(city.suspended(), 'clear did not leave the city suspended')


def recover_resume(city, incident):
    clear(city, incident)
    city.gc('resume')


def recover_reload(city, incident):
    recover_resume(city, incident)
    city.gc('reload')


def recover_restart_script(city, incident):
    """Run the real script twice: at the stop, then just after the reset it was told about."""
    spec = importlib.util.spec_from_file_location('restart', ROOT / 'infra/operator/restart-after-rate-limit.py')
    restart = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(restart)
    prefix = ['docker', 'compose', '--project-directory', str(ROOT), 'exec', '-T']
    run_command = restart.run_command
    issued = []
    used = 100
    start = int(time())
    reset = start + 120

    def offline(argv, timeout, cwd=None):
        if argv == restart.CURSOR_USAGE_COMMAND:
            return 0, json.dumps({'payAsYouGo': {'mode': 'disabled'}, 'usedPercent': used,
                                  'resetsAt': restart.utc_text(reset)}).encode()
        require(argv[:len(prefix)] == prefix, f'unexpected command {argv}')
        rest = argv[len(prefix):]
        service = rest.index('city')
        action = rest[service + 1:]
        issued.append(' '.join(action[:2]).removeprefix(f'{WORKFLOW}/'))
        return run_command(['docker', 'exec', *rest[:service], city.container_id, *action], timeout, cwd)

    restart.run_command = offline
    with tempfile.TemporaryDirectory() as directory:
        Path(directory, 'same-account-cursor').write_text(restart.utc_text(start - 60) + '\n', encoding='utf-8')
        args = ['--provider', 'cursor', '--state-dir', directory, '--project-directory', str(ROOT)]
        restart.main(args, now=start)
        later = reset + restart.RESET_MARGIN_SECONDS + 1
        used, reset = 0, later + 30 * 24 * 3600  # Quota is back, in a window whose reset is still to come.
        restart.main(args, now=later)
        state = json.loads(Path(directory, 'state.json').read_text(encoding='utf-8'))
    require(state['incidents'][incident]['stage'] == 'resumed', f'the script did not resume: {state}')
    require(state['incidents'][incident]['reload'] == 'done', f'the script did not reload: {state}')
    return issued


RECOVERIES = {'resume': recover_resume, 'reload': recover_reload, 'restart-script': recover_restart_script}


def rehearse(city, recover):
    city.start()
    incident, bead_id, suspended_at = city.stop_author()
    city.stay_held()
    if city.stop == 'exit':
        city.x('sh', '-c', f'echo recovery > {PROBE}/mode')
    before = len(city.calls())
    issued = RECOVERIES[recover](city, incident)
    require(city.observe_guard_starts(incident) >= 1, 'missing guard starts in the archived hold')

    def closed():
        bead = city.author_bead()
        return bead if bead['status'] == 'closed' else None

    bead = wait('the test author to close its bead', closed, CACHED_SECONDS + 60)
    resume_events = city.events('city.resumed')
    require(resume_events, 'missing city.resumed event')
    resumed = resume_events[-1]['ts']
    ticks = city.ticks()
    demanded = next((t for t in ticks if epoch(t['at']) >= epoch(resumed) and AUTHOR in t['demand']), None)
    seconds = epoch(bead['metadata']['gc.claimed_at']) - epoch(resumed)
    result = {'recover': recover, 'stop': city.stop, 'held_seconds': city.hold_seconds, 'bead': bead_id,
              'suspended_at': suspended_at, 'resumed_at': resumed,
              'claimed_at': bead['metadata']['gc.claimed_at'], 'resume_to_claim_seconds': round(seconds),
              'demand_seen': demanded, 'commands': issued, 'startup_health': city.health(), 'ticks': ticks}
    try:
        require(bead['id'] == bead_id and bead['metadata']['gc.outcome'] == 'pass', 'the original bead did not pass')
        require(len(city.calls()) == before + 1, 'recovery took other than one launch')
        require(city.observe_guard_starts(incident) >= 1, 'missing guard starts in the archived hold')
        require_no_quarantine(result['startup_health'])
        require(not city.suspended(), 'the city was suspended again')
        if recover != 'resume':
            require(seconds <= PROMPT_SECONDS, f'{recover} took {seconds:.0f}s, over {PROMPT_SECONDS}s')
        else:
            require(seconds <= CACHED_SECONDS, f'claim took {seconds:.0f}s, over {CACHED_SECONDS}s')
        if recover == 'resume':
            require(seconds > PROMPT_SECONDS, f'control claimed in {seconds:.0f}s: the delay did not reproduce')
        result['result'] = 'pass'
    except Failure as error:
        result.update(result='fail', reason=str(error))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--image', required=True, help='built city image, for example PROJECT-city')
    parser.add_argument('--recover', choices=RECOVERIES, required=True)
    parser.add_argument('--stop', choices=('refusal', 'exit'), required=True)
    parser.add_argument('--hold-seconds', type=int, nargs='+', default=[35, 50, 65, 80, 95],
                        help='one run per value: how long the city stays held before recovery')
    parser.add_argument('--output', type=Path, required=True, help='JSON Lines file to append one row per run to')
    args = parser.parse_args()
    if args.recover == 'restart-script' and args.stop != 'exit':
        parser.error('the restart script leaves gate holds to the owner; use --stop exit')
    if args.recover == 'resume' and not all(35 <= held <= 200 for held in args.hold_seconds):
        parser.error('the control needs 35 to 200 s: the refused session must settle, and the cached '
                     'result must outlive the prompt limit')
    failed = 0
    for held in args.hold_seconds:
        city = City(args.image, args.stop, held)
        try:
            try:
                result = rehearse(city, args.recover)
            except RUN_ERRORS as error:
                result = {'recover': args.recover, 'stop': args.stop, 'held_seconds': held,
                          'result': 'fail', 'reason': f'{type(error).__name__}: {error}'}
            if result['result'] == 'fail' and city.container_id:
                result['diagnostics'] = city.diagnostics()
        finally:
            try:
                city.remove()
            except RUN_ERRORS as error:
                cleanup = f'could not remove container {city.container_id}: {error}'
                reason = result.get('reason')
                result.update(result='fail', reason=f'{reason}; {cleanup}' if reason else cleanup)
        result['guard_starts'] = city.guard_starts
        # In the exit case the first record is the CLI failure, not a refusal.
        refusals = None if city.guard_starts is None else max(0, city.guard_starts - (args.stop == 'exit'))
        result['refusal_count'] = refusals
        with args.output.open('a', encoding='utf-8') as out:
            print(json.dumps(result), file=out)
        failed += result['result'] != 'pass'
        print(f'{args.stop}/{args.recover} held {held}s: {result["result"]}, refusals={refusals}, '
              f'resume to claim {result.get("resume_to_claim_seconds", "-")}s {result.get("reason", "")}',
              flush=True)
        if city.guard_starts is not None and city.guard_starts > MAX_GUARD_STARTS:
            break
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
