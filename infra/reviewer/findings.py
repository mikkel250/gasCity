"""Validate a reviewer's output and compute the verdict.

The model reports; this module decides. See section 4.4 of
docs/plans/frontier/phase-2-design.md for the order of the steps.
"""
import json
from pathlib import Path
import sys

if not __package__:  # imported by a script that was run with -I
    sys.path.append(str(Path(__file__).resolve().parents[2]))
from infra.planner.preflight import unique_json_object  # noqa: E402
from infra.reviewer.packet import packet_text  # noqa: E402
from infra.reviewer.repro import SandboxError  # noqa: E402

MAX_FINDINGS = 8
SCHEMA_TEXT = Path(__file__).with_name('findings-schema-v1.txt').read_text(encoding='utf-8')
TOP_FIELDS = {'schema', 'status', 'status_reason', 'coverage', 'findings'}
COVERAGE_FIELDS = {'requirement', 'result', 'code', 'test'}
FINDING_FIELDS = {'id', 'title', 'severity', 'confidence', 'requirement', 'file', 'line', 'evidence',
                  'failure', 'repro', 'fix_complexity', 'specific_fix'}
EVIDENCE_FIELDS = {'source', 'file', 'quote'}
FAILURE_FIELDS = {'input', 'actual', 'expected'}
REPRO_FIELDS = {'args', 'stdin', 'exit', 'stdout', 'stderr'}
COVERAGE_RESULTS = ('met', 'not_met', 'not_shown')
SEVERITIES = ('P0', 'P1', 'P2', 'P3')
CONFIDENCES = (50, 75, 100)
EVIDENCE_SOURCES = ('diff', 'code', 'test', 'spec', 'plan')
FIX_COMPLEXITIES = ('Routine', 'Complex', 'Difficult')
# The oracle's limits for one case.
REPRO_MAX_ARGS = 16
REPRO_ARG_BYTES = 1024
REPRO_STREAM_BYTES = 64 * 1024


class InvalidOutput(Exception):
    """The reviewer's output cannot be used. This is a failed review, never a clean one."""

    def __init__(self, reason, detail=''):
        super().__init__(reason, detail)
        self.reason = reason
        self.detail = detail


class ReproFailed(Exception):
    """The sandbox gave no answer, so no verdict can be computed."""


def _bad(detail):
    raise InvalidOutput('invalid_output', detail)


def _object(value, fields, label):
    if not isinstance(value, dict) or set(value) != fields:
        _bad(f'{label} must have exactly the fields {" ".join(sorted(fields))}')
    return value


def _text(value, label, *, blank=True):
    if not isinstance(value, str) or not (blank or value.strip()):
        _bad(f'{label} must be a {"" if blank else "nonblank "}string')
    return value


def _choice(value, choices, label):
    # Type first: True == 1 and 50.0 == 50 must not pass as a listed value.
    if type(value) not in {type(choice) for choice in choices} or value not in choices:
        _bad(f'{label} must be one of {" ".join(map(str, choices))}')
    return value


def _repro(value, label):
    if value is None:
        return
    _object(value, REPRO_FIELDS, label)
    args = value['args']
    if (not isinstance(args, list) or len(args) > REPRO_MAX_ARGS
            or any(not isinstance(arg, str) or '\0' in arg or len(arg.encode('utf-8', 'replace')) > REPRO_ARG_BYTES
                   for arg in args)):
        _bad(f'{label} args are not valid command-line arguments')
    if type(value['exit']) is not int or not 0 <= value['exit'] <= 255:
        _bad(f'{label} exit must be an exit status')
    for stream in ('stdin', 'stdout', 'stderr'):
        if len(_text(value[stream], f'{label} {stream}').encode('utf-8', 'replace')) > REPRO_STREAM_BYTES:
            _bad(f'{label} {stream} is too large')


def parse(text):
    """Parse and validate the model's answer: one JSON object, no unknown fields."""
    def constant(name):
        raise ValueError(name)

    try:
        output = json.loads(text, object_pairs_hook=unique_json_object, parse_constant=constant)
    except (ValueError, RecursionError):
        _bad('not one JSON object')
    _object(output, TOP_FIELDS, 'output')
    _choice(output['schema'], (1,), 'schema')
    status = _choice(output['status'], ('reviewed', 'cannot_review'), 'status')
    reason = _text(output['status_reason'], 'status_reason')
    if (status == 'reviewed') != (not reason.strip()):
        _bad('status_reason must be empty when reviewed and given otherwise')
    if not isinstance(output['coverage'], list) or not isinstance(output['findings'], list):
        _bad('coverage and findings must be lists')
    for index, item in enumerate(output['coverage']):
        label = f'coverage[{index}]'
        _object(item, COVERAGE_FIELDS, label)
        _text(item['requirement'], f'{label} requirement', blank=False)
        _choice(item['result'], COVERAGE_RESULTS, f'{label} result')
        _text(item['code'], f'{label} code')
        _text(item['test'], f'{label} test')
    if len(output['findings']) > MAX_FINDINGS:
        _bad(f'more than {MAX_FINDINGS} findings')
    ids = set()
    for index, finding in enumerate(output['findings']):
        label = f'findings[{index}]'
        _object(finding, FINDING_FIELDS, label)
        if _text(finding['id'], f'{label} id', blank=False) in ids:
            _bad(f'{label} id is repeated')
        ids.add(finding['id'])
        for field in ('title', 'requirement', 'file'):
            _text(finding[field], f'{label} {field}', blank=False)
        _text(finding['specific_fix'], f'{label} specific_fix')
        _choice(finding['severity'], SEVERITIES, f'{label} severity')
        _choice(finding['confidence'], CONFIDENCES, f'{label} confidence')
        _choice(finding['fix_complexity'], FIX_COMPLEXITIES, f'{label} fix_complexity')
        if type(finding['line']) is not int or finding['line'] < 1:
            _bad(f'{label} line must be a positive integer')
        evidence = _object(finding['evidence'], EVIDENCE_FIELDS, f'{label} evidence')
        _choice(evidence['source'], EVIDENCE_SOURCES, f'{label} evidence source')
        _text(evidence['file'], f'{label} evidence file')
        _text(evidence['quote'], f'{label} evidence quote')
        for field, value in _object(finding['failure'], FAILURE_FIELDS, f'{label} failure').items():
            _text(value, f'{label} failure {field}')
        _repro(finding['repro'], f'{label} repro')
    return output


def check_coverage(output, requirements):
    """Every requirement of the packet exactly once, and nothing else."""
    listed = [item['requirement'] for item in output['coverage']]
    if sorted(listed) != sorted(requirements):
        missing = sorted(set(requirements) - set(listed))
        raise InvalidOutput('incomplete_coverage',
                            'missing ' + ' '.join(missing) if missing else 'a requirement is repeated or unknown')


def meets_request_bar(finding):
    """Whether a finding that stands asks for changes. The fix round uses the same rule."""
    return finding['severity'] == 'P0' or (finding['severity'] == 'P1' and finding['confidence'] >= 75)


def post_process(output, packet, sandbox):
    """Apply steps 3 to 7 to a validated output with complete coverage.

    The verdict is None when nothing requests changes but either all requirements
    are "not_shown" or a requirement is "not_met" with no standing finding.

    `sandbox` follows repro.py, or is None when no sandbox is configured; a
    repro is then recorded as not run and the finding stands on its quote.
    """
    findings, standing = [], set()
    for reported in output['findings']:
        finding = dict(reported)
        evidence = finding['evidence']
        text = packet_text(packet, evidence['source'], evidence['file'])
        # An empty quote is a substring of everything and shows nothing.
        finding['quote_found'] = bool(evidence['quote'].strip()) and text is not None and evidence['quote'] in text
        finding['repro_result'] = None
        findings.append(finding)
    cases = [{'id': finding['id'], **finding['repro']} for finding in findings
             if finding['quote_found'] and finding['repro'] is not None]
    if cases and sandbox is not None:
        try:
            results = sandbox(cases)
        except SandboxError as exc:
            raise ReproFailed(str(exc)) from None
    for finding in findings:
        if finding['quote_found'] and finding['repro'] is not None:
            if sandbox is None:
                finding['repro_result'] = 'not_run'
            else:
                # Matching the stated expectation means the claimed failure did not happen.
                outcomes = {'match': 'not_reproduced', 'differ': 'reproduced', 'no_build': 'no_build'}
                finding['repro_result'] = outcomes[results[finding['id']]]
        finding['fix_complexity_reported'] = finding['fix_complexity']
        if finding['fix_complexity'] == 'Routine' and not finding['specific_fix'].strip():
            finding['fix_complexity'] = 'Complex'
        stands = finding['quote_found'] and finding['repro_result'] != 'not_reproduced'
        if stands:
            standing.add(finding['requirement'])
        finding['requests_changes'] = stands and meets_request_bar(finding)
        if not finding['quote_found']:
            disposition = {'state': 'declined', 'reason': 'quote_not_in_packet'}
        elif finding['repro_result'] == 'not_reproduced':
            disposition = {'state': 'advisory', 'reason': 'not_reproduced'}
        elif finding['severity'] in ('P2', 'P3'):
            disposition = {'state': 'advisory', 'reason': 'severity'}
        else:
            # P0 and P1 wait for the fix round, which records the final state.
            disposition = {'state': 'pending', 'reason': ''}
        finding['disposition'] = disposition
    coverage = output['coverage']
    if all(item['result'] == 'not_shown' for item in coverage):
        unresolved = [item['requirement'] for item in coverage]
    else:
        unresolved = [item['requirement'] for item in coverage
                      if item['result'] == 'not_met' and item['requirement'] not in standing]
    if any(f['requests_changes'] for f in findings):
        verdict = 'request_changes'
    else:
        verdict = None if unresolved else 'no_changes_requested'
    return {
        'verdict': verdict,
        'unresolved_requirements': unresolved,
        'coverage': coverage,
        'findings': findings,
        'counts': {
            'reported': len(findings),
            'dropped_quote': sum(not f['quote_found'] for f in findings),
            'reproduced': sum(f['repro_result'] == 'reproduced' for f in findings),
            'not_reproduced': sum(f['repro_result'] == 'not_reproduced' for f in findings),
            'repro_not_run': sum(f['repro_result'] == 'not_run' for f in findings),
            'requests_changes': sum(f['requests_changes'] for f in findings),
        },
    }
