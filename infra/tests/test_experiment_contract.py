import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'pilot-telemetry'))
import experiment_contract as contract


PROFILE = 'composer-pilot-v1'
PROFILE_PATH = Path('profiles') / f'{PROFILE}.json'
PROFILE_BYTES = (Path(__file__).resolve().parents[2] / PROFILE_PATH).read_bytes()
CAPS = {'cursor:own': 40, 'cursor:third_party': 10}


def fixture(rule='aa-v1', count=None):
    info = contract.RULES[rule]
    count = count if count is not None else (36 if rule in ('e2-v1', 'e4-v1') else 12)
    units = [{'id': f'T{i:02}', 'class': 'task', 'kind': 'scored'} for i in range(count)]
    if rule in ('e0-v1', 'aa-v1'):
        units.append({'id': 'C', 'class': 'control', 'kind': 'control'})
    if rule in ('e2-v1', 'e4-v1'):
        for i, unit in enumerate(units):
            unit['kind'] = 'defect' if i < 24 else 'clean'
    if rule == 'e3-v1':
        for unit in units:
            unit.update(task=unit['id'], candidate_sha='b' * 40, before='fail')
    arms = dict.fromkeys(info.arms, hashlib.sha256(PROFILE_BYTES).hexdigest())
    if rule == 'e4-v1':
        arms['B'] = 'b' * 64
    reg = {
        'schema': 1, 'id': 'fixture', 'question': 'Question?', 'decision': 'Decision?', 'arms': arms,
        'variable': 'none' if rule == 'aa-v1' else 'review',
        'task_set': {'name': 'synthetic', 'sha256': 'c' * 64, 'tasks': count},
        'plans_sha256': 'd' * 64, 'runs_per_arm': info.repetitions, 'order_seed': 42,
        'primary': info.primary, 'rule_id': rule, 'quota_caps': dict(CAPS),
        'exclusions': 'infra-v1', 'extension': 'ab-v1' if rule == 'ab-v1' else 'none',
        'pools': dict.fromkeys(info.arms, 'cursor:own'),
        'freeze': dict.fromkeys(contract.FREEZE_HASHES, 'e' * 64) | {
            'cursor_agent_version': 'synthetic', 'analyzer_sha256': contract.analyzer_sha256(),
            'units_sha256': contract.units_sha256(units),
        },
    }
    if rule == 'e3-v1':
        reg['baseline_quota'] = {'pool': 'cursor:own', 'points': 24, 'task_runs': 24, 'evidence_sha256': 'a' * 64}
    return reg, units


class ExperimentContractTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.git('init', '-q')
        self.git('config', 'user.name', 'Synthetic Test')
        self.git('config', 'user.email', 'synthetic@example.invalid')
        self.git('commit', '-qm', 'base', '--allow-empty')
        self.reg, self.units = fixture()
        self.path = self.root / 'docs/experiments/fixture.json'
        self.path.parent.mkdir(parents=True)
        self.raw = json.dumps(self.reg).encode()
        self.path.write_bytes(self.raw)

    def git(self, *args):
        subprocess.run(['git', '-C', str(self.root), *args], check=True, capture_output=True)

    def test_registration_matches_head_index_and_worktree(self):
        get = lambda: contract.read_registration(self.root, 'fixture')
        with self.assertRaisesRegex(ValueError, 'not committed'):
            get()
        self.git('add', str(self.path))
        with self.assertRaisesRegex(ValueError, 'not committed'):
            get()
        self.git('commit', '-qm', 'register')
        self.assertEqual(get(), (self.reg, hashlib.sha256(self.raw).hexdigest()))
        self.path.write_bytes(self.raw + b' ')
        with self.assertRaisesRegex(ValueError, 'working copy differs'):
            get()
        self.git('add', str(self.path))
        self.path.write_bytes(self.raw)
        with self.assertRaisesRegex(ValueError, 'index differs'):
            get()
        self.git('reset', '-q', 'HEAD', '--', str(self.path))
        self.assertEqual(get()[0], self.reg)
        self.path.unlink()
        other = self.root / 'other.json'
        other.write_bytes(self.raw)
        self.path.symlink_to(other)
        with self.assertRaisesRegex(ValueError, 'regular file'):
            get()

    def test_profile_task_plan_and_every_frozen_component_detects_change(self):
        state = contract.expected_fingerprint(self.reg)
        contract.check_inputs(self.reg, self.units, state)
        for key in state:
            with self.subTest(key=key):
                changed = state | {key: None}
                with self.assertRaisesRegex(ValueError, f'{key} differs'):
                    contract.check_inputs(self.reg, self.units, changed)
        altered = [self.units[0] | {'class': 'other'}, *self.units[1:]]
        with self.assertRaisesRegex(ValueError, 'unit metadata differs'):
            contract.check_inputs(self.reg, altered, state)
        changed = copy.deepcopy(self.reg)
        changed['freeze']['analyzer_sha256'] = 'e' * 64
        with self.assertRaisesRegex(ValueError, 'local analyzer differs'):
            contract.check_inputs(changed, self.units, contract.expected_fingerprint(changed))

    def test_registration_rule_refusals(self):
        for key, value, reason in (
            ('schema', True, 'schema'), ('id', '../fixture', 'experiment id'),
            ('question', '', 'question'), ('arms', {'A': 'e' * 64}, 'arms'),
            ('arms', {'A': 'e' * 64, 'B': 'f' * 64}, 'identical'), ('variable', 'model', 'identical'),
            ('plans_sha256', 'not-hash', 'plans_sha256'), ('runs_per_arm', 2, 'runs_per_arm'),
            ('order_seed', True, 'order_seed'), ('primary', 'gate_pass', 'primary'),
            ('quota_caps', CAPS | {'cursor:own': 0}, 'quota_caps'), ('exclusions', 'drop-unusual', 'exclusions'),
            ('extension', 'ab-v1', 'extension'), ('pools', {'A': 'unknown', 'B': 'cursor:own'}, 'pools'),
            ('pools', {'A': 'cursor', 'B': 'cursor'}, 'pools'),
            ('pools', {'A': 'cursor:own', 'B': 'cursor:third_party'}, 'identical'),
            ('task_set', dict(name='fixture', sha256='d' * 64, tasks=11), 'task count'),
        ):
            with self.subTest(key=key, value=value):
                contract.validate_registration(self.reg)
                with self.assertRaisesRegex(ValueError, reason):
                    contract.validate_registration(self.reg | {key: value})

    def test_caps_name_every_pool_of_the_arms_providers_and_no_other(self):
        claude = {'claude:five_hour': 50, 'claude:weekly': 20}
        reg, _ = fixture('e4-v1')
        for pools, caps in ((('cursor:own', 'cursor:third_party'), CAPS),
                            (('cursor:own', 'claude:weekly'), CAPS | claude),
                            (('claude:weekly', 'claude:five_hour'), claude)):
            with self.subTest(pools=pools):
                chosen = reg | {'pools': dict(zip('AB', pools)), 'quota_caps': caps}
                contract.validate_registration(chosen)
                for missing in caps:
                    with self.assertRaisesRegex(ValueError, 'quota_caps'):
                        contract.validate_registration(
                            chosen | {'quota_caps': {key: value for key, value in caps.items() if key != missing}})
                for extra in ({'cursor': 40}, {key: 5 for key in (CAPS | claude) if key not in caps} or {'other': 1}):
                    with self.assertRaisesRegex(ValueError, 'quota_caps'):
                        contract.validate_registration(chosen | {'quota_caps': caps | extra})
        for caps in (40, None, list(CAPS), CAPS | {'cursor:own': 101}, CAPS | {'cursor:third_party': True}):
            with self.subTest(caps=caps), self.assertRaisesRegex(ValueError, 'quota_caps'):
                contract.validate_registration(fixture()[0] | {'quota_caps': caps})
        old = {key: value for key, value in reg.items() if key != 'quota_caps'} | {'quota_cap_points': 40}
        with self.assertRaisesRegex(ValueError, 'missing or unexpected fields'):
            contract.validate_registration(old)

    def test_a_ledger_snapshot_carries_both_cursor_pools(self):
        reading = {'usedPercent': 5, 'resetsAt': '2027-02-01T00:00:00Z'}
        good = {'provider': 'cursor', 'captured_at': '2027-01-01T00:00:00Z', 'payAsYouGo': {'mode': 'disabled'},
                'own': reading, 'third_party': reading | {'usedPercent': 7}}
        provider, _, windows = contract.ledger_snapshot(good)
        self.assertEqual((provider, windows['own'][0], windows['third_party'][0]), ('cursor', 5, 7))
        without = lambda key: {name: value for name, value in good.items() if name != key}
        one_figure = {'captured_at': good['captured_at'], **reading, 'payAsYouGo': good['payAsYouGo']}
        for bad, says in (
                (one_figure, 'missing or unexpected fields'), (without('third_party'), 'missing or unexpected'),
                (without('own'), 'missing or unexpected'), (without('payAsYouGo'), 'missing or unexpected'),
                (good | {'provider': 'other'}, 'provider'), (good | {'payAsYouGo': {'mode': 'enabled'}}, 'disabled'),
                (good | {'third_party': None}, 'third_party'),
                (good | {'third_party': {'resetsAt': reading['resetsAt']}}, 'third_party'),
                (good | {'third_party': reading | {'usedPercent': None}}, 'usedPercent'),
                (good | {'own': reading | {'usedPercent': '5'}}, 'usedPercent'),
                (good | {'third_party': reading | {'resetsAt': '2026-12-01T00:00:00Z'}}, 'precede its reset')):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, says):
                contract.ledger_snapshot(bad)

    def test_order_is_seeded_blocked_alternating_and_uses_same_tasks_in_both_halves(self):
        expected = contract.schedule(self.reg, self.units)
        self.assertEqual(expected, contract.schedule(self.reg, list(reversed(self.units))))
        self.assertNotEqual(expected, contract.schedule(self.reg | {'order_seed': 43}, self.units))
        self.assertEqual(len(expected), 26)
        for block in (1, 2, 3, 4):
            rows = [slot for slot in expected if slot.block == block]
            half = len(rows) // 2
            self.assertIn(half, (3, 4))
            arms = 'AB' if block % 2 else 'BA'
            self.assertEqual([slot.arm for slot in rows], [arms[0]] * half + [arms[1]] * half)
            self.assertEqual([slot.unit for slot in rows[:half]], [slot.unit for slot in rows[half:]])
        reg, units = fixture('ab-v1')
        full = contract.schedule(reg, units, extended=True)
        self.assertEqual(full[:48], contract.schedule(reg, units))
        self.assertEqual({slot.repetition for slot in full[48:]}, {3, 4})

    def test_replacement_registration_requires_aa_ancestry_and_distinct_reserve_ids(self):
        handoff = {'prior_id': 'prior', 'registration_sha256': 'a' * 64, 'ledger_sha256': 'b' * 64,
                   'tasks': {'T00': 'R00', 'T01': 'R01'}}
        contract.validate_registration(self.reg | {'replacement': handoff})
        wrong_rule, _ = fixture('ab-v1')
        with self.assertRaisesRegex(ValueError, 'earlier A/A registration'):
            contract.validate_registration(wrong_rule | {'replacement': handoff})
        for change in ({'prior_id': self.reg['id']}, {'ledger_sha256': '-'}):
            with self.assertRaisesRegex(ValueError, 'earlier A/A registration'):
                contract.validate_registration(self.reg | {'replacement': handoff | change})
        for tasks in ({}, {'T00': 'T00'}, {'T00': 'R00', 'T01': 'R00'}):
            with self.assertRaisesRegex(ValueError, 'distinct reserve IDs'):
                contract.validate_registration(self.reg | {'replacement': handoff | {'tasks': tasks}})

    def test_e3_baseline_quota_pool_must_match_arm_b(self):
        reg, _ = fixture('e3-v1')
        contract.validate_registration(reg)
        changed = reg['baseline_quota'] | {'pool': 'claude:weekly'}
        with self.assertRaisesRegex(ValueError, 'baseline quota or mismatched pool'):
            contract.validate_registration(reg | {'baseline_quota': changed})

    def test_retry_of_only_allowed_in_aa_or_e2(self):
        for rule in contract.RULES:
            with self.subTest(rule=rule):
                reg, _ = fixture(rule)
                contract.validate_registration(reg)
                retry = reg | {'retry_of': 'f' * 64}
                if rule in ('aa-v1', 'e2-v1'):
                    contract.validate_registration(retry)
                else:
                    with self.assertRaisesRegex(ValueError, 'retry_of must bind'):
                        contract.validate_registration(retry)

    def test_e3_allows_at_most_two_e1_candidates_per_task(self):
        reg, units = fixture('e3-v1', count=3)
        units[1].update(task=units[0]['task'], candidate_sha='c' * 40)
        units[2]['candidate_sha'] = 'd' * 40
        contract.validate_units(reg, units)
        units[2]['task'] = units[0]['task']
        with self.assertRaisesRegex(ValueError, 'too many E1 candidates per task or set'):
            contract.validate_units(reg, units)

    def test_only_ab_can_register_a_planner_variable(self):
        reg, _ = fixture('ab-v1')
        contract.validate_registration(reg | {'variable': 'planner'})
        reg, _ = fixture('e0-v1')
        with self.assertRaisesRegex(ValueError, 'planner variable requires ab-v1'):
            contract.validate_registration(reg | {'variable': 'planner'})

    def test_e0_requires_full_half_blocks_including_control(self):
        for count in (3, 5, 6, 8):
            reg, _ = fixture('e0-v1', count=count)
            contract.validate_registration(reg)
            self.assertTrue(all(size in (3, 4) for size in contract.block_sizes(count + 1)))
        reg, _ = fixture('e0-v1', count=4)
        with self.assertRaisesRegex(ValueError, 'invalid task count'):
            contract.validate_registration(reg)

    def test_unit_roles_and_counts(self):
        for rule in contract.RULES:
            with self.subTest(rule=rule):
                reg, units = fixture(rule)
                contract.validate_units(reg, units)
                with self.assertRaisesRegex(ValueError, 'unit IDs'):
                    contract.validate_units(reg, units + units[:1])
                with self.assertRaisesRegex(ValueError, 'unit|control|packet|candidate'):
                    contract.validate_units(reg, units[:-1])
        reg, units = fixture('e3-v1', count=2)
        units[1].update(task=units[0]['task'], candidate_sha='c' * 40)
        contract.validate_units(reg, units)
        units[1]['candidate_sha'] = 'bad'
        with self.assertRaisesRegex(ValueError, 'candidate'):
            contract.validate_units(reg, units)
        for count in (0, 1, 2, 5):
            reg, units = fixture('e3-v1', count=count)
            contract.validate_units(reg, units)
            self.assertEqual(len(contract.schedule(reg, units)), count)


if __name__ == '__main__':
    unittest.main()
