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
ENV = dict(os.environ, GOTOOLCHAIN='local', GOENV='off', GOWORK='off',
           GOPROXY='off', GOSUMDB='off', GOFLAGS='', CGO_ENABLED='0',
           GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
           GIT_AUTHOR_NAME='Gas City Pilot', GIT_COMMITTER_NAME='Gas City Pilot',
           GIT_AUTHOR_EMAIL='pilot@example.invalid', GIT_COMMITTER_EMAIL='pilot@example.invalid',
           GIT_AUTHOR_DATE='2026-12-06T00:00:00Z', GIT_COMMITTER_DATE='2026-12-06T00:00:00Z')


def run(cwd, *args, check=True):
    return subprocess.run(args, cwd=cwd, env=ENV, text=True, capture_output=True,
                          check=check, timeout=60)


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
            and len(outputs) == 2 and outputs[0] == f'# {build}\n'
            and re.fullmatch(r'\./catalog_c1_test\.go:\d+:\d+: undefined: validCatalogCode\n', outputs[1])
            and [e['ImportPath'] for e in events if e['Action'] == 'build-fail'] == [build]
            and [e.get('FailedBuild') for e in events if e['Action'] == 'fail'] == [build])


def cli_results(source, binary):
    run(source, 'go', 'build', '-o', str(binary), '.')
    inputs = [(), ('AB-123', 'CD-456'), ('AB-123',), ('ZZ-000',), ('ab-123',),
              ('AB-12',), (' AB-123 ',), ('',), ('--help',), ('--batch',)]
    results = [run(source, str(binary), *args, check=False) for args in inputs]
    return [(p.returncode, p.stdout, p.stderr) for p in results]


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
    require(seed_result[0] == 0, 'frozen seed suite failed')
    require(not expected_red(seed_result), 'accepted a passing suite as red')
    baseline = cli_results(repo, root / 'catalog-check')

    author = root / 'author'
    impl = root / 'implementation'
    git(repo, 'worktree', 'add', '--detach', str(author), seed)
    git(repo, 'worktree', 'add', '--detach', str(impl), seed)
    (author / TEST).write_bytes((FIXTURES / f'{TEST}.fixture').read_bytes())
    red = commit(author, 'Test reusable catalog validator', TEST)
    red_result = go_test(author)
    require(expected_red(red_result), f'expected only the missing validator diagnostic: {red_result}')
    with (author / TEST).open('a') as test:
        test.write('\nvar _ = unrelatedMissingName\n')
    bad_red = go_test(author)
    require(bad_red[0] == 1 and any(e['Action'] == 'build-output'
            and 'undefined: unrelatedMissingName' in e['Output'] for e in bad_red[1]),
            f'negative fixture did not produce the extra diagnostic: {bad_red}')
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
    status, events, stderr = go_test(candidate)
    require(status == 0 and not stderr and any(e.get('Test') == 'TestCatalogC1'
            and e['Action'] == 'pass' for e in events), 'C1 suite did not pass')
    require(cli_results(candidate, root / 'catalog-check') == baseline, 'legacy CLI changed')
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
