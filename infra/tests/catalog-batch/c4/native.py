#!/usr/bin/env python3
"""Check stream failures on the accepted Catalog C1–C3 prefix."""
import argparse
from pathlib import Path
import runpy

from replay import go_test, require, snapshot, test_outcomes

HERE = Path(__file__).resolve().parent
TEST = 'catalog_c4_test.go'
NAME = 'TestCatalogC4'
CASES = ('reader', 'stdout', 'stderr')
PRIOR = {'TestCatalogC1', 'TestCatalogC2', 'TestCatalogC3'}


def replace(code, old, new):
    require(code.count(old) == 1, f'expected one fixture anchor: {old!r}')
    return code.replace(old, new)


def install(source, *, ignore=(), late=None):
    path = source / 'batch.go'
    code = path.read_text()
    if 'reader' in ignore:
        code = replace(code, 'records, err := readRecords(input)\n\tif err != nil {\n\t\treturn 1\n\t}',
                       'records, _ := readRecords(input)')
    if late == 'reader':
        code = replace(code, '\tif err != nil {\n\t\treturn 1\n\t}',
                       '\tif err != nil && len(records) <= 1 {\n\t\treturn 1\n\t}')
    for name, write in (
        ('stdout', 'fmt.Fprintln(stdout, record)'),
        ('stderr', 'fmt.Fprintf(stderr, "line %d: invalid catalog code %q\\n", i+1, record)'),
    ):
        if name not in ignore:
            indent = '\t\t\t' if name == 'stdout' else '\t\t'
            first_only = ' && i == 0' if late == name else ''
            code = replace(code, write, f'if _, err := {write}; err != nil{first_only} {{\n'
                           f'{indent}\treturn 1\n{indent}}}')
    path.write_text(code)


def verify(source, failing):
    result = go_test(source)
    status, _, stderr = result
    passed = set(test_outcomes(result, 'pass'))
    failed = set(test_outcomes(result, 'fail')) - {None}
    expected_fail = {NAME, *(f'{NAME}/{case}' for case in failing)} if failing else set()
    expected_pass = PRIOR | {f'{NAME}/{case}' for case in CASES if case not in failing}
    if not failing:
        expected_pass.add(NAME)
    require(status == bool(failing) and not stderr and not test_outcomes(result, 'build-fail')
            and expected_pass <= passed and failed == expected_fail,
            f'C4 expected failures {failing}, got: {result}')


def check_red(source):
    verify(source, ('stdout', 'stderr'))
    batch = source / 'batch.go'
    accepted = batch.read_text()
    for case in CASES:
        for fault in ({'ignore': (case,)}, {'late': case}):
            batch.write_text(accepted)
            install(source, **fault)
            verify(source, (case,))
    batch.write_text(accepted)
    install(source)
    verify(source, ())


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
                if args.value == 'c4-red':
                    test = replace(test, '\t\t\trest := strings.TrimPrefix(stderr.String(), want)\n', '')
                    test = replace(test, '!stderr.failed || status != 1 || stdout.Len() != 0 || '
                                   '!strings.HasPrefix(stderr.String(), want) || strings.Contains(rest, "invalid catalog code")',
                                   '!stderr.failed || status != 1 || !strings.HasPrefix(stderr.String(), want)')
                (repo / TEST).write_text(test)
            else:
                install(repo, ignore=('stderr',) if args.value == 'c4-green' else ())
        else:
            with snapshot(repo, args.value) as candidate:
                if args.stage == 'red':
                    check_red(candidate)
                else:
                    verify(candidate, ())
                    c3 = runpy.run_path(str(HERE.with_name('rehearsal-c3') / 'native.py'))
                    c3['check_shared_validator'](candidate)
    except ValueError as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
