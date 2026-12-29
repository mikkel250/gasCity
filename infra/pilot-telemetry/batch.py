#!/usr/bin/env python3
"""Validate and compare offline batch evidence, total Claude usage, or capture host quota."""

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile


STAGES = ('red', 'green')
ID = r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}'
SHA256 = r'[0-9a-f]{64}'
COMMIT = r'[0-9a-f]{40}'
UTC = r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z'
# Profiles with a pinned provider and model. Other profile IDs record Cursor runs.
PROFILE_PINS = {'composer-pilot-v1': ('cursor', 'composer-2.5'),
                'composer-pilot-v2': ('cursor', 'composer-2.5'),
                'auto-pilot-v1': ('cursor', 'auto'),
                'luna-pilot-v1': ('cursor', 'gpt-6-luna-medium'),
                'haiku-pilot-v1': ('claude', 'claude-haiku-5-5')}
CLI_VERSION_KEYS = {'cursor': 'cursor_agent', 'claude': 'claude_code'}
# Claude snapshot window name to its key in rate_limit_event unifiedWindows.
CLAUDE_WINDOWS = {'five_hour': 'five_hour', 'weekly': 'seven_day'}
CLAUDE_QUOTA_COMMAND = ['claude', '-p', 'Reply OK', '--model', PROFILE_PINS['haiku-pilot-v1'][1],
                        '--output-format', 'stream-json', '--verbose']
CLAUDE_PRICES = Path(__file__).with_name('claude-prices.json')
TOKEN_FIELDS = 'input_tokens output_tokens cache_write_tokens cache_read_tokens'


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


def is_percent(value):
    return type(value) in (int, float) and 0 <= value <= 100


def validate_window(window, captured):
    require(is_percent(window['usedPercent']), 'usedPercent must be a finite number from 0 to 100')
    resets = timestamp(window['resetsAt'], 'resetsAt')
    require(captured < resets, 'quota snapshot must precede its reset')
    return window['usedPercent'], resets


def validate_snapshot(snapshot):
    """Return provider, capture time and {window name: (used percent, reset time)}.

    Cursor snapshots carry no provider tag and have one unnamed window.
    """
    if isinstance(snapshot, dict) and 'provider' in snapshot:
        fields(snapshot, 'quota snapshot', 'provider captured_at ' + ' '.join(CLAUDE_WINDOWS))
        require(snapshot['provider'] == 'claude', 'unknown quota snapshot provider')
        captured = timestamp(snapshot['captured_at'], 'captured_at')
        windows = {}
        for name in CLAUDE_WINDOWS:
            fields(snapshot[name], name, 'usedPercent resetsAt')
            windows[name] = validate_window(snapshot[name], captured)
        return 'claude', captured, windows
    fields(snapshot, 'quota snapshot', 'captured_at usedPercent resetsAt payAsYouGo')
    mode = snapshot['payAsYouGo']
    fields(mode, 'payAsYouGo', 'mode')
    require(mode['mode'] == 'disabled', 'pay-as-you-go must be disabled')
    captured = timestamp(snapshot['captured_at'], 'captured_at')
    return 'cursor', captured, {'': validate_window(snapshot, captured)}


def host_env():
    # Match the allowlisted host subscription environment, not inherited API overrides.
    return {key: os.environ[key] for key in ('HOME', 'PATH', 'USER', 'TMPDIR') if key in os.environ}


def utc_text(moment):
    return moment.isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def cursor_quota():
    try:
        result = subprocess.run(['cursor-agent', 'usage', '--json'], env=host_env(), check=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=30)
        usage = parse_json(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
        raise ValueError('cursor-agent usage --json failed or did not return valid JSON') from None
    mode = usage.get('payAsYouGo') if isinstance(usage, dict) else None
    require(isinstance(mode, dict) and mode.get('mode') == 'disabled',
            'pay-as-you-go must be disabled')
    return {
        'captured_at': utc_text(datetime.now(timezone.utc)),
        'usedPercent': usage.get('usedPercent'),
        'resetsAt': usage.get('resetsAt'),
        'payAsYouGo': {'mode': 'disabled'},
    }


def claude_quota():
    try:
        # An empty directory keeps project settings and instructions out of the call.
        with tempfile.TemporaryDirectory() as cwd:
            result = subprocess.run(CLAUDE_QUOTA_COMMAND, cwd=cwd, env=host_env(), check=True,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, timeout=60)
        # Split on newline only: JSON strings may hold other Unicode line separators.
        events = [parse_json(line) for line in result.stdout.decode('utf-8').split('\n') if line.strip()]
        require(all(isinstance(event, dict) for event in events), 'not an event')
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
        raise ValueError('claude quota call failed or did not return valid stream JSON') from None
    sources = [event.get('apiKeySource') for event in events
               if event.get('type') == 'system' and event.get('subtype') == 'init']
    require(sources and all(source == 'none' for source in sources),
            'claude must use the subscription login, not an API key')
    limits = [event.get('rate_limit_info') for event in events if event.get('type') == 'rate_limit_event']
    require(limits and all(isinstance(info, dict) for info in limits), 'missing or malformed rate_limit_event')
    require(all(info.get('isUsingOverage') is False for info in limits), 'paid overage must not be in use')
    # Any other status means paid extra usage would cover work past the included window.
    require(all(info.get('overageStatus') == 'rejected' for info in limits), 'paid overage must be disabled')
    windows = limits[-1].get('unifiedWindows')
    snapshot = {'provider': 'claude', 'captured_at': utc_text(datetime.now(timezone.utc))}
    for name, key in CLAUDE_WINDOWS.items():
        window = windows.get(key) if isinstance(windows, dict) else None
        used, resets = (window.get('utilization'), window.get('resetsAt')) if isinstance(window, dict) else (None, None)
        require(type(used) in (int, float) and 0 <= used <= 1 and type(resets) is int and 0 < resets < 10 ** 11,
                f'missing or malformed {key} rate limit window')
        snapshot[name] = {'usedPercent': round(used * 100, 4),
                          'resetsAt': utc_text(datetime.fromtimestamp(resets, timezone.utc))}
    return snapshot


def quota_snapshot(output, provider):
    snapshot = claude_quota() if provider == 'claude' else cursor_quota()
    validate_snapshot(snapshot)
    with open(output, 'x', encoding='utf-8', opener=lambda path, flags: os.open(path, flags, 0o600)) as file:
        file.write(json.dumps(snapshot, indent=2) + '\n')


def load_prices():
    return parse_json(CLAUDE_PRICES.read_text(encoding='utf-8'))


def jsonl_files(directory):
    def refuse(error):
        raise ValueError(f'cannot read directory {Path(error.filename).name}') from None
    return sorted(Path(root) / name for root, _, names in os.walk(directory, onerror=refuse)
                  for name in names if name.endswith('.jsonl'))


def session_files(paths):
    """Expand directories, and add the subagent transcripts stored beside a session file."""
    found = {}
    for path in paths:
        if path.is_dir():
            candidates = jsonl_files(path)
            require(candidates, f'no JSONL files in {path.name}')
        else:
            subagents = path.with_suffix('') / 'subagents'
            candidates = [path, *(jsonl_files(subagents) if subagents.exists() else [])]
        found.update((candidate.resolve(), candidate) for candidate in candidates)
    return list(found.values())


def token_count(usage, key, name):
    value = usage.get(key) if isinstance(usage, dict) else None
    require(type(value) is int and value >= 0, f'{name}: missing or invalid {key}')
    return value


def message_usage(message, name):
    """Read one assistant record's billable tokens, refusing anything the price table can't price."""
    usage = message.get('usage')
    counts = {key: token_count(usage, key, name)
              for key in ('input_tokens', 'output_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens')}
    written = counts.pop('cache_creation_input_tokens')
    split = usage.get('cache_creation')
    for ttl in ('5m', '1h'):
        # Only a record with no cache writes may leave the breakdown out.
        counted = written or split is not None
        counts[ttl] = token_count(split, f'ephemeral_{ttl}_input_tokens', name) if counted else 0
    require(counts['5m'] + counts['1h'] == written, f'{name}: cache write lifetimes disagree with the total')
    require(usage.get('speed') in (None, 'standard') and usage.get('service_tier') in (None, 'standard'),
            f'{name}: unpriced speed or service tier')
    geo = usage.get('inference_geo')
    require(geo in (None, '', 'global', 'not_available', 'us'), f'{name}: unpriced inference geography')
    tools = usage.get('server_tool_use')
    require(tools is None or (isinstance(tools, dict) and tools.get('web_search_requests', 0) == 0),
            f'{name}: unpriced server tool use')
    steps = usage.get('iterations')
    require(steps is None or (isinstance(steps, list) and len(steps) <= 1 and
                              all(isinstance(step, dict) and step.get('type') == 'message' for step in steps)),
            f'{name}: unpriced usage iterations')
    counts['us'] = geo == 'us'
    return counts


def session_messages(paths):
    """Map message ID to (model, usage of its last finished record or None)."""
    messages = {}
    for path in session_files(paths):
        try:
            text = path.read_text(encoding='utf-8')
        except (OSError, UnicodeError):
            raise ValueError(f'cannot read {path.name}') from None
        require(text.endswith('\n'), f'{path.name}: empty or partial file')
        for number, line in enumerate(text[:-1].split('\n'), 1):
            name = f'{path.name} line {number}'
            try:
                record = parse_json(line)
            except (ValueError, RecursionError):
                raise ValueError(f'{name}: invalid or partial JSON') from None
            require(isinstance(record, dict), f'{name}: not a JSON object')
            if record.get('type') != 'assistant':
                continue
            message = record.get('message')
            require(isinstance(message, dict), f'{name}: assistant record without a message')
            key, model = message.get('id'), message.get('model')
            if model == '<synthetic>':  # Claude Code's local error notices; no model call.
                counts = message_usage(message, name)
                require(not any(counts.values()), f'{name}: synthetic message reports usage')
                continue
            require(nonblank(key), f'{name}: assistant message without an ID')
            require(matches(model, ID), f'{name}: assistant message without a valid model')
            seen_model, final = messages.get(key, (model, None))
            require(seen_model == model, f'{name}: one message ID names two models')
            counts = message_usage(message, name)
            messages[key] = model, counts if message.get('stop_reason') is not None else final
    require(messages, 'no assistant usage records')
    return messages


def claude_usage(run_id, paths):
    try:
        prices = load_prices()
        totals = {}
        for model, counts in session_messages(paths).values():
            require(model in prices['models'], f'no price for model {model}')
            require(counts is not None, 'partial data: a message has no finished record')
            price = prices['models'][model]
            prompt = counts['input_tokens'] + counts['cache_read_input_tokens'] + counts['5m'] + counts['1h']
            rate = price['long_prompt' if prompt > price['long_prompt_over_tokens'] else 'short_prompt']
            cost = (counts['input_tokens'] * rate['input'] + counts['output_tokens'] * rate['output'] +
                    counts['5m'] * rate['cache_write_5m'] + counts['1h'] * rate['cache_write_1h'] +
                    counts['cache_read_input_tokens'] * rate['cache_read']) / 1_000_000
            if counts['us']:
                cost *= prices['us_inference_multiplier']
            total = totals.setdefault(model, dict.fromkeys(TOKEN_FIELDS.split(), 0) | {'cost_usd': 0})
            total['input_tokens'] += counts['input_tokens']
            total['output_tokens'] += counts['output_tokens']
            total['cache_write_tokens'] += counts['5m'] + counts['1h']
            total['cache_read_tokens'] += counts['cache_read_input_tokens']
            total['cost_usd'] += cost
        require(all(total['cost_usd'] > 0 for total in totals.values()), 'a model reports no tokens')
    except (OSError, ValueError) as exc:
        return {'run_id': run_id, 'status': 'unavailable', 'reason': str(exc)}
    for total in totals.values():
        total['cost_usd'] = round(total['cost_usd'], 10)
    return {'run_id': run_id, 'status': 'available', 'price_table': prices['version'], 'models': totals,
            'cost_usd': round(sum(total['cost_usd'] for total in totals.values()), 10)}


def is_cost(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def validate_usage(usage, run_id):
    require(isinstance(usage, dict) and usage.get('status') in ('available', 'unavailable'),
            'usage status must be available or unavailable')
    if usage['status'] == 'unavailable':
        fields(usage, 'usage', 'run_id status reason')
        require(nonblank(usage['reason']), 'unavailable usage needs a reason')
    else:
        fields(usage, 'usage', 'run_id status price_table models cost_usd')
        require(matches(usage['price_table'], ID), 'invalid usage price_table version')
        models = usage['models']
        require(isinstance(models, dict) and models and all(matches(model, ID) for model in models),
                'usage models must be keyed by exact model')
        for total in models.values():
            fields(total, 'model usage', TOKEN_FIELDS + ' cost_usd')
            tokens = [total[key] for key in TOKEN_FIELDS.split()]
            require(all(type(count) is int and count >= 0 for count in tokens) and any(tokens),
                    'usage token counts must be nonnegative integers, not all zero')
            require(is_cost(total['cost_usd']), 'usage cost_usd must be a positive finite number')
        require(is_cost(usage['cost_usd']) and
                math.isclose(usage['cost_usd'], sum(total['cost_usd'] for total in models.values()),
                             rel_tol=1e-9, abs_tol=1e-9), 'usage cost_usd disagrees with its models')
    require(usage['run_id'] == run_id, 'usage run_id disagrees with manifest')


def profile_provider(profile):
    return PROFILE_PINS.get(profile, ('cursor', None))[0]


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


def validate_quota_bounds(before, after, start, end):
    require(start is None or before is None or before <= start, 'before snapshot follows ledger start')
    require(end is None or after is None or end <= after, 'after snapshot precedes ledger end')


def validate_manifest(manifest):
    optional = ' usage' if isinstance(manifest, dict) and 'usage' in manifest else ''
    fields(manifest, 'batch manifest', 'schema_version run_id workflow_id profile config_sha256 '
           'plan_sha256 spec_sha256 base_commit tool_versions requested_models beads ledger '
           'outcome block_reason quota oracle pr' + optional)
    require(type(manifest['schema_version']) is int and manifest['schema_version'] == 1,
            'unsupported batch manifest schema_version')
    for key in ('run_id', 'workflow_id', 'profile'):
        require(matches(manifest[key], ID), f'invalid {key}')
    for key in ('config_sha256', 'plan_sha256', 'spec_sha256'):
        require(matches(manifest[key], SHA256), f'invalid {key}')
    require(matches(manifest['base_commit'], COMMIT), 'invalid base_commit')
    provider = profile_provider(manifest['profile'])
    versions, cli = manifest['tool_versions'], CLI_VERSION_KEYS[provider]
    require(isinstance(versions, dict) and {'gas_city', cli} <= versions.keys() and
            all(matches(key, ID) and nonblank(value) for key, value in versions.items()),
            f'tool_versions must include nonblank gas_city and {cli} versions')
    models = manifest['requested_models']
    fields(models, 'requested_models', 'red green')
    require(all(matches(model, ID) for model in models.values()), 'invalid requested model slug')
    pin = PROFILE_PINS.get(manifest['profile'], (None, None))[1]
    require(pin is None or all(model == pin for model in models.values()),
            f'requested_models disagree with the profile: expected {pin}')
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
    snapshots = [validate_snapshot(quota[key]) if quota[key] is not None else None
                 for key in ('before', 'after')]
    require(all(snapshot is None or snapshot[0] == provider for snapshot in snapshots),
            'quota provider does not match the profile')
    before, after = (snapshot[1] if snapshot else None for snapshot in snapshots)
    require(before is None or after is None or before < after, 'quota snapshots out of order')
    validate_quota_bounds(before, after, start, end)
    if 'usage' in manifest:
        require(provider == 'claude', 'usage is read from Claude Code transcripts; omit it for Cursor runs')
        validate_usage(manifest['usage'], manifest['run_id'])
    return start, end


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


def window_readings(before, after, window):
    if before is None or after is None:
        return None, 'missing before or after snapshot'
    (old, old_reset), (new, new_reset) = before[2][window], after[2][window]
    if old_reset != new_reset:
        return None, 'reset period changed'
    if new < old:
        return None, 'usage fell'
    return (old, new), None


def window_result(label, before, after, window, count):
    readings, reason = window_readings(before, after, window)
    if readings is not None:
        old, new = readings
        delta = new - old
        average = f'{delta / count:.6g} pp/bead' if count else 'unavailable (no judged beads)'
        return f'{label}: {delta:.6g} pp / {count} judged beads; average {average}'
    return f'{label}: unavailable ({reason}); {count} judged beads; average unavailable'


def quota_result(manifest, mixed_providers):
    provider = profile_provider(manifest['profile'])
    count = len({row['bead'] for row in manifest['ledger']})
    before, after = (validate_snapshot(snapshot) if snapshot is not None else None
                     for snapshot in (manifest['quota']['before'], manifest['quota']['after']))
    if provider == 'claude':
        labels = {name: f'claude {name} quota (account-level estimate)' for name in CLAUDE_WINDOWS}
    else:
        labels = {'': ('cursor ' if mixed_providers else '') + 'quota (account-level estimate)'}
    return '; '.join(window_result(label, before, after, window, count) for window, label in labels.items())


def usage_result(manifest):
    usage = manifest.get('usage')
    if usage is None:
        reason = ('not recorded' if profile_provider(manifest['profile']) == 'claude'
                  else 'not read for Cursor runs')
        return f'unavailable ({reason})'
    if usage['status'] == 'unavailable':
        # JSON quoting keeps a hand-written reason from adding lines to the report.
        return f"unavailable ({json.dumps(usage['reason'])[1:-1]})"
    models = '; '.join(
        ' '.join([model, *(f'{key}={total[key]}' for key in TOKEN_FIELDS.split()),
                  f"cost_usd={total['cost_usd']:.6f}"])
        for model, total in sorted(usage['models'].items()))
    return (f"{models}; total API-equivalent cost_usd={usage['cost_usd']:.6f} "
            f"(price table {usage['price_table']})")


def compare(left, right):
    for key in ('plan_sha256', 'base_commit', 'spec_sha256', 'beads'):
        require(left[key] == right[key], f'cannot compare: mismatched {key}')
    require(left['oracle']['suite_sha256'] == right['oracle']['suite_sha256'],
            'cannot compare: mismatched oracle suite_sha256')
    require(left['run_id'] != right['run_id'], 'cannot compare: expected two distinct run IDs')

    runs = left, right
    providers = [profile_provider(run['profile']) for run in runs]
    mixed = providers[0] != providers[1]
    by_bead = []
    for side, run in zip('AB', runs):
        print(f"{side}: {run['run_id']} ({run['profile']}, {run['outcome']}); "
              f"batch oracle: {run['oracle']['batch']}; {quota_result(run, mixed)}")
        if 'claude' in providers:
            print(f'{side} usage: {usage_result(run)}')
        ledger = {bead: [] for bead in run['beads']}
        for row in run['ledger']:
            ledger[row['bead']].append(row)
        by_bead.append(ledger)
    if mixed:
        print('quota percentages are not comparable across providers and are not pooled')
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
    quota_cmd.add_argument('--provider', choices=tuple(CLI_VERSION_KEYS), default='cursor')
    usage_cmd = commands.add_parser('usage', help="total one run's Claude Code session tokens and cost")
    usage_cmd.add_argument('--run-id', required=True)
    usage_cmd.add_argument('sessions', type=Path, nargs='+', help='session JSONL files or directories')
    compare_cmd = commands.add_parser('compare', help='compare two runs on the same plan and base')
    compare_cmd.add_argument('left', type=Path)
    compare_cmd.add_argument('right', type=Path)
    args = parser.parse_args()
    try:
        if args.command == 'quota-snapshot':
            quota_snapshot(args.output, args.provider)
        elif args.command == 'usage':
            require(matches(args.run_id, ID), 'invalid run_id')
            print(json.dumps(claude_usage(args.run_id, args.sessions), indent=2))
        elif args.command == 'validate':
            read_manifest(args.manifest)
        else:
            compare(read_manifest(args.left), read_manifest(args.right))
    except (OSError, ValueError) as exc:
        parser.exit(2, f'{args.command}: {exc}\n')


if __name__ == '__main__':
    main()
