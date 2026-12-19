#!/usr/bin/env python3
"""Fake edits and behavior checks for the offline native C2 rehearsal."""
import argparse
from pathlib import Path
import re

from replay import go_test, require, snapshot, test_outcomes

HERE = Path(__file__).resolve().parent
TEST = 'catalog_c2_test.go'
TEST_NAME = 'TestCatalogC2'
CASES = ('empty', 'LF', 'CRLF', 'unterminated', 'unvalidated')


def put_reader(source, variant='reference'):
    code = (HERE / 'batch.go.fixture').read_text()
    changes = {
        'drop-final': ('if line != "" {', 'if line != "" && err != io.EOF {'),
        'wrong-records': ('return records, nil',
                          'if len(records) == 0 { return []string{"extra"}, nil }; '
                          'for i := range records { records[i] += "!" }; return records, nil'),
    }
    if variant != 'reference':
        before, after = changes[variant]
        require(code.count(before) == 1, f'cannot make {variant} fixture')
        code = code.replace(before, after)
    (source / 'batch.go').write_text(code)


def passes(result):
    status, _, stderr = result
    return status == 0 and not stderr and {TEST_NAME, *(f'{TEST_NAME}/{c}' for c in CASES)} <= set(
        test_outcomes(result, 'pass'))


def fails_cases(result, cases):
    status, _, stderr = result
    failures = [name for name in test_outcomes(result, 'fail') if name]
    return (status == 1 and not stderr and not test_outcomes(result, 'build-fail')
            and failures == [*(f'{TEST_NAME}/{case}' for case in cases), TEST_NAME])


def check_red(source):
    result = go_test(source)
    status, events, stderr = result
    build_output = [e['Output'] for e in events if e['Action'] == 'build-output']
    failed_builds = [e['ImportPath'] for e in events if e['Action'] == 'build-fail']
    require(status == 1 and not stderr and len(failed_builds) == 1
            and len(build_output) >= 2 and build_output[0] == f'# {failed_builds[0]}\n'
            and all(re.fullmatch(r'\./catalog_c2_test\.go:\d+:\d+: undefined: readRecords\n', line)
                    for line in build_output[1:])
            and [e.get('FailedBuild') for e in events if e['Action'] == 'fail'] == failed_builds,
            f'expected only missing readRecords diagnostics: {result}')
    require(not (source / 'batch.go').exists(), 'reader fixture would overwrite candidate source')
    put_reader(source, 'drop-final')
    result = go_test(source)
    require(fails_cases(result, ('unterminated',)), f'C2 test must reject the dropped final record: {result}')
    put_reader(source, 'wrong-records')
    result = go_test(source)
    require(fails_cases(result, CASES), f'C2 test must reject wrong records in every case: {result}')
    put_reader(source)
    result = go_test(source)
    require(passes(result), f'C2 test must pass against the reference reader: {result}')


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
                if args.value == 'c2-red':
                    assertion = '!slices.Equal(got, tc.want)'
                    require(test.count(assertion) == 1, 'cannot make count-only test fixture')
                    test = test.replace('\n\t"slices"', '').replace(assertion, 'len(got) != len(tc.want)')
                (repo / TEST).write_text(test)
            else:
                put_reader(repo, 'drop-final' if args.value == 'c2-green' else 'reference')
            return
        with snapshot(repo, args.value) as candidate:
            if args.stage == 'red':
                check_red(candidate)
            else:
                result = go_test(candidate)
                require(not fails_cases(result, ('unterminated',)),
                        f'C2 candidate failed the final record case: {result}')
                require(passes(result), f'expected C2 green suite: {result}')
    except ValueError as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
