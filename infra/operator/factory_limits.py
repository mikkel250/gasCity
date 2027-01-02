"""Subscription checks for factory-run. Only a failed call can attest to its own refusal."""
from datetime import datetime, timezone
import json
import time

from infra.planner import preflight, runner

WEEK = 7 * 86400
WINDOWS = {'five_hour': 5 * 3600, 'seven_day': WEEK, 'seven_day_sonnet': WEEK, 'seven_day_opus': WEEK}


class Stop(Exception):
    """A result. Resume must show it, not try again."""


class Pause(Exception):
    """Resume later, without spending a try."""


class NoResult(Exception):
    """An interrupted tool, provider or Docker operation."""


def settings(root):
    path = root / 'stop-percent.json'
    try:
        data = json.loads(path.read_bytes(), object_pairs_hook=preflight.unique_json_object)
        if (isinstance(data, dict) and data.keys() <= {'claude', 'cursor', 'codex-1', 'codex-2'}
                and all(type(value) is int and 1 <= value <= 100 for value in data.values())):
            return data
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError):
        pass
    raise Stop(f'{path}: expected an object of stop percentages (1–100) for claude, cursor, codex-1 or codex-2')


def utc(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def due(record, stops):
    limit = record.get('limit')
    if not limit:
        return True
    if limit['kind'] == 'reserve':
        stop = stops.get(limit['provider'])
        if stop is None or stop > limit['record']['usedPercent']:
            return True
    return time.time() >= limit['reset']


def billing(events):
    if any(info.get('isUsingOverage') is not False or info.get('overageStatus') != 'rejected' for info in events):
        raise Stop('Claude paid overage is in use or not disabled')


def checked_refusal(provider, record, window, reset, windows):
    """The provider reader supplies its own rejection and a possibly separate reset reading."""
    now = time.time()
    if (not record or not isinstance(window, str) or window not in windows or type(reset) is not int
            or not now < reset <= now + windows[window]):
        return None
    return dict(provider=provider, kind='refusal', window=window, record=record, reset=reset)


def refusal(provider, events):
    """Read only structured events from the failed call. Cursor supplies no such event."""
    if provider != 'claude' or not events:
        return None
    billing(events)
    if events[-1].get('status') != 'rejected':
        return None
    blocked = []
    for event in events:
        if event.get('status') != 'rejected':
            continue
        window, reset = event.get('rateLimitType'), event.get('resetsAt')
        record = dict(status='rejected', rateLimitType=window, resetsAt=reset,
                      isUsingOverage=False, overageStatus='rejected')
        limit = checked_refusal(provider, record, window, reset, WINDOWS)
        if not limit:
            return None
        blocked.append(limit)
    return max(blocked, key=lambda limit: limit['reset'])


def claude_call(data, status):
    stream = runner.read_claude_stream(data, runner.READ_TOOLS)
    events = stream['limits']
    billing(events)
    result = stream['result']
    # An incomplete stream may contradict the events before the bad row.
    if (not stream['complete'] or not events or stream['api_key_sources'] != ['none'] or not stream['models']
            or stream['models'][0] != runner.HAIKU_MODEL
            or any(model not in (runner.HAIKU_MODEL, '<synthetic>') for model in stream['models'])
            or not (result.get('is_error') is True if result is not None else status)):
        return None
    # Only init rows set api_key_sources, and a rejection replaces an api_key_route failure.
    if any(json.loads(line).get('apiKeySource', 'none') != 'none' for line in data.split(b'\n') if line.strip()):
        return None
    return refusal('claude', events)


def reserve(run, used, reset):
    name = run.current['subscription']
    stop = run.stops.get(name)
    if stop is None:
        return
    if type(used) not in (int, float) or not 0 <= used <= 100:
        raise NoResult(f'{name} usage is missing or unreadable')
    if used < stop:
        return
    if run.provider != 'cursor':
        window, length = 'seven_day', WEEK
    else:
        window, length = 'allowance', 31 * 86400
        try:
            if not isinstance(reset, str) or not reset.endswith('Z'):
                raise ValueError
            reset = int(datetime.fromisoformat(reset).timestamp())
        except (ValueError, OverflowError):
            raise NoResult('Cursor allowance reset is missing or unreadable') from None
    now = time.time()
    if type(reset) is not int or not now < reset <= now + length:
        raise NoResult(f'{name} {window} reset is missing or unreadable')
    run.pause(dict(provider=name, kind='reserve', window=window, reset=reset,
                   record=dict(usedPercent=used, stopPercent=stop, resetsAt=reset)))
