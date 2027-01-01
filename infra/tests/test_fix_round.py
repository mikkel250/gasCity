"""P8 rules on public specs, synthetic packets and recorded results, without a factory."""
import copy
import hashlib
import json
from pathlib import Path
import unittest
from unittest import mock

from infra.planner import preflight
from infra.reviewer import findings, fix_round as rules, packet
from infra.tests.reviewer import fixture

DEV = Path(__file__).resolve().parents[2] / 'benchmark/dev'
SPEC = fixture.SPEC.encode()
SEED = 'a' * 40
F1 = 'first/whole/F1'
F2 = 'first/whole/F2'
GRAFT = [{'bead': 'B1', 'test_commit': 'T1', 'fix_commit': 'G1'},
         {'bead': 'B2', 'test_commit': 'T2', 'fix_commit': 'G2'}]
PASSED = {'source': 'collector', 'reason': 'gates_passed'}


def reported(id_='F1', result='differ', **fields):
    repro = fixture.REPRO if result is not None else None
    return fixture.finding(id=id_, repro_result=result, **{'quote_found': True, 'repro': repro, **fields})


def reviewed(*items, name='first', requirements=fixture.REQUIREMENTS):
    return rules.collect_review(name, [None], [{'status': 'reviewed', 'bead': None, 'requirements': requirements,
                                                'findings': list(items)}])


def assignment(id_=F1, bead='B1', criterion=None):
    return {'finding': id_, 'bead': bead, 'criterion': criterion or f'{bead}.1'}


def decline(id_=F1, reason='spec_silent', quote='A hold reduces'):
    return {'finding': id_, 'declined': reason, 'quote': quote}


def answer(*triage, count=1):
    beads = fixture.default_beads()[:count]
    for bead in beads:
        bead['red']['tests'] = ['TestHold']
    plan = {'schema': 2, 'status': 'ready', 'questions': [], 'decisions': [], 'beads': beads} if count else None
    return {'schema': 1, 'triage': list(triage), 'plan': plan}


def checked(draft, first=None, spec=SPEC):
    return rules.check_answer(json.dumps(draft), first or reviewed(reported()), spec, SEED)


class ResultTests(unittest.TestCase):
    def test_only_listed_results_and_only_in_the_right_step(self):
        for step, reasons in {
            'review': ('reviewed', 'cannot_review', 'timeout', 'tool_used'),
            'recheck': ('reviewed', 'cannot_review', 'timeout', 'tool_used'),
            'plan-fix': ('ready', 'blocked', 'all_declined', 'timeout', 'prompt_too_large'),
            'repro': ('match', 'differ', 'no_build'), 'oracle': ('pass', 'fail'),
        }.items():
            for reason in (*reasons, 'provider_error', 'unlisted', 'interrupted', 'cleanup_failed', 'infra',
                           'model_mismatch', 'model_missing', 'cli_error', 'cli_exit', 'repro_failed'):
                with self.subTest(step=step, reason=reason):
                    self.assertEqual(rules.has_result(step, reason), reason in reasons)
        self.assertFalse(rules.has_result('oracle', 'pass', source='operator'))
        self.assertFalse(rules.has_result('plan-fix', 'packet_too_large', source='packet'))
        for step, reason in [('review', 'pass'), ('recheck', 'invalid_plan'), ('oracle', 'timeout'),
                             ('prepare', 'blocked'), ('prepare', 'interface_drift'), ('prepare', 'bead_too_large'),
                             ('repro', 'timeout'), ('plan-fix', 'tool_used'), ('unknown', 'pass')]:
            self.assertFalse(rules.has_result(step, reason), (step, reason))

    def test_refused_answers_only_after_retry(self):
        for step, reason in [('review', 'invalid_output'), ('review', 'incomplete_coverage'),
                             ('recheck', 'invalid_output'), ('recheck', 'incomplete_coverage'),
                             ('plan-fix', 'invalid_plan')]:
            self.assertFalse(rules.has_result(step, reason, attempts=2.0))
            self.assertFalse(rules.has_result(step, 'provider_error', attempts=2))
            for attempts in (0, 1, 2, 3):
                self.assertEqual(rules.has_result(step, reason, attempts=attempts), attempts == 2, (step, reason))

    def test_packet_content_shape_and_size_but_not_io(self):
        for step in ('review', 'recheck'):
            for reason in ('invalid_plan', 'invalid_spec', 'unsupported_tree', 'no_change', 'binary_file',
                           'missing_test_file', 'missing_read_file', 'gate_file', 'oracle_file', 'transcript',
                           'unclassified_content', 'unowned_change', 'bead_without_change', 'packet_too_large'):
                self.assertTrue(rules.has_result(step, reason, source='packet'), reason)
            self.assertTrue(rules.has_result(step, 'invalid_packet', source='packet', detail='not JSON'))
            self.assertFalse(rules.has_result(step, 'invalid_packet', source='packet', detail='unreadable'))
            self.assertFalse(rules.has_result(step, 'invalid_packet', source='packet'))
            self.assertFalse(rules.has_result(step, 'unreadable_input', source='packet', detail='error'))
            for reason in ('invalid_output', 'unreadable_input', 'write_failed', 'unknown', 'timeout'):
                self.assertFalse(rules.has_result(step, reason, source='packet', attempts=2), reason)

    def test_fix_run_needs_a_collected_end_or_a_rule_refusal(self):
        for end in ('blocked', 'timeout', 'capped', 'gates_passed'):
            self.assertTrue(rules.has_result('fix_run', end, source='collector'))
            for source in ('operator', 'verify', 'lineage', 'prepare', ''):
                self.assertFalse(rules.has_result('fix_run', end, source=source))
            for written in ('contaminated', 'infra'):
                with self.assertRaisesRegex(ValueError, 'collector established ' + end):
                    rules.has_result('fix_run', written, source='operator', established=end)
                self.assertFalse(rules.has_result('fix_run', written, source='operator'))
        self.assertFalse(rules.has_result('fix_run', 'infra', source='verify', established='gates_passed'))
        self.assertFalse(rules.has_result('fix_run', 'timeout', source='operator', established='blocked'))
        self.assertFalse(rules.has_result('fix_run', 'green_failed', source='operator', exit_status=1))
        self.assertFalse(rules.has_result('fix_run', 'green_failed', source='lineage', exit_status=True))
        self.assertFalse(rules.has_result('fix_run', 'quality', source='verify', exit_status=10.0))
        for source, status, reasons in [
                ('verify', 10, ['quality']),
                ('lineage', 1, ['red_failed', 'green_failed', 'history_not_linear', 'commit_count',
                                'bead_out_of_order', 'test_commit_scope', 'implementation_scope',
                                'tree_too_large', 'accepted_test_changed'])]:
            for reason in reasons:
                self.assertTrue(rules.has_result('fix_run', reason, source=source, exit_status=status), reason)
                self.assertFalse(rules.has_result('fix_run', reason, source=source, exit_status=3))
                self.assertFalse(rules.has_result('fix_run', reason, source='collector', exit_status=status))
            for reason in ('infra', 'interrupted', 'invalid_bundle', 'unknown', 'judge_infrastructure'):
                self.assertFalse(rules.has_result('fix_run', reason, source=source, exit_status=status))

    def test_repro_answer_requires_both_exit_and_complete_verdict(self):
        ok = {'schema': 1, 'results': {'F1': 'match', 'F2': 'differ'}}
        build = {'schema': 1, 'result': 'fail', 'reason': 'build_failed'}
        ids = ['F1', 'F2']
        self.assertEqual(rules.repro_results(0, ok, ids), ok['results'])
        self.assertEqual(rules.repro_results(1, build, ids), dict.fromkeys(ids, 'no_build'))
        for status, body in [(1, None), (1, ok), (True, build), (0, dict(ok, schema=2)),
                             (0, dict(ok, results=ids)), (0, build), (3, build), (-9, build), (1, dict(build, result='infra')),
                             (1, dict(build, reason='cleanup_failed')), (1, dict(build, schema=True)),
                             (0, dict(ok, extra=True)), (0, dict(ok, schema=1.0)), (0, dict(ok, results={'F1': 'match'})),
                             (0, dict(ok, results={'F1': 'match', 'F2': 'no_build'}))]:
            with self.subTest(status=status, body=body), self.assertRaisesRegex(rules.NoResult, 'repro'):
                rules.repro_results(status, body, ids)


class ReviewTests(unittest.TestCase):
    def test_one_answer_per_packet_even_if_both_name_f1(self):
        records = [{'status': 'reviewed', 'bead': bead, 'requirements': reqs, 'findings': [reported()]}
                   for bead, reqs in [('B1', ['R1']), ('B2', ['R2'])]]
        before = copy.deepcopy(records)
        review = rules.collect_review('first', ['B1', 'B2'], records)
        self.assertEqual(records, before)
        self.assertEqual([f['id'] for f in review.findings], ['first/B1/F1', 'first/B2/F1'])
        self.assertEqual([f['fixable'] for f in review.findings], [False, True])
        for actual in [records[:1], records * 2, [records[0]] * 2]:
            with self.assertRaisesRegex(rules.NoResult, 'packet'):
                rules.collect_review('first', ['B1', 'B2'], actual)
        for packets, actual in [([], []), (['B1', 'B1'], records[:1]), (['B2'], records[:1]),
                                (['B1', None], [records[0], dict(records[1], bead=None)])]:
            with self.assertRaisesRegex(rules.NoResult, 'packet'):
                rules.collect_review('first', packets, actual)
        for packets, actual in [(['B1'], []), ([], records)]:
            with self.assertRaisesRegex(rules.NoResult, 'packet'):
                rules.collect_review('first', packets, actual, refusal='invalid_spec')
        with self.assertRaisesRegex(ValueError, 'unsplit'):
            rules.collect_review('recheck', ['B1', 'B2'], records)
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            reviewed(reported(), reported())
        with self.assertRaisesRegex(ValueError, 'review name'):
            reviewed(name='other')

    def test_failure_on_any_packet_never_silently_disappears(self):
        first = {'status': 'reviewed', 'bead': 'B1', 'requirements': ['R2'], 'findings': [reported()]}
        failure = {'status': 'review_failed', 'bead': 'B2', 'reason': 'timeout'}
        result = rules.collect_review('first', ['B1', 'B2'], [first, failure])
        decision = rules.decide('R', result)
        with self.assertRaisesRegex(ValueError, 'no usable review'):
            checked(answer(assignment('first/B1/F1')), result)
        for status, reason in [('other', 'timeout'), ('review_failed', 'reviewed'),
                               ('other', 'reviewer_declined'), ('cannot_review', 'unknown')]:
            with self.assertRaisesRegex(rules.NoResult, reason):
                rules.collect_review('first', ['B2'], [dict(failure, status=status, reason=reason)])
        self.assertEqual(decision['outcome'], 'unreviewed')
        self.assertEqual(decision['findings'][0]['reason'], 'no_accepted_fix')
        with self.assertRaisesRegex(rules.NoResult, 'provider_error'):
            rules.collect_review('first', ['B1', 'B2'], [dict(failure, bead='B1'), dict(failure, reason='provider_error')])
        for record in [{'status': 'reviewed'}, {'status': 'reviewed', 'bead': None},
                       {'status': 'reviewed', 'reason': 'provider_error', 'bead': None, 'findings': []}]:
            with self.assertRaisesRegex(rules.NoResult, 'packet|invalid reviewed record'):
                rules.collect_review('first', [None], [record])
        with self.assertRaisesRegex(rules.NoResult, 'invalid_output'):
            rules.collect_review('first', [], [], refusal='invalid_output')

    def test_invalid_answer_closes_the_review_only_after_the_retry(self):
        for reason in ('invalid_output', 'incomplete_coverage'):
            record = {'status': 'review_failed', 'bead': None, 'reason': reason}
            for tries in ({}, {'attempts': [{}]}):
                with self.assertRaisesRegex(rules.NoResult, reason):
                    rules.collect_review('first', [None], [dict(record, **tries)])
            self.assertFalse(rules.collect_review('first', [None], [dict(record, attempts=[{}, {}])]).usable)

    def test_each_reason_for_not_reviewing_is_a_result(self):
        for reason in ('reviewer_declined', 'unresolved_requirement', 'packet_too_large'):
            record = {'status': 'cannot_review', 'bead': None, 'reason': reason}
            self.assertFalse(rules.collect_review('first', [None], [record]).usable, reason)

    def test_uses_post_processed_repro_not_model_advice(self):
        synthetic = {'files': [{'source': 'code', 'path': 'internal/ledger/hold.go', 'text': fixture.HOLD_CANDIDATE}]}
        for mode, changes in [('match', False), ('differ', True)]:
            processed = findings.post_process(fixture.answer(fixture.finding(repro=fixture.REPRO)), synthetic,
                                              lambda cases: {'F1': mode})
            finding = reviewed(*processed['findings']).findings[0]
            self.assertEqual((finding['requests_changes'], finding['fixable']), (changes, changes))
        with self.assertRaisesRegex(rules.NoResult, 'inconsistent'):
            reviewed(reported(result='match', repro=None))
        for result in ('not_run', 'killed', 'unknown', None):
            with self.assertRaisesRegex(rules.NoResult, 'repro'):
                reviewed(reported(result=result, repro=fixture.REPRO))

    def test_questions_and_disposition_precedence(self):
        for item, requests, state, reason, defect, carried in [
                (reported(result=None, quote_found=False, severity='P3'), False, 'declined', 'quote_not_in_packet',
                 'unsupported', {}),
                (reported(result='match', severity='P2'), False, 'advisory', 'not_reproduced', 'rejected', {}),
                (reported(severity='P2'), False, 'advisory', 'severity', 'unresolved', {'R': 'confirmed'}),
                (reported(severity='P3'), False, 'advisory', 'severity', 'unresolved', {'R': 'confirmed'}),
                (reported(confidence=50), False, 'advisory', 'low_confidence', 'unresolved', {'R': 'confirmed'}),
                (reported(result=None, severity='P0', confidence=50), True, 'declined', 'no_command', 'unresolved',
                 {'R': 'not_checked'}),
                (reported(result='no_build'), True, 'declined', 'no_build', 'unresolved', {'R': 'not_checked'}),
                (reported(requirement='R4'), True, 'declined', 'unknown_requirement', 'unresolved', {'R': 'confirmed'}),
                (reported(repro=dict(fixture.REPRO, stderr='x' * 600)), True, 'declined', 'repro_too_long',
                 'unresolved', {'R': 'confirmed'})]:
            with self.subTest(reason=reason):
                first = reviewed(item)
                finding, = first.findings
                self.assertEqual((finding['requests_changes'], finding['fixable']), (requests, False))
                result = rules.decide('R', first)
                self.assertEqual((result['outcome'], result['candidate']), ('nothing_to_fix', 'R'))
                row, = result['findings']
                self.assertEqual((row['state'], row['reason'], row['defect'], row['carried']),
                                 (state, reason, defect, carried))
        for severity, confidence in [('P0', 50), ('P1', 75), ('P1', 100)]:
            self.assertTrue(reviewed(reported(severity=severity, confidence=confidence)).findings[0]['fixable'])


class SpecTests(unittest.TestCase):
    def test_each_dev_requirement_and_only_its_transitive_references(self):
        references = {('D4', 'R7'): {'R4'}, ('D4', 'R8'): {'R7', 'R4'}, ('D8', 'R7'): {'R2', 'R4'}}
        paths = sorted(DEV.glob('*/spec.md'))
        self.assertEqual(len(paths), 10)
        for path in paths:
            spec = path.read_bytes()
            requirements = preflight.spec_requirements(spec)
            for key in requirements:
                with self.subTest(spec=path.parent.name, key=key):
                    keep = {key} | references.get((path.parent.name, key), set())
                    expected = spec
                    for omitted in requirements.keys() - keep:
                        expected = expected.replace(f'- **{omitted}.** {requirements[omitted]}\n'.encode(), b'')
                    cut = rules.cut_spec(spec, [key])
                    self.assertEqual(cut, expected)
                    self.assertEqual(preflight.spec_requirements(cut), {k: requirements[k] for k in keep})

    def test_bytes_cycles_nonrequirements_and_bad_references(self):
        start = '\ufeff# Title R3\r\n\r\n- **R1.** See R2.\r\n\tAlso R1.  \r\n'.encode()
        end = '\r\n# Details\n- **R2.** See R1 (é).'.encode()
        spec = start + b'- **R3.** Not kept.\r\n' + end
        self.assertEqual(rules.cut_spec(spec, ['R1']), start + end)
        self.assertEqual(rules.cut_spec(spec, ['R1', 'R3']), spec)
        last = b'# T\n- **R1.** Kept.\n- **R2.** Dropped, without a final newline.'
        self.assertEqual(rules.cut_spec(last, ['R1']), b'# T\n- **R1.** Kept.\n')
        with self.assertRaisesRegex(ValueError, 'unknown requirement R9'):
            rules.cut_spec(spec, ['R9'])
        with self.assertRaisesRegex(ValueError, 'unknown requirement R9'):
            rules.cut_spec(start.replace(b'See R2', b'See R9'), ['R1'])
        with self.assertRaisesRegex(ValueError, 'empty'):
            rules.cut_spec(spec, [])
        with self.assertRaisesRegex(ValueError, 'duplicate spec requirement'):
            rules.cut_spec(SPEC + SPEC, ['R1'])


class PlanTests(unittest.TestCase):
    def test_strict_envelope_and_normal_plan(self):
        good = answer(assignment())
        checked(good)
        with mock.patch.object(json, 'loads', side_effect=RecursionError):
            with self.assertRaisesRegex(ValueError, 'nested too deeply'):
                checked(good)
        for draft, reason in [(dict(good, schema=True), 'schema'), (dict(good, schema=2), 'schema'),
                              (dict(good, extra=True), 'unknown fields'),
                              (dict(good, triage={}), 'triage must be a list'), ({'schema': 1}, 'missing'),
                              (dict(good, plan=[]), 'plan must be an object')]:
            with self.assertRaisesRegex(ValueError, reason):
                checked(draft)
        for change, reason in [({'status': 'later'}, 'status'), ({'schema': 2.0}, 'schema'), ({'schema': 1}, 'schema'),
                               ({'decisions': 'text'}, 'decisions must be a list'), ({'decisions': [1]}, 'decisions must be nonblank'),
                               ({'questions': {}}, 'questions must be a list'), ({'questions': [{}]}, 'ready'), ({'beads': []}, 'beads'), ({'extra': 1}, 'unknown')]:
            with self.assertRaisesRegex(ValueError, reason):
                checked(dict(good, plan={**good['plan'], **change}))
        for text, reason in [('{}x', 'Extra data'), ('{"schema":1,"schema":1}', 'duplicate JSON key'),
                             ('{"x":NaN}', 'NaN')]:
            with self.assertRaisesRegex(ValueError, reason):
                rules.check_answer(text, reviewed(reported()), SPEC, SEED)
        with self.assertRaisesRegex(ValueError, 'no usable review'):
            checked(good, reviewed())

    def test_blocked_needs_real_questions_and_no_beads_or_triage(self):
        draft = answer()
        question = {'question': 'Which order?', 'requirements': ['R1'], 'choices': ['first', 'last']}
        draft['plan'].update(status='blocked', beads=[], questions=[question])
        draft['plan'].update(base_commit='invented', spec_sha256='invented')
        plan = checked(draft)
        self.assertEqual(plan.plan['questions'], [question])
        self.assertEqual((plan.plan['base_commit'], plan.plan['spec_sha256']), (SEED, hashlib.sha256(SPEC).hexdigest()))
        self.assertEqual(rules.decide('R', reviewed(reported()), plan=plan)['outcome'], 'plan_failed')
        for change, reason in [({'questions': []}, 'blocked'), ({'beads': [{}]}, 'blocked'),
                               ({'questions': [dict(question, extra=1)]}, 'unknown fields'),
                               ({'questions': [dict(question, choices=[])]}, 'empty'),
                               ({'questions': [dict(question, requirements=['R9'])]}, 'unknown requirement'),
                               ({'questions': [dict(question, question=' ')]}, 'nonblank')]:
            with self.assertRaisesRegex(ValueError, reason):
                checked(dict(draft, plan={**draft['plan'], **change}))
        with self.assertRaisesRegex(ValueError, 'blocked'):
            checked(dict(draft, triage=[decline()]))

    def test_ready_and_all_declined_have_the_same_triage_checks(self):
        first = reviewed(reported(), reported('F2'), reported('F3', None))
        for count, item in [(0, decline()), (1, assignment())]:
            valid = answer(item, decline(F2, 'spec_disagrees'), count=count)
            self.assertEqual(set(checked(valid, first).triage), {F1, F2})
            for triage, reason in [([item], 'missing'), ([item, item], 'duplicate'),
                                   ([item, decline('first/whole/F3')], 'not fixable'),
                                   ([item, decline('F2')], 'not fixable'), ([item, decline(F2, 'unlikely')], 'decline'),
                                   ([item, decline(F2, quote='A hold  reduces')], 'quote'),
                                   ([item, decline(F2, quote='\n')], 'quote'), ([item, decline(F2, quote=5)], 'quote'),
                                   ([item, 3], 'object'),
                                   ([item, dict(decline(F2), bead='B1')], 'unknown fields'),
                                   ([item, {'finding': F2}], 'missing'), ([item, decline([])], 'finding')]:
                with self.subTest(count=count, triage=triage), self.assertRaisesRegex(ValueError, reason):
                    checked(dict(valid, triage=triage), first)
        with self.assertRaisesRegex(ValueError, 'null'):
            checked(answer(assignment(), count=0))

    def test_only_real_beads_and_criteria_and_every_bead(self):
        checked(answer(assignment()))
        for draft, reason in [(answer(assignment(bead='B9')), 'unknown bead'),
                              (answer(assignment(criterion='B2.1')), 'unknown criterion'),
                              (answer(assignment(), count=2), 'no finding'), (answer(decline()), 'no finding')]:
            with self.assertRaisesRegex(ValueError, reason):
                checked(draft)
        for field in ('bead', 'criterion'):
            with self.assertRaisesRegex(ValueError, field + ' must be nonblank text'):
                checked(answer(dict(assignment(), **{field: ['x']})))
        for bad in ('bead', 'criterion'):
            draft = answer(assignment())
            beads = draft['plan']['beads']
            entries = beads if bad == 'bead' else beads[0]['criteria']
            entries.append(copy.deepcopy(entries[0]))
            with self.assertRaisesRegex(ValueError, 'duplicate ' + bad):
                checked(draft)

    def test_beads_come_back_in_dependency_order(self):
        first = reviewed(reported(), reported('F2', repro=dict(fixture.REPRO, args=['help'])))
        draft = answer(assignment(), assignment(F2, 'B2'), count=2)
        one, two = draft['plan']['beads']
        one['needs'] = ['B2']
        self.assertEqual([b['id'] for b in checked(draft, first).plan['beads']], ['B2', 'B1'])
        for needs, reason in [(['B1'], 'cycle'), (['B9'], 'unknown dependency')]:
            two['needs'] = needs
            with self.assertRaisesRegex(ValueError, reason):
                checked(draft, first)

    def test_refused_plan_text_names_bead_field_and_cause(self):
        call = 'run([]string{"X"}, nil)'
        for change, reason in [
                (lambda b: b.update(title=call), 'B1: title: unclassified_content; write no JSON'),
                (lambda b: b['criteria'][-1].update(given=call), 'B1: criterion extra given: unclassified_content'),
                (lambda b: b['criteria'][-1].update(expect=call), 'B1: criterion extra expect: unclassified_content'),
                (lambda b: b['files'][0].pop('action'), 'B1: files: missing action'),
                (lambda b: b['files'][0].update(extra=1), 'B1: files: unknown fields: extra'),
                (lambda b: b['files'][0].update(action=' '), 'B1: files.action must be nonblank'),
                (lambda b: b.update(files={}), 'B1: files must be a list'),
                (lambda b: b.update(test_files=b['test_files'] * 2), 'B1: test_files: duplicate entries'),
                # The packet builder's own check stays the last word.
                (lambda b: b['files'][0].update(path=call), 'packet refused plan text: unclassified_content')]:
            draft = answer(assignment())
            bead = draft['plan']['beads'][0]
            bead['criteria'].append(dict(bead['criteria'][0], id='extra'))
            checked(draft)
            change(bead)
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                checked(draft)

    def test_script_owns_named_criteria_and_closes_every_requirement_set(self):
        draft = answer(assignment())
        draft['plan'].update(base_commit='invented', spec_sha256='invented')
        criteria = draft['plan']['beads'][0]['criteria']
        criteria[0].update(requirements=['R1'], given='invented', expect='invented')
        criteria.append(dict(criteria[0], id='extra', requirements=['R8']))
        spec = (DEV / 'D4/spec.md').read_bytes()
        plan = checked(draft, reviewed(reported(requirement='R3'), requirements=['R3']), spec)
        named, other = plan.plan['beads'][0]['criteria']
        self.assertEqual(named['requirements'], ['R3'])
        self.assertEqual(other, dict(criteria[1], requirements=['R4', 'R7', 'R8']))
        self.assertEqual(plan.spec, rules.cut_spec(spec, ['R3', 'R8']))
        self.assertEqual(plan.plan['spec_sha256'], hashlib.sha256(plan.spec).hexdigest())
        self.assertEqual(plan.plan['base_commit'], SEED)
        merged = checked(answer(assignment(), assignment(F2)),
                         reviewed(reported(requirement='R8'), reported('F2', requirement='R1'),
                                  requirements=['R8', 'R1']), spec)
        self.assertEqual(merged.plan['beads'][0]['criteria'][0]['requirements'], ['R1', 'R4', 'R7', 'R8'])

    def test_same_command_with_conflicting_expectations_cannot_both_be_assigned(self):
        for field, value in [('args', []), ('stdin', 'different'), ('stdout', 'different'), ('exit', 1), ('stderr', 'x')]:
            first = reviewed(reported(), reported('F2', repro={**fixture.REPRO, field: value}))
            with self.subTest(field=field):
                with self.assertRaisesRegex(ValueError, 'share|conflict'):
                    checked(answer(assignment(), assignment(F2)), first)
                separate = answer(assignment(), assignment(F2, 'B2'), count=2)
                if field in ('args', 'stdin'):
                    checked(separate, first)
                else:
                    with self.assertRaisesRegex(ValueError, 'conflict'):
                        checked(separate, first)
                checked(answer(assignment(), decline(F2)), first)
        # Missing a duplicate is the planner's mistake, not a script refusal.
        checked(answer(assignment(), assignment(F2, 'B2'), count=2), reviewed(reported(), reported('F2')))

    def test_json_round_trip_and_packet_rule(self):
        payload = '{"a":"b"}\n"\\u007b" { }\t\r\n{"nested":["é"]}'
        repro = dict(args=['balance', payload], stdin=payload, exit=2, stdout=payload, stderr=payload)
        plan = checked(answer(assignment()), reviewed(reported(repro=repro)))
        public = packet.plan_beads(plan.plan, plan.spec, ['R2'])[0]
        view = {key: public[key] for key in ('id', 'title', 'criteria', 'files', 'test_files')}
        self.assertIsNone(packet.check_plan_text(json.dumps({'beads': [view]})))
        criterion = view['criteria'][0]
        given, expect = criterion['given'], criterion['expect']
        self.assertNotRegex(given + expect, r'[{}\n\r]')
        self.assertTrue(given.startswith('command '))
        args, stdin = given.removeprefix('command ').split(' with standard input ')
        self.assertTrue(expect.startswith('exit status 2, standard output '))
        stdout, stderr = expect.removeprefix('exit status 2, standard output ').split(', standard error ')
        self.assertEqual([json.loads(s) for s in (args, stdin, stdout, stderr)], [repro['args'], payload, payload, payload])
        draft = answer(assignment())
        draft['plan']['beads'][0]['title'] = '{"gate":"red"}'
        with self.assertRaisesRegex(ValueError, 'gate_file'):
            checked(draft)

    def test_limit_applies_to_each_encoded_field(self):
        for field, key in [('stdin', 'given'), ('stderr', 'expect')]:
            empty = checked(answer(assignment())).plan['beads'][0]['criteria'][0][key]
            room = 600 - len(empty)
            repro = dict(fixture.REPRO, **{field: 'x' * room})
            first = reviewed(reported(repro=repro))
            self.assertTrue(first.findings[0]['fixable'])
            self.assertEqual(len(checked(answer(assignment()), first).plan['beads'][0]['criteria'][0][key]), 600)
            for text in ('x' * (room + 1), '{' * room):
                over = reviewed(reported(repro={**repro, field: text}))
                self.assertEqual(rules.decide('R', over)['findings'][0]['reason'], 'repro_too_long')

    def test_defects_text_projects_only_standing_not_declined(self):
        first = reviewed(reported(title='seen', specific_fix='secret'), reported('F2', title='declined'),
                         reported('F3', None, title='no command'), reported('F4', 'match', title='not reproduced'),
                         reported('F5', severity='P3', title='advisory'))
        plan = checked(answer(assignment(), decline(F2)), first)
        text = rules.defects_text(first, plan)
        self.assertIsNone(packet.forbidden_content(text))
        for value in (F1, 'first/whole/F3', 'seen', 'no command', 'R2', 'command ["balance"]', 'exit status 0',
                      *first.findings[0]['failure'].values()):
            self.assertIn(value, text)
        for value in ('secret', 'declined', 'not reproduced', 'advisory', 'P1', 'hold.go', 'spec_silent'):
            self.assertNotIn(value, text)


class DecisionTests(unittest.TestCase):
    def setUp(self):
        self.first = reviewed(reported(), reported('F2', repro=dict(fixture.REPRO, args=['help'])))
        self.plan = checked(answer(assignment(), assignment(F2, 'B2'), count=2), self.first)
        self.repros = {F1: {'R': 'differ', 'G1': 'match', 'G2': 'match'},
                       F2: {'R': 'differ', 'G1': 'differ', 'G2': 'match'}}
        self.passing = dict(plan=self.plan, run=PASSED, graft=GRAFT, repros=self.repros, recheck=reviewed(name='recheck'))

    def decision(self, **changes):
        return rules.decide('R', self.first, **{**self.passing, **changes})

    def test_outcome_order_and_incomplete_steps(self):
        for reason in ('timeout', 'invalid_plan', 'prompt_too_large'):
            decision = rules.decide('R', self.first, plan={'reason': reason, 'attempts': 2})
            self.assertEqual((decision['outcome'], decision['candidate']), ('plan_failed', 'R'))
            self.assertEqual([f['reason'] for f in decision['findings']], ['no_accepted_fix'] * 2)
        for run in [{'source': 'collector', 'reason': end} for end in ('blocked', 'capped', 'timeout')] + [
                {'source': 'lineage', 'reason': 'green_failed', 'exit_status': 1},
                {'source': 'verify', 'reason': 'quality', 'exit_status': 10}]:
            result = rules.decide('R', self.first, plan=self.plan, run=run)
            self.assertEqual((result['outcome'], result['candidate']), ('fix_failed', 'R'))
        for change, reason in [({'plan': None}, 'plan-fix'), ({'run': None}, 'fix_run'),
                               ({'plan': {'reason': 'ready'}}, 'ready'),
                               ({'plan': {'reason': 'provider_error'}}, 'provider_error'),
                               ({'plan': {'reason': 'invalid_plan', 'attempts': 1}}, 'invalid_plan'),
                               ({'run': {'source': 'operator', 'reason': 'infra'}}, 'infra'),
                               ({'run': {'source': 'verify', 'reason': 'interrupted'}}, 'interrupted'),
                               ({'recheck': None}, 'recheck')]:
            with self.assertRaisesRegex(rules.NoResult, reason):
                self.decision(**change)
        for review in ('first', 'recheck'):
            refused = rules.collect_review(review, [], [], refusal='packet_too_large')
            failed = rules.collect_review(review, [None], [dict(status='cannot_review', bead=None,
                                                               reason='reviewer_declined')])
            for result in (refused, failed):
                if review == 'first':
                    self.assertEqual(rules.decide('R', result)['outcome'], 'unreviewed')
                else:
                    decision = self.decision(recheck=result)
                    self.assertEqual((decision['outcome'], decision['candidate']), ('recheck_failed', 'R'))

    def test_declined_is_rejected_even_beside_a_failed_fix(self):
        for count in (0, 1):
            plan = checked(answer(decline(), assignment(F2) if count else decline(F2), count=count), self.first)
            result = rules.decide('R', self.first, plan=plan, run={'source': 'collector', 'reason': 'blocked'})
            self.assertEqual(result['outcome'], 'fix_failed' if count else 'all_declined')
            self.assertEqual(result['findings'][0], dict(id=F1, requirement='R2', review='first', state='declined',
                                                       reason='spec_silent', quote='A hold reduces', defect='rejected', carried={}))

    def test_one_finding_fixed_beside_one_declined(self):
        plan = checked(answer(assignment(), decline(F2)), self.first)
        result = self.decision(plan=plan, graft=GRAFT[:1], repros={F1: {'R': 'differ', 'G1': 'match'}})
        self.assertEqual((result['outcome'], result['candidate']), ('fixed', 'G1'))
        fixed, declined = result['findings']
        self.assertEqual((fixed['state'], fixed['defect']), ('fixed', 'resolved'))
        self.assertEqual((declined['state'], declined['reason'], declined['defect'], declined['carried']),
                         ('declined', 'spec_silent', 'rejected', {}))

    def test_fixed_requires_a_clean_recheck_and_records_graft_commits(self):
        result = self.decision()
        self.assertEqual((result['outcome'], result['candidate'], result['gaps']), ('fixed', 'G2', []))
        for row, commit in zip(result['findings'], GRAFT, strict=True):
            self.assertEqual((row['state'], row['reason'], row['defect'], row['carried']),
                             ('fixed', '', 'resolved', {'R': 'confirmed'}))
            self.assertEqual(row['criterion'], commit['bead'] + '.1')
            self.assertEqual({key: row[key] for key in commit}, commit)
        with self.assertRaisesRegex(ValueError, 'recheck'):
            self.decision(recheck=reviewed())
        with self.assertRaisesRegex(ValueError, 'first'):
            rules.decide('R', reviewed(name='recheck'))

    def test_repro_must_differ_at_start_and_match_own_and_later_green(self):
        self.assertEqual(rules.repro_gaps('R', self.first, self.plan, GRAFT, self.repros), [])
        for id_, commit, actual in [(F1, 'R', 'match'), (F1, 'G1', 'differ'), (F1, 'G2', 'differ'),
                                    (F2, 'R', 'match'), (F2, 'G1', 'match'), (F2, 'G2', 'no_build'), (F2, 'R', 'no_build')]:
            with self.subTest(id_=id_, commit=commit):
                bad = copy.deepcopy(self.repros)
                bad[id_][commit] = actual
                decision = self.decision(repros=bad, recheck=None)
                self.assertEqual((decision['outcome'], decision['candidate']), ('returned_to_planner', 'R'))
                gap, = decision['gaps']
                self.assertEqual((gap['id'], gap['requirement'], gap['commit'], gap['actual']),
                                 (id_, 'R2', commit, actual))
                self.assertTrue(all(f['reason'] == 'no_accepted_fix' for f in decision['findings']))
                carried = next(f['carried'] for f in decision['findings'] if f['id'] == id_)
                if commit == 'R' and actual == 'match':
                    self.assertNotIn('R', carried)
                if commit == 'G2':
                    self.assertEqual(carried['G2'], 'not_checked' if actual == 'no_build' else 'confirmed')
        bad = copy.deepcopy(self.repros)
        bad[F1].update(R='match', G2='differ')
        self.assertEqual(len(self.decision(repros=bad, recheck=None)['gaps']), 2)

    def test_merged_findings_still_need_individual_checks(self):
        first = reviewed(reported(), reported('F2', requirement='R3'))
        plan = checked(answer(assignment(), assignment(F2)), first)
        row = {'R': 'differ', 'G1': 'match'}
        args = dict(plan=plan, run=PASSED, graft=GRAFT[:1], recheck=reviewed(name='recheck'))
        fixed = rules.decide('R', first, **args, repros={F1: row, F2: row})
        self.assertEqual([f['state'] for f in fixed['findings']], ['fixed', 'fixed'])
        with self.assertRaisesRegex(rules.NoResult, 'repro'):
            rules.decide('R', first, **args, repros={F1: row})
        gap = rules.decide('R', first, **args, repros={F1: row, F2: dict(row, G1='differ')})
        self.assertEqual(gap['gaps'], [dict(id=F2, requirement='R3', commit='G1', actual='differ')])
        self.assertEqual(gap['outcome'], 'returned_to_planner')

    def test_missing_or_unlisted_repro_is_no_result_even_beside_a_gap(self):
        bad = copy.deepcopy(self.repros)
        bad[F1]['R'] = 'match'
        for other in [None, {**bad, F2: []}, {F1: bad[F1]}, {**bad, F2: {'G1': 'differ', 'G2': 'match'}},
                      {**bad, F2: dict(bad[F2], R='crash')}, {**bad, 'extra': bad[F1]}]:
            with self.assertRaisesRegex(rules.NoResult, 'repro'):
                self.decision(repros=other)
        for graft in [[], GRAFT[:1], GRAFT[::-1], [GRAFT[0], dict(GRAFT[1], fix_commit='G1')],
                      [GRAFT[0], dict(GRAFT[1], test_commit=None)]]:
            with self.assertRaisesRegex(ValueError, 'graft'):
                self.decision(graft=graft)

    def test_first_nonfixable_does_not_block_but_any_recheck_request_does(self):
        first = reviewed(reported(), reported('F2', None, severity='P0'))
        plan = checked(answer(assignment()), first)
        args = dict(plan=plan, run=PASSED, graft=GRAFT[:1], repros={F1: {'R': 'differ', 'G1': 'match'}})
        advisory = reviewed(reported(severity='P2'), name='recheck')
        decision = rules.decide('R', first, **args, recheck=advisory)
        self.assertEqual(decision['outcome'], 'fixed')
        self.assertEqual(decision['findings'][1]['carried'], {'R': 'not_checked', 'G1': 'not_checked'})
        self.assertEqual(decision['findings'][2]['state'], 'advisory')
        for result in (None, 'differ', 'no_build'):
            again = reviewed(reported(result=result, severity='P0', requirement='R3'), name='recheck')
            decision = rules.decide('R', first, **args, recheck=again)
            self.assertEqual((decision['outcome'], decision['candidate']), ('returned_to_planner', 'R'))
            gap, = decision['gaps']
            self.assertEqual((gap['id'], gap['requirement']), ('recheck/whole/F1', 'R3'))
            row = decision['findings'][-1]
            self.assertEqual((row['state'], row['reason'], row['defect']), ('declined', 'returned_to_planner', 'unresolved'))
            self.assertEqual(row['carried'], {'R': 'not_checked', 'G1': 'confirmed' if result == 'differ' else 'not_checked'})


if __name__ == '__main__':
    unittest.main()
