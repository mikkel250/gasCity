#!/usr/bin/env python3
"""Validate and compare offline batch evidence, or capture host Cursor quota."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess


STAGES = ('red', 'green')
ID = r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}'
SHA256 = r'[0-9a-f]{64}'
COMMIT = r'[0-9a-f]{40}'
UTC = r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def fields(data, name, keys):
    require(isinstance(data, dict) and data.keys() == set(keys.split()),
            f'{name}: missing or unexpected fields')


def matches(value, pattern):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def nonblank(value):
    return isinstance(value, str) and bool(value.strip())


def timestamp(value, name):
    if matches(value, UTC):
        try:
            return datetime.fromisoformat(value[:-1] + '+00:00')
        except ValueError:
            pass
    raise ValueError(f'{name}: expected an ISO 8601 UTC timestamp ending in Z')


def unique_object(pairs):
    data = dict(pairs)
    require(len(data) == len(pairs), 'duplicate JSON key')
    return data


def invalid_number(_):
    raise ValueError('non-finite JSON number')


def parse_json(raw):
    return json.loads(raw, object_pairs_hook=unique_object, parse_constant=invalid_number)


def validate_snapshot(snapshot):
    fields(snapshot, 'quota snapshot', 'captured_at usedPercent resetsAt payAsYouGo')
    mode = snapshot['payAsYouGo']
    fields(mode, 'payAsYouGo', 'mode')
    require(mode['mode'] == 'disabled', 'pay-as-you-go must be disabled')
    percent = snapshot['usedPercent']
    require(type(percent) in (int, float) and 0 <= percent <= 100,
            'usedPercent must be a finite number from 0 to 100')
    captured = timestamp(snapshot['captured_at'], 'captured_at')
    resets = timestamp(snapshot['resetsAt'], 'resetsAt')
    require(captured < resets, 'quota snapshot must precede its reset')
    return captured, resets


def quota_snapshot(output):
    # Match the allowlisted host subscription environment, not inherited API overrides.
    env = {key: os.environ[key] for key in ('HOME', 'PATH', 'USER', 'TMPDIR') if key in os.environ}
    try:
        result = subprocess.run(['cursor-agent', 'usage', '--json'], env=env, check=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=30)
        usage = parse_json(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
        raise ValueError('cursor-agent usage --json failed or did not return valid JSON') from None
    mode = usage.get('payAsYouGo') if isinstance(usage, dict) else None
    require(isinstance(mode, dict) and mode.get('mode') == 'disabled',
            'pay-as-you-go must be disabled')
    snapshot = {
        'captured_at': datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z'),
        'usedPercent': usage.get('usedPercent'),
        'resetsAt': usage.get('resetsAt'),
        'payAsYouGo': {'mode': 'disabled'},
    }
    validate_snapshot(snapshot)
    with open(output, 'x', encoding='utf-8', opener=lambda path, flags: os.open(path, flags, 0o600)) as file:
        file.write(json.dumps(snapshot, indent=2) + '\n')


def validate_ledger(manifest, beads):
    ledger = manifest['ledger']
    require(isinstance(ledger, list), 'ledger must be an array')
    stages = iter((bead, stage) for bead in beads for stage in STAGES)
    expected = next(stages)
    parent = manifest['base_commit']
    iteration, attempts = 0, set()
    start = end = None
    for number, row in enumerate(ledger, 1):
        name = f'ledger record {number}'
        fields(row, name, 'run profile config_sha256 plan_sha256 bead stage attempt_bead '
                          'iteration parent commit class check reason started_at ended_at')
        require(all(row[key] == manifest[key] for key in ('profile', 'config_sha256', 'plan_sha256'))
                and row['run'] == manifest['run_id'], f'{name}: run identity disagrees with manifest')
        require((row['bead'], row['stage']) == expected, f'{name}: bead or stage out of order')
        attempt = row['attempt_bead']
        require(matches(attempt, ID) and attempt != manifest['workflow_id'] and attempt not in attempts,
                f'{name}: invalid or duplicate attempt bead ID')
        attempts.add(attempt)
        require(type(row['iteration']) is int and row['iteration'] > iteration,
                f'{name}: iterations must be positive and increasing within the stage')
        iteration = row['iteration']
        require(row['parent'] == parent, f'{name}: parent must be the last accepted commit or base')
        require(row['class'] in ('pass', 'quality_failure'), f'{name}: not a judged attempt')
        passed = row['class'] == 'pass'
        require(matches(row['commit'], COMMIT) or (not passed and row['commit'] is None),
                f'{name}: invalid commit')
        require((passed and row['check'] is None) or
                (not passed and matches(row['check'], r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}')),
                f'{name}: invalid failed check identifier')
        require(nonblank(row['reason']), f'{name}: missing reason')
        started = timestamp(row['started_at'], f'{name} started_at')
        ended = timestamp(row['ended_at'], f'{name} ended_at')
        require((end is None or end <= started) and started <= ended,
                f'{name}: attempt timestamps out of order')
        start, end = start or started, ended
        if passed:
            expected = next(stages, None)
            parent, iteration = row['commit'], 0
    return start, end, expected is None


def validate_manifest(manifest):
    fields(manifest, 'batch manifest', 'schema_version run_id workflow_id profile config_sha256 '
           'plan_sha256 spec_sha256 base_commit tool_versions requested_models beads ledger '
           'outcome block_reason quota oracle pr')
    require(type(manifest['schema_version']) is int and manifest['schema_version'] == 1,
            'unsupported batch manifest schema_version')
    for key in ('run_id', 'workflow_id', 'profile'):
        require(matches(manifest[key], ID), f'invalid {key}')
    for key in ('config_sha256', 'plan_sha256', 'spec_sha256'):
        require(matches(manifest[key], SHA256), f'invalid {key}')
    require(matches(manifest['base_commit'], COMMIT), 'invalid base_commit')
    versions = manifest['tool_versions']
    require(isinstance(versions, dict) and {'gas_city', 'cursor_agent'} <= versions.keys() and
            all(matches(key, ID) and nonblank(value) for key, value in versions.items()),
            'tool_versions must include nonblank gas_city and cursor_agent versions')
    models = manifest['requested_models']
    fields(models, 'requested_models', 'red green')
    require(all(matches(model, ID) for model in models.values()), 'invalid requested model slug')
    beads = manifest['beads']
    require(isinstance(beads, list) and beads and all(matches(bead, ID) for bead in beads)
            and len(beads) == len(set(beads)), 'beads must be a nonempty ordered list of unique bead IDs')
    start, end, gates_complete = validate_ledger(manifest, beads)
    outcome, reason = manifest['outcome'], manifest['block_reason']
    require((outcome == 'complete' and gates_complete and reason is None) or
            (outcome == 'blocked' and nonblank(reason)), 'outcome disagrees with ledger or block_reason')

    oracle = manifest['oracle']
    fields(oracle, 'oracle', 'suite_sha256 batch beads')
    require(matches(oracle['suite_sha256'], SHA256) and
            oracle['batch'] in ('pass', 'fail', 'not_run', 'inconclusive'), 'invalid batch oracle verdict')
    require(oracle['batch'] != 'pass' or gates_complete, 'batch oracle pass requires completed gates')
    green_passes = {row['bead'] for row in manifest['ledger']
                    if row['stage'] == 'green' and row['class'] == 'pass'}
    verdicts = oracle['beads']
    require(isinstance(verdicts, dict) and all(bead in green_passes and verdict in ('pass', 'fail')
                                             for bead, verdict in verdicts.items()),
            'per-bead oracle verdicts require an accepted green attempt')
    pr = manifest['pr']
    require(pr is None or matches(pr, r'https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[1-9][0-9]*'),
            'pr must be null or a GitHub pull request URL')

    quota = manifest['quota']
    fields(quota, 'quota', 'before after')
    before, after = (validate_snapshot(quota[key])[0] if quota[key] is not None else None
                     for key in ('before', 'after'))
    require(before is None or after is None or before < after, 'quota snapshots out of order')
    require(start is None or before is None or before <= start, 'before snapshot follows ledger start')
    require(end is None or after is None or end <= after, 'after snapshot precedes ledger end')


def read_manifest(path):
    try:
        manifest = parse_json(path.read_text(encoding='utf-8'))
        validate_manifest(manifest)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f'{path}: {exc}') from None
    return manifest


def bead_result(rows, oracle, batch_oracle):
    green_passed = bool(rows and rows[-1]['stage'] == 'green' and rows[-1]['class'] == 'pass')
    failed = [row['check'] for row in rows if row['class'] == 'quality_failure']
    if not rows:
        first_pass, wall = 'unreached', '-'
    else:
        retry = failed or any(row['iteration'] > 1 for row in rows)
        first_pass = 'fail' if retry else 'pass' if green_passed else 'incomplete'
        wall = (timestamp(rows[-1]['ended_at'], 'ended_at') -
                timestamp(rows[0]['started_at'], 'started_at')).total_seconds()
        wall = f'{wall:.3f}'
    passed = oracle == 'pass' or (green_passed and oracle == 'not_run' and batch_oracle != 'fail')
    score = (passed, -len(rows) if passed else 0)
    return score, (first_pass, str(len(rows)), ','.join(failed) or '-', wall, oracle)


def quota_result(manifest):
    label = 'quota (account-level estimate)'
    count = len({row['bead'] for row in manifest['ledger']})
    before, after = (manifest['quota'][key] for key in ('before', 'after'))
    if before is None or after is None:
        reason = 'missing before or after snapshot'
    elif validate_snapshot(before)[1] != validate_snapshot(after)[1]:
        reason = 'reset period changed'
    elif after['usedPercent'] < before['usedPercent']:
        reason = 'usage fell'
    else:
        delta = after['usedPercent'] - before['usedPercent']
        average = f'{delta / count:.6g} pp/bead' if count else 'unavailable (no judged beads)'
        return f'{label}: {delta:.6g} pp / {count} judged beads; average {average}'
    return f'{label}: unavailable ({reason}); {count} judged beads; average unavailable'


def compare(left, right):
    for key in ('plan_sha256', 'base_commit', 'spec_sha256', 'beads'):
        require(left[key] == right[key], f'cannot compare: mismatched {key}')
    require(left['oracle']['suite_sha256'] == right['oracle']['suite_sha256'],
            'cannot compare: mismatched oracle suite_sha256')
    require(left['run_id'] != right['run_id'], 'cannot compare: expected two distinct run IDs')

    runs = left, right
    by_bead = []
    for side, run in zip('AB', runs):
        print(f"{side}: {run['run_id']} ({run['profile']}, {run['outcome']}); "
              f"batch oracle: {run['oracle']['batch']}; {quota_result(run)}")
        ledger = {bead: [] for bead in run['beads']}
        for row in run['ledger']:
            ledger[row['bead']].append(row)
        by_bead.append(ledger)
    columns = ('first-pass', 'attempts', 'failed checks', 'wall (s)', 'oracle')
    print('\t'.join(['bead', *(f'{side} {column}' for side in 'AB' for column in columns), 'result']))
    counts = dict(win=0, loss=0, tie=0)
    for bead in left['beads']:
        (a_score, a), (b_score, b) = (
            bead_result(ledger[bead], run['oracle']['beads'].get(bead, 'not_run'), run['oracle']['batch'])
            for ledger, run in zip(by_bead, runs)
        )
        verdict = 'win' if a_score > b_score else 'loss' if a_score < b_score else 'tie'
        counts[verdict] += 1
        print('\t'.join((bead, *a, *b, verdict)))
    print('A vs B: {win} wins, {loss} losses, {tie} ties'.format(**counts))


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest='command', required=True)
    validate_cmd = commands.add_parser('validate', help='validate a batch manifest')
    validate_cmd.add_argument('manifest', type=Path)
    quota_cmd = commands.add_parser('quota-snapshot', help='save a quota snapshot to a new file')
    quota_cmd.add_argument('output', type=Path)
    compare_cmd = commands.add_parser('compare', help='compare two runs on the same plan and base')
    compare_cmd.add_argument('left', type=Path)
    compare_cmd.add_argument('right', type=Path)
    args = parser.parse_args()
    try:
        if args.command == 'quota-snapshot':
            quota_snapshot(args.output)
        elif args.command == 'validate':
            read_manifest(args.manifest)
        else:
            compare(read_manifest(args.left), read_manifest(args.right))
    except (OSError, ValueError) as exc:
        parser.exit(2, f'{args.command}: {exc}\n')


if __name__ == '__main__':
    main()
