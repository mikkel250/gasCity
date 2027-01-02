#!/usr/bin/env python3
"""Review one packet with the selected model in a disposable container, then compute the verdict.

Exit status: 0 reviewed with no changes requested, 1 reviewed with changes
requested, 2 cannot review (a human must look), 3 the review failed, 4 the
review failed on a provider, quota or model error and the caller must stop.
"""
import argparse
import contextlib
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import resource
import signal
import subprocess
import sys
import tempfile
import uuid

if not __package__:  # run as a script, possibly with -I
    sys.path.append(str(Path(__file__).resolve().parents[2]))
from infra.planner import runner  # noqa: E402
from infra.reviewer import calls  # noqa: E402
from infra.reviewer.calls import Failed  # noqa: E402
from infra.reviewer import findings as review_findings  # noqa: E402
from infra.reviewer import packet as review_packet  # noqa: E402
from infra.reviewer.repro import command_sandbox  # noqa: E402

PROMPT_TEMPLATE = Path(__file__).with_name('prompt-v2.txt')
DEFAULT_TIMEOUT_SECONDS = 300
VERSION_TIMEOUT_SECONDS = 60
STREAM_LIMIT_BYTES = 16 * 1024 * 1024
CLI = '/opt/cursor-agent/cursor-agent'
# The factory user in infra/Dockerfile. The login file is readable only by it.
FACTORY_USER = '10001:10001'
LOGIN_SUBPATH = '.config/cursor/auth.json'
LAUNCH = 'exec "$0" --print --mode ask --model "$1" --output-format stream-json --trust "$(cat /packet/prompt.txt)"'
IMAGE = re.compile(r'(?:[a-z0-9][a-z0-9._/:-]*@)?sha256:[0-9a-f]{64}')
VOLUME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]*')
MODEL = re.compile(r'[a-z0-9][a-z0-9.-]*')
PROVIDER_ERROR = runner.PROVIDER_ERROR
TOOL_EVENTS = ('tool_call', 'tool_use', 'tool_result')
# Stream events that can quote the packet, so their words say nothing about the provider.
CONTENT_EVENTS = ('user', 'assistant', 'thinking', *TOOL_EVENTS)
CONTENT_LINE = re.compile(r'\{\s*"type"\s*:\s*"(%s)"' % '|'.join(CONTENT_EVENTS))
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


class Arguments(argparse.ArgumentParser):
    def error(self, message):
        raise Failed('invalid_arguments', detail=message)


def prompt_prefix():
    """The filled prompt, up to and including PACKET START. Its hash names the arm."""
    template = PROMPT_TEMPLATE.read_text(encoding='utf-8')
    return (template.replace('{MAX_FINDINGS}', str(review_findings.MAX_FINDINGS))
            .replace('{SCHEMA}', review_findings.SCHEMA_TEXT.rstrip('\n')))


def mount(*fields):
    text = io.StringIO()
    csv.writer(text, lineterminator='').writerow(fields)
    return text.getvalue()


def isolation(name, *, create=False):
    """Options shared by every reviewer container: nothing from the factory is visible or writable."""
    return [
        'docker', *(['create'] if create else ['run', '--rm']), '--name', name, '--pull', 'never',
        '--label', f'org.gascity.review.pid={os.getpid()}',
        '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
        '--user', FACTORY_USER, '--pids-limit', '512', '--memory', '2g', '--memory-swap', '2g', '--cpus', '2',
        '--log-driver', 'none', '--workdir', '/review',
        '--tmpfs', '/review:ro,nosuid,nodev,noexec,size=1m',
        '--tmpfs', '/tmp:rw,nosuid,nodev,size=256m,mode=1777',
        '--tmpfs', '/home/factory:rw,nosuid,nodev,size=256m,uid=10001,gid=10001,mode=0700',
        # Hide the baked-in factory files and tools.
        '--tmpfs', '/opt/factory:ro,nosuid,nodev,noexec,size=1m',
        '--tmpfs', '/usr/local/bin:ro,nosuid,nodev,noexec,size=1m',
    ]


def review_command(name, args, prompt_file):
    prompt = mount('type=bind', f'src={prompt_file}', 'dst=/packet/prompt.txt', 'readonly')
    if args.model == runner.HAIKU_MODEL:
        return [*isolation(name, create=True), '--mount', prompt, '--entrypoint', '/bin/sh',
                *runner.CLAUDE_EFFORT, '--env', runner.CLAUDE_LOGIN, args.image, '-c', 'exec "$@" "$(cat /packet/prompt.txt)"', '_',
                runner.CLAUDE, *runner.cli_arguments(args.model)]
    if args.model == runner.CODEX_MODEL:  # The planner's own call: no tools, the prompt on stdin, one file of the login.
        return runner.container_command(name, args.image, 'bridge', runner.cli_arguments(args.model),
                                        login_volume=args.login_volume, entrypoint=runner.CODEX, prompt_file=prompt_file)
    return [
        *isolation(name), '--mount', prompt,
        '--mount', mount('type=volume', f'source={args.login_volume}', f'volume-subpath={LOGIN_SUBPATH}',
                         f'target=/home/factory/{LOGIN_SUBPATH}', 'readonly', 'volume-nocopy'),
        '--entrypoint', '/bin/sh', args.image, '-c', LAUNCH, CLI, args.model,
    ]


def version_command(name, args):
    cli = {runner.HAIKU_MODEL: runner.CLAUDE, runner.CODEX_MODEL: runner.CODEX}.get(args.model, CLI)
    return [*isolation(name), '--network', 'none', '--entrypoint', cli, args.image, '--version']


def limit_output():
    resource.setrlimit(resource.RLIMIT_FSIZE, (STREAM_LIMIT_BYTES, STREAM_LIMIT_BYTES))


def run_container(command, name, stdout, stderr, seconds):
    """Run to completion or to the deadline. Returns the exit status, or None on timeout."""
    cleanup_failed = False
    try:
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                              start_new_session=True, preexec_fn=limit_output) as child:
            try:
                return child.wait(timeout=seconds)
            except subprocess.TimeoutExpired:
                return None
            finally:
                if child.poll() is None:
                    os.killpg(child.pid, signal.SIGKILL)
    finally:
        # Killing the client does not stop the container, and a live one could
        # keep calling the model with the mounted login.
        previous = signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
        try:
            removed = subprocess.run(['docker', 'rm', '-f', name], capture_output=True, timeout=30,
                                     start_new_session=True)
            cleanup_failed = removed.returncode != 0 and b'No such container' not in removed.stderr
        except (OSError, subprocess.SubprocessError):
            cleanup_failed = True
        finally:
            try:
                signal.pthread_sigmask(signal.SIG_SETMASK, previous)
            except Failed:
                if not cleanup_failed:
                    raise
                # A pending stop must not hide a container still needing cleanup.
        if cleanup_failed:
            raise Failed('cleanup_failed', stop=True, detail=name)


def cli_version(args, scratch, output):
    name = f'gascity-review-{uuid.uuid4().hex}'
    with open(scratch / 'version', 'w+b') as stdout, \
            open(output / 'version-stderr.txt', 'xb', opener=lambda path, flags: os.open(path, flags, 0o600)) as stderr:
        status = run_container(version_command(name, args), name, stdout, stderr, VERSION_TIMEOUT_SECONDS)
        stdout.seek(0)
        version = stdout.read(200).decode('utf-8', 'replace').strip()
    if status != 0 or not version or len(version) > 100 or not version.isprintable():
        raise Failed('cli_version_unavailable')
    return version


def read_stream(data):
    """Read all events and diagnostic lines before deciding whether the call is usable."""
    ambiguous = False

    def fields(pairs):
        # A duplicate key could hide another model. Finish collecting provider
        # diagnostics, but never trust this stream as a response.
        nonlocal ambiguous
        obj = dict(pairs)
        ambiguous |= len(obj) != len(pairs)
        return obj

    events, other = [], []
    with io.StringIO(data.decode('utf-8', 'replace'), newline=None) as stream:
        for line in stream:
            try:
                event = json.loads(line, object_pairs_hook=fields)
            except (ValueError, RecursionError):
                event = None
            if isinstance(event, dict):
                events.append(event)
            elif match := CONTENT_LINE.match(line.lstrip()):
                # Preserve a cut-off tool or final assistant event; never fall back to an earlier answer.
                if match[1] in (*TOOL_EVENTS, 'assistant'):
                    events.append({'type': match[1]})
            else:
                other.append(line)
    return events, other, ambiguous


def event_complaint(event, result):
    """The part of one event that could carry a provider error, or ''."""
    kind = event.get('type')
    if kind in CONTENT_EVENTS or (kind == 'system' and event.get('subtype') == 'init'):
        return ''
    # Counts, timings and IDs can read as 429. The final answer is judged on its own.
    return json.dumps({key: value for key, value in event.items()
                       if key not in ('usage', 'modelUsage') and not key.endswith(('_id', '_ms'))
                       and not (event is result and key == 'result')}, ensure_ascii=False)


def is_review_text(text):
    """Whether the result text reads as a review, valid or not, rather than an error."""
    body = text.strip().removeprefix('```json').removeprefix('```').lstrip()
    return body.startswith('{') and ('"coverage"' in body or '"findings"' in body)


def token_counts(usage):
    if (isinstance(usage, dict) and usage
            and all(type(count) is int and count >= 0 for count in usage.values())):
        return dict(usage)
    return None


def packet_lookup(event):
    """Accept only known Cursor lookups in the two read-only packet directories."""
    call = event.get('tool_call')
    if (event.get('type') != 'tool_call' or event.get('subtype') not in ('started', 'completed')
            or not isinstance(call, dict)):
        return False
    keys = call.keys() - {'hookAdditionalContexts', 'toolCallId', 'startedAtMs', 'completedAtMs'}
    if len(keys) != 1:
        return False
    key, = keys
    tool = call[key]
    args = tool.get('args') if isinstance(tool, dict) else None
    if not isinstance(args, dict) or tool.keys() - {'args', 'result'}:
        return False
    if key == 'getMcpToolsToolCall':
        return (args.keys() <= {'server', 'toolName', 'toolCallId'} and args.get('server') == 'cursor'
                and isinstance(args.get('toolName'), str) and bool(args['toolName']))
    fields = {
        'readToolCall': {'path', 'offset', 'limit'}, 'globToolCall': {'targetDirectory', 'globPattern'},
        'grepToolCall': {'path', 'pattern', 'glob', 'outputMode', 'caseInsensitive', 'headLimit'},
        'listToolCall': {'path'}, 'lsToolCall': {'path'},
    }
    if key not in fields or not args.keys() <= fields[key]:
        return False
    path = args.get('targetDirectory' if key == 'globToolCall' else 'path')
    if not isinstance(path, str) or not re.fullmatch(r'[A-Za-z0-9_./-]+', path) or '..' in Path(path).parts:
        return False
    # Relative paths start in /review. Glob patterns must not redirect the search.
    pattern = args.get('globPattern', args.get('glob', '*'))
    target = Path('/review') / path
    return ((target.is_relative_to('/review') or target.is_relative_to('/packet'))
            and isinstance(pattern, str) and not pattern.startswith('/') and '..' not in pattern
            and re.fullmatch(r'[a-zA-Z0-9_.*?/-]+', pattern) is not None)


def last_message(events):
    # Cursor joins all assistant messages in result, including any preamble.
    for event in reversed(events):
        if event.get('type') == 'assistant':
            message = event.get('message')
            content = message.get('content') if isinstance(message, dict) else None
            if isinstance(content, list):
                return ''.join(part['text'] for part in content
                               if isinstance(part, dict) and isinstance(part.get('text'), str))
            break
    return None


def check_provider(data, errors, status, answer_like, entry, count_tokens, *, record_tools=False, claude=False):
    """A provider stop takes precedence even over a timeout or nonzero exit."""
    events, other, ambiguous = read_stream(data)
    if record_tools:
        # Record calls even on provider stops. Tool results stay in the private stream.
        tools = [node for event in events for node in review_packet.json_nodes(event)
                 if isinstance(node, dict) and node.get('type') in TOOL_EVENTS]
        entry['tool_calls'] = [{k: v for k, v in tool.items() if k in ('type', 'subtype', 'call_id', 'tool_call')}
                               for tool in tools]
        for tool in tools:
            if isinstance(call := tool.get('tool_call'), dict):
                for value in call.values():
                    if isinstance(value, dict):
                        value.pop('result', None)
    result = next((event for event in reversed(events) if event.get('type') == 'result'), {})
    entry['tokens'] = count_tokens(result.get('usage'))
    text = result.get('result')
    failed = status != 0 or result.get('is_error') not in (None, False)
    complaints = [errors.decode('utf-8', 'replace'), *other]
    # Normal Claude quota telemetry contains the words "rate_limit" even on a successful call.
    complaints.extend(event_complaint(event, result) for event in events
                      if not (claude and event.get('type') == 'rate_limit_event'))
    answer = last_message(events)
    if isinstance(text, str) and (failed or not (answer and text.endswith(answer) and answer_like(answer))):
        complaints.append(text)
    if answer and not answer_like(answer):
        complaints.append(answer)
    if any(PROVIDER_ERROR.search(complaint) for complaint in complaints):
        raise Failed('provider_error', stop=True)
    if ambiguous:
        raise Failed('cli_error', stop=True, detail='duplicate JSON key in CLI stream')
    return events, result, failed


def claude_answer(data, errors, status, answer_like, entry, *, tools=()):
    check_provider(data, errors, status, answer_like, entry, runner.token_counts, record_tools=True, claude=True)
    if entry['tool_calls'] and not tools:
        raise Failed('tool_used')
    if status is None:
        raise Failed('timeout')
    stream = runner.read_claude_stream(data, tools)
    entry['reported_model'] = next(iter(stream['models']), None)
    try:
        return runner.judge_claude(stream, status)
    except runner.Refused as exc:
        raise Failed(exc.reason, stop=exc.reason != 'tool_used') from None


def codex_answer(data, status, entry):
    """The stream was checked for login values before it was saved. A limit, login or model refusal is a stop."""
    stream = runner.read_codex_stream(data)
    entry['tokens'] = runner.token_counts((stream['result'] or {}).get('usage'))  # It never names the served model.
    if status is None:
        raise Failed('timeout')
    try:
        return runner.judge_codex(stream, status)
    except runner.Refused as exc:
        raise Failed(exc.reason, stop=exc.reason not in ('tool_used', 'no_result')) from None


def attempt(args, prompt_file, output, number, record, previous):
    def launch(name, stream, errors):
        command = review_command(name, args, prompt_file)
        if args.model in (runner.HAIKU_MODEL, runner.CODEX_MODEL):
            limits = (STREAM_LIMIT_BYTES,) * 2 if args.model == runner.HAIKU_MODEL else None
            try:
                return runner.run_container(command, name, stream, errors, args.timeout, limits=limits)
            except runner.Refused as exc:
                if exc.reason == 'timeout':
                    # Both discard partial streams. Record a completed timeout like Cursor for replay.
                    stream.touch()
                    errors.touch()
                    return None
                raise Failed(exc.reason, stop=True, detail=exc.detail) from None
        with stream.open('xb') as stdout, errors.open('xb') as stderr:
            return run_container(command, name, stdout, stderr, args.timeout)

    def cursor_answer(data, errors, status, entry):
        events, result, failed = check_provider(data, errors, status, is_review_text, entry, token_counts,
                                               record_tools=True)
        inits = [event for event in events if event.get('type') == 'system' and event.get('subtype') == 'init']
        models = [event.get('model') for event in inits]
        reported = [model for model in models if model is not None and str(model).strip()]
        # Auto selects its own model. Still require one nonblank name, and record what answered.
        expected = reported[0] if args.model == 'auto' and reported else args.reported_model
        for model in reported:
            entry['reported_model'] = str(model)
            if not isinstance(model, str) or model != expected:
                raise Failed('model_mismatch', stop=True)
        if any(event.get('apiKeySource') != 'login' for event in inits):
            raise Failed('api_key_route', stop=True)
        if not all(packet_lookup(tool) for tool in entry.get('tool_calls', [])):
            raise Failed('tool_used')
        if status is None:
            raise Failed('timeout')
        if failed:
            raise Failed('cli_exit' if status else 'cli_error')
        if len(models) != 1 or len(reported) != 1:
            raise Failed('model_missing')
        text = last_message(events)
        if (text is None or result.get('subtype') != 'success' or result.get('is_error') is not False
                or not isinstance(result.get('result'), str) or not result['result'].endswith(text)
                or events[-1] is not result):
            raise Failed('cli_error')
        return text

    def judge(data, errors, status, entry):
        if args.model == runner.HAIKU_MODEL:
            text = claude_answer(data, errors, status, is_review_text, entry)
        elif args.model == runner.CODEX_MODEL:
            text = codex_answer(data, status, entry)
        else:
            text = cursor_answer(data, errors, status, entry)
        output_json = review_findings.parse(text)
        if output_json['status'] == 'reviewed':
            review_findings.check_coverage(output_json, record['requirements'])
        entry['outcome'] = 'ok'
        return output_json

    inputs = dict(role='review', prompt_sha256=calls.digest(prompt_file.read_bytes()), model=args.model,
                  reported_model=args.reported_model, image=args.image, timeout=args.timeout,
                  cli_version=record['cli_version'], packet_sha256=record['packet_sha256'])
    try:
        return calls.obtain(output, previous, number, inputs, record['attempts'], launch, judge)
    except review_findings.InvalidOutput as exc:
        record['attempts'][-1]['outcome'] = exc.reason
        raise


def total_tokens(attempts):
    counted = [entry['tokens'] for entry in attempts if entry['tokens'] is not None]
    if not counted or len(counted) != len(attempts):
        return None  # A sum that leaves out a call would understate the cost.
    total = {}
    for tokens in counted:
        for key, count in tokens.items():
            total[key] = total.get(key, 0) + count
    return total


def review(args, output, record, *, previous=()):
    previous = tuple(previous)  # Both slots must see all earlier tries.
    packet, digest = review_packet.load(args.packet)
    record.update(packet_sha256=digest, bead=packet['bead'], requirements=packet['requirements'])
    prefix = prompt_prefix()
    record['prompt_sha256'] = hashlib.sha256(prefix.encode()).hexdigest()
    sandbox = None if args.no_repro else command_sandbox(args.repro_command)
    with tempfile.TemporaryDirectory(prefix='gascity-review-') as scratch:
        scratch = Path(scratch).resolve()
        record['cli_version'] = cli_version(args, scratch, output)
        prompt_file = scratch / 'prompt.txt'
        # The shell drops trailing newlines when it passes the file as one argument.
        prompt_file.write_text((prefix + review_packet.render(packet)).rstrip('\n'), encoding='utf-8')
        prompt_file.chmod(0o444)
        try:
            answer = attempt(args, prompt_file, output, 1, record, previous)
        except review_findings.InvalidOutput:
            # One rerun, for output that could not be used. Every other failure is final.
            answer = attempt(args, prompt_file, output, 2, record, previous)
    record['reported_model'] = record['attempts'][-1]['reported_model']
    if answer['status'] == 'cannot_review':
        record.update(status='cannot_review', reason='reviewer_declined', status_reason=answer['status_reason'])
        return
    try:
        record.update(review_findings.post_process(answer, packet, sandbox))
    except review_findings.ReproFailed as exc:
        raise Failed('repro_failed', detail=str(exc)) from None
    if record['verdict'] is None:
        record.update(status='cannot_review', reason='unresolved_requirement')
    else:
        record['status'] = 'reviewed'


def new_output_directory(path):
    try:
        parent = path.parent.resolve(strict=True)
        inside = review_packet.inside_checkout(parent)
        if not inside:
            (parent / path.name).mkdir(mode=0o700)
    except OSError:
        raise Failed('invalid_arguments', detail='the output directory must be new, in an existing directory') from None
    if inside:
        # Raw streams repeat the packet, which may be held-out material.
        raise Failed('invalid_arguments', detail='the output directory belongs outside the repository')
    return parent / path.name


def parse_arguments(argv):
    parser = Arguments(description=__doc__, allow_abbrev=False,
                       formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--image', required=True, help='pinned factory image: sha256:<id> or name@sha256:<digest>')
    parser.add_argument('--login-volume', help='Docker volume with the Cursor or Codex login; omit for Claude')
    parser.add_argument('--model', required=True, help='model slug or auto')
    parser.add_argument('--reported-model', required=True,
                        help='expected model name (auto accepts any single nonblank name)')
    parser.add_argument('--timeout', type=int, default=DEFAULT_TIMEOUT_SECONDS, help='seconds per model call')
    repro = parser.add_mutually_exclusive_group(required=True)
    repro.add_argument('--repro-command', help='JSON array: the sandbox command bound to this candidate')
    repro.add_argument('--no-repro', action='store_true', help='record each repro as not run')
    parser.add_argument('--output', type=Path, required=True, help='new private directory outside the repository')
    parser.add_argument('packet', type=Path)
    args = parser.parse_args(argv)
    if not IMAGE.fullmatch(args.image):
        parser.error('the image must be pinned by ID or digest')
    if args.model == runner.HAIKU_MODEL:
        if args.login_volume is not None or args.reported_model != args.model:
            parser.error('Haiku uses the Claude subscription and must report the requested model')
    elif not args.login_volume or not VOLUME.fullmatch(args.login_volume):
        parser.error('invalid login volume name')
    if args.model == runner.CODEX_MODEL and args.reported_model != args.model:
        parser.error('Codex cannot report the model that answered; give the requested one')
    if not MODEL.fullmatch(args.model) or args.model.endswith('-fast'):
        parser.error('invalid model slug, or a fast variant')
    if not args.reported_model.strip() or not 1 <= args.timeout <= 3600:
        parser.error('invalid reported model or timeout')
    if args.repro_command is not None:
        try:
            args.repro_command = json.loads(args.repro_command)
        except ValueError:
            args.repro_command = None
        if (not isinstance(args.repro_command, list) or not args.repro_command
                or not all(isinstance(part, str) and part for part in args.repro_command)):
            parser.error('the repro command must be a JSON array of strings')
    return args


def interrupted(_signum, _frame):
    raise Failed('interrupted', stop=True)


def run(argv):
    """Review one packet and return the record and the directory it was written to."""
    record = {'schema': 1, 'status': 'review_failed', 'reason': '', 'stop': False, 'verdict': None, 'attempts': []}
    output = None
    try:
        try:
            args = parse_arguments(argv)
            output = new_output_directory(args.output)
            record.update(image=args.image, model=args.model, expected_reported_model=args.reported_model,
                          timeout_seconds=args.timeout, max_findings=review_findings.MAX_FINDINGS,
                          repro_sandbox='none' if args.no_repro else 'command')
            review(args, output, record)
        except review_packet.CannotReview as exc:
            record.update(status='cannot_review', reason=exc.reason, detail=exc.detail)
        except review_packet.Refused as exc:
            record.update(reason=exc.reason, detail=exc.detail)
        except review_findings.InvalidOutput as exc:
            record.update(reason=exc.reason, detail=exc.detail)
        except Failed as exc:
            record.update(reason=exc.reason, stop=exc.stop, **({'detail': exc.detail} if exc.detail else {}))
        except (OSError, subprocess.SubprocessError):
            record.update(reason='infra_error')
        except Exception as exc:
            # An uncaught exception would exit 1, which means "changes requested".
            record.update(status='review_failed', reason='internal_error', detail=type(exc).__name__)
        record['tokens'] = total_tokens(record['attempts'])
        record['duration_ms'] = sum(entry['duration_ms'] or 0 for entry in record['attempts'])
        if record['status'] != 'reviewed':
            # Never leave a verdict or findings beside a failure.
            record['verdict'] = None
        if output is not None:
            with open(output / 'findings.json', 'x', encoding='utf-8',
                      opener=lambda path, flags: os.open(path, flags, 0o600)) as handle:
                json.dump(record, handle, indent=2, sort_keys=True)
                handle.write('\n')
    except Exception as exc:  # recording was interrupted or findings.json could not be written
        record.update(status='review_failed', verdict=None)
        if not record['stop']:  # keep the reason for a stop
            if isinstance(exc, Failed):
                record.update(reason=exc.reason, stop=exc.stop)
            else:
                record['reason'] = 'internal_error'
        if output is not None:
            with contextlib.suppress(OSError):
                (output / 'findings.json').unlink(missing_ok=True)
            output = None
    return record, output


def main(argv=None):
    for stop in STOP_SIGNALS:
        signal.signal(stop, interrupted)
    record, output = run(argv)
    summary = {key: record.get(key) for key in ('schema', 'status', 'reason', 'stop', 'verdict')}
    if record.get('reason') == 'invalid_arguments':
        summary['detail'] = record.get('detail', '')
    summary['findings'] = str(output / 'findings.json') if output is not None else None
    print(json.dumps(summary, sort_keys=True))
    if record['status'] == 'reviewed':
        return 1 if record['verdict'] == 'request_changes' else 0
    if record['status'] == 'cannot_review':
        return 2
    return 4 if record['stop'] else 3


if __name__ == '__main__':
    raise SystemExit(main())
