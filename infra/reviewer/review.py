#!/usr/bin/env python3
"""Review one packet with a pinned model in a disposable container, then compute the verdict.

Exit status: 0 reviewed with no changes requested, 1 reviewed with changes
requested, 2 cannot review (a human must look), 3 the review failed, 4 the
review failed on a provider, quota or model error and the caller must stop.
"""
import argparse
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
import time
import uuid

if not __package__:  # run as a script, possibly with -I
    sys.path.append(str(Path(__file__).resolve().parents[2]))
from infra.reviewer import findings as review_findings  # noqa: E402
from infra.reviewer import packet as review_packet  # noqa: E402
from infra.reviewer.repro import command_sandbox  # noqa: E402

CHECKOUT = Path(__file__).resolve().parents[2]
PROMPT_TEMPLATE = Path(__file__).with_name('prompt-v1.txt')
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
# Wording is unverified against a live quota stop, so the match is broad. A
# match only ever stops work; it never turns a failure into a result.
PROVIDER_ERROR = re.compile(
    r'usage limit|quota|rate.?limit|too many requests|\b429\b|billing|payment'
    r'|model\b[^\n]*\b(?:unavailable|not available|not found|unknown|invalid|unsupported)'
    r'|(?:unavailable|unknown|invalid|unsupported)\b[^\n]*\bmodel', re.I)
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


class Failed(Exception):
    """The review did not produce a usable answer."""

    def __init__(self, reason, *, stop=False, detail=''):
        super().__init__(reason)
        self.reason = reason
        self.stop = stop
        self.detail = detail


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


def isolation(name):
    """Options shared by every reviewer container: nothing from the factory is visible or writable."""
    return [
        'docker', 'run', '--rm', '--name', name, '--pull', 'never',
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
    return [
        *isolation(name),
        '--mount', mount('type=bind', f'src={prompt_file}', 'dst=/packet/prompt.txt', 'readonly'),
        '--mount', mount('type=volume', f'source={args.login_volume}', f'volume-subpath={LOGIN_SUBPATH}',
                         f'target=/home/factory/{LOGIN_SUBPATH}', 'readonly', 'volume-nocopy'),
        '--entrypoint', '/bin/sh', args.image, '-c', LAUNCH, CLI, args.model,
    ]


def version_command(name, args):
    return [*isolation(name), '--network', 'none', '--entrypoint', CLI, args.image, '--version']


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
            signal.pthread_sigmask(signal.SIG_SETMASK, previous)
        if cleanup_failed:
            raise Failed('cleanup_failed', stop=True, detail=name)


def cli_version(args, scratch):
    name = f'gascity-review-{uuid.uuid4().hex}'
    with open(scratch / 'version', 'w+b') as stdout:
        status = run_container(version_command(name, args), name, stdout, subprocess.DEVNULL,
                               VERSION_TIMEOUT_SECONDS)
        stdout.seek(0)
        version = stdout.read(200).decode('utf-8', 'replace').strip()
    if status != 0 or not version or len(version) > 100 or not version.isprintable():
        raise Failed('cli_version_unavailable')
    return version


def stream_events(path):
    events = []
    with open(path, encoding='utf-8', errors='replace') as stream:
        for line in stream:
            try:
                event = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(event, dict):
                events.append(event)
    return events


def token_counts(usage):
    if (isinstance(usage, dict) and usage
            and all(type(count) is int and count >= 0 for count in usage.values())):
        return dict(usage)
    return None


def attempt(args, prompt_file, output, number, record):
    """One model call. Returns the model's text. Raises Failed or InvalidOutput."""
    entry = {'stream': f'stream-{number}.jsonl', 'stderr': f'stderr-{number}.txt', 'outcome': 'started',
             'exit_code': None, 'duration_ms': None, 'reported_model': None, 'tokens': None}
    record['attempts'].append(entry)
    name = f'gascity-review-{uuid.uuid4().hex}'
    started = time.monotonic()
    try:
        with open(output / entry['stream'], 'xb') as stdout, open(output / entry['stderr'], 'xb') as stderr:
            status = run_container(review_command(name, args, prompt_file), name, stdout, stderr, args.timeout)
        entry['duration_ms'] = round((time.monotonic() - started) * 1000)
        entry['exit_code'] = status
        if status is None:
            raise Failed('timeout')
        events = stream_events(output / entry['stream'])
        result = next((event for event in reversed(events) if event.get('type') == 'result'), {})
        entry['tokens'] = token_counts(result.get('usage'))
        text = result.get('result')
        with open(output / entry['stderr'], encoding='utf-8', errors='replace') as stderr:
            complaint = stderr.read(65536)
        failed = status != 0 or result.get('is_error') not in (None, False)
        if failed and isinstance(text, str):
            complaint += '\n' + text
        if PROVIDER_ERROR.search(complaint):
            raise Failed('provider_error', stop=True)
        if failed:
            raise Failed('cli_exit' if status else 'cli_error')
        models = [event.get('model') for event in events
                  if event.get('type') == 'system' and event.get('subtype') == 'init']
        if len(models) != 1 or not isinstance(models[0], str) or not models[0].strip():
            raise Failed('model_missing')
        entry['reported_model'] = models[0]
        if models[0] != args.reported_model:
            # Another model answered. More calls would spend an unapproved route.
            raise Failed('model_mismatch', stop=True)
        if not isinstance(text, str):
            raise review_findings.InvalidOutput('invalid_output', 'the stream has no result text')
        if PROVIDER_ERROR.search(text) and not text.lstrip().startswith('{'):
            # An error reported as an ordinary answer must not earn a rerun.
            raise Failed('provider_error', stop=True)
        output_json = review_findings.parse(text)
        if output_json['status'] == 'reviewed':
            review_findings.check_coverage(output_json, record['requirements'])
        entry['outcome'] = 'ok'
        return output_json
    except (Failed, review_findings.InvalidOutput) as exc:
        entry['outcome'] = exc.reason
        raise
    finally:
        if entry['duration_ms'] is None:
            entry['duration_ms'] = round((time.monotonic() - started) * 1000)


def total_tokens(attempts):
    counted = [entry['tokens'] for entry in attempts if entry['tokens'] is not None]
    if not counted or len(counted) != len(attempts):
        return None  # A sum that leaves out a call would understate the cost.
    total = {}
    for tokens in counted:
        for key, count in tokens.items():
            total[key] = total.get(key, 0) + count
    return total


def review(args, output, record):
    packet, digest = review_packet.load(args.packet)
    record.update(packet_sha256=digest, bead=packet['bead'], requirements=packet['requirements'])
    prefix = prompt_prefix()
    record['prompt_sha256'] = hashlib.sha256(prefix.encode()).hexdigest()
    sandbox = None if args.no_repro else command_sandbox(args.repro_command)
    with tempfile.TemporaryDirectory(prefix='gascity-review-') as scratch:
        scratch = Path(scratch).resolve()
        record['cli_version'] = cli_version(args, scratch)
        prompt_file = scratch / 'prompt.txt'
        # The shell drops trailing newlines when it passes the file as one argument.
        prompt_file.write_text((prefix + review_packet.render(packet)).rstrip('\n'), encoding='utf-8')
        prompt_file.chmod(0o444)
        try:
            answer = attempt(args, prompt_file, output, 1, record)
        except review_findings.InvalidOutput:
            # One rerun, for output that could not be used. Every other failure is final.
            answer = attempt(args, prompt_file, output, 2, record)
    record['reported_model'] = record['attempts'][-1]['reported_model']
    if answer['status'] == 'cannot_review':
        record.update(status='cannot_review', reason='reviewer_declined', status_reason=answer['status_reason'])
        return
    try:
        record.update(review_findings.post_process(answer, packet, sandbox))
    except review_findings.ReproFailed:
        raise Failed('repro_failed') from None
    record['status'] = 'reviewed'


def new_output_directory(path):
    try:
        parent = path.parent.resolve(strict=True)
        # Compare directory identity, not spelling (e.g. case-folded APFS).
        inside = any(directory.samefile(CHECKOUT) for directory in (parent, *parent.parents))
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
    parser.add_argument('--login-volume', required=True, help='Docker volume that holds the CLI login file')
    parser.add_argument('--model', required=True, help='pinned model slug')
    parser.add_argument('--reported-model', required=True,
                        help='exact model name the CLI reports for that slug; anything else fails the review')
    parser.add_argument('--timeout', type=int, default=DEFAULT_TIMEOUT_SECONDS, help='seconds per model call')
    repro = parser.add_mutually_exclusive_group(required=True)
    repro.add_argument('--repro-command', help='JSON array: the sandbox command bound to this candidate')
    repro.add_argument('--no-repro', action='store_true', help='record each repro as not run')
    parser.add_argument('--output', type=Path, required=True, help='new private directory outside the repository')
    parser.add_argument('packet', type=Path)
    args = parser.parse_args(argv)
    if not IMAGE.fullmatch(args.image):
        parser.error('the image must be pinned by ID or digest')
    if not VOLUME.fullmatch(args.login_volume):
        parser.error('invalid login volume name')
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


def main(argv=None):
    for stop in STOP_SIGNALS:
        signal.signal(stop, interrupted)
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
            record.update(status='cannot_review', reason=exc.reason)
        except review_packet.Refused as exc:
            record.update(reason=exc.reason)
        except review_findings.InvalidOutput as exc:
            record.update(reason=exc.reason, detail=exc.detail)
        except Failed as exc:
            record.update(reason=exc.reason, stop=exc.stop, **({'detail': exc.detail} if exc.detail else {}))
        except (OSError, subprocess.SubprocessError):
            record.update(reason='infra_error')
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
    except Failed as exc:  # a stop signal while recording
        record.update(status='review_failed', reason=exc.reason, stop=True, verdict=None)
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
