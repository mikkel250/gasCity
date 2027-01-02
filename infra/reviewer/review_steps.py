"""Host steps 6, 7 and 9. The caller supplies lineage-passed runs and a fresh try directory."""
import json
import subprocess

from infra.lineage import catalog as lineage
from infra.planner import preflight, runner
from infra.reviewer import calls, findings, fix_planner, fix_round, packet, repro, review as reviewer


# A missing result is not a negative review. The operator owns containment and retry.
_ERRORS = (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, RecursionError,
           lineage.Refused, runner.Refused, calls.Failed, fix_round.NoResult, repro.SandboxError,
           findings.InvalidOutput)


def _output(path):
    if not path.exists():
        return reviewer.new_output_directory(path)
    if path.is_symlink() or packet.inside_checkout(path.resolve()) or any(path.iterdir()):
        raise calls.Failed('invalid_arguments')
    path.chmod(0o700)
    return path.resolve()


def _json(path):
    return json.loads(path.read_bytes(), object_pairs_hook=preflight.unique_json_object)


def _hash(path):
    return calls.digest(path.read_bytes())


def _inputs(bundle, spec, plan):
    return dict(bundle_sha256=_hash(bundle), spec_sha256=_hash(spec), plan_sha256=_hash(plan))


def _error(exc):
    reason = 'repro_failed' if isinstance(exc, repro.SandboxError) else getattr(exc, 'reason', 'infra_error')
    return dict(outcome='no_result', reason=reason)


def _finish(output, receipt, outcome, reason='', **fields):
    receipt['outcome'] = outcome
    if reason:  # Keep refusal details for resume, without changing the publisher's passing schema.
        receipt.update(reason=reason, **fields)
    try:
        calls.publish(output / 'outcome.json', receipt)
    except OSError as exc:
        return _error(exc)
    return dict(outcome=outcome, reason=reason, **fields)


def _repo(output, bundle, base, candidate, digest):
    if not all(runner.COMMIT.fullmatch(sha) for sha in (base, candidate)):
        raise calls.Failed('invalid_sha')
    data = bundle.read_bytes()
    if calls.digest(data) != digest:
        raise calls.Failed('bundle_mismatch')
    # As at lineage, never give the worker's bundle directly to host Git.
    repo = output / 'repo.git'
    lineage.import_bundle(data, repo)
    return repo, lineage.linear_history(repo, base, candidate)


def _packets(output, repo, base, candidate, spec, plan, bundle, receipt, *, name, image, login_volume, model, timeout):
    runner.export_commit(repo, base, output / 'base')
    runner.export_commit(repo, candidate, output / 'candidate')
    built = packet.build(spec, plan, output / 'base', output / 'candidate')
    beads = [item['bead'] for item in built]
    if name == 'recheck' and beads != [None]:
        raise packet.CannotReview('packet_too_large')
    entries = receipt['recheck'] if name == 'recheck' else receipt['packets']
    if name == 'first':
        expected = [None] if beads == [None] else [b['id'] for b in _json(plan)['beads']]
        receipt['packets_expected'] = len(expected)
        if beads != expected:
            raise calls.Failed('missing_packet')
    directory = output / 'packets'
    summary = packet.write_packets(directory, built)
    records = []
    for item, saved in zip(built, summary, strict=True):
        key = item['bead'] or 'whole'
        record, path = reviewer.run([
            '--model', model, '--reported-model', 'Auto' if model == 'auto' else model, '--image', image,
            *(['--login-volume', login_volume] if login_volume is not None else []),
            '--timeout', str(timeout), '--repro-command', json.dumps(repro.bench_command(bundle, base, candidate)),
            '--output', str(output / key), str(directory / saved['path']),
        ])
        reason = record['reason'] or record['status']
        if path is None:
            raise calls.Failed(reason)
        raw = (path / 'findings.json').read_bytes()
        digest = calls.digest(packet.canonical(item))
        if (json.loads(raw) != record or record.get('packet_sha256') != digest or record['bead'] != item['bead']
                or record['requirements'] != item['requirements']):
            raise calls.Failed('review_mismatch')
        entries.append(dict(name=key, packet_sha256=digest, findings_sha256=calls.digest(raw),
                            status=record['status'], verdict=record['verdict']))
        if record['stop'] or (record['status'] == 'review_failed' and not fix_round.has_result(
                'review', reason, attempts=len(record['attempts']))):
            raise calls.Failed(reason)
        if record['status'] == 'reviewed':
            findings.check_coverage(record, item['requirements'])
            if name == 'first' and record['unresolved_requirements']:
                raise packet.CannotReview('unresolved_requirement')
        records.append(record)
        if len(records) < len(beads):
            # A later provider error must not turn a decisive refusal into a retry.
            partial = fix_round.collect_review(name, [item['bead']], [record])
            if not partial.usable:
                if record['status'] == 'cannot_review':
                    raise packet.CannotReview(reason)
                raise packet.Refused(reason)
            if _requests(partial)[0] == 'needs_person':
                return partial
    collected = fix_round.collect_review(name, beads, records)
    if not collected.usable:
        failed = next(record for record in records if record['status'] != 'reviewed')
        if failed['status'] == 'cannot_review':
            raise packet.CannotReview(failed['reason'])
        raise packet.Refused(failed['reason'])
    for record in records:
        requested = any(f['requests_changes'] for f in record['findings'])
        verdict = 'request_changes' if requested else 'no_changes_requested'
        if record['verdict'] != verdict:
            raise calls.Failed('review_mismatch')
    if any(f['requests_changes'] for f in collected.findings) != any(
            entry['verdict'] == 'request_changes' for entry in entries):
        raise calls.Failed('review_mismatch')
    return collected


def _requests(first):
    if not first.usable:
        raise calls.Failed('invalid_review')
    for finding in first.findings:
        if finding['repro_result'] == 'no_build':
            return 'needs_person', 'no_build'
        if finding['requests_changes'] and not finding['fixable']:
            return 'needs_person', finding['reason']
    return ('fix_needed' if any(f['fixable'] for f in first.findings) else 'clean'), ''


def _counts(rows):
    return {state: sum(row['state'] == state for row in rows) for state in ('fixed', 'advisory', 'declined')}


def review(bundle, base, candidate, spec, plan, output, *, run, image, login_volume, model='auto', timeout=900):
    """Review B to R. Only clean passes directly; only fix_needed permits planning."""
    try:
        output = _output(output)
        receipt = dict(schema=1, run=run, base=base, candidate=candidate, **_inputs(bundle, spec, plan),
                       packets=[], packets_expected=0, fix=None, counts=_counts([]))
    except _ERRORS as exc:
        return _error(exc)
    try:
        if _json(plan)['base_commit'] != base:
            raise calls.Failed('plan_mismatch')
        repo, _ = _repo(output, bundle, base, candidate, receipt['bundle_sha256'])
        first = _packets(output, repo, base, candidate, spec, plan, bundle, receipt, name='first',
                         image=image, login_volume=login_volume, model=model, timeout=timeout)
        outcome, reason = _requests(first)
        if outcome == 'clean':
            receipt['counts'] = _counts(fix_round.decide(candidate, first)['findings'])
    except packet.Refused as exc:
        outcome = 'cannot_review' if isinstance(exc, packet.CannotReview) else 'review_failed'
        reason = exc.reason
    except _ERRORS as exc:
        return _finish(output, receipt, **_error(exc))
    return _finish(output, receipt, outcome, reason)


def _first(review_dir, bundle, spec):
    receipt = _json(review_dir / 'outcome.json')
    if (receipt['outcome'] != 'fix_needed' or receipt['bundle_sha256'] != _hash(bundle)
            or receipt['spec_sha256'] != _hash(spec) or len(receipt['packets']) != receipt['packets_expected']):
        raise calls.Failed('invalid_review')
    beads, records = [], []
    for entry in receipt['packets']:
        name = entry['name']
        if name != 'whole' and not preflight.BEAD_ID.fullmatch(name):
            raise calls.Failed('invalid_review')
        raw = (review_dir / name / 'findings.json').read_bytes()
        record = json.loads(raw)
        if (calls.digest(raw) != entry['findings_sha256'] or record['packet_sha256'] != entry['packet_sha256']
                or record['status'] != 'reviewed' or record['verdict'] != entry['verdict']):
            raise calls.Failed('review_mismatch')
        if record['unresolved_requirements']:
            raise calls.Failed('invalid_review')
        beads.append(None if name == 'whole' else name)
        records.append(record)
    first = fix_round.collect_review('first', beads, records)
    if _requests(first)[0] != 'fix_needed':
        raise calls.Failed('invalid_review')
    return receipt, first


def plan_fix(review_dir, bundle, spec, output, *, image, login_volume, model='auto', timeout=900):
    """Plan one fix from a complete, actionable first review. Only ready has run inputs."""
    record = {'attempts': []}
    try:
        output = _output(output)
        receipt, first = _first(review_dir, bundle, spec)
        repo, _ = _repo(output, bundle, receipt['base'], receipt['candidate'], receipt['bundle_sha256'])
        result = fix_planner.plan(first, spec.read_bytes(), repo, receipt['candidate'], output, record,
                                  image=image, login_volume=login_volume, expected_model=model, timeout=timeout)
        if result.plan is None:
            answer = dict(outcome='all_declined', reason='all_declined')
        elif result.spec is None:
            answer = dict(outcome='fix_plan_failed', reason='blocked', questions=result.plan['questions'])
        else:
            record.update(review_sha256=_hash(review_dir / 'outcome.json'), plan_sha256=_hash(output / 'plan.json'),
                          triage_sha256=_hash(output / 'triage.json'))
            answer = dict(outcome='ready', reason='', seed=record['seed'], bundle=str(output / 'seed.bundle'),
                          spec=str(output / 'spec.md'), plan=str(output / 'plan.json'))
    except _ERRORS as exc:
        answer = _error(exc)
        if fix_round.has_result('plan-fix', answer['reason'], attempts=len(record['attempts'])):
            answer['outcome'] = 'fix_plan_failed'
    if record.get('image'):
        try:
            calls.publish(output / 'planner-run.json', dict(record, **answer))
        except OSError as exc:
            return _error(exc)
    return answer


def _repros(bundle, base, original, fix_bundle, seed, graft, first, plan):
    assigned = [f for f in first.findings if 'bead' in plan.triage.get(f['id'], {})]
    cases = [dict(id=f['id'], **f['repro']) for f in assigned]
    answers = {case['id']: {} for case in cases}
    commits = [(bundle, base, original)] + [(fix_bundle, seed, bead['fix_commit']) for bead in graft]
    for source, start, commit in commits:
        run = repro.command_sandbox(repro.bench_command(source, start, commit))
        for key, result in run(cases).items():
            answers[key][commit] = result
    return answers


def recheck(review_dir, fix_dir, bundle, spec, fix_bundle, candidate, output, *, run, image, login_volume,
            model='auto', timeout=900):
    """Reproduce at R and each green, then review S to F against the original spec."""
    try:
        output = _output(output)
        receipt, first = _first(review_dir, bundle, spec)
        original = receipt['candidate']
        record = _json(fix_dir / 'planner-run.json')
        plan_path, cut, triage = (fix_dir / name for name in ('plan.json', 'spec.md', 'triage.json'))
        plan = fix_round.FixPlan(_json(triage), _json(plan_path), cut.read_bytes())
        seed = plan.plan['base_commit']
        if (record['outcome'] != 'ready' or record['review_sha256'] != _hash(review_dir / 'outcome.json')
                or record['plan_sha256'] != _hash(plan_path) or record['triage_sha256'] != _hash(triage)
                or plan.plan['spec_sha256'] != _hash(cut) or seed != record['seed']):
            raise calls.Failed('fix_plan_mismatch')
        fix = receipt['fix'] = dict(run=run, seed=seed, candidate=candidate, **_inputs(fix_bundle, cut, plan_path),
                                     recheck=[], recheck_expected=1)
    except _ERRORS as exc:
        return _error(exc)
    try:
        repo, commits = _repo(output, fix_bundle, seed, candidate, fix['bundle_sha256'])
        graft = [dict(bead=bead['id'], test_commit=test, fix_commit=green)
                 for bead, test, green in zip(plan.plan['beads'], commits[::2], commits[1::2], strict=True)]
        answers = _repros(bundle, receipt['base'], original, fix_bundle, seed, graft, first, plan)
        calls.publish(output / 'repros.json', answers)
        checked = None
        if not fix_round.repro_gaps(original, first, plan, graft, answers):
            view = output / 'recheck-plan.json'
            calls.publish(view, dict(plan.plan, spec_sha256=receipt['spec_sha256']))
            checked = _packets(output, repo, seed, candidate, spec, view, fix_bundle, fix, name='recheck',
                               image=image, login_volume=login_volume, model=model, timeout=timeout)
            if any(f['repro_result'] == 'no_build' for f in checked.findings):
                raise packet.CannotReview('no_build')
        decision = fix_round.decide(original, first, plan=plan, run=dict(source='collector', reason='gates_passed'),
                                    graft=graft, repros=answers, recheck=checked)
        calls.publish(output / 'decision.json', decision)
        receipt['counts'] = _counts(decision['findings'])
        reason = '' if decision['outcome'] == 'fixed' else ('repro_gaps' if checked is None else 'request_changes')
        return _finish(output, receipt, decision['outcome'], reason, gaps=decision['gaps'])
    except packet.Refused as exc:
        return _finish(output, receipt, 'recheck_failed', exc.reason)
    except _ERRORS as exc:
        return _finish(output, receipt, **_error(exc))
