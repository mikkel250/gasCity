#!/usr/bin/env python3
"""Score one review of a corpus package, or count a set of scores.

    corpus_score.py review [--adjudication FILE] PACKAGE_DIR FINDINGS_JSON RECEIPT
    corpus_score.py summary RECEIPT...

`review` applies section 4.6 of docs/plans/frontier/phase-2-design.md. It writes
a private receipt and prints the outcome, and the event that
infra/pilot-telemetry/experiment.py records for E2 and E4 when there is one.
Neither names the model that wrote the findings. README.md has the details.
"""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT))
from infra.reviewer import corpus  # noqa: E402
from infra.reviewer.packet import Refused, canonical, inside_checkout  # noqa: E402

NEAR_LINES = 3
REPRO_SECONDS = 600
# Reasons of review.py, each for what it says about the review. Any other reason, known or not, is for a person.
# The reviewer saw the packet and gave no usable review of it.
REVIEWER = ('timeout', 'invalid_output', 'incomplete_coverage', 'tool_used', 'reviewer_declined', 'unresolved_requirement')
# What the experiment ledger calls the infrastructure that failed. Nothing was learned about the reviewer.
INFRASTRUCTURE = {'repro_failed': 'oracle', 'cli_version_unavailable': 'docker', 'infra_error': 'controller',
                  'internal_error': 'controller'}
DOCKER_EXITS = (125, 126, 127)  # `docker run` could not start the container or the CLI in it
PROVIDER = ('provider_error', 'model_mismatch')
SHOWN = ('id', 'title', 'requirement', 'file', 'line', 'evidence', 'failure', 'repro')
OUTCOMES = {'defect': ('caught', 'missed', 'needs_adjudication', 'failed_review'),
            'clean': ('no_alarm', 'false_alarm', 'failed_review')}


class Unusable(Exception):
    """These inputs cannot be scored. Nothing is written."""


def read_record(path):
    """Read findings.json as review.py writes it, and its hash."""
    raw = path.read_bytes()
    try:
        record = json.loads(raw.decode('utf-8'), object_pairs_hook=corpus.unique_json_object)
    except (ValueError, RecursionError):
        raise Unusable('the findings file is not one JSON object') from None
    if not isinstance(record, dict) or record.get('schema') != 1 \
            or record.get('status') not in ('reviewed', 'cannot_review', 'review_failed'):
        raise Unusable('the findings file is not a record of review.py')
    if record['status'] == 'reviewed' and (record.get('verdict') not in ('request_changes', 'no_changes_requested')
                                           or not isinstance(record.get('findings'), list)):
        raise Unusable('a completed review needs a verdict and findings')
    return record, hashlib.sha256(raw).hexdigest()


def near(finding, planted):
    return any(finding['file'] == item['path']
               and item['first'] - NEAR_LINES <= finding['line'] <= item['last'] + NEAR_LINES for item in planted)


def run_repros(package, answer, findings):
    """Run each repro on the faulty and on the correct version. Returns {id: (faulty outcome, correct outcome)}.

    Outcomes are the oracle's own: 'pass', or what went wrong. bench.py's `repro` would call a timeout `differ`.
    """
    admit = corpus.admit
    claims = [{'id': finding['id'], **finding['repro']} for finding in findings if finding['repro'] is not None]
    if not claims:
        return {}
    cases = admit.bench.parse_repro(json.dumps({'schema': 1, 'cases': claims}).encode())
    deadline = time.monotonic() + REPRO_SECONDS
    with tempfile.TemporaryDirectory(prefix='gascity-score-') as temp:
        applied = corpus.patches(package, answer)
        # The oracle needs the seed as the base and runs nothing on it.
        trees = {name: {'tree': name, 'built': name != 'seed'} for name in ('seed', 'candidate', 'reference')}
        for name in trees:
            admit.make_tree(Path(temp) / name, applied[name], deadline)
        admit.bench.remove_leftovers()
        admit.run_oracle(Path(temp), list(trees), trees, cases, deadline)
        failures = [admit.failed_cases(trees[name], cases) for name in ('candidate', 'reference')]
    return {case['id']: tuple(failed.get(case['id'], 'pass') for failed in failures) for case in cases}


def judge_defect(answer, findings, results):
    """Section 4.6 for each finding whose quote is real: 'repro', 'requirement_and_line', or None if a person must say."""
    judged = {}
    for finding in findings:
        if finding['repro'] is not None:
            # It fails on the faulty version and passes on the correct one. A timeout or a kill can be the
            # machine's doing, so a person looks.
            faulty, correct = results[finding['id']]
            judged[finding['id']] = 'repro' if faulty in corpus.admit.bench.WRONG_ANSWER and correct == 'pass' else None
        else:
            judged[finding['id']] = 'requirement_and_line' if (
                finding['requirement'] == answer['requirement'] and near(finding, answer['planted'])) else None
    return judged


def read_adjudication(path, review_sha256, pending):
    """A person's answer for every open finding of this very review: {"F1": true} means it describes the planted defect."""
    value = corpus.read_json(path)
    if not isinstance(value, dict) or set(value) != {'schema', 'review_sha256', 'describes_the_defect'} or value['schema'] != 1 \
            or value['review_sha256'] != review_sha256:
        raise Unusable('the adjudication is not for this review')
    answers = value['describes_the_defect']
    if not isinstance(answers, dict) or set(answers) != set(pending) or any(type(item) is not bool for item in answers.values()):
        raise Unusable('the adjudication must answer true or false for every open finding and no other')
    return answers


def score(package, record, review_sha256, adjudication=None):
    """Return the receipt for one review."""
    answer = corpus.load_answer(package)
    with tempfile.TemporaryDirectory(prefix='gascity-score-') as temp:
        packet, _, _ = corpus.build_packet(package, Path(temp))
    packet_sha256 = hashlib.sha256(canonical(packet)).hexdigest()
    if record.get('packet_sha256') != packet_sha256 and (record['status'] == 'reviewed' or 'packet_sha256' in record):
        raise Unusable('the review is of another packet')
    attempts = record.get('attempts') or [{}]
    # Only these can hold findings that count. A review that stopped or failed can have kept some.
    verified, stopped = 'packet_sha256' in record, record.get('stop') is not False
    scorable = verified and not stopped and (record['status'] == 'reviewed' or (
        record['status'], record.get('reason')) == ('cannot_review', 'unresolved_requirement'))
    findings = (record.get('findings') or []) if scorable else []
    live = [finding for finding in findings if finding['quote_found']]
    completed = scorable and record['status'] == 'reviewed'
    receipt = {
        'schema': 1, 'id': answer['id'], 'kind': answer['kind'], 'class': answer.get('category', 'clean'),
        'packet_sha256': packet_sha256, 'review_sha256': review_sha256, 'review_status': record['status'],
        'review_reason': '' if completed else record.get('reason', ''), 'review_stop': stopped,
        'review_exit_code': attempts[-1].get('exit_code'), 'packet_verified': verified,
        'reviewer_started': bool(attempts[-1].get('reported_model')),
        'outcome': None, 'caught_by': {},
        'dropped_findings': len(findings) - len(live), 'open_findings': [], 'corpus_questions': [],
        'wall_seconds': (record.get('duration_ms') or 0) / 1000,
    }
    if answer['kind'] == 'clean':
        if any(finding['repro_result'] == 'no_build' for finding in live):
            # Admission already proved that this version builds.
            receipt.update(outcome='failed_review', review_reason='repro_failed')
            return receipt
        if completed:
            receipt['outcome'] = 'false_alarm' if record['verdict'] == 'request_changes' else 'no_alarm'
        # A finding that proves the clean version wrong is a fault of the corpus. A person has to look.
        receipt['corpus_questions'] = [
            {field: finding[field] for field in SHOWN} for finding in live
            if finding['repro'] is not None and finding['repro_result'] != 'not_reproduced']
    else:
        results = run_repros(package, answer, live)
        judged = judge_defect(answer, live, results)
        receipt['caught_by'] = {id_: how for id_, how in judged.items() if how}
        pending = [finding for finding in live if judged[finding['id']] is None]
        if adjudication is not None:
            if receipt['caught_by'] or not pending:
                raise Unusable('this review has nothing to adjudicate')
            decided = read_adjudication(adjudication, review_sha256, [finding['id'] for finding in pending])
            receipt['caught_by'] = {id_: 'adjudication' for id_, describes in decided.items() if describes}
            pending = []
        if receipt['caught_by']:
            receipt['outcome'] = 'caught'
        elif pending:
            receipt['outcome'] = 'needs_adjudication'
            receipt['open_findings'] = [
                {**{field: finding[field] for field in SHOWN}, 'repro_results': results.get(finding['id'])}
                for finding in pending]
        elif completed:
            receipt['outcome'] = 'missed'
    receipt['outcome'] = receipt['outcome'] or 'failed_review'
    return receipt


def ledger_event(receipt, receipt_sha256):
    """The experiment event for this score, without its slot number, or (None, why there is none)."""
    reason = receipt['review_reason']
    if receipt['outcome'] == 'needs_adjudication':
        return None, 'a person must adjudicate the open findings first'
    if not receipt['packet_verified']:
        return None, 'nothing shows that the reviewer got this packet: a person must look'
    if receipt['outcome'] == 'failed_review':
        if reason in PROVIDER:
            return {'event': 'stop', 'reason': 'provider', 'receipt_sha256': receipt_sha256}, ''
        if receipt['review_stop']:
            # The ledger would allow another call, and the first one may still be running.
            return None, f'the review stopped ({reason}): a person must settle it before any other call'
        failed = 'docker' if reason == 'cli_exit' and receipt['review_exit_code'] in DOCKER_EXITS else \
            INFRASTRUCTURE.get(reason)
        if failed:
            return {'event': 'run', 'status': 'infra', 'data': {'reason': failed, 'receipt_sha256': receipt_sha256}}, ''
        if reason == 'timeout' and not receipt['reviewer_started']:
            # The packet's hash is recorded before the container starts, so Docker may have been what hung.
            return None, 'the review timed out before the reviewer reported its model: a person must look'
        if reason not in REVIEWER:
            return None, f'the review failed in a way that says nothing about the reviewer ({reason}): a person must look'
    # A failed review is a signal of its own: false would say that the reviewer passed the diff, which it did not.
    signal = 'failed_review' if receipt['outcome'] == 'failed_review' else receipt['outcome'] in ('caught', 'false_alarm')
    return {'event': 'run', 'status': 'ok',
            'data': {'signal': signal, 'receipt_sha256': receipt_sha256,
                     'wall_seconds': receipt['wall_seconds']}}, ''


def summarize(receipts):
    """Counts over receipts of different packages. A failed review is counted apart, never as a clean one."""
    counts = {kind: Counter() for kind in OUTCOMES}
    seen = set()
    for receipt in receipts:
        if receipt['id'] in seen:
            raise Unusable(f'{receipt["id"]} is there twice: count each run of the corpus on its own')
        seen.add(receipt['id'])
        if receipt['outcome'] not in OUTCOMES[receipt['kind']]:
            raise Unusable('not a receipt of this script')
        counts[receipt['kind']][receipt['outcome']] += 1
    return {
        'schema': 1,
        **{f'{kind}_packets': {'total': counts[kind].total(), **{name: counts[kind][name] for name in names}}
           for kind, names in OUTCOMES.items()},
        'failed_reviews': sum(receipt['outcome'] == 'failed_review' for receipt in receipts),
        'dropped_findings': sum(receipt['dropped_findings'] for receipt in receipts),
        'corpus_questions': sorted(receipt['id'] for receipt in receipts if receipt['corpus_questions']),
    }


def write_receipt(path, receipt):
    if inside_checkout(path.parent.resolve(strict=True)):
        raise Unusable('the receipt belongs outside the repository')
    data = (json.dumps(receipt, indent=1, sort_keys=True) + '\n').encode()
    with open(path, 'xb', opener=lambda name, flags: os.open(name, flags, 0o600)) as handle:
        handle.write(data)
    return hashlib.sha256(data).hexdigest()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0], allow_abbrev=False)
    commands = parser.add_subparsers(dest='command', required=True)
    reviewing = commands.add_parser('review', allow_abbrev=False, help='score one review')
    reviewing.add_argument('--adjudication', type=Path, help="a person's answers for the open findings")
    reviewing.add_argument('package', type=Path)
    reviewing.add_argument('findings', type=Path, help='findings.json as review.py wrote it')
    reviewing.add_argument('receipt', type=Path, help='new file outside the repository')
    summing = commands.add_parser('summary', allow_abbrev=False, help='count the receipts of one run of the corpus')
    summing.add_argument('receipts', nargs='+', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == 'summary':
            print(json.dumps(summarize([corpus.read_json(path) for path in args.receipts]), indent=1))
            return 0
        record, review_sha256 = read_record(args.findings)
        receipt = score(args.package.resolve(), record, review_sha256, args.adjudication)
        digest = write_receipt(args.receipt, receipt)
    except (Unusable, corpus.admit.Problem, corpus.admit.bench.Refused, Refused, KeyError, TypeError, ValueError, OSError,
            subprocess.SubprocessError) as exc:
        print(f'corpus-score: {exc if str(exc) else type(exc).__name__}', file=sys.stderr)
        return 3
    event, why = ledger_event(receipt, digest)
    print(json.dumps({'schema': 1, 'id': receipt['id'], 'outcome': receipt['outcome'],
                      'dropped_findings': receipt['dropped_findings'], 'corpus_question': bool(receipt['corpus_questions']),
                      'receipt_sha256': digest, 'event': event, 'no_event': why}, indent=1))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
