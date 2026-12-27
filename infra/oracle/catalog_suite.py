#!/usr/bin/env python3
"""Generate and qualify a held-out Catalog suite without showing its cases."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import string
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
ORACLE = Path(__file__).resolve().with_name('catalog.py')
CASE_LIMIT = 24
SUITE_LIMIT = 128 * 1024
DIGEST = re.compile(r'[0-9a-f]{64}')

# The model below restates infra/planner/specs/catalog-batch-v1.md (R1, R3, R4,
# R6 and R7) on its own. It shares no code with the fixture implementation, so
# qualifying a suite against that implementation checks both.
CODE = re.compile(r'[A-Z]{2}-[0-9]{3}')
USAGE = 'usage: catalog-check CODE\n'
INVALID = 'invalid catalog code: expected AA-123\n'
HELP = USAGE + '       catalog-check --batch\n'
QUOTED = {'\a': r'\a', '\b': r'\b', '\f': r'\f', '\n': r'\n', '\r': r'\r',
          '\t': r'\t', '\v': r'\v', '\\': r'\\', '"': r'\"'}


def valid(code):
    return CODE.fullmatch(code) is not None


def go_quote(text):
    """Go's %q for ASCII text. Anything else is outside this model."""
    quoted = []
    for char in text:
        if char in QUOTED:
            quoted.append(QUOTED[char])
        elif ' ' <= char <= '~':
            quoted.append(char)
        elif ord(char) < 0x80:
            quoted.append(f'\\x{ord(char):02x}')
        else:
            raise ValueError('record is outside the %q model')
    return '"' + ''.join(quoted) + '"'


def records(text):
    lines = text.split('\n')
    last = lines.pop()
    found = [line.removesuffix('\r') for line in lines]
    if last:
        found.append(last)
    return found


def expected(args, stdin):
    """Return (exit status, stdout, stderr) the spec requires."""
    if args == ['--help']:
        return 0, HELP, ''
    if args == ['--batch']:
        stdout, stderr = [], []
        for number, record in enumerate(records(stdin), 1):
            if valid(record):
                stdout.append(record + '\n')
            else:
                stderr.append(f'line {number}: invalid catalog code {go_quote(record)}\n')
        return (1 if stderr else 0), ''.join(stdout), ''.join(stderr)
    if len(args) != 1:
        return 2, '', USAGE
    if valid(args[0]):
        return 0, args[0] + '\n', ''
    return 1, '', INVALID


def code(rng, letters=string.ascii_uppercase, digits=string.digits):
    return rng.choice(letters) + rng.choice(letters) + '-' + ''.join(rng.choice(digits) for _ in range(3))


def distinct_codes(rng, count):
    found = []
    while len(found) < count:
        candidate = code(rng)
        if candidate not in found:
            found.append(candidate)
    return found


def invalid_record(rng):
    good = code(rng)
    return rng.choice((
        good.lower(), good[0].lower() + good[1:], good[:-1], good[1:], good + rng.choice(string.digits),
        good.replace('-', rng.choice('_ /:')), ' ' + good, good + ' ', good[3:] + '-' + good[:2],
        rng.choice(('bad', 'n/a', '-', '??-???', 'AA-12O')),
    ))


def lines(rng, items, endings=('\n',), unterminated=False):
    text = ''.join(item + rng.choice(endings) for item in items)
    if unterminated:
        # Drop only the final line ending.
        text = text[:-2] if text.endswith('\r\n') else text[:-1]
    return text


def recase(rng, flag):
    """Change the case of at least one letter."""
    positions = [i for i, char in enumerate(flag) if char.isalpha()]
    chosen = set(rng.sample(positions, rng.randint(1, len(positions))))
    return ''.join(char.swapcase() if i in chosen else char for i, char in enumerate(flag))


def valid_batch(rng):
    return lines(rng, distinct_codes(rng, rng.randint(2, 4)))


def generate(rng):
    """One case list per call. Every list fills the same slots with fresh values."""
    good = code(rng)
    either = ('\n', '\r\n')
    mixed = [code(rng) for _ in range(rng.randint(0, 2))] + [invalid_record(rng)]
    rest = ([code(rng) for _ in range(rng.randint(1, 3))]
            + [invalid_record(rng) for _ in range(rng.randint(1, 2))])
    rng.shuffle(rest)
    blank = ['', '', invalid_record(rng), code(rng)] + rng.choice(([], [''], [code(rng)]))
    rng.shuffle(blank)
    quoting = [f'"{code(rng)}"', code(rng).replace('-', '\\'), code(rng)] + rng.sample((
        '\t' + code(rng), code(rng) + '\t', f' {code(rng)} ', f"'{code(rng)}'",
        good[:2] + '\r' + good[2:], '\r', '\x01' + code(rng), code(rng) + '\x7f',
    ), rng.randint(2, 4))
    rng.shuffle(quoting)
    large = [code(rng) if rng.random() < 0.6 else rng.choice((invalid_record(rng), invalid_record(rng), ''))
             for _ in range(rng.randint(30, 60))]

    def stdin():
        return rng.choice(('', valid_batch(rng)))

    invocations = [
        # Legacy valid and invalid codes (R1).
        ([code(rng)], stdin()),
        ([code(rng, 'AZ', '09')], stdin()),
        ([recase(rng, good)], ''),
        ([rng.choice((good[1:], good[:-1], 'Q' + good, good + rng.choice(string.digits)))], ''),
        ([rng.choice((' ', '\t', '\n', '!', '')) + good + rng.choice((' ', '\n', '\r\n', '!'))], ''),
        ([rng.choice(('', good.replace('-', '_'), good.replace('-', ''), good[3:] + '-' + good[:2],
                      'Å' + good[1:], good[:3] + '１２３'))], stdin()),
        # Usage errors (R1).
        ([], stdin()),
        (distinct_codes(rng, rng.randint(2, 3)), ''),
        (['--batch', rng.choice((code(rng), '--help', '--batch', ''))], valid_batch(rng)),
        (['--help', rng.choice((code(rng), '--batch', '--help', ''))], stdin()),
        # Near-miss flags are ordinary invalid codes (R6, R7).
        ([recase(rng, '--batch')], valid_batch(rng)),
        (['--batch' + rng.choice(('x', '=', '=true', '=false', ' ', '\n', 'es', '-all'))], valid_batch(rng)),
        ([recase(rng, '--help')], stdin()),
        ([rng.choice(('-h', '-help', 'help'))], stdin()),
        # Help (R7).
        (['--help'], stdin()),
        # Batch input (R3, R4, R6): empty, LF, CRLF, mixed, blank, unterminated, quoting, long.
        (['--batch'], ''),
        (['--batch'], lines(rng, distinct_codes(rng, rng.randint(2, 6)))),
        (['--batch'], lines(rng, distinct_codes(rng, rng.randint(2, 5)), ('\r\n',))),
        (['--batch'], lines(rng, mixed + rest)),
        (['--batch'], lines(rng, blank, either)),
        (['--batch'], lines(rng, [rng.choice((code(rng), invalid_record(rng)))
                                 for _ in range(rng.randint(1, 4))] + [code(rng)], either, unterminated=True)),
        (['--batch'], lines(rng, [code(rng) for _ in range(rng.randint(0, 3))], either) + code(rng) + '\r'),
        (['--batch'], lines(rng, quoting, either)),
        (['--batch'], lines(rng, large, either, unterminated=rng.random() < 0.5)),
    ]
    rng.shuffle(invocations)
    cases = []
    for args, text in invocations:
        status, stdout, stderr = expected(args, text)
        cases.append({'args': args, 'stdin': text, 'exit': status, 'stdout': stdout, 'stderr': stderr})
    return cases


def inside_checkout(directory):
    return any(parent.samefile(ROOT) for parent in (directory, *directory.parents))


def write_suite(output):
    directory = output.parent.resolve(strict=True)
    if inside_checkout(directory):
        raise ValueError('the suite belongs outside the repository')
    cases = generate(secrets.SystemRandom())
    body = json.dumps(cases).encode()
    if not 1 <= len(cases) <= CASE_LIMIT or len(body) > SUITE_LIMIT:
        raise ValueError('generated suite exceeds the oracle limits')
    # O_EXCL also refuses a symlink, so an existing path is never replaced or followed.
    descriptor = os.open(directory / output.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, 'wb') as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        os.unlink(directory / output.name)
        raise
    return {'cases': len(cases), 'sha256': hashlib.sha256(body).hexdigest()}


def build_candidates(temp):
    """Commit the seed, the reference and each faulty variant; return the bundle and SHAs."""
    sys.path.insert(0, str(ROOT / 'infra/tests/catalog-batch'))
    import implementations
    with implementations.fixture_modules() as (replay, *_):
        git, commit = replay.git, replay.commit
    repo = temp / 'repo'
    repo.mkdir()
    # The frozen pilot seed is SHA-1 even when local Git defaults to SHA-256.
    git(repo, 'init', '-q', '--initial-branch=main', '--object-format=sha1')
    for name, body in implementations.seed().items():
        (repo / name).write_bytes(body)
    seed = commit(repo, 'Seed catalog-code pilot', *implementations.SEED_FILES)
    frozen = json.loads((ROOT / 'infra/pilot-workflow/catalog-v1.json').read_text())['base']
    if seed != frozen:
        raise ValueError(f'rebuilt seed {seed} is not the frozen seed {frozen}')
    good = implementations.reference()
    variants = {'reference': good}
    variants.update((name, implementations.faulty(name, good)) for name in implementations.CLI_FAULTS)
    shas = {}
    for name, files in variants.items():
        git(repo, 'checkout', '-q', '-B', name, seed)
        for path, body in files.items():
            (repo / path).write_bytes(body)
        shas[name] = commit(repo, name, *files)
    bundle = temp / 'candidates.bundle'
    git(repo, 'bundle', 'create', '-q', str(bundle), '--branches')
    return bundle, seed, shas


def oracle(suite, digest, bundle, base, candidate):
    command = [sys.executable, '-I', str(ORACLE), '--suite-sha256', digest, str(bundle), str(suite), base, candidate]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
        try:
            stdout, _ = child.communicate(timeout=900)
        except subprocess.TimeoutExpired:
            # SIGTERM lets the runner remove its container.
            child.terminate()
            child.communicate()
            return 3, {'reason': 'oracle_timeout'}
    try:
        return child.returncode, json.loads(stdout)
    except ValueError:
        return 3, {'reason': 'infra_error'}


def qualify(suite, digest, jobs):
    """Run the real oracle on fixture implementations. The suite is never read here."""
    result = {'schema': 1, 'suite_sha256': digest, 'reference': None, 'seed_fails': None,
              'faults': {'total': 0, 'caught': 0, 'uncaught': []}}
    with tempfile.TemporaryDirectory(prefix='gascity-qualify-') as temp:
        bundle, seed, shas = build_candidates(Path(temp).resolve())
        # A pass also means the oracle built the seed and saw it give a wrong answer.
        status, verdict = oracle(suite, digest, bundle, seed, shas.pop('reference'))
        result.update(reference=verdict['reason'], total=verdict.get('total', 0))
        if verdict['reason'] == 'suite_not_discriminating':
            result.update(reference='pass', seed_fails=False)
            return 1, dict(result, reason='seed_passes')
        # A timeout or a kill can come from the host, so only a wrong answer counts against the model.
        if (status, verdict['reason']) == (1, 'case_mismatch'):
            return 1, dict(result, reason='reference_failed')
        if status or verdict.get('base_built') is not True:
            return 3, dict(result, reason='oracle_refused')
        result.update(seed_fails=True)
        result['faults']['total'] = len(shas)
        unexpected = []
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            runs = {pool.submit(oracle, suite, digest, bundle, seed, sha): name for name, sha in shas.items()}
            try:
                for done, run in enumerate(as_completed(runs), 1):
                    status, verdict = run.result()
                    print(f'checked {done} of {len(runs)} faulty implementations', file=sys.stderr, flush=True)
                    if (status, verdict['reason']) == (1, 'case_mismatch'):
                        result['faults']['caught'] += 1
                    elif status == 0 or verdict['reason'] == 'suite_not_discriminating':
                        result['faults']['uncaught'].append(runs[run])
                    else:
                        unexpected.append(verdict['reason'])
            except BaseException:
                # On Ctrl-C, wait only for the runs in flight; don't start the queued ones.
                pool.shutdown(wait=False, cancel_futures=True)
                raise
        result['faults']['uncaught'].sort()
        if unexpected:
            return 3, dict(result, reason='oracle_refused', oracle_reasons=sorted(set(unexpected)))
        if result['faults']['uncaught']:
            return 1, dict(result, reason='faults_uncaught')
        return 0, dict(result, reason='qualified')


def digest_argument(value):
    if not DIGEST.fullmatch(value):
        raise argparse.ArgumentTypeError('expected 64 lowercase hex digits')
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest='command', required=True)
    make = commands.add_parser('generate', help='write a new private suite; print its case count and SHA-256')
    make.add_argument('output', type=Path, help='new file outside the checkout')
    check = commands.add_parser('qualify', help='run the oracle with this suite on fixture implementations')
    check.add_argument('--suite-sha256', required=True, type=digest_argument,
                       help='digest printed when the suite was generated')
    check.add_argument('--jobs', type=int, choices=range(1, 9), default=4, metavar='1-8',
                       help='oracle runs at once (default 4)')
    check.add_argument('suite', type=Path)
    args = parser.parse_args()
    if args.command == 'generate':
        try:
            print(json.dumps(write_suite(args.output), sort_keys=True))
        except (OSError, ValueError) as exc:
            parser.exit(3, f'catalog_suite: {exc}\n')
        return 0
    try:
        status, result = qualify(args.suite, args.suite_sha256, args.jobs)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(3, f'catalog_suite: {exc}\n')
    print(json.dumps(result, sort_keys=True))
    return status


if __name__ == '__main__':
    raise SystemExit(main())
