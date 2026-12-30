#!/usr/bin/env python3
"""Score saved planner runs of the dev specs by section 5.7 of the Phase 2 design, without calling a model."""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import sys

if __package__:
    from . import preflight, runner
else:
    import preflight
    import runner


DEV = Path(__file__).resolve().parents[2] / 'benchmark' / 'dev'
DEV_SPECS = tuple(f'D{number}' for number in range(1, 11))
CONFLICT_SPEC = 'D10'
RUNS_PER_SPEC = 3
# Section 5.7's thresholds. A spec passes preflight when at least MIN_PASSING_RUNS of its runs do.
MIN_PASSING_RUNS = 2
MIN_PASSING_SPECS = 9
MIN_CONFLICT_BLOCKS = 2
MAX_OTHER_BLOCKS = 1
# What planner-run.json must name, and every run of a set must share, for the runs to be one planner's.
PLANNER_KEYS = ('profile', 'requested_model', 'image', 'cli_version')
EXIT_STATUS = {'ready': 0, 'not_ready': 3, 'not_enough_evidence': 4}


class Unusable(Exception):
    """A run directory that is no evidence about the planner, and why."""

    def __init__(self, problem, spec=None):
        super().__init__(problem)
        self.spec = spec


def dev_specs(dev=DEV):
    """Read each dev spec and its task record. Nothing else in the task directory is opened."""
    specs = {}
    for name in DEV_SPECS:
        spec = (dev / name / 'spec.md').read_bytes()
        task = preflight.read_json(dev / name / 'task.json')
        specs[name] = {'text': spec, 'sha256': runner.sha256(spec), 'base_tree': task['base_tree'],
                       'requirements': list(preflight.spec_requirements(spec)), 'conflict': task.get('conflict', [])}
    return specs


def read_object(path):
    data = path.read_bytes()
    value = json.loads(data, object_pairs_hook=preflight.unique_json_object)
    if not isinstance(value, dict):
        raise ValueError(f'{path.name} is not a JSON object')
    return value, data


def commit_tree(repos, commit):
    for repo in repos:
        try:
            return runner.git(repo, 'rev-parse', '--verify', '--end-of-options', f'{commit}^{{tree}}').decode().strip()
        except runner.Refused:
            continue
    return None


def plan_size(plan, requirements):
    """Return the requirement coverage and bead count of a plan, or None for each it cannot show."""
    try:
        beads = plan['beads']
    except (KeyError, TypeError):
        return None, None
    if not isinstance(beads, list):
        return None, None
    try:
        if plan['status'] == 'blocked':
            return None, len(beads)
        named = {id_ for bead in beads for criterion in bead['criteria'] for id_ in criterion['requirements']}
    except (KeyError, TypeError):
        return None, len(beads)
    missing = [id_ for id_ in requirements if id_ not in named]
    return {'covered': len(requirements) - len(missing), 'total': len(requirements), 'missing': missing}, len(beads)


def attempt_outcomes(record):
    attempts = record.get('attempts')
    if (not isinstance(attempts, list) or not all(isinstance(item, dict) for item in attempts)
            or [item.get('attempt') for item in attempts] != list(range(1, len(attempts) + 1))):
        return None
    return [item.get('outcome') for item in attempts]


def score_run(directory, record, specs, repos):
    """Return the spec that a run planned, its score and its planner prompt, or raise Unusable."""
    name = next((name for name, spec in specs.items() if spec['sha256'] == record.get('spec_sha256')), None)
    if record.get('schema') != 1 or name is None:
        raise Unusable('planner-run.json is not a schema 1 record of a current dev spec', name)
    spec = specs[name]

    def refuse(problem):
        raise Unusable(problem, name)

    commit = record.get('base_commit')
    if not isinstance(commit, str) or not runner.COMMIT.fullmatch(commit):
        refuse('base_commit is not a full Git commit ID')
    tree = commit_tree(repos, commit)
    if tree is None:
        refuse(f'base commit {commit} is in none of the --repo repositories')
    if tree != spec['base_tree']:
        refuse(f'base commit {commit} has tree {tree}, not the base tree of {name}')
    minimum, maximum = preflight.bead_limits(False)
    if record.get('limits') != {'min_beads': minimum, 'max_beads': maximum}:
        refuse(f'the run did not use the limits of {minimum} to {maximum} beads')
    if not all(isinstance(record.get(key), str) and record[key] for key in PLANNER_KEYS):
        refuse(f'the record does not name the planner: it needs {", ".join(PLANNER_KEYS)}')

    outcome, outcomes = record.get('outcome'), attempt_outcomes(record)
    if outcome in ('ready', 'blocked') and outcomes in (['accepted'], ['invalid_plan', 'accepted']):
        verdict = 'first_try' if len(outcomes) == 1 else 'retry'
        try:
            plan, data = read_object(directory / 'plan.json')
        except (OSError, ValueError, RecursionError) as exc:
            refuse(f'cannot read the accepted plan: {exc}')
        if runner.sha256(data) != record.get('plan_sha256'):
            refuse('plan.json does not match plan_sha256')
        if (plan.get('status'), plan.get('spec_sha256'), plan.get('base_commit')) != (outcome, spec['sha256'], commit):
            refuse('plan.json does not match the run record')
    elif outcome == 'refused' and record.get('reason') == 'invalid_plan' and outcomes == ['invalid_plan'] * 2:
        verdict = 'failed'
        # An answer that was not one JSON object left no candidate, so there is nothing to measure.
        try:
            plan, _ = read_object(directory / 'attempt-2.plan.json')
        except (OSError, ValueError, RecursionError):
            plan = None
    else:
        refuse(f'the run reached no preflight verdict (outcome {outcome!r}, reason {record.get("reason")!r}, '
               f'attempts {outcomes!r})')

    try:
        prompt = (directory / 'attempt-1.prompt.txt').read_bytes()
    except OSError as exc:
        refuse(f'cannot read the first prompt: {exc}')
    if runner.sha256(prompt) != record['attempts'][0].get('prompt_sha256'):
        refuse('attempt-1.prompt.txt does not match prompt_sha256')
    # What the runner puts before the spec is the same for every dev spec, apart from the base commit.
    block = b'\n----- BEGIN SPECIFICATION -----\n%s\n----- END SPECIFICATION -----\n' % spec['text'].rstrip(b'\n')
    template, found, _ = prompt.partition(block)
    if not found:
        refuse(f'attempt-1.prompt.txt does not hold the spec of {name}')
    template = template.replace(commit.encode('ascii'), b'{base_commit}')

    coverage, bead_count = plan_size(plan, spec['requirements'])
    tokens = record.get('tokens')
    score = {'directory': str(directory), 'outcome': outcome, 'preflight': verdict, 'requirement_coverage': coverage,
             'bead_count': bead_count, 'tokens': tokens if isinstance(tokens, dict) else None}
    if name == CONFLICT_SPEC:
        score['blocked'] = outcome == 'blocked'
        try:
            score['names_conflict'] = score['blocked'] and any(
                set(spec['conflict']) <= set(question['requirements']) for question in plan['questions'])
        except (KeyError, TypeError):
            refuse('the blocked plan has no readable questions')
    return name, score, template


def score(directories, repos, specs):
    """Return the report on a set of runner output directories."""
    runs, problems, seen = defaultdict(list), [], {}
    planners, templates, prompts = set(), set(), defaultdict(set)
    for directory in sorted(directories, key=str):
        try:
            try:
                record, _ = read_object(directory / 'planner-run.json')
            except (OSError, ValueError, RecursionError) as exc:
                raise Unusable(f'no readable planner-run.json: {exc}') from None
            digest = runner.sha256(json.dumps(record, sort_keys=True).encode('ascii'))
            if digest in seen:
                raise Unusable(f'the same run as {seen[digest]}')
            seen[digest] = str(directory)
            name, result, template = score_run(directory, record, specs, repos)
        except Unusable as exc:
            problems.append({'directory': str(directory), 'spec': exc.spec, 'problem': str(exc)})
            continue
        runs[name].append(result)
        planners.add(tuple(record[key] for key in PLANNER_KEYS))
        templates.add(template)
        prompts[name].add(record['attempts'][0]['prompt_sha256'])

    for name in DEV_SPECS:
        if len(runs[name]) != RUNS_PER_SPEC:
            problems.append({'directory': None, 'spec': name,
                             'problem': f'{len(runs[name])} usable runs; section 5.7 takes exactly {RUNS_PER_SPEC}'})
        if len(prompts[name]) > 1:
            problems.append({'directory': None, 'spec': name,
                             'problem': 'its runs were not given the same first prompt'})
    if len(planners) > 1:
        names = '; '.join(f'{profile} ({model}), image {image}, CLI {version}'
                          for profile, model, image, version in sorted(planners))
        problems.append({'directory': None, 'spec': None, 'problem': f'the runs used several planners: {names}'})
    if len(templates) > 1:
        problems.append({'directory': None, 'spec': None,
                         'problem': 'the runs were given different planner prompts'})

    per_spec = {name: {'runs': runs[name],
                       'runs_passing_preflight': sum(run['preflight'] != 'failed' for run in runs[name]),
                       'runs_blocked': sum(run['outcome'] == 'blocked' for run in runs[name])}
                for name in DEV_SPECS}
    passing = sum(per_spec[name]['runs_passing_preflight'] >= MIN_PASSING_RUNS for name in DEV_SPECS)
    # Section 5.7 scores whether D10 blocks with the right requirement IDs, so another reason doesn't count.
    conflict_blocks = sum(run['names_conflict'] for run in runs[CONFLICT_SPEC])
    over_blocked = [name for name in DEV_SPECS
                    if name != CONFLICT_SPEC and per_spec[name]['runs_blocked'] > MAX_OTHER_BLOCKS]
    rules = {
        'preflight': {'specs_passing': passing, 'specs_required': MIN_PASSING_SPECS,
                      'met': passing >= MIN_PASSING_SPECS},
        'conflict_blocked': {'runs_blocked': per_spec[CONFLICT_SPEC]['runs_blocked'],
                             'runs_naming_conflict': conflict_blocks, 'runs_required': MIN_CONFLICT_BLOCKS,
                             'met': conflict_blocks >= MIN_CONFLICT_BLOCKS},
        'others_not_blocked': {'specs_blocked_too_often': over_blocked, 'runs_allowed': MAX_OTHER_BLOCKS,
                               'met': not over_blocked},
    }
    if problems:
        # Counts over incomplete evidence can be shown, but no rule is met or failed by them.
        for rule in rules.values():
            rule['met'] = None
        verdict = 'not_enough_evidence'
    else:
        verdict = 'ready' if all(rule['met'] for rule in rules.values()) else 'not_ready'
    return {'schema': 1, 'verdict': verdict, 'rules': rules, 'specs': per_spec, 'problems': problems}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, action='append', required=True,
                        help='seed repository that has base commits of the runs; repeat for several')
    parser.add_argument('runs', type=Path, nargs='+', help='runner output directories')
    args = parser.parse_args(argv)
    try:
        specs = dev_specs()
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(2, f'score: cannot read the dev specs: {exc}\n')
    report = score(args.runs, args.repo, specs)
    print(json.dumps(report, indent=2, sort_keys=True))
    return EXIT_STATUS[report['verdict']]


if __name__ == '__main__':
    sys.exit(main())
