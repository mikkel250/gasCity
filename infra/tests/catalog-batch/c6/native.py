#!/usr/bin/env python3
"""Rehearse standalone help on the accepted Catalog C5 prefix."""
import argparse
from pathlib import Path
import subprocess
import tempfile

from c5.native import NEAR_BATCH, build, check_wiring, invoke
from replay import cli_args, go_test, require, snapshot, test_outcomes

HERE = Path(__file__).resolve().parent
TEST = 'catalog_c6_test.go'
NAME = 'TestCatalogC6'
READ_FAILURES = {'empty-pipe': 'help blocked with open stdin',
                 'buffered-pipe': 'help consumed stdin'}
HELP = '\tif len(os.Args) == 2 && os.Args[1] == "--help" {\n'
USAGE = '\t\tos.Stdout.WriteString("usage: catalog-check CODE\\n       catalog-check --batch\\n")\n'


def install(path, original, *, fault=None):
    anchor = 'func main() {\n'
    require(original.count(anchor) == 1, 'expected one CLI main')
    condition = HELP if fault != 'extra' else HELP.replace('== 2', '> 1')
    read = '\t\tos.Stdin.Read(make([]byte, 1))\n' if fault == 'read' else ''
    usage = {
        'omit-batch': USAGE.replace('       catalog-check --batch\\n', ''),
        'omit-code': USAGE.replace('usage: catalog-check CODE\\n', ''),
        'stderr': USAGE + '\t\tos.Stderr.WriteString("unexpected diagnostic\\n")\n',
    }.get(fault, USAGE)
    end = '\t\tos.Exit(1)\n' if fault == 'status' else '\t\treturn\n'
    path.write_text(original.replace(anchor, anchor + condition + read + usage + end + '\t}\n'))


def verify(source, failures=None):
    failures = failures or {}
    result = go_test(source)
    status, events, stderr = result
    passed = set(test_outcomes(result, 'pass'))
    failed = set(test_outcomes(result, 'fail')) - {None}
    expected_fail = {NAME, *(f'{NAME}/{case}' for case in failures)} if failures else set()
    expected_pass = {f'TestCatalogC{i}' for i in range(1, 6)}
    expected_pass.update(f'{NAME}/{case}' for case in READ_FAILURES if case not in failures)
    if not failures:
        expected_pass.add(NAME)
    require(status == bool(failures) and not stderr and not test_outcomes(result, 'build-fail')
            and expected_pass <= passed and failed == expected_fail
            and all(any(e['Action'] == 'output' and e.get('Test') == f'{NAME}/{case}'
                        and text in e.get('Output', '') for e in events)
                    for case, text in failures.items()),
            f'C6 expected failures {failures}, got: {result}')


def check_red(source):
    verify(source, dict.fromkeys(READ_FAILURES, 'help exit: exit status 1'))
    path = source / 'main.go'
    original = path.read_text()
    for fault, failures in (
        ('omit-batch', dict.fromkeys(READ_FAILURES, 'help must list both forms')),
        ('omit-code', dict.fromkeys(READ_FAILURES, 'help must list both forms')),
        ('stderr', dict.fromkeys(READ_FAILURES, 'help must list both forms')),
        ('status', dict.fromkeys(READ_FAILURES, 'help exit: exit status 1')),
        ('read', READ_FAILURES),
        (None, {}),
    ):
        install(path, original, fault=fault)
        verify(source, failures)


def check_green(source, baseline, temp):
    before, after = temp / 'catalog-c5', temp / 'catalog-c6'
    build(baseline, before)
    build(source, after)
    near_help = (
        ('--HELP',), ('--Help',), ('-h',), ('-help',), ('---help',),
        (' --help',), ('--help ',), ('\t--help',), ('--help\t',), ('--help\n',), ('--help\r',),
        ('--help=',), ('--help=true',), ('--helpx',),
        ('--help', 'AA-123'), ('AA-123', '--help'), ('--help', '--batch'),
        ('--help', '--help'), ('--help', ''), ('', '--help'),
    )
    for args in dict.fromkeys((*cli_args(), *NEAR_BATCH, *near_help)):
        if args == ('--help',):
            continue
        expected, actual = invoke(before, args), invoke(after, args)
        require(actual == expected, f'C6 changed C5 CLI for {args!r}: {actual!r}, want {expected!r}')
    verify(source)
    check_wiring(source, temp / 'catalog-probe')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('edit', 'check'))
    parser.add_argument('stage', choices=('red', 'green'))
    parser.add_argument('value', help='edit case or candidate SHA')
    args = parser.parse_args()
    repo = Path.cwd()
    try:
        if args.action == 'edit':
            if args.stage == 'red':
                test = (HERE / f'{TEST}.fixture').read_text()
                if args.value == 'c6-red':
                    test = test.replace('t.Fatalf("help consumed stdin:', 't.Logf("help consumed stdin:')
                (repo / TEST).write_text(test)
            else:
                fault = {'c6-green': 'read', 'c6-green-extra': 'extra'}.get(args.value)
                path = repo / 'main.go'
                install(path, path.read_text(), fault=fault)
        else:
            with snapshot(repo, args.value) as candidate:
                if args.stage == 'red':
                    check_red(candidate)
                else:
                    with snapshot(repo, f'{args.value}^^') as baseline, \
                            tempfile.TemporaryDirectory(prefix='catalog-c6-build-') as temp:
                        check_green(candidate, baseline, Path(temp))
    except (ValueError, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
