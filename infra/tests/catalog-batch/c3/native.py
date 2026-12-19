#!/usr/bin/env python3
"""Fake edits and behavior checks for C3 on accepted C1/C2 commits."""
import argparse
from pathlib import Path
import re

from replay import MODULE, go_test, require, snapshot, test_outcomes

HERE = Path(__file__).resolve().parent
TEST = 'catalog_c3_test.go'
TEST_NAME = 'TestCatalogC3'
CASES = ('empty', 'valid', 'mixed', 'invalid')


def replace(text, before, after):
    require(text.count(before) == 1, f'expected one fixture anchor: {before!r}')
    return text.replace(before, after)


def batch_body(variant):
    body = (HERE / 'run_batch.go.fixture').read_text()
    if variant == 'reverse-output':
        body = replace(body, 'status := 0', 'status := 0; var output string')
        body = replace(body, 'fmt.Fprintln(stdout, record)', 'output = record + "\\n" + output')
        return replace(body, 'return status', 'fmt.Fprint(stdout, output); return status')
    changes = {
        'stop': ('status = 1', 'return 1'),
        'wrong-output': ('fmt.Fprintln(stdout, record)', 'fmt.Fprintln(stdout, strings.ToLower(record))'),
        'wrong-diagnostic': ('i+1, record)', 'i, record)'),
        'wrong-status': ('status = 1', 'status = 0'),
        'wrong-empty-status': ('status := 0', 'if len(records) == 0 { return 1 }; status := 0'),
        'skip-blank': ('if validCatalogCode(record) {',
                       'if record == "" { continue }; if validCatalogCode(record) {'),
        'keep-cr': ('records, err := readRecords(input)',
                    'raw, _ := io.ReadAll(input); records, err := readRecords(strings.NewReader('
                    'strings.ReplaceAll(string(raw), "\\r\\n", "\\r\\r\\n")))'),
        'extra-final-blank': ('records, err := readRecords(input)',
                              'raw, _ := io.ReadAll(input); records, err := readRecords(strings.NewReader(string(raw))); '
                              'if strings.HasSuffix(string(raw), "\\n") { records = append(records, "") }'),
    }
    return replace(body, *changes[variant]) if variant != 'reference' else body


def put_batch(source, variant):
    path = source / 'batch.go'
    code = replace(path.read_text(), '\t"bufio"\n', '\t"bufio"\n\t"fmt"\n')
    path.write_text(code + '\n' + batch_body(variant))


def passes(result):
    status, _, stderr = result
    expected = {'TestCatalogC1', 'TestCatalogC2', TEST_NAME, *(f'{TEST_NAME}/{c}' for c in CASES)}
    return status == 0 and not stderr and expected <= set(test_outcomes(result, 'pass'))


def fails(result, cases, *, allow_extra=False):
    status, _, stderr = result
    expected = {TEST_NAME, *(f'{TEST_NAME}/{case}' for case in cases)}
    failures = {name for name in test_outcomes(result, 'fail') if name}
    return (status == 1 and not stderr and not test_outcomes(result, 'build-fail')
            and (failures == expected or (allow_extra and expected <= failures
                 and all(name.startswith(f'{TEST_NAME}/') for name in failures - expected))))


def check_red(source):
    result = go_test(source)
    status, events, stderr = result
    build = f'{MODULE} [{MODULE}.test]'
    output = [e['Output'] for e in events if e['Action'] == 'build-output']
    require(status == 1 and not stderr and len(output) >= 2 and output[0] == f'# {build}\n'
            and all(re.fullmatch(r'\./catalog_c3_test\.go:\d+:\d+: undefined: runBatch\n', line)
                    for line in output[1:])
            and [e['ImportPath'] for e in events if e['Action'] == 'build-fail'] == [build]
            and [e.get('FailedBuild') for e in events if e['Action'] == 'fail'] == [build],
            f'expected only missing runBatch diagnostics: {result}')
    stub = source / 'catalog_c3_rehearsal_stub.go'
    require(not stub.exists(), 'C3 stub would overwrite candidate source')
    for variant, cases in (('stop', ('mixed',)), ('wrong-output', ('valid', 'mixed')),
                           ('wrong-diagnostic', ('mixed', 'invalid')),
                           ('wrong-status', ('mixed', 'invalid')), ('wrong-empty-status', ('empty',)),
                           ('skip-blank', ('mixed',)), ('keep-cr', ('valid', 'mixed')),
                           ('reverse-output', ('valid', 'mixed')), ('extra-final-blank', ('valid',)),
                           ('reference', ())):
        imports = '"fmt"; "io"'
        if variant in ('wrong-output', 'keep-cr', 'extra-final-blank'):
            imports += '; "strings"'
        stub.write_text(f'package main\nimport ({imports})\n\n' + batch_body(variant))
        result = go_test(source)
        if cases:
            require(fails(result, cases, allow_extra=True), f'C3 test must reject {variant}: {result}')
        else:
            require(passes(result), f'C3 test must pass against the reference batch processor: {result}')


def check_shared_validator(source):
    # The public tests use the unchanged validator above. This scratch-only
    # substitution distinguishes reuse from a duplicate or weaker matcher.
    code = source / 'code.go'
    renamed, count = re.subn(r'(?m)^func\s+validCatalogCode\s*\(',
                            'func originalCatalogCode(', code.read_text())
    require(count == 1, 'expected one shared validator declaration')
    code.write_text(renamed + '\nfunc validCatalogCode(code string) bool { return code == "probe-only" }\n')
    probe = source / 'catalog_c3_shared_validator_test.go'
    require(not probe.exists(), 'C3 validator probe would overwrite candidate source')
    probe.write_text((HERE / 'shared_validator_test.go.fixture').read_text())
    result = go_test(source, '-run', '^TestC3SharedValidator$')
    require(result[0] == 0 and not result[2] and 'TestC3SharedValidator' in test_outcomes(result, 'pass'),
            f'C3 batch must apply the shared validator: {result}')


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
                if args.value == 'c3-red':
                    test = replace(test, 'stdout.String() != tc.stdout || stderr.String() != tc.stderr',
                                   "strings.Count(stdout.String(), \"\\n\") != strings.Count(tc.stdout, \"\\n\") || "
                                   "strings.Count(stderr.String(), \"\\n\") != strings.Count(tc.stderr, \"\\n\")")
                (repo / TEST).write_text(test)
            else:
                put_batch(repo, 'stop' if args.value == 'c3-green' else 'reference')
            return
        with snapshot(repo, args.value) as candidate:
            if args.stage == 'red':
                check_red(candidate)
            else:
                result = go_test(candidate)
                require(not fails(result, ('mixed',)), f'C3 candidate failed the mixed record case: {result}')
                require(passes(result), f'expected C3 green suite: {result}')
                check_shared_validator(candidate)
    except ValueError as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
