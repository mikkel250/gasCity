import copy
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_experiment_contract import PROFILE_BYTES, PROFILE_PATH, contract, fixture
from test_experiment_rules import choose_review, choose_worker, finish, quota_event, run_event, snapshot, worker_data
from experiment import Ledger, json_text


TOOL = Path(contract.__file__).with_name('experiment.py')
RECEIPT = 'f' * 64


def unscored(action, status='infra', reason='controller'):
    return {'event': 'run', 'slot': action['number'], 'status': status,
            'data': {'reason': reason, 'receipt_sha256': RECEIPT}}


def extension_outcome(action):
    return 'pass' if action['arm'] == 'B' and action['repetition'] == 1 and action['unit'] in ('T00', 'T01', 'T02') else 'blocked'


def spent(own, third_party):
    """The first half-block uses these points of each Cursor pool, and the later ones nothing."""
    def change(event, index):
        for edge in ('before', 'after'):
            for pool, points in (('own', own), ('third_party', third_party)):
                event[edge][pool]['usedPercent'] = points if index or edge == 'after' else 0
        return event
    return change


def run_to_quota(ledger, choose):
    """Apply runs until the ledger asks for a quota reading, and return that action."""
    while (action := ledger.next_action())['event'] == 'run':
        event = choose(ledger, action)
        event.pop('_fixture_oracle', None)
        ledger.apply(event)
    return action


class RecordingLedger(Ledger):
    def __init__(self, reg, units):
        super().__init__(reg, units)
        self.events = []

    def apply(self, event):
        super().apply(event)
        self.events.append(event)


class LedgerTest(unittest.TestCase):
    def test_infrastructure_retry_success_stays_in_slot_and_is_not_excluded(self):
        reg, units = fixture('e0-v1', count=8)
        ledger = Ledger(reg, units)
        first = ledger.next_action()
        ledger.apply(unscored(first))
        self.assertEqual(ledger.next_action(), first | {'retry': True})
        with self.assertRaisesRegex(ValueError, 'next scheduled slot'):
            ledger.apply(unscored(first | {'number': first['number'] + 1}))
        bad = run_event(first['number'], worker_data(first['number']))
        bad['data']['manifest']['oracle']['batch'] = 'pass'
        with self.assertRaisesRegex(ValueError, 'must withhold oracle verdicts'):
            ledger.apply(bad)
        self.assertEqual(ledger.report()['infrastructure_retries'], 0)
        out = finish(ledger, choose_worker(), lambda _: 2)
        self.assertEqual(out['dropped_pairs'], 0)
        self.assertEqual(out['infrastructure_retries'], 1)
        self.assertEqual(out['metrics']['scored_runs'], 16)
        self.assertEqual(out['metrics']['window_points'], len(out['quota_by_block']) * 2)

    def test_infrastructure_drops_both_arms_regardless_of_which_failed(self):
        for first_arm_fails in (False, True):
            with self.subTest(first_arm_fails=first_arm_fails):
                reg, units = fixture()
                ledger = Ledger(reg, units)
                hits = []

                def choose(_, action):
                    if action['unit'] == 'T00':
                        hits.append(action['arm'])
                        if first_arm_fails or len(hits) >= 2:
                            return unscored(action)
                    return choose_worker()(ledger, action)

                out = finish(ledger, choose)
                entries = {row['unit']: row for row in out['paired_outcomes']}
                self.assertEqual(out['dropped_pairs'], 1)
                self.assertEqual(out['infrastructure_retries'], 1)
                self.assertEqual(out['exclusions'][0]['reason'], 'infra_retry_failed')
                self.assertEqual(len(hits), 2 if first_arm_fails else 3)
                self.assertEqual(sum(block['scored_runs'] for block in out['quota_by_block']), 22)
                self.assertEqual(entries['T00'], {'unit': 'T00', 'class': 'task', 'kind': 'scored'})
                self.assertTrue(all('A' in entries[unit] and 'B' in entries[unit] for unit in ('T01', 'T02')))

    def test_two_dropped_pairs_are_allowed_but_third_voids_and_stops(self):
        for count in (2, 3):
            reg, units = fixture()
            ledger = Ledger(reg, units)
            ids = {f'T{i:02}' for i in range(count)}
            out = finish(ledger, lambda _, a: unscored(a) if a['unit'] in ids else choose_worker()(ledger, a))
            self.assertEqual(out['dropped_pairs'], count)
            if count == 3:
                self.assertEqual(out['decision'], 'void')
                self.assertIsNone(out['next'])
                with self.assertRaisesRegex(ValueError, 'next scheduled slot'):
                    ledger.apply(run_event(1, worker_data(1)))
            else:
                self.assertNotEqual(out['decision'], 'void')
                self.assertEqual(out['infrastructure_retries'], 2)

    def test_e2_drop_discards_both_repetitions_even_if_first_was_scored(self):
        for dropped_repetition in (1, 2):
            with self.subTest(dropped_repetition=dropped_repetition):
                reg, units = fixture('e2-v1')
                ledger = Ledger(reg, units)
                attempted = []

                def choose(l, action):
                    if action['unit'] == 'T00':
                        attempted.append(action['repetition'])
                        if action['repetition'] == dropped_repetition:
                            return unscored(action)
                    return choose_review(lambda a: int(a['unit'][1:]) < 24)(l, action)

                out = finish(ledger, choose)
                self.assertEqual(attempted, [1, 1] if dropped_repetition == 1 else [1, 2, 2])
                self.assertEqual(out['exclusions'][0]['repetition'], 1)
                self.assertEqual(out['decision'], 'enable_for_e3')
                self.assertEqual(out['metrics']['scored_defects'], 23)
                self.assertEqual(out['metrics']['caught'], 23)
                self.assertEqual(out['metrics']['agreement_pairs'], 35)
                self.assertEqual(out['metrics']['self_agreement'], 35)

    def test_contamination_excludes_pair_without_retry_or_hygiene_violation(self):
        reg, units = fixture('ab-v1')
        ledger = Ledger(reg, units)

        def choose(_, action):
            if (action['unit'], action['arm'], action['repetition']) == ('T00', 'B', 1):
                return unscored(action, 'contaminated', 'cross_run_read')
            return choose_worker(lambda a: 'pass' if a['arm'] == 'B' else 'blocked')(ledger, action)

        out = finish(ledger, choose)
        self.assertEqual(out['decision'], 'adopt_b')
        self.assertEqual(out['infrastructure_retries'], 0)
        self.assertEqual(out['metrics']['b_hygiene'], [])
        self.assertEqual(out['exclusions'][0]['reason'], 'contaminated')
        first_unit = next(row for row in out['paired_outcomes'] if row['unit'] == 'T00')
        self.assertEqual([row['repetition'] for row in first_unit['A'] + first_unit['B']], [2, 2])

    def test_ab_hygiene_in_a_dropped_pair_still_blocks_adoption(self):
        for violation in ((), ('test_edits',)):
            with self.subTest(violation=violation):
                reg, units = fixture('ab-v1')
                ledger = Ledger(reg, units)
                first_b = next(slot for slot in ledger.slots if slot.block == 2 and slot.arm == 'B')

                def is_dropped_pair(action):
                    return (action['unit'], action['repetition']) == (first_b.unit, first_b.repetition)

                worker = choose_worker(lambda a: 'pass' if a['arm'] == 'B' else 'blocked',
                                       lambda a: violation if a['arm'] == 'B' and is_dropped_pair(a) else ())

                def choose(l, action):
                    return unscored(action) if action['arm'] == 'A' and is_dropped_pair(action) else worker(l, action)

                out = finish(ledger, choose)
                self.assertEqual(out['dropped_pairs'], 1)
                self.assertEqual(out['exclusions'][0]['unit'], first_b.unit)
                self.assertEqual(out['metrics']['initial_net_wins'], 23)
                self.assertEqual(out['metrics']['b_hygiene'], list(violation))
                self.assertEqual(out['decision'], 'keep_a' if violation else 'adopt_b')

    def test_quota_or_provider_stops_immediately_but_accounts_for_attempted_half(self):
        for reason in ('provider', 'quota'):
            for first_slot in (True, False):
                with self.subTest(reason=reason, first_slot=first_slot):
                    reg, units = fixture()
                    ledger = Ledger(reg, units)
                    first = ledger.next_action()
                    if not first_slot:
                        ledger.apply(run_event(first['number'], worker_data(first['number'])))
                    ledger.apply({'event': 'stop', 'reason': reason, 'receipt_sha256': RECEIPT})
                    with self.assertRaisesRegex(ValueError, 'next scheduled slot'):
                        ledger.apply(unscored(first))
                    pending = ledger.next_action()
                    self.assertEqual(pending, {'event': 'quota', 'arm': first['arm'], 'block': first['block']})
                    ledger.apply(quota_event(pending, 0, 3, 5))
                    self.assertEqual(ledger.decision()['decision'], 'stopped')
                    self.assertIn(reason, ledger.decision()['reason'])
                    self.assertIsNone(ledger.next_action())

    def test_cumulative_cap_boundary_and_quota_windows(self):
        for points, expected in ((39, 'replace_with_reserves'), (40, 'stopped'), (41, 'stopped')):
            with self.subTest(points=points):
                reg, units = fixture()
                ledger = Ledger(reg, units)
                out = finish(ledger, choose_worker(), lambda i: 20 if i == 0 else points - 20 if i == 1 else 0)
                self.assertEqual(out['decision'], expected)
                self.assertEqual(out['quota_by_pool']['cursor:own']['observed_points'], points)
        # A five-hour window at its cap stops the run whichever of the two Claude pools the arm names.
        for window, expected, points in (('weekly', 'stopped', 21), ('five_hour', 'stopped', 40)):
            with self.subTest(window=window):
                reg, units = fixture('e4-v1')
                reg['pools']['B'] = f'claude:{window}'
                reg['quota_caps'] |= {'claude:five_hour': 40, 'claude:weekly': 40}

                def windows(q, i):
                    if i == 1:
                        q['after']['five_hour'] = q['after']['weekly'] | {'usedPercent': 40}
                    return q

                out = finish(Ledger(reg, units), choose_review(lambda _: False),
                             lambda i: 21 if i < 2 else 0, windows)
                self.assertEqual(out['decision'], expected)
                self.assertEqual(out['quota_by_pool']['cursor:own']['observed_points'], 21)
                self.assertEqual(out['quota_by_pool'][f'claude:{window}']['observed_points'], points)

    def test_either_cursor_cap_stops_the_next_run_whichever_pool_the_arm_names(self):
        # Composer arms name their own pool, and a leak into the third-party one stops them all the same.
        for arm in ('own', 'third_party'):
            for own, third, reached in ((40, 9, 'cursor:own'), (39, 10, 'cursor:third_party'), (39, 9, None)):
                with self.subTest(arm=arm, own=own, third=third):
                    reg, units = fixture()
                    reg['pools'] = dict.fromkeys(reg['arms'], f'cursor:{arm}')
                    ledger = Ledger(reg, units)
                    out = finish(ledger, choose_worker(), alter_quota=spent(own, third))
                    used = {'cursor:own': own, 'cursor:third_party': third}
                    self.assertEqual({pool: total['observed_points'] for pool, total in out['quota_by_pool'].items()},
                                     used)
                    self.assertEqual(out['quota_by_arm']['A']['observed_points'], used[f'cursor:{arm}'])
                    if reached:
                        self.assertEqual((out['decision'], out['next']), ('stopped', None))
                        self.assertEqual(out['reason'], f'{reached} reached the registered quota cap.')
                        self.assertEqual(out['quota_cap_reached'], {reached: used[reached]})
                        self.assertEqual(len(ledger.quota), 1)
                    else:
                        self.assertEqual((out['decision'], out['quota_cap_reached']), ('replace_with_reserves', {}))
                        self.assertEqual(len(ledger.quota), 8)

    def test_a_quota_event_without_both_readings_is_refused(self):
        ledger = Ledger(*fixture())
        action = run_to_quota(ledger, choose_worker(lambda _: 'blocked'))
        good = quota_event(action, 0, 0, 1)
        prior = ledger.report()
        for edge in ('before', 'after'):
            one_figure = {'captured_at': good[edge]['captured_at'], **good[edge]['own'],
                          'payAsYouGo': good[edge]['payAsYouGo']}
            without = {key: value for key, value in good[edge].items() if key != 'third_party'}
            unread = good[edge] | {'third_party': good[edge]['third_party'] | {'usedPercent': None}}
            for bad in (one_figure, without, unread):
                with self.subTest(edge=edge, bad=bad), self.assertRaisesRegex(ValueError, 'fields|usedPercent'):
                    ledger.apply(good | {edge: bad})
                self.assertEqual(ledger.report(), prior)
        ledger.apply(good)
        self.assertEqual(ledger.next_action()['event'], 'run')

    def test_a_reset_of_one_pool_leaves_only_that_pool_unmeasured_and_blocks(self):
        for reset, other in (('own', 'third_party'), ('third_party', 'own')):
            with self.subTest(reset=reset):
                def change(event, _):
                    event['after'][reset]['resetsAt'] = '2027-01-09T00:00:00Z'
                    return event

                ledger = Ledger(*fixture())
                out = finish(ledger, choose_worker(), alter_quota=change)
                self.assertEqual((out['decision'], len(ledger.quota)), ('stopped', 1))
                self.assertIn(f'Unresolved quota gap in cursor:{reset} half-block 1/A: reset period changed',
                              out['reason'])
                self.assertEqual(out['quota_by_pool'][f'cursor:{reset}']['unavailable_blocks'], 1)
                self.assertEqual(out['quota_by_pool'][f'cursor:{other}']['observed_points'], 0)

    def test_a_full_pool_shows_no_use_of_its_cap(self):
        for full in ('own', 'third_party'):
            for before, after, blocked in ((100, 100, True), (99, 100, True), (99, 99, False)):
                with self.subTest(full=full, before=before, after=after):
                    def change(event, i):
                        event['before'][full]['usedPercent'] = after if i else before
                        event['after'][full]['usedPercent'] = after
                        return event

                    ledger = Ledger(*fixture())
                    out = finish(ledger, choose_worker(), alter_quota=change)
                    self.assertEqual(len(ledger.quota), 1 if blocked else 8)
                    if blocked:
                        self.assertIn(f'Unresolved quota gap in cursor:{full}', out['reason'])
                        self.assertIn('read 100%', out['reason'])
                        self.assertIsNone(out['quota_by_pool'][f'cursor:{full}']['observed_points'])

        def unbounded(event, i):
            if i == 1:
                event['before'] = None
                event['after']['third_party']['usedPercent'] = 100
            return event

        out = finish(Ledger(*fixture('e4-v1')), choose_review(lambda _: False), alter_quota=unbounded)
        self.assertEqual(out['decision'], 'stopped')
        self.assertIsNone(out['quota_by_block'][1]['pools']['cursor:third_party']['bounded_points'])
        self.assertEqual(out['quota_by_block'][1]['pools']['cursor:own']['bounded_points'], 1)

    def test_e0_calibrates_on_the_arm_pool_alone(self):
        def third_party_used_between_blocks(event, i):
            event['before']['third_party']['usedPercent'] = event['after']['third_party']['usedPercent'] = i
            return event

        out = finish(Ledger(*fixture('e0-v1', 6)), choose_worker(), lambda i: 10 if i == 0 else 0,
                     third_party_used_between_blocks)
        self.assertEqual((out['decision'], out['metrics']['window_points']), ('one_arm', 10))

    def test_e4_arms_on_two_cursor_pools_share_one_stream_of_snapshots(self):
        reg, units = fixture('e4-v1')
        reg['pools']['B'] = 'cursor:third_party'
        review = choose_review(lambda _: False)
        ledger = Ledger(reg, units)
        out = finish(ledger, review, lambda _: 1)
        halves = len(ledger.quota) // 2
        self.assertEqual(out['decision'], 'keep_composer')
        self.assertEqual({arm: total['observed_points'] for arm, total in out['quota_by_arm'].items()},
                         {'A': halves, 'B': halves})
        self.assertEqual({pool: total['observed_points'] for pool, total in out['quota_by_pool'].items()},
                         {'cursor:own': halves, 'cursor:third_party': halves})
        ledger = Ledger(reg, units)
        out = finish(ledger, review, lambda _: 2)
        self.assertEqual((out['decision'], out['quota_cap_reached']), ('stopped', {'cursor:third_party': 10}))

        # The second half-block belongs to the other pool, and still follows and is bounded by the first.
        ledger = Ledger(reg, units)
        ledger.apply(quota_event(run_to_quota(ledger, review), 1, 0, 1))
        action = run_to_quota(ledger, review)
        self.assertEqual(action['arm'], 'B')
        with self.assertRaisesRegex(ValueError, 'out of order or overlapping'):
            ledger.apply(quota_event(action, 0, 0, 1, pool='third_party', other=1))
        ledger.apply(quota_event(action, 2, 0, 1, pool='third_party', other=1) | {'before': None})
        self.assertEqual({pool: reading['bounded_points'] for pool, reading in ledger.quota[1]['pools'].items()},
                         {'cursor:own': 1, 'cursor:third_party': 2})

    def test_a_replacement_fills_only_the_unmeasured_pool(self):
        ledger = Ledger(*fixture())
        action = run_to_quota(ledger, choose_worker(lambda _: 'blocked'))

        def reading(own, third_party):
            event = quota_event(action, 0, 0, own)
            event['after']['third_party']['usedPercent'] = third_party
            return event

        ledger.apply(reading(20, 100))
        self.assertIsNone(ledger.next_action())
        with self.assertRaisesRegex(ValueError, 'replacement quota must have usable readings'):
            ledger.apply(reading(1, 100))
        ledger.apply(reading(1, 3))
        self.assertEqual({pool: total['observed_points'] for pool, total in ledger.report()['quota_by_pool'].items()},
                         {'cursor:own': 20, 'cursor:third_party': 3})
        self.assertEqual(ledger.next_action()['event'], 'run')
        with self.assertRaisesRegex(ValueError, 'not for the current half-block'):
            ledger.apply(reading(1, 3))

    def test_a_replacement_for_the_other_pool_keeps_the_idle_attestation_of_the_arm_pool(self):
        ledger = Ledger(*fixture('e0-v1', 6))
        action = run_to_quota(ledger, choose_worker())
        busy = quota_event(action, 0, 0, 10, idle=False)
        busy['after']['third_party']['usedPercent'] = 100
        ledger.apply(busy)
        ledger.apply(quota_event(action, 0, 0, 10, idle=True))
        self.assertEqual([(block['used_after'], block['idle']) for block in ledger.quota], [(10, False)])

    def test_final_cap_still_allows_oracle_scoring_but_never_extension(self):
        for points in (40, 41):
            reg, units = fixture()
            out = finish(Ledger(reg, units), choose_worker(), lambda i: points if i == 7 else 0)
            self.assertEqual(out['decision'], 'replace_with_reserves')
            self.assertEqual(out['metrics']['first_passes'], 12)
            self.assertEqual(out['quota_cap_reached'], {'cursor:own': points})

        reg, units = fixture('ab-v1')
        ledger = Ledger(reg, units)
        out = finish(ledger, choose_worker(extension_outcome), lambda i: 40 if i == 11 else 0)
        self.assertEqual(out['decision'], 'extension_blocked')
        self.assertIn('quota cap', out['reason'])
        self.assertIsNone(out['next'])
        with self.assertRaisesRegex(ValueError, 'no registered extension'):
            ledger.apply({'event': 'extend'})

    def test_unavailable_quota_blocks_run_until_replaced_by_a_valid_pair(self):
        reg, units = fixture('ab-v1')
        ledger = Ledger(reg, units)
        choose = choose_worker(lambda _: 'blocked')
        full = []
        out = finish(ledger, choose, lambda _: 2, lambda q, i: full.append(q) or q | {'after': None})
        self.assertEqual(len(full), 1)
        self.assertEqual(out['decision'], 'stopped')
        self.assertIn('quota gap', out['reason'])
        self.assertIsNone(out['next'])
        with self.assertRaisesRegex(ValueError, 'replacement quota must have usable readings'):
            ledger.apply(full[0] | {'after': None})
        ledger.apply(full[0])
        out = finish(ledger, choose, lambda _: 2)
        self.assertEqual(out['decision'], 'keep_a')
        self.assertEqual(out['quota_by_pool']['cursor:own']['observed_points'], 24)
        self.assertEqual(out['quota_by_pool']['cursor:own']['unavailable_blocks'], 0)

    def test_missing_before_can_be_bounded_by_previous_after_in_same_reset(self):
        reg, units = fixture('e4-v1')
        for change_reset, spend, expected in ((False, 3, 'keep_composer'), (False, 37, 'stopped'),
                                               (True, 3, 'stopped')):
            with self.subTest(change_reset=change_reset, spend=spend):
                def missing(q, i):
                    if i == 1:
                        q['before'] = None
                        if change_reset:
                            q['after']['own']['resetsAt'] = '2027-01-09T00:00:00Z'
                    return q

                out = finish(Ledger(reg, units), choose_review(lambda _: False),
                             lambda i: 2 if i == 0 else spend if i == 1 else 0, missing)
                self.assertEqual(out['decision'], expected)
                self.assertEqual(out['quota_by_block'][1]['bounded_points'], None if change_reset else spend + 1)
                self.assertIsNone(out['quota_by_block'][1]['points'])

    def test_final_quota_gap_reports_results_but_blocks_extension(self):
        reg, units = fixture('ab-v1')
        for outcome, expected in ((extension_outcome, 'extension_blocked'),
                                  (lambda a: 'pass' if a['arm'] == 'B' else 'blocked', 'adopt_b')):
            ledger = Ledger(reg, units)
            out = finish(ledger, choose_worker(outcome),
                         alter_quota=lambda q, i: q | {'after': None} if i == 11 else q)
            self.assertEqual(out['decision'], expected)
            self.assertEqual(out['quota_by_pool']['cursor:own']['unavailable_blocks'], 1)
            self.assertIsNone(out['next'])
            with self.assertRaisesRegex(ValueError, 'no registered extension'):
                ledger.apply({'event': 'extend'})

    def test_quota_gap_stops_only_its_pool_until_the_next_required_half(self):
        reg, units = fixture('e4-v1')
        reg['pools']['B'] = 'claude:weekly'
        reg['quota_caps'] |= {'claude:five_hour': 40, 'claude:weekly': 40}
        ledger = Ledger(reg, units)
        out = finish(ledger, choose_review(lambda _: False),
                     alter_quota=lambda q, i: q | {'after': None} if i == 0 else q)
        self.assertEqual(out['decision'], 'stopped')
        self.assertIn('Unresolved quota gap in cursor:own', out['reason'])
        self.assertEqual([block['pool'] for block in out['quota_by_block']],
                         ['cursor:own', 'claude:weekly', 'claude:weekly'])

    def test_quota_snapshots_must_enclose_recorded_attempts(self):
        reg, units = fixture()
        ledger = Ledger(reg, units)
        choose = choose_worker(lambda _: 'blocked')
        while (action := ledger.next_action())['event'] == 'run':
            event = choose(ledger, action)
            event.pop('_fixture_oracle')
            ledger.apply(event)
        good = quota_event(action, 0, 0, 1)
        with self.assertRaisesRegex(ValueError, 'before snapshot follows ledger start'):
            ledger.apply(quota_event(action, 1, 0, 1))
        with self.assertRaisesRegex(ValueError, 'after snapshot precedes ledger end'):
            ledger.apply(good | {'before': None, 'after': snapshot(0, 0)})
        ledger.apply(good)
        self.assertEqual(ledger.next_action()['event'], 'run')

    def test_worker_evidence_refusals(self):
        for outcome, change, reason in (
                ('blocked', {'end': 'gates_passed'}, 'terminal worker evidence disagrees with W6 gates'),
                ('pass', {'end': 'blocked'}, 'terminal worker evidence disagrees with W6 gates'),
                ('pass', {'hygiene': ['unknown']}, 'invalid hygiene violations')):
            with self.subTest(outcome=outcome, change=change):
                reg, units = fixture()
                ledger = Ledger(reg, units)
                action = ledger.next_action()
                good = worker_data(action['number'], outcome, ('test_edits',))
                prior = ledger.report()
                with self.assertRaisesRegex(ValueError, reason):
                    ledger.apply(run_event(action['number'], good | change))
                self.assertEqual(ledger.report(), prior)
                ledger.apply(run_event(action['number'], good))
                self.assertNotEqual(ledger.next_action(), action)

    def test_worker_provider_must_match_arm_pool(self):
        reg, units = fixture()
        ledger = Ledger(reg | {'pools': dict.fromkeys(reg['arms'], 'claude:weekly')}, units)
        action = ledger.next_action()
        event = run_event(action['number'], worker_data(action['number']))
        prior = ledger.report()
        with self.assertRaisesRegex(ValueError, 'worker manifest provider differs from the arm pool'):
            ledger.apply(event)
        self.assertEqual(ledger.report(), prior)
        control = Ledger(reg, units)
        self.assertEqual(control.next_action(), action)
        control.apply(event)
        self.assertNotEqual(control.next_action(), action)

    def test_unscored_evidence_reasons(self):
        for status, reason in (('infra', 'controller'), ('contaminated', 'cross_run_read')):
            with self.subTest(status=status):
                reg, units = fixture()
                ledger = Ledger(reg, units)
                action = ledger.next_action()
                prior = ledger.report()
                with self.assertRaisesRegex(ValueError, 'invalid infrastructure or contamination evidence'):
                    ledger.apply(unscored(action, status, 'unknown'))
                self.assertEqual(ledger.report(), prior)
                ledger.apply(unscored(action, status, reason))
                if status == 'infra':
                    self.assertEqual(ledger.next_action(), action | {'retry': True})
                else:
                    self.assertEqual(ledger.report()['exclusions'][0]['reason'], 'contaminated')

    def test_refuses_unpaired_or_reused_manifest_and_early_oracle_verdict(self):
        reg, units = fixture()
        ledger = Ledger(reg, units)
        first = ledger.next_action()
        good = run_event(first['number'], worker_data(first['number']))
        bad = copy.deepcopy(good)
        bad['data']['manifest']['oracle']['batch'] = 'pass'
        with self.assertRaisesRegex(ValueError, 'must withhold oracle verdicts'):
            ledger.apply(bad)
        stale = copy.deepcopy(good)
        stale['data']['manifest']['tool_versions']['cursor_agent'] = 'different'
        with self.assertRaisesRegex(ValueError, 'Cursor version differs'):
            ledger.apply(stale)
        ledger.apply(good)
        candidate_sha = good['data']['manifest']['ledger'][-1]['commit']
        reveal = {'event': 'oracle', 'slot': first['number'], 'candidate_sha': candidate_sha, 'verdict': 'pass'}
        with self.assertRaisesRegex(ValueError, 'finished round'):
            ledger.apply(reveal)
        second = ledger.next_action()
        with self.assertRaisesRegex(ValueError, 'manifest was already used'):
            ledger.apply(good | {'slot': second['number']})
        while (action := ledger.next_action())['event'] == 'run':
            ledger.apply(run_event(action['number'], worker_data(action['number'])))
        q = quota_event(action, 0, 3, 5)
        with self.assertRaisesRegex(ValueError, 'quota pool differs'):
            ledger.apply(quota_event(action, 0, 3, 5, provider='claude'))
        ledger.apply(q)
        action = ledger.next_action()
        self.assertEqual(action['unit'], first['unit'])
        candidate = run_event(action['number'], worker_data(action['number'], half=1))
        wrong = copy.deepcopy(candidate)
        wrong['data']['manifest']['oracle']['suite_sha256'] = 'a' * 64
        with self.assertRaisesRegex(ValueError, 'paired task base, spec or oracle differs'):
            ledger.apply(wrong)
        wrong_base = copy.deepcopy(candidate)
        manifest = wrong_base['data']['manifest']
        manifest['base_commit'] = manifest['ledger'][0]['parent'] = '2' * 40
        prior = ledger.report()
        with self.assertRaisesRegex(ValueError, 'paired task base, spec or oracle differs'):
            ledger.apply(wrong_base)
        self.assertEqual(ledger.report(), prior)
        ledger.apply(candidate)
        self.assertNotEqual(ledger.next_action(), action)
        while (action := ledger.next_action())['event'] == 'run':
            ledger.apply(run_event(action['number'], worker_data(action['number'], half=1)))
        with self.assertRaisesRegex(ValueError, 'out of order or overlapping'):
            ledger.apply(quota_event(action, 0, 3, 5))
        ledger.apply(quota_event(action, 1, 5, 6))
        index = 2
        while (action := ledger.next_action())['event'] != 'oracle':
            if action['event'] == 'run':
                ledger.apply(run_event(action['number'], worker_data(action['number'], half=index)))
            else:
                ledger.apply(quota_event(action, index, 6, 6))
                index += 1
        self.assertEqual(action, {key: value for key, value in reveal.items() if key != 'verdict'})
        with self.assertRaisesRegex(ValueError, 'finished round'):
            ledger.apply(reveal | {'candidate_sha': 'f' * 40})
        ledger.apply(reveal)
        with self.assertRaisesRegex(ValueError, 'finished round'):
            ledger.apply(reveal)

    def test_worker_configuration_and_tools_are_pinned_to_arm_and_shared_in_aa(self):
        for rule in ('aa-v1', 'ab-v1'):
            with self.subTest(rule=rule):
                reg, units = fixture(rule)
                ledger = Ledger(reg, units)
                while (action := ledger.next_action())['arm'] == 'A':
                    if action['event'] == 'quota':
                        ledger.apply(quota_event(action, 0, 0, 1))
                    else:
                        ledger.apply(run_event(action['number'], worker_data(action['number'])))
                event = run_event(action['number'], worker_data(action['number'], half=1))
                manifest = event['data']['manifest']
                manifest['config_sha256'] = 'c' * 64
                for row in manifest['ledger']:
                    row['config_sha256'] = 'c' * 64
                if rule == 'aa-v1':
                    with self.assertRaisesRegex(ValueError, 'worker configuration differs from the arm pin'):
                        ledger.apply(event)
                    ledger.apply(run_event(action['number'], worker_data(action['number'], half=1)))
                else:
                    ledger.apply(event)
                action = ledger.next_action()
                good = copy.deepcopy(event)
                good['slot'] = action['number']
                manifest = good['data']['manifest']
                manifest['run_id'] = 'fixture-other'
                for row in manifest['ledger']:
                    row['run'] = 'fixture-other'
                    row['config_sha256'] = 'a' * 64 if rule == 'aa-v1' else 'c' * 64
                manifest['config_sha256'] = manifest['ledger'][0]['config_sha256']
                bad = copy.deepcopy(good)
                bad['data']['manifest']['tool_versions']['gas_city'] = 'drifted'
                with self.assertRaisesRegex(ValueError, 'worker configuration differs from the arm pin'):
                    ledger.apply(bad)
                ledger.apply(good)

    def test_plan_and_bead_pins_only_vary_by_arm_for_planner(self):
        for variable in ('planner', 'review'):
            with self.subTest(variable=variable):
                reg, units = fixture('ab-v1')
                ledger = Ledger(reg | {'variable': variable}, units)
                while (action := ledger.next_action())['event'] == 'run':
                    ledger.apply(run_event(action['number'], worker_data(action['number'])))
                ledger.apply(quota_event(action, 0, 0, 1))
                action = ledger.next_action()
                good = run_event(action['number'], worker_data(action['number'], half=1))
                changed = copy.deepcopy(good)
                manifest = changed['data']['manifest']
                manifest['plan_sha256'] = 'a' * 64
                original_bead = manifest['beads'][0]
                manifest['beads'][0] = 'replacement-bead'
                for row in manifest['ledger']:
                    row['plan_sha256'] = 'a' * 64
                    if row['bead'] == original_bead:
                        row['bead'] = 'replacement-bead'
                if variable == 'review':
                    with self.assertRaisesRegex(ValueError, 'paired task plan'):
                        ledger.apply(changed)
                    ledger.apply(good)
                    continue
                for key, path in (('spec_sha256', ()), ('suite_sha256', ('oracle',))):
                    bad = copy.deepcopy(changed)
                    target = bad['data']['manifest']
                    for component in path:
                        target = target[component]
                    target[key] = '0' * 64
                    with self.assertRaisesRegex(ValueError, 'paired task base, spec or oracle differs'):
                        ledger.apply(bad)
                ledger.apply(changed)
                first_unit = action['unit']
                while (action := ledger.next_action()) is not None:
                    if action['event'] == 'quota':
                        index = len(ledger.quota)
                        ledger.apply(quota_event(action, index, 1, 1))
                    else:
                        data = worker_data(action['number'], half=len(ledger.quota))
                        if (action['unit'], action['arm']) == (first_unit, 'B'):
                            self.assertEqual(action['repetition'], 2)
                            with self.assertRaisesRegex(ValueError, 'paired task plan'):
                                ledger.apply(run_event(action['number'], data))
                            break
                        ledger.apply(run_event(action['number'], data))
                else:
                    self.fail('expected a second run for the same task and arm')

    def test_unchanged_e3_candidate_must_keep_its_e1_verdict(self):
        reg, units = fixture('e3-v1', count=1)
        ledger = Ledger(reg, units)
        action = ledger.next_action()
        ledger.apply(run_event(action['number'], {'candidate_sha': units[0]['candidate_sha'],
                                                 'attempts': 1, 'wall_seconds': 8}))
        ledger.apply(quota_event(ledger.next_action(), 0, 0, 1))
        reveal = ledger.next_action()
        with self.assertRaisesRegex(ValueError, 'unchanged candidate must keep its E1 verdict'):
            ledger.apply(reveal | {'verdict': 'pass'})
        self.assertEqual(ledger.next_action(), reveal)
        ledger.apply(reveal | {'verdict': 'fail'})
        self.assertEqual(ledger.decision()['metrics']['rescued'], 0)

    def test_retry_ancestry_is_reported_from_registration(self):
        reg, units = fixture('e2-v1')
        self.assertNotIn('retry_of', Ledger(reg, units).report())
        self.assertEqual(Ledger(reg | {'retry_of': RECEIPT}, units).report()['retry_of'], RECEIPT)

    def test_excluded_easy_control_is_distinct_from_a_failed_control(self):
        for rule in ('aa-v1', 'e0-v1'):
            for control in ('pass', 'blocked', 'infra', 'contaminated'):
                with self.subTest(rule=rule, control=control):
                    reg, units = fixture(rule, count=5 if rule == 'e0-v1' else 12)
                    ledger = Ledger(reg, units)
                    last_control = [slot.number for slot in ledger.slots if slot.unit == 'C'][-1]
                    def outcome(action):
                        if action['unit'] == 'C':
                            return 'blocked' if action['number'] == last_control and control == 'blocked' else 'pass'
                        return 'pass' if int(action['unit'][1:]) < 4 else 'blocked'

                    worker = choose_worker(outcome)

                    def choose(l, action):
                        if action['number'] == last_control and control in ('infra', 'contaminated'):
                            return unscored(action, control, 'controller' if control == 'infra' else 'cross_run_read')
                        return worker(l, action)

                    out = finish(ledger, choose)
                    if control == 'pass':
                        self.assertEqual(out['decision'], 'continue' if rule == 'aa-v1' else 'two_arms')
                    else:
                        self.assertEqual(out['decision'], 'pipeline_fault')
                        if control == 'blocked':
                            self.assertEqual(out['reason'], 'The easy control did not pass both times.')
                        else:
                            self.assertEqual(out['reason'], 'Exclusions left fewer than two easy-control verdicts.')
                            self.assertEqual(out['exclusions'][0]['unit'], 'C')

    def test_gate_and_oracle_outcomes_not_inferred_from_unusual_results(self):
        reg, units = fixture('ab-v1')
        outcomes = ['pass', 'escape', 'blocked', 'capped', 'timeout']
        out = finish(Ledger(reg, units), choose_worker(lambda a: outcomes[int(a['unit'][1:]) % len(outcomes)]))
        rows = {unit['unit']: unit for unit in out['paired_outcomes']}
        self.assertEqual(out['dropped_pairs'], 0)
        self.assertEqual([rows[f'T{i:02}']['A'][0]['result'] for i in range(5)], outcomes)
        self.assertEqual(out['metrics']['escapes'], {'A': 6, 'B': 6})


class ExperimentCliTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.git('init', '-q')
        self.git('config', 'user.name', 'Synthetic Test')
        self.git('config', 'user.email', 'synthetic@example.invalid')
        (self.root / PROFILE_PATH.parent).mkdir()
        (self.root / PROFILE_PATH).write_bytes(PROFILE_BYTES)
        self.git('add', str(PROFILE_PATH))
        self.git('commit', '-qm', 'base')
        self.reg, units = fixture()
        self.path = self.root / 'docs/experiments/fixture.json'
        self.path.parent.mkdir(parents=True)
        self.save(self.path, self.reg)
        self.units = self.save('units.json', units)
        self.observed = contract.expected_fingerprint(self.reg)
        self.receipt = self.save('receipt.json', self.observed)
        self.ledger = self.root / 'ledger.json'

    def git(self, *args):
        subprocess.run(['git', '-C', str(self.root), *args], check=True, capture_output=True)

    def save(self, path, data):
        file = self.root / path
        file.write_text(json.dumps(data), encoding='utf-8')
        return file

    def cli(self, *args, error=None):
        proc = subprocess.run([sys.executable, '-I', str(TOOL), '--repo', str(self.root), *map(str, args)],
                              capture_output=True, text=True, timeout=5)
        if error is not None:
            self.assertEqual(proc.returncode, 2, proc)
            self.assertEqual(proc.stdout, '')
            self.assertIn(error, proc.stderr)
        else:
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stderr, '')
        return proc.stdout

    def commit(self):
        self.git('add', str(self.path))
        self.git('commit', '-qm', 'register')

    def begin(self, name, *args, error=None):
        return self.cli(name, self.reg['id'], *args, '--units', self.units, '--observed', self.receipt, error=error)

    def record(self, data, error=None):
        file = self.save('event.json', data)
        return self.cli('record', self.reg['id'], self.ledger, file, '--observed', self.receipt, error=error)

    def report(self, error=None):
        text = self.cli('analyze', self.reg['id'], self.ledger, error=error)
        return json.loads(text) if error is None else None

    def finish_registered_aa(self, passes=('C',), points=1, expected='replace_with_reserves'):
        self.commit()
        self.begin('init', self.ledger)
        reg, units = fixture()
        ledger = RecordingLedger(reg, units)
        choose = choose_worker(lambda a: 'pass' if a['unit'] in passes else 'blocked')
        finish(ledger, choose, lambda _: points)
        data = json.loads(self.ledger.read_bytes())
        self.ledger.write_text(json_text(data | {'events': ledger.events}), encoding='utf-8')
        self.assertEqual(self.report()['decision'], expected)

    def register_replacement(self, replacements, adjust=lambda reg, units: None):
        prior, reg_path = self.ledger, self.path
        old_id = self.reg['id']
        new_id = old_id + '-reserve'
        self.reg = copy.deepcopy(self.reg) | {'id': new_id, 'replacement': {
            'prior_id': old_id, 'registration_sha256': sha256(reg_path.read_bytes()).hexdigest(),
            'ledger_sha256': sha256(prior.read_bytes()).hexdigest(), 'tasks': replacements,
        }}
        self.reg['task_set']['sha256'] = '8' * 64
        self.reg['plans_sha256'] = '9' * 64
        units = json.loads(self.units.read_bytes())
        units = [unit | {'id': replacements.get(unit['id'], unit['id'])} for unit in units]
        adjust(self.reg, units)
        self.reg['freeze']['units_sha256'] = contract.units_sha256(units)
        self.path = self.save(reg_path.with_name(f'{new_id}.json'), self.reg)
        self.units = self.save(f'{new_id}.units.json', units)
        self.receipt = self.save(f'{new_id}.observed.json', contract.expected_fingerprint(self.reg))
        self.ledger = self.root / f'{new_id}.ledger.json'
        self.commit()
        return prior

    def finish_replacement(self, order):
        at_start = self.report()
        index = len(at_start['quota_by_block'])
        used = at_start['quota_by_pool']['cursor:own']['observed_points']
        while (action := self.report()['next']) is not None:
            if action['event'] == 'run':
                self.assertEqual(action['number'], order.pop(0)['number'])
                self.record(run_event(action['number'], worker_data(action['number'], half=index)))
            elif action['event'] == 'quota':
                self.record(quota_event(action, index, used, used))
                index += 1
            else:
                self.record(action | {'verdict': 'pass'})
        self.assertEqual(order, [])
        return self.report()

    def test_aa_reserve_registration_replays_untouched_pairs_and_schedules_only_replacements(self):
        self.finish_registered_aa()
        previous = self.report()
        replacements = {f'T{i:02}': f'R{i:02}' for i in range(4)}
        prior = self.register_replacement(replacements)
        self.begin('check', error='prior ledger is required')
        self.begin('check', '--prior-ledger', prior)
        order = json.loads(self.begin('order', '--prior-ledger', prior))
        self.assertEqual(len(order), 8)
        self.assertEqual({slot['unit'] for slot in order}, set(replacements.values()))
        self.assertGreater(min(slot['number'] for slot in order), 26)
        self.begin('init', self.ledger, '--prior-ledger', prior)
        out = self.finish_replacement(order)
        retained = [row for row in previous['paired_outcomes'] if row['unit'] not in replacements]
        self.assertEqual([row for row in out['paired_outcomes'] if row['unit'] not in replacements.values()], retained)
        self.assertEqual(out['decision'], 'continue')
        self.assertEqual(out['metrics']['first_passes'], 4)
        self.assertEqual(out['quota_by_pool']['cursor:own']['observed_points'], 8)
        self.assertEqual(out['replacement'], self.reg['replacement'])
        altered = json.loads(self.ledger.read_bytes())
        altered['prior']['events'].pop()
        self.save(self.ledger, altered)
        self.report(error='prior ledger hash differs')

    def test_aa_reserve_registration_refuses_changed_freeze_or_retained_units(self):
        self.finish_registered_aa()
        original = self.reg, self.path, self.units, self.receipt, self.ledger
        for task, mutate, error in (
                ('T00', lambda r, u: r['freeze'].update(image_sha256='0' * 64), 'freeze differs'),
                ('T00', lambda r, u: u[1].update({'class': 'changed'}), 'retained unit metadata differs'),
                ('T00', lambda r, u: r['replacement'].update(registration_sha256='0' * 64),
                 'prior registration hash differs'),
                ('C', lambda r, u: None, 'only scored tasks')):
            with self.subTest(error=error):
                self.reg, self.path, self.units, self.receipt, self.ledger = original
                prior = self.register_replacement({task: 'R00'}, mutate)
                self.begin('check', '--prior-ledger', prior, error=error)

    def test_aa_reserve_registration_requires_a_range_failure(self):
        self.finish_registered_aa(('C', 'T00', 'T01', 'T02', 'T03'), expected='continue')
        self.begin('check', '--prior-ledger', self.ledger, error='only for a reserve registration')
        prior = self.register_replacement({'T00': 'R00'})
        other = self.save('wrong-prior.json', {'events': []})
        self.begin('check', '--prior-ledger', other, error='prior ledger hash differs')
        self.begin('check', '--prior-ledger', prior, error='did not decide to replace tasks')

    def test_aa_reserve_registration_cannot_reset_cap(self):
        self.finish_registered_aa(points=5)
        prior = self.register_replacement({'T00': 'R00'})
        self.begin('check', '--prior-ledger', prior, error='no verified quota headroom')

    def test_aa_reserve_registration_refuses_swapping_the_same_slot_twice(self):
        self.finish_registered_aa()
        prior = self.register_replacement({'T00': 'R00'})
        order = json.loads(self.begin('order', '--prior-ledger', prior))
        self.begin('init', self.ledger, '--prior-ledger', prior)
        self.assertEqual(self.finish_replacement(order)['decision'], 'replace_with_reserves')
        finished = self.reg, self.path, self.units, self.receipt, self.ledger
        original_pairs = {row['unit']: row for row in self.report()['paired_outcomes']}
        same = self.register_replacement({'R00': 'R01'})
        self.begin('check', '--prior-ledger', same, error='already swapped')
        self.reg, self.path, self.units, self.receipt, self.ledger = finished
        disjoint = self.register_replacement({'T01': 'R01', 'T02': 'R02', 'T03': 'R03'})
        order = json.loads(self.begin('order', '--prior-ledger', disjoint))
        self.begin('init', self.ledger, '--prior-ledger', disjoint)
        out = self.finish_replacement(order)
        self.assertEqual(out['decision'], 'continue')
        self.assertIn(original_pairs['R00'], out['paired_outcomes'])

    def test_check_order_init_and_replay_bind_registration_and_observed_identity(self):
        self.begin('check', error='not committed')
        self.commit()
        self.assertEqual(self.begin('check'), '')
        schedule = self.begin('order')
        self.assertEqual(schedule, self.begin('order'))
        first = json.loads(schedule)[0]
        self.begin('init', self.ledger)
        self.begin('init', self.ledger, error='File exists')
        self.assertEqual(self.ledger.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.report()['next']['number'], first['number'])
        good = run_event(first['number'], worker_data(first['number']))
        report = json.loads(self.record(good))
        self.assertEqual(report, self.report())
        prior = self.ledger.read_bytes()
        self.record(good, error='next scheduled slot')
        self.assertEqual(self.ledger.read_bytes(), prior)
        self.save(self.path, self.reg | {'question': 'Changed?'})
        self.report(error='working copy differs')
        self.commit()
        self.report(error='committed registration differs from the initialized ledger')

    def test_record_refuses_handwritten_drift(self):
        self.commit()
        self.begin('init', self.ledger)
        first = self.report()['next']
        prior = self.ledger.read_bytes()
        self.record({'event': 'drift', 'reason': 'frozen input arms differs'},
                    error='drift is recorded from observed inputs')
        self.assertEqual(self.ledger.read_bytes(), prior)
        self.record(run_event(first['number'], worker_data(first['number'])))
        self.assertNotEqual(self.report()['next'], first)

    def test_first_manifest_profile_must_match_committed_arm_digest(self):
        other = self.root / PROFILE_PATH.with_name('other.json')
        other.write_bytes(b'{"profile":"other"}\n')
        self.git('add', str(other))
        self.commit()
        self.begin('init', self.ledger)
        first = self.report()['next']
        good = run_event(first['number'], worker_data(first['number']))
        wrong = copy.deepcopy(good)
        wrong['data']['manifest']['profile'] = 'other'
        for row in wrong['data']['manifest']['ledger']:
            row['profile'] = 'other'
        self.record(wrong, error='worker profile digest differs from the registered arm')
        unknown = copy.deepcopy(wrong)
        unknown['data']['manifest']['profile'] = 'unknown'
        for row in unknown['data']['manifest']['ledger']:
            row['profile'] = 'unknown'
        self.record(unknown, error='worker profile is not committed')
        self.record(good)

    def test_committed_profile_drift_voids_and_replays_after_profile_restoration(self):
        self.commit()
        self.begin('init', self.ledger)
        first = self.report()['next']
        accepted = json.loads(self.record(run_event(first['number'], worker_data(first['number']))))
        pending = accepted['next']
        self.assertEqual(pending['event'], 'run')

        profile = self.root / PROFILE_PATH
        profile.write_bytes(PROFILE_BYTES + b'\n')
        self.git('add', str(PROFILE_PATH))
        self.git('commit', '-qm', 'change profile')
        changed = contract.profile_sha256(self.root, PROFILE_PATH.stem)
        self.assertNotEqual(changed, self.reg['arms']['A'])
        self.save(self.receipt, self.observed | {'arms': dict.fromkeys(self.reg['arms'], changed)})
        self.record(unscored(pending), error='frozen input arms differs')
        voided = self.report()
        self.assertEqual(voided['decision'], 'void')
        self.assertEqual(voided['reason'], 'frozen input arms differs')
        data = json.loads(self.ledger.read_bytes())
        self.assertEqual([event['event'] for event in data['events']], ['run', 'drift'])

        profile.write_bytes(PROFILE_BYTES)
        self.git('add', str(PROFILE_PATH))
        self.git('commit', '-qm', 'restore profile')
        self.save(self.receipt, self.observed)
        self.assertEqual(self.report(), voided)
        self.record(unscored(pending), error='next scheduled slot')
        self.assertEqual(self.report(), voided)

    def test_drifted_receipt_can_close_the_voided_half_with_valid_quota(self):
        self.commit()
        self.begin('init', self.ledger)
        first = self.report()['next']
        pending = json.loads(self.record(run_event(first['number'], worker_data(first['number']))))['next']
        self.save(self.receipt, self.observed | {'cursor_agent_version': 'changed'})
        self.record(unscored(pending), error='frozen input cursor_agent_version differs')
        quota = {'event': 'quota', 'arm': first['arm'], 'block': first['block']}
        voided = self.report()
        self.assertEqual(voided['decision'], 'void')
        self.assertEqual(voided['next'], quota)
        before = self.ledger.read_bytes()
        self.record(unscored(pending), error='invalid or unexpected frozen input drift')
        self.assertEqual(self.ledger.read_bytes(), before)
        self.record(quota_event(quota | {'block': first['block'] + 1}, 0, 0, 2),
                    error='invalid or unexpected frozen input drift')
        self.assertEqual(self.ledger.read_bytes(), before)
        self.record(quota_event(quota, 1, 0, 2), error='before snapshot follows ledger start')
        self.assertEqual(self.ledger.read_bytes(), before)
        closed = json.loads(self.record(quota_event(quota, 0, 0, 2)))
        self.assertEqual(closed, self.report())
        self.assertEqual(closed['decision'], 'void')
        self.assertEqual(closed['reason'], voided['reason'])
        self.assertEqual(closed['quota_by_pool']['cursor:own']['observed_points'], 2)
        self.assertIsNone(closed['next'])

    def test_observed_drift_at_extension_handoff_persists_the_void(self):
        self.reg, units = fixture('ab-v1')
        self.save(self.path, self.reg)
        self.save(self.units, units)
        self.observed = contract.expected_fingerprint(self.reg)
        self.save(self.receipt, self.observed)
        self.commit()
        self.begin('init', self.ledger)
        ledger = RecordingLedger(self.reg, units)
        self.assertEqual(finish(ledger, choose_worker(extension_outcome))['decision'], 'extend')
        data = json.loads(self.ledger.read_bytes())
        self.save(self.ledger, data | {'events': ledger.events})
        self.assertEqual(self.report()['next'], {'event': 'extend'})
        self.save(self.receipt, self.observed | {'image_sha256': 'f' * 64})
        self.record({'event': 'extend'}, error='frozen input image_sha256 differs')
        self.assertEqual(self.report()['decision'], 'void')
        self.save(self.receipt, self.observed)
        self.record({'event': 'extend'}, error='no registered extension')
        self.assertEqual(self.report()['decision'], 'void')

    def test_observed_drift_during_quota_recovery_cannot_be_undone(self):
        self.commit()
        self.begin('init', self.ledger)
        ledger = RecordingLedger(self.reg, json.loads(self.units.read_bytes()))
        original = []
        finish(ledger, choose_worker(lambda _: 'blocked'),
               alter_quota=lambda q, _: original.append(q) or q | {'after': None})
        data = json.loads(self.ledger.read_bytes())
        self.save(self.ledger, data | {'events': ledger.events})
        self.assertEqual(self.report()['decision'], 'stopped')
        self.save(self.receipt, self.observed | {'image_sha256': 'f' * 64})
        self.record(original[0], error='frozen input image_sha256 differs')
        self.assertEqual(self.report()['decision'], 'void')
        self.save(self.receipt, self.observed)
        self.record(original[0])
        self.assertEqual(self.report()['decision'], 'void')
        self.assertIsNone(self.report()['next'])

    def test_observed_drift_voids_and_cannot_be_undone_by_returning_to_frozen_inputs(self):
        self.commit()
        self.begin('init', self.ledger)
        first = self.report()['next']
        self.save(self.receipt, self.observed | {'image_sha256': 'f' * 64})
        self.record(unscored(first), error='frozen input image_sha256 differs')
        self.assertEqual(self.report()['decision'], 'void')
        self.save(self.receipt, self.observed)
        self.record(unscored(first), error='next scheduled slot')
        self.assertEqual(self.report()['decision'], 'void')


if __name__ == '__main__':
    unittest.main()
