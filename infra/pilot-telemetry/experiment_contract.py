"""Committed experiment registrations, frozen input receipts and seeded slot order."""

from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import random
import subprocess

from batch import (COMMIT, ID, SHA256, fields, is_percent, matches, nonblank, parse_json, require, timestamp,
                   validate_snapshot, validate_window)


@dataclass(frozen=True)
class Rule:
    arms: str
    repetitions: int
    primary: str


RULES = {
    'e0-v1': Rule('A', 2, 'task_success'),
    'aa-v1': Rule('AB', 1, 'task_success'),
    'e2-v1': Rule('A', 2, 'defects_caught'),
    'e3-v1': Rule('B', 1, 'oracle_transition'),
    'e4-v1': Rule('AB', 1, 'defects_caught'),
    'ab-v1': Rule('AB', 2, 'task_success'),
}
REVIEW_RULES = ('e2-v1', 'e4-v1')
POOLS = ('cursor:own', 'cursor:third_party', 'claude:five_hour', 'claude:weekly')
FREEZE_HASHES = ('image_sha256', 'prompts_sha256', 'gates_sha256', 'oracle_sha256')


def sibling_pools(pool):
    """Every pool of this pool's provider: a run can use any of them, so each quota reading covers them all."""
    return [other for other in POOLS if other.split(':')[0] == pool.split(':')[0]]


def ledger_snapshot(snapshot):
    """Return provider, capture time and {window name: (used percent, reset time)} of a ledger quota snapshot.

    A Cursor snapshot here must carry both pools. The pilot manifest's one-figure form is not accepted.
    """
    if isinstance(snapshot, dict) and snapshot.get('provider') == 'claude':
        return validate_snapshot(snapshot)
    names = [pool.split(':')[1] for pool in sibling_pools('cursor:own')]
    fields(snapshot, 'quota snapshot', 'provider captured_at payAsYouGo ' + ' '.join(names))
    require(snapshot['provider'] == 'cursor', 'unknown quota snapshot provider')
    mode = snapshot['payAsYouGo']
    fields(mode, 'payAsYouGo', 'mode')
    require(mode['mode'] == 'disabled', 'pay-as-you-go must be disabled')
    captured = timestamp(snapshot['captured_at'], 'captured_at')
    windows = {}
    for name in names:
        fields(snapshot[name], name, 'usedPercent resetsAt')
        windows[name] = validate_window(snapshot[name], captured)
    return 'cursor', captured, windows


def analyzer_sha256():
    root = Path(__file__).resolve().parent
    files = ('batch.py', 'experiment_contract.py', 'experiment.py', 'experiment_rules.py')
    # Include file boundaries and names so this also pins the implementation split.
    return sha256(b''.join(name.encode() + b'\0' + sha256((root / name).read_bytes()).digest()
                          for name in files)).hexdigest()


def units_sha256(units):
    require(isinstance(units, list) and all(isinstance(unit, dict) and matches(unit.get('id'), ID)
                                           for unit in units), 'unit metadata must have valid IDs')
    normalized = sorted(units, key=lambda unit: unit['id'])
    return sha256(json.dumps(normalized, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def validate_registration(reg):
    e3 = isinstance(reg, dict) and reg.get('rule_id') == 'e3-v1'
    retry = isinstance(reg, dict) and 'retry_of' in reg
    replacement = isinstance(reg, dict) and 'replacement' in reg
    fields(reg, 'registration', 'schema id question decision arms variable task_set plans_sha256 '
           'runs_per_arm order_seed primary rule_id quota_caps exclusions extension pools freeze' +
           (' baseline_quota' if e3 else '') + (' retry_of' if retry else '') + (' replacement' if replacement else ''))
    require(type(reg['schema']) is int and reg['schema'] == 1, 'unsupported registration schema')
    require(matches(reg['id'], ID), 'invalid experiment id')
    for key in ('question', 'decision', 'variable'):
        require(nonblank(reg[key]), f'{key} must not be blank')
    rule_id = reg['rule_id']
    require(isinstance(rule_id, str) and rule_id in RULES, 'unknown rule_id')
    rule = RULES[rule_id]
    require(reg['variable'] != 'planner' or rule_id == 'ab-v1', 'planner variable requires ab-v1')
    fields(reg['arms'], 'arms', ' '.join(rule.arms))
    require(all(matches(value, SHA256) for value in reg['arms'].values()), 'invalid arms profile hash')
    fields(reg['pools'], 'pools', ' '.join(rule.arms))
    require(all(pool in POOLS for pool in reg['pools'].values()), 'invalid pools')
    if rule_id == 'aa-v1':
        require(reg['arms']['A'] == reg['arms']['B'] and reg['pools']['A'] == reg['pools']['B'] and
                reg['variable'] == 'none', 'A/A requires identical profiles and pools and no variable')
    task_set = reg['task_set']
    fields(task_set, 'task_set', 'name sha256 tasks')
    require(matches(task_set['name'], ID) and matches(task_set['sha256'], SHA256), 'invalid task_set')
    count = task_set['tasks']
    require(type(count) is int and (count == 36 if rule_id in REVIEW_RULES else
                                   0 <= count <= 24 if e3 else
                                   count == 12 if rule_id in ('aa-v1', 'ab-v1') else count >= 3 and count != 4),
            'invalid task count for rule_id')
    require(matches(reg['plans_sha256'], SHA256), 'invalid plans_sha256')
    require(type(reg['runs_per_arm']) is int and reg['runs_per_arm'] == rule.repetitions,
            'runs_per_arm disagrees with rule_id')
    require(type(reg['order_seed']) is int and reg['order_seed'] >= 0, 'invalid order_seed')
    require(reg['primary'] == rule.primary, 'primary disagrees with rule_id')
    capped = {sibling for pool in reg['pools'].values() for sibling in sibling_pools(pool)}
    caps = reg['quota_caps']
    require(isinstance(caps, dict) and caps.keys() == capped and
            all(is_percent(cap) and cap > 0 for cap in caps.values()),
            f'quota_caps must give a percentage cap for exactly: {", ".join(sorted(capped))}')
    require(reg['exclusions'] == 'infra-v1', 'unknown exclusions')
    require(reg['extension'] == ('ab-v1' if rule_id == 'ab-v1' else 'none'), 'invalid extension for rule_id')
    require(not retry or (rule_id in ('aa-v1', 'e2-v1') and matches(reg['retry_of'], SHA256)),
            'retry_of must bind the previous A/A or qualification report by hash')
    freeze = reg['freeze']
    hash_keys = (*FREEZE_HASHES, 'analyzer_sha256', 'units_sha256')
    fields(freeze, 'freeze', ' '.join((*hash_keys, 'cursor_agent_version')))
    require(all(matches(freeze[key], SHA256) for key in hash_keys), 'invalid freeze hash')
    require(nonblank(freeze['cursor_agent_version']), 'invalid frozen cursor_agent_version')
    if replacement:
        prior = reg['replacement']
        fields(prior, 'replacement', 'prior_id registration_sha256 ledger_sha256 tasks')
        require(rule_id == 'aa-v1' and matches(prior['prior_id'], ID) and prior['prior_id'] != reg['id'] and
                all(matches(prior[key], SHA256) for key in ('registration_sha256', 'ledger_sha256')),
                'replacement must bind an earlier A/A registration and ledger')
        tasks = prior['tasks']
        require(isinstance(tasks, dict) and tasks and all(matches(key, ID) and matches(value, ID)
                for key, value in tasks.items()) and not tasks.keys() & tasks.values() and
                len(tasks) == len(set(tasks.values())), 'replacement tasks must map old IDs to distinct reserve IDs')
    if e3:
        baseline = reg['baseline_quota']
        fields(baseline, 'baseline_quota', 'pool points task_runs evidence_sha256')
        require(baseline['pool'] == reg['pools']['B'] and is_percent(baseline['points']) and
                baseline['points'] > 0 and type(baseline['task_runs']) is int and baseline['task_runs'] > 0 and
                matches(baseline['evidence_sha256'], SHA256), 'invalid E3 baseline quota or mismatched pool')


def git_file(root, spec, error):
    result = subprocess.run(['git', 'show', spec], cwd=root, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
    require(result.returncode == 0, error)
    return result.stdout


def profile_sha256(root, profile):
    return sha256(git_file(root, f'HEAD:profiles/{profile}.json', 'worker profile is not committed')).hexdigest()


def read_registration(root, experiment_id):
    require(matches(experiment_id, ID), 'invalid experiment id')
    root = root.resolve()
    name = f'docs/experiments/{experiment_id}.json'
    committed = git_file(root, f'HEAD:{name}', 'registration is not committed at HEAD')
    require(git_file(root, f':{name}', 'registration index differs from HEAD') == committed,
            'registration index differs from HEAD')
    path = root / name
    require(path.is_file() and path.resolve() == path, 'registration must be a regular file in docs/experiments')
    require(path.read_bytes() == committed, 'registration working copy differs from HEAD')
    reg = parse_json(committed)
    validate_registration(reg)
    require(reg['id'] == experiment_id, 'registration id disagrees with filename')
    return reg, sha256(committed).hexdigest()


def validate_units(reg, units):
    rule = reg['rule_id']
    require(isinstance(units, list), 'unit metadata must be an array')
    expected = reg['task_set']['tasks']
    ids, kinds, tasks = set(), Counter(), Counter()
    for unit in units:
        fields(unit, 'unit metadata', 'id class kind' + (' task candidate_sha before' if rule == 'e3-v1' else ''))
        require(matches(unit['id'], ID) and unit['id'] not in ids, 'unit IDs must be unique tokens')
        ids.add(unit['id'])
        require(matches(unit['class'], ID), 'invalid unit class')
        kind = unit['kind']
        require(kind in ('defect', 'clean') if rule in REVIEW_RULES else
                kind in ('scored', 'control') if rule in ('e0-v1', 'aa-v1') else kind == 'scored',
                'invalid unit kind')
        kinds[kind] += 1
        if rule == 'e3-v1':
            require(matches(unit['task'], ID) and matches(unit['candidate_sha'], COMMIT) and
                    unit['before'] in ('pass', 'fail'), 'invalid E1 candidate receipt')
            tasks[unit['task']] += 1
    if rule in REVIEW_RULES:
        require(kinds == {'defect': 24, 'clean': 12}, 'review corpus must contain 24 defective and 12 clean packets')
    else:
        require(kinds['scored'] == expected, 'wrong scored unit count')
        require(kinds['control'] == int(rule in ('e0-v1', 'aa-v1')), 'wrong easy control count')
        require(len(tasks) <= 12 and all(count <= 2 for count in tasks.values()), 'too many E1 candidates per task or set')


def expected_fingerprint(reg):
    return {'arms': reg['arms'], 'pools': reg['pools'], 'task_set_sha256': reg['task_set']['sha256'],
            'plans_sha256': reg['plans_sha256'], **reg['freeze'],
            **({'baseline_evidence_sha256': reg['baseline_quota']['evidence_sha256']}
               if 'baseline_quota' in reg else {}),
            **({'retry_of': reg['retry_of']} if 'retry_of' in reg else {})}


class FingerprintDrift(ValueError):
    pass


def check_fingerprint(reg, receipt):
    expected = expected_fingerprint(reg)
    fields(receipt, 'input fingerprint', ' '.join(expected))
    for key, value in expected.items():
        if receipt[key] != value:
            raise FingerprintDrift(f'frozen input {key} differs')
    require(analyzer_sha256() == expected['analyzer_sha256'], 'local analyzer differs from registration')


def check_inputs(reg, units, receipt):
    check_fingerprint(reg, receipt)
    validate_units(reg, units)
    require(units_sha256(units) == reg['freeze']['units_sha256'], 'unit metadata differs from registration')


@dataclass(frozen=True)
class Slot:
    number: int
    block: int
    arm: str
    unit: str
    repetition: int

    @property
    def half(self):
        return self.block, self.arm


def block_sizes(count):
    fours, remaining = divmod(count, 4)
    if remaining and fours >= 3 - remaining:
        # Exchange fours for threes to avoid short blocks when possible.
        exchange = 3 - remaining
        return [4] * (fours - exchange) + [3] * (exchange + 1)
    return [3, 2] if count == 5 else [4] * fours + ([remaining] if remaining else [])


def schedule(reg, units, extended=False):
    """Keep the initial slots unchanged when the single A/B extension is authorized."""
    rule = RULES[reg['rule_id']]
    rng = random.Random(reg['order_seed'])
    one_order = sorted(unit['id'] for unit in units)
    results = []
    block = 0
    for rep in range(1, rule.repetitions + (2 if extended else 0) + 1):
        order = one_order.copy()
        rng.shuffle(order)
        for size in block_sizes(len(order)):
            block += 1
            group, order = order[:size], order[size:]
            for arm in rule.arms if block % 2 else rule.arms[::-1]:
                for unit in group:
                    results.append(Slot(len(results) + 1, block, arm, unit, rep))
    return results
