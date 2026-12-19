#!/usr/bin/env python3
"""Replay the public C1 reference changes in a disposable Git repository."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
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


def go_test(source):
    result = run(source, 'go', 'test', '-count=1', '-json', './...', check=False)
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


def cli_results(source, binary):
    run(source, 'go', 'build', '-o', str(binary), '.')
    codes = (
        'AB-123', 'ZZ-000', 'AA-000', 'AZ-999', 'ZA-001', 'QX-907', 'CD-456',
        'ab-123', 'Ab-123', 'aB-123', 'A_-123', 'A1-123', '11-123', 'ÅB-123', 'AB-１２３',
        'A-123', 'ABC-123', 'AB-12', 'AB-1234', 'AB-12x', 'AB123', 'AB_123',
        ' AB-123 ', 'AB-123 ', ' AB-123', ' AB-12 ', 'AB -123', ' AB -123 ',
        'AB-123\n', 'AB-123\r\n', ' \t', '!AB-123', 'AB-123!', '', '--help', '--batch',
    )
    inputs = [(), ('AB-123', 'CD-456')] + [(code,) for code in codes]
    results = {}
    for args in inputs:
        # Text capture would normalize line endings before the comparison.
        p = run(source, str(binary), *args, check=False, text=False)
        results[args] = (p.returncode, p.stdout, p.stderr)
    return results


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
    baseline = cli_results(repo, root / 'catalog-check')

    author = root / 'author'
    impl = root / 'implementation'
    git(repo, 'worktree', 'add', '--detach', str(author), seed)
    git(repo, 'worktree', 'add', '--detach', str(impl), seed)
    test = author / TEST
    fixture = (FIXTURES / f'{TEST}.fixture').read_bytes()
    test.write_bytes(fixture)
    red = commit(author, 'Test reusable catalog validator', TEST)
    red_result = go_test(author)
    require(expected_red(red_result), f'expected only missing validator diagnostics: {red_result}')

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

    git(impl, 'merge', '--ff-only', red)
    (impl / 'code.go').write_bytes((FIXTURES / 'code.go.fixture').read_bytes())
    main = impl / 'main.go'
    main.write_text(main.read_text().replace('\t"regexp"\n', '').replace(
        'var catalogCode = regexp.MustCompile(`^[A-Z]{2}-[0-9]{3}$`)\n\n', '').replace(
        'catalogCode.MatchString(args[0])', 'validCatalogCode(args[0])'))
    green = commit(impl, 'Extract reusable catalog validator', 'main.go', 'code.go')
    require(git(repo, 'rev-list', '--parents', '-n', '1', red) == f'{red} {seed}'
            and git(repo, 'rev-list', '--parents', '-n', '1', green) == f'{green} {red}',
            'unexpected commit chain')
    require(git(repo, 'diff', '--name-only', seed, red) == TEST
            and git(repo, 'diff', '--name-only', red, green) == 'code.go\nmain.go',
            'unexpected changed files')
    candidate = root / 'candidate'
    git(repo, 'worktree', 'add', '--detach', str(candidate), green)
    # The frozen reference patch must change the CLI guard, not just add a tested helper.
    main_source = (candidate / 'main.go').read_text()
    validator_source = (candidate / 'code.go').read_text()
    require('\n\tif !validCatalogCode(args[0]) {\n' in main_source
            and '"regexp"' not in main_source and 'catalogCode' not in main_source
            and re.search(r'^func validCatalogCode\(', validator_source, re.MULTILINE),
            'green CLI did not extract the validator to code.go and call it from main.go')
    green_result = go_test(candidate)
    status, events, stderr = green_result
    require(status == 0 and not stderr and any(e.get('Test') == 'TestCatalogC1'
            and e['Action'] == 'pass' for e in events), f'C1 suite did not pass: {green_result}')
    actual = cli_results(candidate, root / 'catalog-check')
    for args, expected in baseline.items():
        require(actual[args] == expected,
                f'legacy CLI changed for {args!r}: expected {expected!r}, got {actual[args]!r}')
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
