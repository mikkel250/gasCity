#!/usr/bin/env python3
"""Replay the public C1 reference changes in a disposable Git repository."""
import argparse
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile

FIXTURES = Path(__file__).resolve().parent
TEST = 'catalog_c1_test.go'
MODULE = 'example.invalid/gascity/catalog-check'
# Don't let a caller's Git environment redirect the disposable worktrees.
ENV = dict({k: v for k, v in os.environ.items() if not k.startswith('GIT_')},
           GOTOOLCHAIN='local', GOENV='off', GOWORK='off',
           GOPROXY='off', GOSUMDB='off', GOFLAGS='', CGO_ENABLED='0',
           GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
           GIT_AUTHOR_NAME='Gas City Pilot', GIT_COMMITTER_NAME='Gas City Pilot',
           GIT_AUTHOR_EMAIL='pilot@example.invalid', GIT_COMMITTER_EMAIL='pilot@example.invalid',
           GIT_AUTHOR_DATE='2026-12-06T00:00:00Z', GIT_COMMITTER_DATE='2026-12-06T00:00:00Z')


def run(cwd, *args, check=True, text=True):
    result = subprocess.run(args, cwd=cwd, env=ENV, text=text, capture_output=True, timeout=60)
    if check and result.returncode:
        raise RuntimeError(f'{args!r} exited {result.returncode}: '
                           f'stdout={result.stdout!r}, stderr={result.stderr!r}')
    return result


def git(cwd, *args):
    return run(cwd, 'git', *args).stdout.rstrip('\n')


def commit(repo, message, *paths):
    git(repo, 'add', '--', *paths)
    git(repo, 'commit', '-m', message)
    return git(repo, 'rev-parse', 'HEAD')


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def go_test(source, *flags):
    result = run(source, 'go', 'test', '-count=1', '-json', *flags, './...', check=False)
    return result.returncode, [json.loads(line) for line in result.stdout.splitlines()], result.stderr


def expected_red(result):
    status, events, stderr = result
    build = f'{MODULE} [{MODULE}.test]'
    outputs = [e['Output'] for e in events if e['Action'] == 'build-output']
    return (status == 1 and not stderr
            and len(outputs) >= 2 and outputs[0] == f'# {build}\n'
            and all(re.fullmatch(r'\./catalog_c1_test\.go:\d+:\d+: undefined: validCatalogCode\n', line)
                    for line in outputs[1:])
            and [e['ImportPath'] for e in events if e['Action'] == 'build-fail'] == [build]
            and [e.get('FailedBuild') for e in events if e['Action'] == 'fail'] == [build])


def cli_args():
    codes = (
        'AB-123', 'ZZ-000', 'AA-000', 'AZ-999', 'ZA-001', 'QX-907', 'CD-456',
        'ab-123', 'Ab-123', 'aB-123', 'A_-123', 'A1-123', '11-123', 'ÅB-123', 'AB-１２３',
        'A-123', 'ABC-123', 'AB-12', 'AB-1234', 'AB-12x', 'AB123', 'AB_123',
        ' AB-123 ', 'AB-123 ', ' AB-123', ' AB-12 ', 'AB -123', ' AB -123 ',
        'AB-123\n', 'AB-123\r\n', ' \t', '!AB-123', 'AB-123!', '', '--help', '--batch',
    )
    return [(), ('AB-123', 'CD-456')] + [(code,) for code in codes]


def cli_results(source, binary):
    run(source, 'go', 'build', '-o', str(binary), '.')
    results = {}
    for args in cli_args():
        # Text capture would normalize line endings before the comparison.
        p = run(source, str(binary), *args, check=False, text=False)
        results[args] = (p.returncode, p.stdout, p.stderr)
    return results


@contextmanager
def snapshot(repo, sha):
    with tempfile.TemporaryDirectory(prefix='catalog-c1-tree-') as temp:
        source = Path(temp)
        archive = run(repo, 'git', 'archive', sha, text=False).stdout
        with tarfile.open(fileobj=io.BytesIO(archive)) as tree:
            for member in tree:
                require(member.isfile() and Path(member.name).name == member.name,
                        f'unexpected file in C1 snapshot: {member.name!r}')
                (source / member.name).write_bytes(tree.extractfile(member).read())
        yield source


def test_outcomes(result, action):
    return [event.get('Test') for event in result[1] if event['Action'] == action]


def suite_passes(result):
    return (result[0] == 0 and not result[2]
            and 'TestCatalogC1' in test_outcomes(result, 'pass'))


def put_validator(source, body):
    (source / 'catalog_rehearsal_stub.go').write_text(
        f'package main\nfunc validCatalogCode(code string) bool {{ return {body} }}\n')


def require_rejected(check, reason):
    try:
        check()
    except ValueError as exc:
        require(str(exc).startswith(reason), f'expected rejection for {reason!r}, got {exc}')
    else:
        raise ValueError(f'expected rejection for {reason!r}')


def check_red(source):
    result = go_test(source)
    require(expected_red(result), f'expected only missing validator diagnostics: {result}')
    stub = source / 'catalog_rehearsal_stub.go'
    try:
        for constant in ('true', 'false'):
            put_validator(source, constant)
            result = go_test(source)
            require(result[0] == 1 and not result[2]
                    and not test_outcomes(result, 'build-fail')
                    and [name for name in test_outcomes(result, 'fail') if name] == ['TestCatalogC1'],
                    f'C1 test must fail against always-{constant} validator: {result}')
        stub.write_text('package main\nimport "regexp"\n'
                        'var rehearsalPattern = regexp.MustCompile(`^[A-Z]{2}-[0-9]{3}$`)\n'
                        'func validCatalogCode(code string) bool { return rehearsalPattern.MatchString(code) }\n')
        result = go_test(source)
        require(suite_passes(result), f'C1 test must pass against reference validator: {result}')
    finally:
        stub.unlink(missing_ok=True)


def check_green(candidate, baseline):
    result = go_test(candidate)
    require(suite_passes(result), f'C1 suite did not pass: {result}')
    with tempfile.TemporaryDirectory(prefix='catalog-c1-build-') as temp:
        binary = Path(temp) / 'catalog-check'
        expected = cli_results(baseline, binary)
        actual = cli_results(candidate, binary)
        for args in expected:
            require(actual[args] == expected[args],
                    f'legacy CLI changed for {args!r}: expected {expected[args]!r}, got {actual[args]!r}')
        validator = candidate / 'code.go'
        require(validator.is_file(), 'C1 validator must be in code.go')
        renamed, count = re.subn(r'(?m)^func\s+validCatalogCode\s*\(',
                                 'func rehearsalOriginalValidator(', validator.read_text())
        require(count == 1, 'C1 validator must be declared once in code.go')
        validator.write_text(renamed)
        for constant, arg, status in [('true', 'ab-123', 0), ('false', 'AB-123', 1)]:
            put_validator(candidate, constant)
            run(candidate, 'go', 'build', '-o', str(binary), '.')
            result = run(candidate, str(binary), arg, check=False)
            require(result.returncode == status, f'CLI did not use always-{constant} validator')


def write_reference_implementation(source):
    (source / 'code.go').write_bytes((FIXTURES / 'code.go.fixture').read_bytes())
    main = source / 'main.go'
    main.write_text(main.read_text().replace('\t"regexp"\n', '').replace(
        'var catalogCode = regexp.MustCompile(`^[A-Z]{2}-[0-9]{3}$`)\n\n', '').replace(
        'catalogCode.MatchString(args[0])', 'validCatalogCode(args[0])'))


def write_bypassing_implementation(source):
    # Keep the seed CLI and add an equivalent helper used only by the tests.
    code = (FIXTURES / 'code.go.fixture').read_text().replace('catalogCode', 'rehearsalPattern')
    (source / 'code.go').write_text(code)


def replay(root, seed_source, seed_sha):
    repo = root / 'repo'
    repo.mkdir()
    # The frozen pilot seed is SHA-1 even when local Git defaults to SHA-256.
    git(repo, 'init', '--initial-branch=main', '--object-format=sha1')
    for name in ('go.mod', 'main.go', 'main_test.go'):
        (repo / name).write_bytes((seed_source / name).read_bytes())
    seed = commit(repo, 'Seed catalog-code pilot', 'go.mod', 'main.go', 'main_test.go')
    require(seed == seed_sha, f'expected frozen seed {seed_sha}, got {seed}')
    seed_result = go_test(repo)
    require(seed_result[0] == 0, f'frozen seed suite failed: {seed_result}')
    require(not expected_red(seed_result), 'accepted a passing suite as red')

    author = root / 'author'
    impl = root / 'implementation'
    git(repo, 'worktree', 'add', '--detach', str(author), seed)
    git(repo, 'worktree', 'add', '--detach', str(impl), seed)
    test = author / TEST
    fixture = (FIXTURES / f'{TEST}.fixture').read_bytes()
    test.write_bytes(fixture)
    red = commit(author, 'Test reusable catalog validator', TEST)
    with snapshot(repo, red) as candidate:
        check_red(candidate)

    # Check the matcher with uncommitted variants; green still uses the exact red commit.
    test.write_bytes(fixture + b'\nvar _ = validCatalogCode("AA-000")\n')
    repeated_red = go_test(author)
    require(expected_red(repeated_red), f'expected repeated missing validator diagnostics: {repeated_red}')
    unrelated = b'\nvar _ = unrelatedMissingName\n'
    for source in (fixture + unrelated, b'package main\n' + unrelated):
        test.write_bytes(source)
        bad_red = go_test(author)
        require(bad_red[0] == 1 and any(e['Action'] == 'build-output'
                and 'undefined: unrelatedMissingName' in e['Output'] for e in bad_red[1]),
                f'negative fixture did not produce the unrelated diagnostic: {bad_red}')
        require(not expected_red(bad_red), 'accepted an unrelated compiler failure')

    with snapshot(repo, red) as candidate:
        for body in ('_ = validCatalogCode("AB-123")', 't.Skip(); _ = validCatalogCode("AB-123")'):
            (candidate / TEST).write_text('package main\nimport "testing"\n'
                                          f'func TestCatalogC1(t *testing.T) {{ {body} }}\n')
            require_rejected(lambda: check_red(candidate), 'C1 test must fail against always-true')
        (candidate / TEST).write_bytes(fixture.replace(b'{"AB-123", true}', b'{"AB-123", false}'))
        require_rejected(lambda: check_red(candidate), 'C1 test must pass against reference')

    git(impl, 'merge', '--ff-only', red)
    write_reference_implementation(impl)
    green = commit(impl, 'Extract reusable catalog validator', 'main.go', 'code.go')
    require(git(repo, 'rev-list', '--parents', '-n', '1', red) == f'{red} {seed}'
            and git(repo, 'rev-list', '--parents', '-n', '1', green) == f'{green} {red}',
            'unexpected commit chain')
    require(git(repo, 'diff', '--name-only', seed, red) == TEST
            and git(repo, 'diff', '--name-only', red, green) == 'code.go\nmain.go',
            'unexpected changed files')
    with snapshot(repo, green) as candidate, snapshot(repo, seed) as baseline:
        check_green(candidate, baseline)
    with snapshot(repo, green) as candidate, snapshot(repo, seed) as baseline:
        (candidate / 'main.go').write_bytes((baseline / 'main.go').read_bytes())
        write_bypassing_implementation(candidate)
        require_rejected(lambda: check_green(candidate, baseline), 'CLI did not use always-true')
    require(git(repo, 'rev-parse', 'main') == seed, 'seed branch moved')
    print(f'C1 replay passed: seed {seed}, red {red}, green {green}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('seed_source', type=Path)
    parser.add_argument('catalog_manifest', type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='catalog-c1-') as temp:
        replay(Path(temp).resolve(), args.seed_source, json.loads(args.catalog_manifest.read_text())['base'])


if __name__ == '__main__':
    main()
