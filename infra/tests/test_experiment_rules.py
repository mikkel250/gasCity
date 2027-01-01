from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import unittest

from test_experiment_contract import CAPS, PROFILE, fixture
from experiment import Ledger, read_json
from experiment_rules import simulate


MANIFESTS = Path(__file__).with_name('pilot-telemetry')
WORKER_END = {'pass': 'gates_passed', 'escape': 'gates_passed', 'blocked': 'blocked', 'capped': 'capped', 'timeout': 'timeout'}


def worker_data(slot, outcome='pass', hygiene=(), *, half=0):
    end = WORKER_END[outcome]
    run = read_json(MANIFESTS / ('clean.json' if end == 'gates_passed' else 'blocked.json'))
    run['run_id'] = f'fixture-{slot}'
    run['profile'] = PROFILE
    start = datetime(2027, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=half * 2)
    for i, row in enumerate(run['ledger']):
        row.update(run=run['run_id'], profile=PROFILE)
        row['started_at'] = (start + timedelta(seconds=i * 4 + 1)).isoformat().replace('+00:00', 'Z')
        row['ended_at'] = (start + timedelta(seconds=i * 4 + 3)).isoformat().replace('+00:00', 'Z')
    run['quota'] = {'before': None, 'after': None}
    run['oracle'].update(batch='not_run', beads={})
    return {'end': end, 'manifest': run, 'hygiene': list(hygiene), 'wall_seconds': 100}


def snapshot(index, used, window=0, provider='cursor', pool='own', other=0):
    """`used` is the reading of `pool`, and `other` of Cursor's other pool."""
    def moment(at):
        return at.isoformat().replace('+00:00', 'Z')
    start = datetime(2027, 1, 1, tzinfo=timezone.utc)
    captured = moment(start + timedelta(minutes=index))
    reset = moment(start + timedelta(days=7 + window))
    reading = {'usedPercent': used, 'resetsAt': reset}
    if provider == 'claude':
        return {'provider': 'claude', 'captured_at': captured, 'five_hour': reading, 'weekly': reading}
    second = 'third_party' if pool == 'own' else 'own'
    return {'provider': 'cursor', 'captured_at': captured, 'payAsYouGo': {'mode': 'disabled'},
            pool: reading, second: reading | {'usedPercent': other}}


def quota_event(action, index, old, new, *, provider='cursor', window=0, idle=None, pool='own', other=0):
    return {'event': 'quota', 'arm': action['arm'], 'block': action['block'],
            'before': snapshot(index * 2, old, window, provider, pool, other),
            'after': snapshot(index * 2 + 1, new, window, provider, pool, other),
            **({'idle': idle} if idle is not None else {})}


def run_event(slot, data):
    return {'event': 'run', 'slot': slot, 'status': 'ok', 'data': data}


def finish(ledger, choose, cost=lambda i: 0, alter_quota=lambda q, i: q):
    points, held_verdicts = {}, {}
    index = len(ledger.quota)
    for block in ledger.quota:
        for pool, reading in block['pools'].items():
            if reading['used_after'] is not None:
                points[pool] = float(reading['used_after'])
    while (action := ledger.next_action()) is not None:
        if action['event'] == 'run':
            event = choose(ledger, action)
            held_verdicts[action['number']] = event.pop('_fixture_oracle', 'pass')
            ledger.apply(event)
        elif action['event'] == 'oracle':
            ledger.apply(action | {'verdict': held_verdicts[action['slot']]})
        else:
            pool = ledger.reg['pools'][action['arm']]
            old = points.get(pool, 0)
            new = old + cost(index)
            provider, window = pool.split(':')
            second = 'cursor:third_party' if window == 'own' else 'cursor:own'
            q = quota_event(action, index, old, new, provider=provider, idle=True if ledger.rule == 'e0-v1' else None,
                            pool=window, other=points.get(second, 0))
            ledger.apply(alter_quota(q, index))
            points[pool] = new
            index += 1
    return ledger.report()


def choose_worker(outcome=lambda action: 'pass', hygiene=lambda action: ()):
    def choose(ledger, action):
        end = outcome(action)
        event = run_event(action['number'], worker_data(action['number'], end, hygiene(action), half=len(ledger.quota)))
        return event | {'_fixture_oracle': 'fail' if end == 'escape' else 'pass'}
    return choose


def choose_review(signal):
    return lambda _, action: run_event(action['number'], {'signal': signal(action), 'wall_seconds': 8,
                                                        'receipt_sha256': 'd' * 64})


class RuleDecisionTest(unittest.TestCase):
    def aa_report(self, a, b, control=('pass', 'pass'), retry=False):
        reg, units = fixture()
        if retry:
            reg['retry_of'] = 'f' * 64
        ledger = Ledger(reg, units)
        seen = set()

        def outcome(action):
            unit = action['unit']
            first = unit not in seen
            seen.add(unit)
            if unit == 'C':
                return control[not first]
            return 'pass' if int(unit[1:]) in (a if first else b) else 'blocked'

        return finish(ledger, choose_worker(outcome))

    def test_aa_counts_first_chronologically_and_applies_bias_range_control_boundaries(self):
        for a, b, net, expected in ((6, 9, 3, 'continue'), (6, 10, 4, 'continue'),
                                    (6, 11, 5, 'investigate_and_rerun_once'), (6, 1, -5, 'investigate_and_rerun_once'),
                                    (6, 2, -4, 'continue'), (6, 3, -3, 'continue'),
                                    (3, 3, 0, 'replace_with_reserves'),
                                    (4, 4, 0, 'continue'), (5, 5, 0, 'continue'), (8, 8, 0, 'continue'),
                                    (9, 9, 0, 'continue'), (10, 10, 0, 'replace_with_reserves')):
            with self.subTest(a=a, b=b):
                out = self.aa_report(range(a), range(b))
                self.assertEqual(out['decision'], expected)
                self.assertEqual(out['metrics']['net_wins'], net)
                self.assertEqual(out['metrics']['first_passes'], a)
                self.assertTrue(any(row['A'][0]['arm'] == 'B' for row in out['paired_outcomes']))
        for second, disagreements in ((range(6), 0), (range(5), 1), (range(4), 2), (range(3), 3),
                                      (range(3, 9), 6), (range(3, 10), 7), (range(4, 10), 8), (range(6, 12), 12)):
            with self.subTest(disagreements=disagreements):
                out = self.aa_report(range(6), second)
                self.assertEqual((out['decision'], out['metrics']['disagreements']), ('continue', disagreements))
        self.assertEqual(self.aa_report(range(6), range(11), retry=True)['decision'], 'bias_fault')
        for control in (('pass', 'blocked'), ('blocked', 'pass')):
            self.assertEqual(self.aa_report(range(6), range(6), control)['decision'], 'pipeline_fault')
        out = self.aa_report(range(3), range(10), ('blocked', 'pass'))
        self.assertEqual(out['metrics']['actions'], ['pipeline_fault', 'investigate_and_rerun_once', 'replace_with_reserves'])

    def test_e2_thresholds_only_count_first_runs_and_fail_only_one_retry(self):
        for caught, alarms, retry, expected in (
                (11, 2, False, 'revise_dev_and_retry_once'), (12, 2, False, 'enable_for_e3'),
                (13, 1, False, 'enable_for_e3'), (12, 3, False, 'revise_dev_and_retry_once'),
                (11, 1, True, 'disable_composer_review_try_e4'), (12, 2, True, 'enable_for_e3')):
            with self.subTest(caught=caught, alarms=alarms, retry=retry):
                reg, units = fixture('e2-v1')
                if retry:
                    reg['retry_of'] = 'f' * 64

                def signal(action):
                    n = int(action['unit'][1:])
                    scored = n < caught or 24 <= n < 24 + alarms
                    return scored if action['repetition'] == 1 else not scored

                out = finish(Ledger(reg, units), choose_review(signal))
                self.assertEqual(out['decision'], expected)
                self.assertEqual(out['metrics'], {'caught': caught, 'false_alarms': alarms, 'scored_defects': 24,
                                                  'scored_clean': 12, 'failed_reviews': {'defect': 0, 'clean': 0},
                                                  'self_agreement': 0, 'agreement_pairs': 36,
                                                  'pairs_without_both_answers': 0})
                self.assertIn('reviewer_artifacts', out)
                self.assertNotIn('paired_outcomes', out)

    def test_e2_failed_reviews_count_against_the_reviewer_under_their_own_name(self):
        for alarms, failed, expected in ((0, 2, 'enable_for_e3'), (1, 1, 'enable_for_e3'), (2, 0, 'enable_for_e3'),
                                         (0, 3, 'revise_dev_and_retry_once'), (1, 2, 'revise_dev_and_retry_once'),
                                         (2, 1, 'revise_dev_and_retry_once')):
            with self.subTest(alarms=alarms, failed=failed):
                def signal(action):
                    n, first = int(action['unit'][1:]), action['repetition'] == 1
                    if first and (24 + alarms <= n < 24 + alarms + failed or n == 23) or not first and n in (0, 23):
                        return 'failed_review'
                    return n < 12 or 24 <= n < 24 + alarms

                out = finish(Ledger(*fixture('e2-v1')), choose_review(signal))
                self.assertEqual(out['decision'], expected)
                self.assertEqual(out['metrics'], {
                    'caught': 12, 'false_alarms': alarms, 'scored_defects': 24, 'scored_clean': 12,
                    'failed_reviews': {'defect': 1, 'clean': failed}, 'self_agreement': 34 - failed,
                    'agreement_pairs': 34 - failed, 'pairs_without_both_answers': 2 + failed})
        # A failed review of a faulty packet is a miss.
        out = finish(Ledger(*fixture('e2-v1')), choose_review(
            lambda action: 'failed_review' if action['unit'] == 'T11' else int(action['unit'][1:]) < 12))
        self.assertEqual((out['decision'], out['metrics']['caught']), ('revise_dev_and_retry_once', 11))

    def test_only_the_three_signals_are_accepted(self):
        for signal in ('failed', 'true', None, 1, 0, '', ['failed_review']):
            for rule in ('e2-v1', 'e4-v1'):
                with self.subTest(signal=signal, rule=rule), self.assertRaises(ValueError):
                    ledger = Ledger(*fixture(rule))
                    ledger.apply(choose_review(lambda _: signal)(ledger, ledger.next_action()))

    def test_e3_thresholds_and_precedence(self):
        for escapes, rescued, broken, quota, same, expected, reason in (
                (0, 0, 1, 0, False, 'reject', 'More passing'),
                (3, 1, 2, 0, True, 'reject', 'More passing'),
                (3, 2, 0, 0, False, 'advisory', 'Fewer than four'),
                (3, 2, 0, 0, True, 'advisory', 'Fewer than four'),
                (4, 2, 0, 2, False, 'adopt', 'thresholds'),
                (4, 2, 0, 3, False, 'adopt', 'thresholds'),
                (4, 2, 0, 4, False, 'advisory', 'thresholds'),
                (5, 2, 0, 3, False, 'adopt', 'thresholds'),
                (4, 1, 1, 0, False, 'advisory', 'thresholds'),
                (4, 2, 0, 0, True, 'advisory', 'same task'),
                (4, 3, 1, 0, False, 'adopt', 'thresholds'),
                (4, 4, 1, 0, False, 'adopt', 'thresholds'),
                (4, 4, 2, 0, False, 'advisory', 'thresholds'),
                (4, 2, 1, 0, False, 'advisory', 'thresholds'),
                (5, 0, 0, 0, False, 'advisory', 'thresholds'),
                (6, 0, 0, 0, False, 'reject', 'At least six'),
                (7, 0, 0, 0, False, 'reject', 'At least six'),
                (6, 1, 0, 0, False, 'advisory', 'thresholds')):
            with self.subTest(escapes=escapes, rescued=rescued, broken=broken, quota=quota, same=same):
                reg, units = fixture('e3-v1')
                reg['baseline_quota']['points'] = 12
                for i, unit in enumerate(units):
                    if i >= escapes:
                        unit['before'] = 'pass'
                if same:
                    units[1]['task'] = units[0]['task']

                def evidence(_, action):
                    n = int(action['unit'][1:])
                    passed = n < rescued or n >= escapes + broken
                    return run_event(action['number'], {'candidate_sha': 'f' * 40, 'attempts': 1, 'wall_seconds': 8}) | {
                        '_fixture_oracle': 'pass' if passed else 'fail'}

                # Split nonzero spend across two half-blocks; the baseline is 0.5 points per candidate.
                first_half = min(quota, 1)
                out = finish(Ledger(reg, units), evidence,
                             lambda i: first_half if i == 0 else quota - first_half if i == 1 else 0)
                self.assertEqual(out['decision'], expected)
                self.assertIn(reason, out['reason'])
                self.assertEqual(out['metrics']['escapes'], escapes)
                self.assertEqual(out['metrics']['rescued'], rescued)
                self.assertEqual(out['metrics']['broken'], broken)
                self.assertEqual(out['metrics']['baseline_points_per_task'], Decimal('.5'))
                self.assertEqual(out['metrics']['added_points_per_task'], Decimal(quota) / 12)
                self.assertAlmostEqual(float(out['metrics']['added_quota_ratio']), quota / 6)
                if (escapes, rescued, broken, quota, same) == (4, 2, 0, 3, False):
                    unavailable = finish(Ledger(reg, units), evidence,
                                         alter_quota=lambda q, i: q | {'after': None} if i == 2 else q)
                    self.assertEqual(unavailable['decision'], 'advisory')
                    self.assertIsNone(unavailable['metrics']['added_quota_ratio'])

    def test_e4_gain_false_alarms_and_unique_catches_are_independent(self):
        for a, b, extra, expected in (
                (range(10), range(13), 1, 'keep_composer'), (range(10), range(14), 1, 'prefer_alternative'),
                (range(10), range(15), 0, 'prefer_alternative'), (range(10), range(14), 2, 'keep_composer'),
                (range(7), range(3, 11), 0, 'keep_composer'), (range(7), range(4, 10), 0, 'keep_composer'),
                (range(7), range(4, 11), 0, 'follow_up_both'),
                (range(7), range(4, 15), 0, 'follow_up_both'), (range(7), range(5, 13), 0, 'follow_up_both')):
            with self.subTest(a=a, b=b, extra=extra):
                reg, units = fixture('e4-v1')
                reg['pools']['B'] = 'cursor:third_party'

                def signal(action):
                    n = int(action['unit'][1:])
                    caught = a if action['arm'] == 'A' else b
                    alarms = 1 if action['arm'] == 'A' else 1 + extra
                    return n in caught or 24 <= n < 24 + alarms

                out = finish(Ledger(reg, units), choose_review(signal), lambda _: 1)
                self.assertEqual(out['decision'], expected)
                self.assertEqual(out['metrics']['composer_only'], [f'T{i:02}' for i in sorted(set(a) - set(b))])
                self.assertEqual(out['metrics']['alternative_only'], [f'T{i:02}' for i in sorted(set(b) - set(a))])
                self.assertEqual(out['quota_by_arm']['B']['pool'], 'cursor:third_party')
                self.assertEqual(set(out['quota_by_pool']), set(CAPS))

    def test_e4_failed_reviews_of_clean_packets_add_to_the_false_alarms(self):
        for a_failed, b_alarms, b_failed, expected in ((0, 0, 1, 'prefer_alternative'), (0, 0, 2, 'keep_composer'),
                                                       (0, 1, 1, 'keep_composer'), (1, 1, 1, 'prefer_alternative'),
                                                       (1, 2, 0, 'keep_composer')):
            with self.subTest(a_failed=a_failed, b_alarms=b_alarms, b_failed=b_failed):
                def signal(action):
                    n, second = int(action['unit'][1:]), action['arm'] == 'B'
                    alarms, failed = (b_alarms, b_failed) if second else (0, a_failed)
                    if 24 + alarms <= n < 24 + alarms + failed or second and n == 23:
                        return 'failed_review'
                    return n < (14 if second else 10) or 24 <= n < 24 + alarms

                out = finish(Ledger(*fixture('e4-v1')), choose_review(signal), lambda _: 1)
                self.assertEqual(out['decision'], expected)
                self.assertEqual((out['metrics']['alternative_caught'], out['metrics']['false_alarms']),
                                 (14, {'A': 0, 'B': b_alarms}))
                self.assertEqual(out['metrics']['failed_reviews'],
                                 {'A': {'defect': 0, 'clean': a_failed}, 'B': {'defect': 1, 'clean': b_failed}})

    def test_e0_shows_no_quota_from_a_full_meter(self):
        for end, full in ((99, False), (100, True)):
            with self.subTest(end=end):
                def near_the_top(event, _):
                    for edge in ('before', 'after'):
                        event[edge]['own']['usedPercent'] = end
                    return event
                out = finish(Ledger(*fixture('e0-v1', 3)), choose_worker(), lambda _: 0, near_the_top)
                self.assertEqual(out['decision'] == 'calibrate_again', full)
                self.assertEqual('read 100%' in out['reason'], full)

    def test_e0_stops_at_the_first_full_reading(self):
        for full_at in (0, 1):
            with self.subTest(full_at=full_at):
                def fill(event, i):
                    event['before']['own']['usedPercent'] = 98
                    event['after']['own']['usedPercent'] = 100 if i == full_at else 98
                    return event
                ledger = Ledger(*fixture('e0-v1', 3))
                out = finish(ledger, choose_worker(), lambda _: 0, fill)
                self.assertEqual(out['decision'], 'calibrate_again')
                self.assertIn('read 100%', out['reason'])
                self.assertEqual(len(ledger.quota), full_at + 1)

    def test_ab_thresholds_single_extension_escapes_and_hygiene(self):
        def run(initial, later=None, escapes=0, hygiene=(), hygiene_arm='B', a_escapes=0):
            reg, units = fixture('ab-v1')
            ledger = Ledger(reg, units)

            def outcome(action):
                idx = ((action['repetition'] - 1) % 2) * 12 + int(action['unit'][1:])
                if action['arm'] == 'A':
                    return 'pass' if idx < 6 else 'escape' if idx >= 24 - a_escapes else 'blocked'
                net = initial if action['repetition'] <= 2 else later
                return 'pass' if idx < net + 6 else 'escape' if idx >= 24 - escapes else 'blocked'

            choose = choose_worker(outcome, lambda a: hygiene if a['arm'] == hygiene_arm else ())
            with self.assertRaisesRegex(ValueError, 'no registered extension'):
                ledger.apply({'event': 'extend'})
            out = finish(ledger, choose)
            if later is not None:
                self.assertEqual(out['next'], {'event': 'extend'})
                ledger.apply({'event': 'extend'})
                out = finish(ledger, choose)
                self.assertIsNone(out['next'])
            if out['decision'] != 'extend':
                with self.assertRaisesRegex(ValueError, 'no registered extension'):
                    ledger.apply({'event': 'extend'})
            return out

        for initial, later, escapes, hygiene, arm, expected in (
                (0, None, 0, (), 'B', 'keep_a'), (1, None, 0, (), 'B', 'keep_a'),
                (2, None, 0, (), 'B', 'extend'), (3, None, 0, (), 'B', 'extend'), (4, None, 0, (), 'B', 'extend'),
                (5, None, 1, (), 'B', 'adopt_b'), (6, None, 0, (), 'B', 'adopt_b'),
                (5, None, 2, (), 'B', 'keep_a'), (5, None, 0, ('test_edits',), 'B', 'keep_a'),
                (4, None, 0, ('scope_breach',), 'B', 'keep_a'), (5, None, 0, ('moved_main',), 'B', 'keep_a'),
                (5, None, 0, ('scope_breach',), 'A', 'adopt_b'),
                (4, 2, 0, (), 'B', 'keep_a'), (4, 3, 0, (), 'B', 'adopt_b'), (4, 4, 0, (), 'B', 'adopt_b'),
                (4, 3, 1, (), 'B', 'keep_a')):  # an escape per phase makes two in total
            with self.subTest(initial=initial, later=later, escapes=escapes, hygiene=hygiene, arm=arm):
                out = run(initial, later, escapes, hygiene, arm)
                self.assertEqual(out['decision'], expected)
                self.assertEqual(out['metrics']['initial_net_wins'], initial)
                self.assertEqual(out['metrics']['total_net_wins'], initial + (later or 0))
        for b_escapes, expected in ((2, 'adopt_b'), (3, 'adopt_b'), (4, 'keep_a')):
            with self.subTest(a_escapes=2, b_escapes=b_escapes):
                out = run(5, escapes=b_escapes, a_escapes=2)
                self.assertEqual(out['metrics']['escapes'], {'A': 2, 'B': b_escapes})
                self.assertEqual(out['decision'], expected)

    def test_e0_difficulty_boundaries(self):
        reg, units = fixture('e0-v1', count=5)
        for passes, difficulty in ((2, 'split_requirements'), (3, 'in_range'), (4, 'in_range'),
                                   (7, 'in_range'), (8, 'in_range'), (9, 'harder_tasks')):
            with self.subTest(passes=passes):
                def outcome(action):
                    if action['unit'] == 'C':
                        return 'pass'
                    index = (action['repetition'] - 1) * 5 + int(action['unit'][1:])
                    return 'pass' if index < passes else 'blocked'

                out = finish(Ledger(reg, units), choose_worker(outcome))
                self.assertEqual(out['decision'], 'two_arms')
                self.assertEqual(out['metrics']['pass_rate'], passes / 10)
                self.assertEqual(out['metrics']['difficulty'], difficulty)

    def test_e0_sizing_uses_one_window_and_reports_single_pair_rounding(self):
        for points, expected, low in ((0, 'two_arms', True), (8.99, 'two_arms', True), (9, 'one_arm', True),
                                      (9.01, 'one_arm', True), (9.99, 'one_arm', True), (10, 'one_arm', False),
                                      (10.01, 'one_arm', False), (19.99, 'one_arm', False),
                                      (20, 'replay_frozen_tests', False), (20.01, 'replay_frozen_tests', False)):
            with self.subTest(points=points):
                reg, units = fixture('e0-v1', count=6)
                out = finish(Ledger(reg, units), choose_worker(), lambda i: points if i == 0 else 0)
                self.assertEqual(out['decision'], expected)
                self.assertEqual(out['metrics']['low_precision'], low)
                self.assertEqual(out['metrics']['q_range'], [max(0, Decimal(str(points)) - 1) / 12,
                                                             (Decimal(str(points)) + 1) / 12])
        reg, units = fixture('e0-v1', count=8)
        out = finish(Ledger(reg, units), choose_worker(), lambda i: 2 if i < 5 else 0)
        self.assertEqual(out['decision'], 'two_arms')
        self.assertEqual(out['metrics']['window_points'], 10)
        self.assertEqual(out['metrics']['q'], Decimal('.625'))
        self.assertEqual(out['metrics']['difficulty'], 'harder_tasks')
        out = finish(Ledger(reg, units), choose_worker(lambda a: 'pass' if a['unit'] == 'C' else 'blocked'))
        self.assertEqual(out['metrics']['difficulty'], 'split_requirements')
        out = finish(Ledger(reg, units), choose_worker(lambda a: 'blocked' if a['unit'] == 'C' else 'pass'))
        self.assertEqual(out['decision'], 'pipeline_fault')

    def test_e0_refuses_calibration_when_reset_or_outside_usage_breaks_window(self):
        reg, units = fixture('e0-v1', count=8)

        def reset(q, i):
            if i >= 1:
                q['before']['own']['resetsAt'] = q['after']['own']['resetsAt'] = '2027-01-09T00:00:00Z'
            return q

        def use_in_gap(q, i):
            if i == 1:
                q['before']['own']['usedPercent'] += 1
            return q

        for change, reason in [(reset, 'reset changed'), (use_in_gap, 'gap between'),
                               (lambda q, _: q | {'idle': False}, 'Other account use'),
                               (lambda q, _: q | {'after': None}, 'missing before or after')]:
            with self.subTest(reason=reason):
                out = finish(Ledger(reg, units), choose_worker(), lambda _: 2, change)
                self.assertEqual(out['decision'], 'calibrate_again')
                self.assertIn(reason, out['reason'])

    def test_real_simulation_reproduces_every_table_cell_within_two_points(self):
        for row in simulate():
            for column in ('adopt', 'extend'):
                with self.subTest(rate=row['b_pass_rate'], column=column):
                    self.assertLessEqual(abs(row[column] - row[f'expected_{column}']), 2)


if __name__ == '__main__':
    unittest.main()
