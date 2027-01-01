"""Pure Phase 2 §3.5 decisions and the paired-design simulation."""

from decimal import Decimal
from math import exp
import random

# The `signal` of a review that gave no usable answer. Neither true nor false, so that it can't pass for
# "changes requested" or "no changes requested".
FAILED_REVIEW = 'failed_review'


def result(decision, reason, **metrics):
    return {'decision': decision, 'reason': reason, 'metrics': metrics}


def paired(rows):
    groups = {}
    for row in rows:
        groups.setdefault((row['unit'], row['repetition']), {})[row['arm']] = row
    return groups.values()


def control_failure(controls):
    if len(controls) < 2:
        return 'Exclusions left fewer than two easy-control verdicts.'
    if controls != ['pass', 'pass']:
        return 'The easy control did not pass both times.'
    return None


def e0(reg, rows, quota):
    scored = [row for row in rows if row['kind'] == 'scored']
    rate = sum(row['result'] == 'pass' for row in scored) / len(scored) if scored else None
    difficulty = ('unavailable' if rate is None else 'harder_tasks' if rate > .8 else
                  'split_requirements' if rate < .3 else 'in_range')
    controls = [row['result'] for row in rows if row['kind'] == 'control']
    if fault := control_failure(controls):
        return result('pipeline_fault', fault, pass_rate=rate, difficulty=difficulty)
    error = calibration_error(quota)
    if error or not scored:
        return result('calibrate_again', error or 'No scored task-runs in the calibration window.',
                      pass_rate=rate, difficulty=difficulty)
    points = quota[-1]['used_after'] - quota[0]['used_before']
    low_precision = points < 10
    sizing_points = points + 1 if low_precision else points
    n = len(scored)
    q = points / n
    cap = Decimal(str(reg['quota_cap_points']))
    decision, reason = (
        ('two_arms', 'The two-arm 12 × 2 design fits the cap.') if sizing_points * 48 < cap * n else
        ('one_arm', 'Only the single-arm 12 × 2 design fits the cap.') if sizing_points * 24 < cap * n else
        ('replay_frozen_tests', 'The 12 × 2 design does not fit; replay frozen tests rather than reducing task count.'))
    return result(decision, reason, q=q, q_range=[max(0, points - 1) / n, (points + 1) / n],
                  low_precision=low_precision, window_points=points, scored_runs=n, sizing_q=sizing_points / n,
                  single_arm_points=sizing_points * 24 / n, two_arm_points=sizing_points * 48 / n,
                  pass_rate=rate, difficulty=difficulty)


def full_meter(quota):
    """Say so if any edge of these half-blocks read 100%: a full meter shows no use."""
    if any(edge is not None and edge >= 100 for block in quota for edge in (block['used_before'], block['used_after'])):
        return 'The pool read 100% in the E0 quota window, and a full meter shows no use.'
    return None


def calibration_error(quota):
    if not quota:
        return 'No E0 quota window was recorded.'
    for i, block in enumerate(quota):
        if block['unavailable']:
            return f"Invalid E0 quota window: {block['unavailable']}."
        if not block['idle']:
            return 'Other account use was not ruled out for the whole E0 quota window.'
        if i and (block['pool'], block['reset']) != (quota[i - 1]['pool'], quota[i - 1]['reset']):
            return 'Quota pool or reset changed inside the E0 quota window.'
        if i and block['used_before'] != quota[i - 1]['used_after']:
            return 'Quota usage changed in a gap between E0 half-blocks.'
    return full_meter(quota)


def aa(reg, rows):
    first_passes = disagreements = net = 0
    controls = []
    for pair in paired(rows):
        first, second = sorted(pair.values(), key=lambda row: row['number'])
        if first['kind'] == 'control':
            controls.extend((first['result'], second['result']))
        else:
            a, b = first['result'] == 'pass', second['result'] == 'pass'
            first_passes += a
            disagreements += a != b
            net += b - a
    fault = control_failure(controls)
    checks = {'bias': abs(net) <= 4, 'range': 4 <= first_passes <= 9, 'control': fault is None}
    actions = []
    if fault:
        actions.append(('pipeline_fault', fault))
    if not checks['bias']:
        actions.append(('bias_fault' if 'retry_of' in reg else 'investigate_and_rerun_once',
                        'Absolute net wins exceeded four.'))
    if not checks['range']:
        actions.append(('replace_with_reserves', 'First runs passed outside the 4–9 range.'))
    decision, reason = actions[0] if actions else ('continue', 'Bias, range and control checks passed.')
    return result(decision, reason, net_wins=net, first_passes=first_passes, checks=checks,
                  disagreements=disagreements, actions=[name for name, _ in actions])


def e2(reg, rows):
    first = [row for row in rows if row['repetition'] == 1]
    defects = [row for row in first if row['kind'] == 'defect']
    clean = [row for row in first if row['kind'] == 'clean']
    caught = sum(row['signal'] is True for row in defects)
    false_alarms = sum(row['signal'] is True for row in clean)
    failed_defects, failed_clean = (sum(row['signal'] == FAILED_REVIEW for row in group) for group in (defects, clean))
    signals = {(row['unit'], row['repetition']): row['signal'] for row in rows}
    pairs = [(row['signal'], signals[row['unit'], 2]) for row in first]
    answered = [pair for pair in pairs if FAILED_REVIEW not in pair]
    if caught >= 12 and false_alarms + failed_clean <= 2:
        decision, reason = 'enable_for_e3', 'Both qualification thresholds passed.'
    elif 'retry_of' in reg:
        decision, reason = 'disable_composer_review_try_e4', 'Qualification failed again.'
    else:
        decision, reason = 'revise_dev_and_retry_once', 'Qualification failed; revise on the dev corpus only.'
    return result(decision, reason, caught=caught, false_alarms=false_alarms, scored_defects=len(defects),
                  scored_clean=len(clean), failed_reviews={'defect': failed_defects, 'clean': failed_clean},
                  self_agreement=sum(a == b for a, b in answered), agreement_pairs=len(answered),
                  pairs_without_both_answers=len(pairs) - len(answered))


def e3(reg, rows, quota):
    rescues = [row['task'] for row in rows if row['before'] == 'fail' and row['after'] == 'pass']
    rescued = len(rescues)
    broken = sum(row['before'] == 'pass' and row['after'] == 'fail' for row in rows)
    escapes = sum(row['before'] == 'fail' for row in rows)
    baseline = reg['baseline_quota']
    measured = [block['points'] for block in quota]
    added_pp = (sum(measured) / len(rows) if rows and measured and None not in measured else None)
    baseline_pp = Decimal(str(baseline['points'])) / baseline['task_runs']
    ratio = added_pp / baseline_pp if added_pp is not None else None
    if broken > rescued:
        decision, reason = 'reject', 'More passing candidates were broken than failing candidates rescued.'
    elif escapes < 4:
        decision, reason = 'advisory', 'Fewer than four escapes; use the E2 result with advisory review.'
    elif rescued >= 2 and len(set(rescues)) == 1:
        decision, reason = 'advisory', 'Both rescues came from the same task.'
    elif rescued - broken >= 2 and broken <= 1 and ratio is not None and ratio <= Decimal('.5'):
        decision, reason = 'adopt', 'Net rescues, broken candidates and added quota met the adoption thresholds.'
    elif escapes >= 6 and rescued == 0:
        decision, reason = 'reject', 'At least six escapes and none was rescued.'
    else:
        decision, reason = 'advisory', 'Adoption thresholds were not all met; no fix beads.'
    return result(decision, reason, escapes=escapes, rescued=rescued, broken=broken, rescue_tasks=len(set(rescues)),
                  baseline_points_per_task=baseline_pp, added_points_per_task=added_pp, added_quota_ratio=ratio)


def e4(rows):
    catches = {'A': set(), 'B': set()}
    alarms = {'A': 0, 'B': 0}
    failed = {arm: {'defect': 0, 'clean': 0} for arm in 'AB'}
    for row in rows:
        if row['signal'] == FAILED_REVIEW:
            failed[row['arm']][row['kind']] += 1
        elif row['signal']:
            if row['kind'] == 'defect':
                catches[row['arm']].add(row['unit'])
            else:
                alarms[row['arm']] += 1
    a, b = catches['A'], catches['B']
    a_only, b_only = sorted(a - b), sorted(b - a)
    against = {arm: alarms[arm] + failed[arm]['clean'] for arm in 'AB'}
    # Both margins: Composer's failed reviews must not excuse the alternative's false alarms.
    gained = len(b) - len(a) >= 4 and alarms['B'] - alarms['A'] <= 1 and against['B'] - against['A'] <= 1
    if len(a_only) >= 4 and len(b_only) >= 4:
        decision, reason = 'follow_up_both', 'Each reviewer had at least four unique catches; test using both.'
    elif gained:
        decision, reason = 'prefer_alternative', 'The alternative met the gain and clean-packet thresholds.'
    else:
        decision, reason = 'keep_composer', 'The alternative did not meet both thresholds.'
    return result(decision, reason, composer_caught=len(a), alternative_caught=len(b), false_alarms=alarms,
                  failed_reviews=failed,
                  composer_only=a_only, alternative_only=b_only, alternative_met_threshold=gained)


def ab_threshold(net, extension_net=None):
    if extension_net is not None:
        return 'adopt_b' if net + extension_net >= 7 else 'keep_a'
    return 'adopt_b' if net >= 5 else 'extend' if net >= 2 else 'keep_a'


def ab(rows, observed_rows, extended):
    net = {False: 0, True: 0}
    escapes = {'A': 0, 'B': 0}
    for row in rows:
        arm = row['arm']
        net[row['repetition'] > 2] += (1 if arm == 'B' else -1) * (row['result'] == 'pass')
        escapes[arm] += row['result'] == 'escape'
    hygiene = sorted({violation for row in observed_rows if row['arm'] == 'B' for violation in row['hygiene']})
    decision = ab_threshold(net[False], net[True] if extended else None)
    if hygiene:
        decision, reason = 'keep_a', 'B had a hygiene violation.'
    elif decision == 'adopt_b' and escapes['B'] > escapes['A'] + 1:
        decision, reason = 'keep_a', 'B had more than one extra escape.'
    else:
        reason = ('The registered net-wins threshold was reached.' if decision == 'adopt_b' else
                  'Run two more repetitions per arm once.' if decision == 'extend' else
                  'The registered net-wins threshold was not reached.')
    return result(decision, reason, initial_net_wins=net[False],
                  total_net_wins=net[False] + net[True], escapes=escapes, b_hygiene=hygiene)


def decide(reg, rows, observed_rows, quota, extended):
    rule = reg['rule_id']
    if rule == 'e0-v1':
        return e0(reg, rows, quota)
    if rule == 'aa-v1':
        return aa(reg, rows)
    if rule == 'e2-v1':
        return e2(reg, rows)
    if rule == 'e3-v1':
        return e3(reg, rows, quota)
    if rule == 'e4-v1':
        return e4(rows)
    return ab(rows, observed_rows, extended)


TABLE = [(50, 1, 8), (60, 9, 24), (70, 36, 40), (75, 57, 41), (80, 78, 35), (90, 97, 14)]


def simulate(trials=50_000, seed=20270105):
    rng = random.Random(seed)
    # Approximate the logistic-normal mean on fixed normal quantiles, then
    # re-use sampled task difficulties for the original and extended runs.
    from statistics import NormalDist
    normal = NormalDist(sigma=1.5)
    grid = [normal.inv_cdf((i + .5) / 4096) for i in range(4096)]

    def probabilities(rate):
        lo, hi = -10, 10
        for _ in range(32):
            mid = (lo + hi) / 2
            if sum(1 / (1 + exp(-x - mid)) for x in grid) < rate * len(grid):
                lo = mid
            else:
                hi = mid
        return [1 / (1 + exp(-x - mid)) for x in grid]

    a = probabilities(.6)
    output = []
    for rate, adopt_expected, extend_expected in TABLE:
        task_rates = list(zip(a, probabilities(rate / 100)))
        adopted = extended = 0
        for _ in range(trials):
            tasks = rng.choices(task_rates, k=12)

            def net_wins():
                draw = rng.random
                return sum((draw() < b) + (draw() < b) - (draw() < a) - (draw() < a) for a, b in tasks)

            net = net_wins()
            decision = ab_threshold(net)
            if decision == 'extend':
                extended += 1
                decision = ab_threshold(net, net_wins())
            adopted += decision == 'adopt_b'
        output.append({'b_pass_rate': rate, 'adopt': round(adopted * 100 / trials, 2),
                       'extend': round(extended * 100 / trials, 2),
                       'expected_adopt': adopt_expected, 'expected_extend': extend_expected})
    return output
