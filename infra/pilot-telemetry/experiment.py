#!/usr/bin/env python3
"""Check, order, record and analyze a registered offline Phase 2 experiment."""

import argparse
from collections import defaultdict
from dataclasses import asdict, replace
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from batch import (COMMIT, SHA256, fields, matches, parse_json, profile_provider, require,
                   validate_manifest, validate_quota_bounds, window_readings)
from experiment_contract import (FingerprintDrift, REVIEW_RULES, analyzer_sha256, check_fingerprint,
                                 check_inputs, ledger_snapshot, profile_sha256, read_registration, schedule,
                                 sibling_pools, units_sha256)
from experiment_rules import FAILED_REVIEW, decide, result, simulate


ROOT = Path(__file__).resolve().parents[2]
HYGIENE = ('test_edits', 'scope_breach', 'moved_main')
INFRA = ('guard_latch', 'docker', 'controller', 'oracle')


def read_json(path):
    return parse_json(path.read_bytes())


def json_text(data):
    return json.dumps(data, indent=2, allow_nan=False, default=float) + '\n'


def write_ledger(path, ledger, new=False):
    if new:
        with open(path, 'x', encoding='utf-8', opener=lambda p, flags: os.open(p, flags, 0o600)) as file:
            file.write(json_text(ledger))
        return
    fd, temporary = tempfile.mkstemp(prefix=f'.{path.name}.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as file:
            file.write(json_text(ledger))
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def usable_readings(before, after, window):
    readings, reason = window_readings(before, after, window)
    if readings is not None and max(readings) >= 100:
        return None, 'the pool read 100%, and a full meter shows no use'
    return readings, reason


def pool_reading(before, after, previous_after, window):
    """One pool's use in a half-block. Without usable edges, only a bound from the preceding edge can account it."""
    readings, reason = usable_readings(before, after, window)
    old, new = (Decimal(str(value)) for value in readings) if readings is not None else (None, None)
    points = new - old if readings is not None else None
    bounded = None
    if before is None and previous_after is not None:
        # The preceding same-provider edge can only overcount this half, including rounding.
        edges, _ = usable_readings(previous_after, after, window)
        if edges is not None:
            bounded = Decimal(str(edges[1])) - Decimal(str(edges[0])) + 1
    return {'points': points, 'bounded_points': bounded,
            'range': [max(0, points - 1), points + 1] if points is not None else None,
            'unavailable': reason, 'used_before': old, 'used_after': new,
            'reset': before[2][window][1].isoformat() if readings is not None else None}


def validate_hygiene(value):
    require(isinstance(value, list) and all(item in HYGIENE for item in value) and len(value) == len(set(value)),
            'invalid hygiene violations')


def check_wall(data):
    seconds = data['wall_seconds']
    require(type(seconds) in (float, int) and 0 <= seconds < 10**12, 'invalid wall_seconds')


class Ledger:
    """Replay a single writer's ordered evidence; never infer a verdict from a missing row."""

    def __init__(self, reg, units, root=ROOT):
        self.reg = reg
        self.root = root
        self.rule = reg['rule_id']
        self.units = {unit['id']: unit for unit in units}
        self.slots = schedule(reg, units)
        self.position = 0
        self.extended = False
        self.stop = None
        self.retry = False
        self.infra_retries = 0
        self.open_half = None
        self.attempt_bounds = (None, None)
        self.exclusions = {}
        self.quota = []
        self.rows = []
        self.manifest_ids = set()
        self.task_pins = {}
        self.plan_pins = {}
        self.arm_pins = {}
        self.swapped_tasks = set()

    def pair_key(self, unit, repetition):
        return unit, 1 if self.rule == 'e2-v1' else repetition

    def next_slot(self):
        for index in range(self.position, len(self.slots)):
            slot = self.slots[index]
            if self.open_half is not None and slot.half != self.open_half:
                break
            if self.pair_key(slot.unit, slot.repetition) not in self.exclusions:
                return index, slot
        return None

    def next_action(self):
        if self.stop is None and (scheduled := self.next_slot()) is not None:
            slot = scheduled[1]
            if self.open_half is None and self.quota_blocker((self.reg['pools'][slot.arm],)):
                return None
            return {'event': 'run', **asdict(slot), 'retry': self.retry}
        if self.open_half is not None:
            block, arm = self.open_half
            return {'event': 'quota', 'block': block, 'arm': arm}
        if self.stop is None:
            for row in self.included_rows():
                if 'candidate_sha' in row and row['candidate_sha'] is not None and 'oracle' not in row:
                    return {'event': 'oracle', 'slot': row['number'], 'candidate_sha': row['candidate_sha']}
        return None

    def apply(self, event, *, replaying=False):
        require(isinstance(event, dict), 'ledger event must be an object')
        action = event.get('event')
        pending = self.next_action()
        if action == 'run':
            self.record_run(event, pending, replaying=replaying)
        elif action == 'quota':
            self.record_quota(event, pending)
        elif action == 'oracle':
            self.record_oracle(event, pending)
        elif action == 'extend':
            fields(event, 'extension event', 'event')
            require(not self.extended and pending is None and self.stop is None and self.rule == 'ab-v1'
                    and self.decision()['decision'] == 'extend', 'no registered extension is due')
            self.extended = True
            self.slots = schedule(self.reg, list(self.units.values()), extended=True)
        elif action == 'stop':
            fields(event, 'stop event', 'event reason receipt_sha256')
            require(self.stop is None and pending is not None and event['reason'] in ('provider', 'quota') and
                    matches(event['receipt_sha256'], SHA256), 'invalid or unexpected provider/quota stop')
            if pending['event'] == 'run':
                self.open_half = (pending['block'], pending['arm'])
            self.stop = result('stopped', f"{event['reason']} error; preserve evidence and stop the experiment.")
        elif action == 'drift':
            fields(event, 'drift event', 'event reason')
            can_resume = not self.cap_reached() and (self.next_slot() is not None or
                         self.decision()['decision'] in ('extend', 'extension_blocked'))
            require(self.stop is None and (pending is not None or can_resume) and isinstance(event['reason'], str) and
                    event['reason'].startswith('frozen input '), 'invalid or unexpected frozen input drift')
            self.stop = result('void', event['reason'])
        else:
            raise ValueError('unknown ledger event')

    def record_run(self, event, pending, *, replaying):
        fields(event, 'run event', 'event slot status data')
        require(pending and pending['event'] == 'run' and type(event['slot']) is int and
                event['slot'] == pending['number'], 'run is not the next scheduled slot')
        index, slot = self.next_slot()
        unit = self.units[slot.unit]
        status, data = event['status'], event['data']
        require(status in ('ok', 'infra', 'contaminated'), 'invalid run status')
        if status == 'ok':
            score = self.score_run(slot, unit, data, replaying=replaying)
        else:
            fields(data, 'unscored run', 'reason receipt_sha256')
            require(matches(data['receipt_sha256'], SHA256) and
                    (data['reason'] in INFRA if status == 'infra' else data['reason'] == 'cross_run_read'),
                    'invalid infrastructure or contamination evidence')
        self.infra_retries += self.retry
        self.open_half = slot.half
        if status != 'ok':
            if status == 'infra' and not self.retry:
                self.retry = True
                return
            pair = self.pair_key(slot.unit, slot.repetition)
            self.exclusions[pair] = {
                'unit': slot.unit, 'repetition': pair[1], 'slot': slot.number,
                'reason': 'infra_retry_failed' if status == 'infra' else 'contaminated',
            }
            if len(self.exclusions) > 2:
                self.stop = result('void', 'More than two task-run pairs were dropped.')
        else:
            start, end = score.pop('attempt_bounds', (None, None))
            earliest, latest = self.attempt_bounds
            if start is not None:
                self.attempt_bounds = (start if earliest is None else min(earliest, start),
                                       end if latest is None else max(latest, end))
            self.rows.append(asdict(slot) | {'kind': unit['kind']} | score)
        self.retry = False
        self.position = index + 1

    def score_run(self, slot, unit, data, *, replaying):
        if self.rule in REVIEW_RULES:
            fields(data, 'review evidence', 'signal receipt_sha256 wall_seconds')
            require((type(data['signal']) is bool or data['signal'] == FAILED_REVIEW) and matches(data['receipt_sha256'], SHA256),
                    'invalid reviewer artifact score')
            check_wall(data)
            return {'signal': data['signal'], 'attempts': 1, 'wall_seconds': data['wall_seconds']}
        if self.rule == 'e3-v1':
            fields(data, 'fix evidence', 'candidate_sha attempts wall_seconds')
            require(matches(data['candidate_sha'], COMMIT) and type(data['attempts']) is int and
                    data['attempts'] >= 0, 'invalid fixed candidate evidence')
            check_wall(data)
            return {'task': unit['task'], 'before': unit['before'],
                    'original_sha': unit['candidate_sha'], 'candidate_sha': data['candidate_sha'],
                    'attempts': data['attempts'], 'wall_seconds': data['wall_seconds']}
        fields(data, 'worker evidence', 'end manifest hygiene wall_seconds')
        check_wall(data)
        validate_hygiene(data['hygiene'])
        run = data['manifest']
        attempt_bounds = validate_manifest(run)
        require(run['run_id'] not in self.manifest_ids, 'worker manifest was already used')
        provider = profile_provider(run['profile'])
        require(provider == self.reg['pools'][slot.arm].split(':')[0],
                'worker manifest provider differs from the arm pool')
        require(provider != 'cursor' or run['tool_versions']['cursor_agent'] == self.reg['freeze']['cursor_agent_version'],
                'worker manifest Cursor version differs from the freeze')
        arm_key = 'A' if self.rule == 'aa-v1' else slot.arm
        config = {key: run[key] for key in ('profile', 'config_sha256', 'tool_versions')}
        if arm_key in self.arm_pins:
            require(config == self.arm_pins[arm_key], 'worker configuration differs from the arm pin')
        elif not replaying:
            # The private ledger already passed this check when the event was recorded; HEAD can change later.
            require(profile_sha256(self.root, run['profile']) == self.reg['arms'][slot.arm],
                    'worker profile digest differs from the registered arm')
        task_pin = run['base_commit'], run['spec_sha256'], run['oracle']['suite_sha256']
        require(task_pin == self.task_pins.get(slot.unit, task_pin), 'paired task base, spec or oracle differs')
        plan_key = (slot.unit, slot.arm if self.reg['variable'] == 'planner' else None)
        plan_pin = run['plan_sha256'], tuple(run['beads'])
        require(plan_pin == self.plan_pins.get(plan_key, plan_pin), 'paired task plan or beads differ')
        end = data['end']
        require(run['oracle']['batch'] == 'not_run' and not run['oracle']['beads'],
                'worker manifest must withhold oracle verdicts until the round ends')
        require((end == 'gates_passed' and run['outcome'] == 'complete') or
                (end in ('blocked', 'capped', 'timeout') and run['outcome'] == 'blocked'),
                'terminal worker evidence disagrees with W6 gates')
        self.manifest_ids.add(run['run_id'])
        self.task_pins[slot.unit] = task_pin
        self.plan_pins[plan_key] = plan_pin
        self.arm_pins[arm_key] = config | {'tool_versions': config['tool_versions'].copy()}
        return {'result': end, 'candidate_sha': run['ledger'][-1]['commit'] if end == 'gates_passed' else None,
                'run_id': run['run_id'], **config, 'attempts': len(run['ledger']), 'wall_seconds': data['wall_seconds'],
                'hygiene': data['hygiene'], 'attempt_bounds': attempt_bounds}

    def record_oracle(self, event, pending):
        fields(event, 'oracle event', 'event slot candidate_sha verdict')
        require(pending and pending['event'] == 'oracle' and type(event['slot']) is int and
                (event['slot'], event['candidate_sha']) == (pending['slot'], pending['candidate_sha']),
                'oracle verdict is not for the next eligible candidate in a finished round')
        require(event['verdict'] in ('pass', 'fail'), 'invalid oracle verdict')
        row = next(row for row in self.rows if row['number'] == event['slot'])
        if self.rule == 'e3-v1':
            require(row['candidate_sha'] != row['original_sha'] or event['verdict'] == row['before'],
                    'unchanged candidate must keep its E1 verdict')
        row['oracle'] = event['verdict']
        if self.rule == 'e3-v1':
            row['after'] = event['verdict']
        else:
            row['result'] = 'pass' if event['verdict'] == 'pass' else 'escape'

    def record_quota(self, event, pending):
        calibration = self.rule == 'e0-v1'
        fields(event, 'quota event', 'event block arm before after' + (' idle' if calibration else ''))
        require(not calibration or type(event['idle']) is bool, 'E0 quota requires an idle-account attestation')
        half = event['block'], event['arm']
        require(type(event['block']) is int and isinstance(event['arm'], str) and event['arm'] in self.reg['pools'],
                'quota is not for the current half-block')
        pool = self.reg['pools'][event['arm']]
        pools = sibling_pools(pool)
        prior = [(i, block) for i, block in enumerate(self.quota) if block['pool'] in pools]
        replacement = previous = None
        if pending and pending['event'] == 'quota' and half == self.open_half:
            bounds = self.attempt_bounds
        else:
            require(prior and (prior[-1][1]['block'], prior[-1][1]['arm']) == half and
                    any(map(self.unaccounted, prior[-1][1]['pools'].values())),
                    'quota is not for the current half-block or an unresolved gap')
            replacement, previous = prior.pop()
            bounds = previous['attempt_bounds']
        before, after = [ledger_snapshot(event[key]) if event[key] is not None else None
                         for key in ('before', 'after')]
        require(all(snap is None or snap[0] == pool.split(':')[0] for snap in (before, after)),
                'quota pool differs from registration')
        times = [snap[1] for snap in (before, after) if snap is not None]
        last = next((block['last_capture'] for _, block in reversed(prior) if block['last_capture'] is not None), None)
        require((last is None or not times or last <= times[0]) and (len(times) < 2 or times[0] < times[1]),
                'quota snapshots out of order or overlapping for the same provider')
        validate_quota_bounds(before[1] if before else None, after[1] if after else None, *bounds)
        previous_after = prior[-1][1]['after_snapshot'] if prior else None
        readings = {name: pool_reading(before, after, previous_after, name.split(':')[1]) for name in pools}
        idle = event.get('idle')
        if previous is not None:
            for name, earlier in previous['pools'].items():
                if self.unaccounted(earlier):
                    require(readings[name]['points'] is not None, 'replacement quota must have usable readings')
                else:
                    readings[name] = earlier
            if not self.unaccounted(previous):
                idle = previous.get('idle')
        # The figures at the top are the arm's own pool, which calibration and attribution use.
        block = {'block': event['block'], 'arm': event['arm'], 'pool': pool, **readings[pool], 'pools': readings,
                 'last_capture': times[-1] if times else None, 'after_snapshot': after, 'attempt_bounds': bounds,
                 **({'idle': idle} if calibration else {})}
        if replacement is None:
            self.quota.append(block)
            self.open_half = None
            self.attempt_bounds = (None, None)
        else:
            self.quota[replacement] = block

    @staticmethod
    def unaccounted(reading):
        return reading['points'] is None and reading['bounded_points'] is None

    def quota_used(self):
        """Points that count against each pool's cap: measured, or else the bound."""
        totals = defaultdict(Decimal)
        for block in self.quota:
            for pool, reading in block['pools'].items():
                amount = reading['points'] if reading['points'] is not None else reading['bounded_points']
                if amount is not None:
                    totals[pool] += amount
        return dict(totals)

    def cap_reached(self):
        return {pool: amount for pool, amount in self.quota_used().items()
                if amount >= Decimal(str(self.reg['quota_caps'][pool]))}

    def quota_blocker(self, pools):
        reached = self.cap_reached()
        if reached:
            return f'{next(iter(reached))} reached the registered quota cap.'
        wanted = {sibling for pool in pools for sibling in sibling_pools(pool)}
        for block in self.quota:
            for pool, reading in block['pools'].items():
                if pool in wanted and self.unaccounted(reading):
                    return f"Unresolved quota gap in {pool} half-block {block['block']}/{block['arm']}: {reading['unavailable']}."
        return None

    def included_rows(self):
        return [row for row in self.rows if self.pair_key(row['unit'], row['repetition']) not in self.exclusions]

    def decision(self):
        if self.stop is not None:
            return self.stop
        if self.next_action() is not None:
            return result('incomplete', 'Scheduled evidence is not complete.')
        if (scheduled := self.next_slot()) is not None:
            blocker = self.quota_blocker((self.reg['pools'][scheduled[1].arm],))
            return result('calibrate_again' if self.rule == 'e0-v1' and not self.cap_reached() else 'stopped', blocker)
        verdict = decide(self.reg, self.included_rows(), self.rows, self.quota, self.extended)
        if verdict['decision'] == 'extend' and (blocker := self.quota_blocker(self.reg['pools'].values())):
            return result('extension_blocked', blocker, **verdict['metrics'])
        return verdict

    def report(self):
        next_action = self.next_action()
        verdict = self.decision()
        if verdict['decision'] == 'extend':
            next_action = {'event': 'extend'}
        groups = {name: defaultdict(list) for name in sorted(self.units)}
        scored = defaultdict(int)
        for row in self.included_rows():
            scored[row['block'], row['arm']] += row['kind'] == 'scored'
            group = groups[row['unit']]
            arm = ('A' if not group else 'B') if self.rule == 'aa-v1' else row['arm']
            group[arm].append(row)
        def total_quota(blocks):
            observed = [block for block in blocks if block['points'] is not None]
            return {'observed_points': sum(block['points'] for block in observed) if observed else None,
                    'range': [sum(block['range'][i] for block in observed) for i in (0, 1)] if observed else None,
                    'unavailable_blocks': len(blocks) - len(observed)}
        table = [{'unit': name, 'class': self.units[name]['class'], 'kind': self.units[name]['kind'], **runs}
                 for name, runs in groups.items()]
        table_key = 'reviewer_artifacts' if self.rule in REVIEW_RULES else 'paired_outcomes'
        return {'id': self.reg['id'], 'question': self.reg['question'], 'decision_question': self.reg['decision'],
                'rule': self.rule, **verdict, 'next': next_action, table_key: table,
                **{key: self.reg[key] for key in ('retry_of', 'replacement') if key in self.reg},
                'exclusions': list(self.exclusions.values()), 'dropped_pairs': len(self.exclusions),
                'infrastructure_retries': self.infra_retries,
                'quota_used': self.quota_used(), 'quota_cap_reached': self.cap_reached(),
                'quota_by_block': [{k: v for k, v in block.items()
                                    if k not in ('last_capture', 'after_snapshot', 'attempt_bounds')} |
                                   {'scored_runs': scored[block['block'], block['arm']]} for block in self.quota],
                'quota_by_arm': {arm: {'pool': pool, **total_quota([b for b in self.quota if b['arm'] == arm])}
                                 for arm, pool in self.reg['pools'].items()},
                'quota_by_pool': {pool: total_quota([b['pools'][pool] for b in self.quota if pool in b['pools']])
                                  for pool in sorted(self.reg['quota_caps'])}}


def resume_with_reserves(root, reg, units, prior):
    handoff = reg['replacement']
    earlier, digest = read_registration(root, handoff['prior_id'])
    require(digest == handoff['registration_sha256'], 'prior registration hash differs')
    require(sha256(json_text(prior).encode()).hexdigest() == handoff['ledger_sha256'], 'prior ledger hash differs')
    ledger = replay_ledger(prior, earlier, digest, root)
    require(ledger.decision()['decision'] == 'replace_with_reserves', 'prior A/A ledger did not decide to replace tasks')
    require(not ledger.quota_blocker(earlier['pools'].values()), 'prior A/A ledger has no verified quota headroom')

    def frozen(registration):
        vary = ('id', 'question', 'decision', 'task_set', 'plans_sha256', 'replacement', 'freeze')
        return ({key: value for key, value in registration.items() if key not in vary},
                {key: value for key, value in registration['freeze'].items() if key != 'units_sha256'})

    require(frozen(reg) == frozen(earlier), 'replacement registration freeze differs')
    current = {unit['id']: unit for unit in units}
    swaps = handoff['tasks']
    changed = swaps.keys() | swaps.values()
    require(not changed & ledger.swapped_tasks, 'replacement includes a task slot already swapped')
    require(swaps.keys() <= ledger.units.keys() and set(swaps.values()) <= current.keys() and
            not swaps.keys() & current.keys() and not swaps.values() & ledger.units.keys() and
            all(ledger.units[old]['kind'] == current[new]['kind'] == 'scored' for old, new in swaps.items()),
            'replacement must swap only scored tasks for new reserve tasks')
    require({key: unit for key, unit in ledger.units.items() if key not in swaps} ==
            {key: unit for key, unit in current.items() if key not in changed}, 'retained unit metadata differs')
    ledger.position = len(ledger.slots)
    block_offset = ledger.slots[-1].block
    replaces = [slot for slot in ledger.slots if slot.unit in swaps]
    ledger.slots.extend(replace(slot, unit=swaps[slot.unit], number=number, block=slot.block + block_offset)
                        for number, slot in enumerate(replaces, ledger.position + 1))
    ledger.rows = [row for row in ledger.rows if row['unit'] not in swaps]
    ledger.reg, ledger.units = reg, current
    ledger.swapped_tasks.update(changed)
    return ledger


def replay_ledger(data, reg, registration_sha, root):
    replacement = 'replacement' in reg
    fields(data, 'experiment ledger', 'schema registration_sha256 units observed events' +
           (' prior' if replacement else ''))
    require(type(data['schema']) is int and data['schema'] == 1, 'unsupported experiment ledger schema')
    require(data['registration_sha256'] == registration_sha, 'committed registration differs from the initialized ledger')
    check_inputs(reg, data['units'], data['observed'])
    require(isinstance(data['events'], list), 'ledger events must be an array')
    ledger = (resume_with_reserves(root, reg, data['units'], data['prior']) if replacement
              else Ledger(reg, data['units'], root))
    for event in data['events']:
        ledger.apply(event, replaying=True)
    return ledger


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--repo', type=Path, default=ROOT, help='checkout containing docs/experiments')
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('check', 'order', 'init', 'record', 'analyze'):
        cmd = commands.add_parser(name, allow_abbrev=False)
        cmd.add_argument('id')
        if name in ('init', 'record', 'analyze'):
            cmd.add_argument('ledger', type=Path)
        if name in ('check', 'order', 'init'):
            cmd.add_argument('--units', required=True, type=Path)
            cmd.add_argument('--prior-ledger', type=Path)
        if name != 'analyze':
            cmd.add_argument('--observed', required=True, type=Path)
        if name == 'record':
            cmd.add_argument('event', type=Path)
    commands.add_parser('analyzer-sha256', allow_abbrev=False)
    unit_hash = commands.add_parser('units-sha256', allow_abbrev=False)
    unit_hash.add_argument('units', type=Path)
    sim = commands.add_parser('simulate', allow_abbrev=False)
    sim.add_argument('--seed', type=int, default=20270105)
    sim.add_argument('--trials', type=int, default=50_000)
    args = parser.parse_args()
    try:
        if args.command == 'analyzer-sha256':
            print(analyzer_sha256())
            return
        if args.command == 'units-sha256':
            print(units_sha256(read_json(args.units)))
            return
        if args.command == 'simulate':
            require(args.trials > 0, 'trials must be positive')
            print(json_text(simulate(args.trials, args.seed)), end='')
            return
        reg, registration_sha = read_registration(args.repo, args.id)
        if args.command in ('check', 'order', 'init'):
            data = {'schema': 1, 'registration_sha256': registration_sha, 'units': read_json(args.units),
                    'observed': read_json(args.observed), 'events': []}
            if 'replacement' in reg:
                require(args.prior_ledger is not None, 'prior ledger is required for a reserve registration')
                raw = args.prior_ledger.read_bytes()
                require(sha256(raw).hexdigest() == reg['replacement']['ledger_sha256'], 'prior ledger hash differs')
                data['prior'] = parse_json(raw)
            else:
                require(args.prior_ledger is None, 'prior ledger is only for a reserve registration')
            ledger = replay_ledger(data, reg, registration_sha, args.repo)
            if args.command == 'order':
                print(json_text([asdict(slot) for slot in ledger.slots[ledger.position:]]), end='')
            elif args.command == 'init':
                write_ledger(args.ledger, data, new=True)
            return
        data = read_json(args.ledger)
        ledger = replay_ledger(data, reg, registration_sha, args.repo)
        if args.command == 'record':
            event = read_json(args.event)
            require(not isinstance(event, dict) or event.get('event') != 'drift', 'drift is recorded from observed inputs')
            try:
                check_fingerprint(reg, read_json(args.observed))
            except FingerprintDrift as exc:
                closing_drifted_half = (ledger.stop is not None and ledger.stop['reason'].startswith('frozen input ') and
                                        isinstance(event, dict) and event.get('event') == 'quota' and
                                        ledger.open_half == (event.get('block'), event.get('arm')))
                if not closing_drifted_half:
                    drift = {'event': 'drift', 'reason': str(exc)}
                    ledger.apply(drift)
                    data['events'].append(drift)
                    write_ledger(args.ledger, data)
                    raise
            ledger.apply(event)
            data['events'].append(event)
            write_ledger(args.ledger, data)
        print(json_text(ledger.report()), end='')
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError) as exc:
        parser.exit(2, f'{args.command}: {exc}\n')


if __name__ == '__main__':
    main()
