"""Append-only model call evidence, shared by review and fix planning.

The round owner supplies all earlier, settled tries in order on an authorized
repeat. A try has at most two logical slots: the call and its one correction.
An unanswered call doesn't consume a slot. Never trust a saved interpretation.
"""
import hashlib
import json
import os
import re
import tempfile
import time
import uuid

from infra.planner.preflight import unique_json_object
from infra.reviewer import fix_round
from infra.reviewer.findings import InvalidOutput


class Failed(Exception):
    def __init__(self, reason, *, stop=False, detail=''):
        super().__init__(reason)
        self.reason = reason
        self.stop = stop
        self.detail = detail


def digest(data):
    return hashlib.sha256(data).hexdigest()


def _sync(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish(path, record):
    """Publish a whole record or none, without replacing an earlier one."""
    data = (json.dumps(record, sort_keys=True) + '\n').encode()
    with tempfile.NamedTemporaryFile(dir=path.parent) as temp:
        temp.write(data)
        temp.flush()
        os.fsync(temp.fileno())
        os.link(temp.name, path)
    _sync(path.parent)
    return digest(data)


def _load(path):
    raw = path.read_bytes()
    try:
        record = json.loads(raw, object_pairs_hook=unique_json_object)
    except (ValueError, RecursionError):
        raise Failed('invalid_call_record', detail=path.name) from None
    if not isinstance(record, dict):
        raise Failed('invalid_call_record', detail=path.name)
    return record, digest(raw)


def _read(directory, number, inputs):
    prefix = f'call-{number}'
    start_path, end_path = directory / f'{prefix}.start.json', directory / f'{prefix}.end.json'
    stdout, stderr = directory / f'stream-{number}.jsonl', directory / f'stderr-{number}.txt'
    names = os.listdir(directory)
    if start_path.name not in names:
        if any(path.name in names for path in (end_path, stdout, stderr)):
            raise Failed('invalid_call_record', detail='missing call start')
        return None
    start, start_digest = _load(start_path)
    name = start.get('container')
    if (not isinstance(name, str) or not re.fullmatch(r'gascity-' + inputs['role'] + r'-[0-9a-f]{32}', name)
            or type(start.get('number')) is not int or type(start.get('timeout')) is not int
            or start != dict(inputs, container=name, number=number)):
        raise Failed('invalid_call_record', detail='wrong call inputs')
    if end_path.name not in names:
        return None
    end, end_digest = _load(end_path)
    try:
        data, errors = stdout.read_bytes(), stderr.read_bytes()
    except FileNotFoundError:
        raise Failed('invalid_call_record', detail='missing stream') from None
    status, elapsed = end.get('exit_code'), end.get('duration_ms')
    if ((status is not None and type(status) is not int) or type(elapsed) is not int or elapsed < 0
            or end != dict(start_sha256=start_digest, stdout_sha256=digest(data), stderr_sha256=digest(errors),
                           exit_code=status, duration_ms=elapsed)):
        raise Failed('invalid_call_record', detail='bad call end or stream digest')
    return data, errors, status, elapsed, end_digest


def obtain(output, previous, number, inputs, attempts, launch, judge):
    """Recover a slot or issue it once. judge applies the runner's transport checks.

    Output/schema checks follow this function, even on replay: refused answers
    still count, including the first answer that determines the retry prompt.
    """
    if number == 2:
        # Review repeats the very same prompt. Bind the correction to the
        # specific refused answer, not just its inputs.
        inputs = dict(inputs, corrects=attempts[0]['end_sha256'])
    stream, stderr = f'stream-{number}.jsonl', f'stderr-{number}.txt'
    for directory in (*previous, output):
        replayed = directory != output
        entry = dict(outcome='started', reported_model=None, tokens=None, duration_ms=None, exit_code=None,
                     stream=os.path.relpath(directory / stream, output), stderr=os.path.relpath(directory / stderr, output),
                     replayed=replayed, prompt_sha256=inputs['prompt_sha256'])
        if replayed:
            saved = _read(directory, number, inputs)
            if saved is None:
                continue
            data, errors, status, elapsed, end_digest = saved
            entry.update(exit_code=status, duration_ms=elapsed, end_sha256=end_digest)
            attempts.append(entry)
        else:
            if number == 1 and any({'call-2.start.json', 'call-2.end.json'}.intersection(os.listdir(old))
                                   for old in previous):
                raise Failed('invalid_call_record', detail='correction without first answer')
            name = f'gascity-{inputs["role"]}-{uuid.uuid4().hex}'
            start = output / f'call-{number}.start.json'
            start_digest = publish(start, dict(inputs, container=name, number=number))
            attempts.append(entry)
            started = time.monotonic()
            data = errors = b''
            try:
                status = launch(name, output / stream, output / stderr)
                elapsed = round((time.monotonic() - started) * 1000)
                entry.update(exit_code=status, duration_ms=elapsed)
                try:
                    data = (output / stream).read_bytes()
                except OSError:
                    errors = (output / stderr).read_bytes()
                    raise
                errors = (output / stderr).read_bytes()
                if digest(start.read_bytes()) != start_digest:
                    raise Failed('invalid_call_record', detail='call start changed during launch')
                _sync(output / stream)
                _sync(output / stderr)
                end = dict(start_sha256=start_digest, stdout_sha256=digest(data), stderr_sha256=digest(errors),
                           exit_code=status, duration_ms=elapsed)
                entry['end_sha256'] = publish(output / f'call-{number}.end.json', end)
            except BaseException as exc:
                entry['outcome'] = getattr(exc, 'reason', 'infra_error')
                if entry['duration_ms'] is None:
                    entry['duration_ms'] = round((time.monotonic() - started) * 1000)
                if isinstance(exc, OSError) and (data or errors):
                    # Look for stops even if only one stream is readable. Without
                    # an end record neither the answer nor its usage can count.
                    try:
                        judge(data, errors, status if data else None, entry.copy())
                    except InvalidOutput:
                        pass
                    except Failed as failure:
                        if failure.stop:
                            entry['outcome'] = failure.reason
                            raise
                raise
        try:
            return judge(data, errors, status, entry)
        except Failed as exc:
            entry['outcome'] = exc.reason
            step = 'review' if inputs['role'] == 'review' else 'plan-fix'
            if not replayed or fix_round.has_result(step, exc.reason):
                raise
            attempts.pop()  # This unanswered call is counted in its own try, not as the correction.
