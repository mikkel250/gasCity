"""Pure P8 rules (docs/plans/frontier/review-fix-round.md, sections 2.2 and 3).

Callers bind receipts to inputs, validate runner records, run preflight in both
modes and verify the graft. NoResult means stop without closing the round;
ValueError from check_answer is the error to give the planner on its one retry.
The two records below are outputs, not model-supplied verdicts.
"""
from codecs import BOM_UTF8
from dataclasses import dataclass
import hashlib
import json
import re

from infra.planner import preflight
from infra.reviewer import packet
from infra.reviewer.findings import meets_request_bar


class NoResult(Exception):
    """The evidence is incomplete. This is not a negative result."""


@dataclass(frozen=True)
class Review:
    name: str
    usable: bool
    findings: list[dict]


@dataclass(frozen=True)
class FixPlan:
    triage: dict[str, dict]  # by round-wide finding ID
    plan: dict | None       # None only when all declined
    spec: bytes | None      # cut spec only for a ready plan


_PACKET_REFUSALS = (
    'invalid_spec', 'invalid_plan', 'unsupported_tree', 'no_change', 'binary_file', 'missing_test_file',
    'missing_read_file', 'gate_file', 'oracle_file', 'transcript', 'unclassified_content', 'unowned_change',
    'bead_without_change', 'packet_too_large',
)
_ENDS = ('gates_passed', 'blocked', 'capped', 'timeout')
_LINEAGE_REFUSALS = (
    'history_not_linear', 'commit_count', 'bead_out_of_order', 'test_commit_scope', 'implementation_scope',
    'tree_too_large', 'accepted_test_changed', 'red_failed', 'green_failed',
)


def has_result(step, reason, *, source='', attempts=0, detail='', exit_status=None, established=None):
    """Classify a completed try. Use runner status for a valid answer, reason otherwise.

    Source is 'packet' for packet refusals, 'collector', 'operator', 'verify'
    or 'lineage' for fix_run, empty otherwise. For 'verify', pass the `result` and
    `exit` of one refused commit in pilot-batch's verify-*.json, not the status of
    `pilot-run verify`, which is 3 for any refusal. For 'lineage', pass the
    validated verdict's reason and the tool's exit status.
    """
    if step == 'fix_run':
        if source == 'operator' and reason in ('infra', 'contaminated') and established in _ENDS:
            raise ValueError(f'collector established {established}; refusing operator end {reason}')
        if source == 'collector':
            return reason in _ENDS
        if source == 'verify':
            return type(exit_status) is int and exit_status == 10 and reason == 'quality'
        return source == 'lineage' and type(exit_status) is int and exit_status == 1 and reason in _LINEAGE_REFUSALS
    if source == 'packet' and step in ('review', 'recheck'):
        # packet.load also uses invalid_packet for an I/O failure.
        return reason in _PACKET_REFUSALS or (reason == 'invalid_packet' and detail not in ('', 'unreadable'))
    if source:
        return False
    retried = type(attempts) is int and attempts == 2
    if step in ('review', 'recheck'):
        return reason in ('reviewed', 'cannot_review', 'timeout', 'tool_used') or (
            reason in ('invalid_output', 'incomplete_coverage') and retried)
    if step == 'plan-fix':
        return reason in ('ready', 'blocked', 'all_declined', 'timeout', 'prompt_too_large') or (
            reason == 'invalid_plan' and retried)
    if step == 'repro':
        return reason in ('match', 'differ', 'no_build')
    return step == 'oracle' and reason in ('pass', 'fail')


def repro_results(exit_status, answer, ids):
    """Classify one parsed bench.py repro verdict, for either sandbox path."""
    if (type(exit_status) is int and isinstance(answer, dict)
            and type(answer.get('schema')) is int and answer['schema'] == 1):
        if exit_status == 1 and answer == {'schema': 1, 'result': 'fail', 'reason': 'build_failed'}:
            return dict.fromkeys(ids, 'no_build')
        results = answer.get('results')
        if (exit_status == 0 and set(answer) == {'schema', 'results'} and isinstance(results, dict)
                and set(results) == set(ids) and all(v in ('match', 'differ') for v in results.values())):
            return results
    raise NoResult('repro: no complete sandbox verdict')


def _encoded(value):
    return json.dumps(value).replace('{', r'\u007b').replace('}', r'\u007d')


def _criterion(repro):
    given = f'command {_encoded(repro["args"])} with standard input {_encoded(repro["stdin"])}'
    expect = (f'exit status {repro["exit"]}, standard output {_encoded(repro["stdout"])}, '
              f'standard error {_encoded(repro["stderr"])}')
    return given, expect


def _classify(finding, requirements):
    """First matching disposition rule; None means eligible for planner triage."""
    if not finding['quote_found']:
        return 'quote_not_in_packet'
    if ((finding['repro'] is None and finding['repro_result'] is not None)
            or (finding['repro'] is not None and not has_result('repro', finding['repro_result']))):
        raise NoResult(f'{finding["id"]}: inconsistent or missing repro result')
    if finding['repro_result'] == 'match':
        return 'not_reproduced'
    if not meets_request_bar(finding):
        return 'severity' if finding['severity'] in ('P2', 'P3') else 'low_confidence'
    if finding['review'] == 'recheck':
        return 'returned_to_planner'
    if finding['repro'] is None:
        return 'no_command'
    if finding['repro_result'] == 'no_build':
        return 'no_build'
    if finding['requirement'] not in requirements:
        return 'unknown_requirement'
    if any(len(field) > preflight.MAX_TEXT for field in _criterion(finding['repro'])):
        return 'repro_too_long'
    return None


def collect_review(name, packets, records, *, refusal=None, detail='') -> Review:
    """Combine validated findings.json records, one per expected packet bead ID (None for whole).

    For a builder refusal pass empty lists and its reason and detail instead.
    Findings have a qualified id, requests_changes, fixable and a reason, not a
    pending disposition. A recheck request always blocks; it never gets a bead.
    """
    if name not in ('first', 'recheck'):
        raise ValueError('invalid review name')
    step = 'review' if name == 'first' else name
    if refusal is not None:
        if packets or records or not has_result(step, refusal, source='packet', detail=detail):
            raise NoResult(f'packet: {refusal}')
        return Review(name, False, [])
    if name == 'recheck' and packets != [None]:
        raise ValueError('recheck needs one unsplit packet')
    if any('bead' not in record for record in records):
        raise NoResult('missing packet identity')
    by_bead = {record['bead']: record for record in records}
    if (not packets or len(by_bead) != len(records) or len(by_bead) != len(packets)
            or set(packets) != by_bead.keys() or (None in packets and len(packets) != 1)):
        raise NoResult('need one review per packet')
    usable, findings = True, {}
    for bead in packets:
        record = by_bead[bead]
        status, reason = record.get('status'), record.get('reason')
        if status == 'reviewed':
            if reason or not isinstance(record.get('findings'), list):
                raise NoResult(f'{step}: invalid reviewed record')
        elif status == 'cannot_review' and reason in ('reviewer_declined', 'unresolved_requirement', 'packet_too_large'):
            usable = False
        elif (status == 'review_failed' and reason not in ('reviewed', 'cannot_review')
              and has_result(step, reason, attempts=len(record.get('attempts', [])))):
            usable = False
        else:
            raise NoResult(f'{step}: {reason}')
        for item in record.get('findings', []):
            id_ = f'{name}/{bead or "whole"}/{item["id"]}'
            if id_ in findings:
                raise ValueError(f'duplicate finding {id_}')
            result = item['repro_result']
            result = {'reproduced': 'differ', 'not_reproduced': 'match'}.get(result, result)
            finding = dict(item, id=id_, review=name, repro_result=result)
            finding.pop('disposition', None)
            reason = _classify(finding, record['requirements'])
            requests = reason not in ('quote_not_in_packet', 'not_reproduced', 'severity', 'low_confidence')
            findings[id_] = dict(finding, requests_changes=requests, fixable=reason is None, reason=reason)
    return Review(name, usable, list(findings.values()))


def _closure(requirements, ids):
    pending, kept = list(ids), set()
    while pending:
        key = pending.pop()
        if key in kept:
            continue
        if key not in requirements:
            raise ValueError(f'unknown requirement {key}')
        kept.add(key)
        pending.extend(re.findall(r'\bR[0-9]+\b', requirements[key]))
    return [key for key in requirements if key in kept]


def cut_spec(spec: bytes, ids) -> bytes:
    """Keep the named requirements and their references; copy all other bytes verbatim."""
    requirements = preflight.spec_requirements(spec)
    kept = set(_closure(requirements, ids))
    if not kept:
        raise ValueError('empty cut spec')
    source = spec.decode('utf-8-sig')
    # The planner's match ends before the requirement's last line terminator.
    parts = [BOM_UTF8] if spec.startswith(BOM_UTF8) else []
    start = 0
    for match in preflight.REQUIREMENT.finditer(source):
        if match[1] not in kept:
            parts.append(source[start:match.start()].encode())
            start = match.end()
            if start < len(source):
                start += 2 if source[start] == '\r' else 1
    parts.append(source[start:].encode())
    return b''.join(parts)


def _triage(rows, fixable, spec, plan):
    triage, commands, assigned = {}, {}, {}
    for item in rows:
        declined = isinstance(item, dict) and 'declined' in item
        keys = ('declined', 'quote') if declined else ('bead', 'criterion')
        preflight.shape(item, 'triage item', ('finding', *keys))
        id_ = item['finding']
        if not isinstance(id_, str) or id_ not in fixable:
            raise ValueError(f'finding {id_!r} is not fixable')
        if id_ in triage:
            raise ValueError(f'duplicate finding {id_}')
        triage[id_] = item
        if declined:
            if item['declined'] not in ('spec_silent', 'spec_disagrees'):
                raise ValueError(f'{id_}: invalid decline reason')
            quote = item['quote']
            if not isinstance(quote, str) or not quote.strip() or quote not in spec:
                raise ValueError(f'{id_}: quote must be nonblank and in the spec')
            continue
        if plan is None:
            raise ValueError('null plan must decline every finding')
        key = (preflight.field_text(item['bead'], 'bead'), preflight.field_text(item['criterion'], 'criterion'))
        finding = fixable[id_]
        given, expect = _criterion(finding['repro'])
        if commands.setdefault(given, expect) != expect:
            raise ValueError(f'{id_}: conflicting results for the same command')
        group = assigned.setdefault(key, [])
        if group and group[0]['repro'] != finding['repro']:
            raise ValueError(f'{id_}: only identical repros may share a criterion')
        group.append(finding)
    if missing := fixable.keys() - triage.keys():
        raise ValueError('missing findings: ' + ', '.join(sorted(missing)))
    return triage, assigned


def _write_criteria(plan, requirements, assigned):
    beads, criteria = {}, {}
    for bead in preflight.array(plan['beads'], 'beads', minimum=1):
        id_ = preflight.add_bead(beads, bead)
        beads[id_] = bead
        preflight.check_bead_fields(bead, id_, requirements, [])
        for criterion in bead['criteria']:
            criteria[id_, criterion['id']] = criterion
    for (bead, criterion), group in assigned.items():
        if bead not in beads:
            raise ValueError(f'unknown bead {bead}')
        if (bead, criterion) not in criteria:
            raise ValueError(f'{bead}: unknown criterion {criterion}')
        given, expect = _criterion(group[0]['repro'])
        criteria[bead, criterion].update(given=given, expect=expect, requirements=[f['requirement'] for f in group])
    if unassigned := beads.keys() - {bead for bead, _ in assigned}:
        raise ValueError('no finding for ' + ', '.join(sorted(unassigned)))
    kept = set()
    for criterion in criteria.values():
        criterion['requirements'] = _closure(requirements, criterion['requirements'])
        kept.update(criterion['requirements'])
    plan['beads'] = [beads[id_] for id_ in preflight.ordered_ancestors(beads)]
    view = [{k: b[k] for k in ('id', 'title', 'criteria', 'files', 'test_files')} for b in plan['beads']]
    for bead in view:
        # Name the field: the planner has one retry, and the packet builder gives only a reason.
        id_ = bead['id']
        for file in preflight.array(bead['files'], f'{id_}: files'):
            preflight.shape(file, f'{id_}: files', ('path', 'action'))
            for key in ('path', 'action'):
                preflight.field_text(file[key], f'{id_}: files.{key}')
        preflight.texts(bead['test_files'], f'{id_}: test_files')
        fields = [(f'{id_}: title', bead['title'])]
        fields += [(f'{id_}: criterion {c["id"]} {key}', c[key]) for c in bead['criteria'] for key in ('given', 'expect')]
        for label, text in fields:
            if reason := packet.forbidden_content(text):
                raise ValueError(f'{label}: {reason}; write no JSON or Go literal such as []string{{"x"}}')
    if reason := packet.check_plan_text(json.dumps({'beads': view})):
        raise ValueError(f'packet refused plan text: {reason}')
    return kept


def check_answer(text: str, first: Review, spec: bytes, seed: str) -> FixPlan:
    """Check one planner answer and fill runner-owned fields. Ready plans still need both preflights."""
    def invalid(value):
        raise ValueError(f'invalid JSON constant: {value}')

    fixable = {f['id']: f for f in first.findings if f['fixable']}
    if not first.usable or not fixable:
        raise ValueError('no usable review with fixable findings')
    try:
        answer = json.loads(text, object_pairs_hook=preflight.unique_json_object, parse_constant=invalid)
    except RecursionError:
        raise ValueError('planner answer nested too deeply') from None
    preflight.shape(answer, 'answer', ('schema', 'triage', 'plan'))
    if type(answer['schema']) is not int or answer['schema'] != 1:
        raise ValueError('answer schema must be 1')
    rows = preflight.array(answer['triage'], 'triage')
    plan = answer['plan']
    requirements = preflight.spec_requirements(spec)
    if plan is not None:
        preflight.shape(plan, 'plan', ('schema', 'status', 'beads', 'questions', 'decisions'),
                        ('spec_sha256', 'base_commit'))
        if type(plan['schema']) is not int or plan['schema'] != 2:
            raise ValueError('plan schema must be 2')
        preflight.texts(plan['decisions'], 'decisions')
        questions = preflight.array(plan['questions'], 'questions')
        if plan['status'] == 'blocked':
            if rows or plan['beads'] != [] or not questions:
                raise ValueError('blocked plan needs questions, empty beads and empty triage')
            for question in questions:
                preflight.shape(question, 'question', ('requirements', 'question', 'choices'))
                preflight.requirement_ids(question['requirements'], 'question', requirements)
                preflight.field_text(question['question'], 'question')
                preflight.texts(question['choices'], 'question choices', minimum=1)
            plan.update(base_commit=seed, spec_sha256=hashlib.sha256(spec).hexdigest())
            return FixPlan({}, plan, None)
        if plan['status'] != 'ready' or questions:
            raise ValueError('expected ready status and no questions')
    triage, assigned = _triage(rows, fixable, spec.decode(), plan)
    if plan is None:
        return FixPlan(triage, None, None)
    cut = cut_spec(spec, _write_criteria(plan, requirements, assigned))
    plan.update(base_commit=seed, spec_sha256=hashlib.sha256(cut).hexdigest())
    return FixPlan(triage, plan, cut)


def defects_text(first: Review, plan: FixPlan) -> str:
    """Project only standing, non-declined requests into the recheck's defects.txt."""
    lines = []
    for finding in first.findings:
        if not finding['requests_changes'] or 'declined' in plan.triage.get(finding['id'], {}):
            continue
        lines.extend(f'{key} {_encoded(finding[key])}' for key in ('id', 'requirement', 'title'))
        lines.extend(f'{key} {_encoded(finding["failure"][key])}' for key in ('input', 'actual', 'expected'))
        if finding['repro'] is not None:
            lines.extend(_criterion(finding['repro']))
        lines.append('')
    return '\n'.join(lines)


def repro_gaps(original: str, first: Review, plan: FixPlan, graft: list[dict], repros: dict) -> list[dict]:
    """Check every assigned ID at R and each green commit before permitting a recheck.

    It must differ at R and where its bead starts, and match from its own green commit on.

    graft lists {bead, test_commit, fix_commit} in order. repros maps finding
    ID to {commit: match|differ|no_build}. A gap is a result; a missing cell isn't.
    """
    beads = [entry['bead'] for entry in graft]
    commits = [original, *(entry['fix_commit'] for entry in graft)]
    chain = commits + [entry.get('test_commit') for entry in graft]
    if (beads != [b['id'] for b in plan.plan['beads']] or not all(chain) or len(set(chain)) != len(chain)):
        raise ValueError('graft must give distinct commits in plan order')
    assigned = {key: item['bead'] for key, item in plan.triage.items() if 'bead' in item}
    if not isinstance(repros, dict) or repros.keys() != assigned.keys():
        raise NoResult('need repro results for exactly the assigned findings')
    requirements = {f['id']: f['requirement'] for f in first.findings}
    gaps = []
    for id_, bead in assigned.items():
        row = repros[id_]
        if not isinstance(row, dict) or row.keys() != set(commits):
            raise NoResult(f'{id_}: need a repro result for each commit')
        start = beads.index(bead)
        for index, commit in enumerate(commits):
            actual = row[commit]
            if not has_result('repro', actual):
                raise NoResult(f'{id_}: no repro result at {commit}: {actual}')
            if actual == 'no_build' or (index in (0, start) and actual != 'differ') or (index > start and actual != 'match'):
                gaps.append(dict(id=id_, requirement=requirements[id_], commit=commit, actual=actual))
    return gaps


def _disposition(finding, outcome, triage, original, graft, repros):
    id_, review, reason = finding['id'], finding['review'], finding['reason']
    row = dict(id=id_, review=review, requirement=finding['requirement'], carried={})
    state, defect = 'declined', 'unresolved'
    if reason == 'quote_not_in_packet':
        defect = 'unsupported'
    elif reason == 'not_reproduced':
        state, defect = 'advisory', 'rejected'
    elif reason in ('severity', 'low_confidence'):
        state = 'advisory'
    elif reason is None:
        item = triage.get(id_, {})
        if 'declined' in item:
            reason, defect = item['declined'], 'rejected'
            row['quote'] = item['quote']
        elif outcome == 'fixed':
            state, reason, defect = 'fixed', '', 'resolved'
            commit = next(entry for entry in graft if entry['bead'] == item['bead'])
            row.update(bead=item['bead'], criterion=item['criterion'], test_commit=commit['test_commit'],
                       fix_commit=commit['fix_commit'])
        else:
            reason = 'no_accepted_fix'
    if defect in ('resolved', 'unresolved'):
        observations = {original: finding['repro_result'] if review == 'first' else None}
        if graft:
            candidate = graft[-1]['fix_commit']
            if review == 'recheck':
                observations[candidate] = finding['repro_result']
            elif id_ in repros:
                # The check repeats R; record what it actually observed there.
                observations = {commit: repros[id_][commit] for commit in (original, candidate)}
            else:
                observations[candidate] = None
        row['carried'] = {commit: 'confirmed' if result == 'differ' else 'not_checked'
                          for commit, result in observations.items() if result != 'match'}
    return dict(row, state=state, reason=reason, defect=defect)


def decide(original: str, first: Review, *, plan=None, run=None, graft=(), repros=None, recheck=None) -> dict:
    """Return outcome, counting candidate, gaps and final dispositions, or raise NoResult.

    plan is a checked FixPlan or a failure dict (reason, attempts); run is a
    dict of has_result('fix_run', ...) arguments. Stop at the first deciding row.
    """
    if first.name != 'first' or (recheck is not None and recheck.name != 'recheck'):
        raise ValueError('expected first review then recheck')
    triage, gaps, checked_graft = {}, [], ()
    findings = first.findings
    if not first.usable:
        outcome = 'unreviewed'
    elif not any(f['fixable'] for f in first.findings):
        outcome = 'nothing_to_fix'
    elif not isinstance(plan, FixPlan):
        if (not plan or plan['reason'] not in ('timeout', 'prompt_too_large', 'invalid_plan')
                or not has_result('plan-fix', **plan)):
            raise NoResult(f'plan-fix: {plan and plan["reason"]}')
        outcome = 'plan_failed'
    elif plan.plan is not None and plan.plan['status'] == 'blocked':
        outcome = 'plan_failed'
    elif plan.plan is None:
        triage, outcome = plan.triage, 'all_declined'
    elif not run or not has_result('fix_run', **run):
        raise NoResult(f'fix_run: {run and run["reason"]}')
    elif run['reason'] != 'gates_passed':
        triage, outcome = plan.triage, 'fix_failed'
    else:
        triage, checked_graft = plan.triage, graft
        gaps = repro_gaps(original, first, plan, graft, repros)
        if gaps:
            outcome = 'returned_to_planner'
        elif recheck is None:
            raise NoResult('missing recheck')
        else:
            findings = findings + recheck.findings
            gaps = [dict(id=f['id'], requirement=f['requirement']) for f in recheck.findings if f['requests_changes']]
            if gaps:
                outcome = 'returned_to_planner'
            else:
                outcome = 'fixed' if recheck.usable else 'recheck_failed'
    return {'outcome': outcome, 'candidate': graft[-1]['fix_commit'] if outcome == 'fixed' else original,
            'gaps': gaps, 'findings': [_disposition(f, outcome, triage, original, checked_graft, repros)
                                      for f in findings]}
