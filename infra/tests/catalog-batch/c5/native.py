#!/usr/bin/env python3
"""Check CLI dispatch on the accepted Catalog C1–C4 prefix."""
import argparse
from pathlib import Path
import subprocess
import tempfile

from replay import ENV, cli_args, go_test, require, snapshot, test_outcomes

HERE = Path(__file__).resolve().parent
TEST = 'catalog_c5_test.go'
NAME = 'TestCatalogC5'
BATCH = ('valid-batch', 'mixed-batch', 'empty-batch')
LEGACY = ('legacy-valid', 'legacy-invalid', 'legacy-no-args', 'legacy-extra-args')
CASES = (*BATCH, 'extra-args', *LEGACY)
PRIOR = {f'TestCatalogC{i}' for i in range(1, 5)}
ENTRY = '\tos.Exit(run(os.Args[1:], os.Stdout, os.Stderr))'


def install(path, original, *, allow_extra=False, ignore_status=False, extra_output=False):
    require(original.count(ENTRY) == 1, 'expected one legacy entrypoint')
    condition = 'len(os.Args) > 1' if allow_extra else 'len(os.Args) == 2'
    dispatch = 'os.Exit(runBatch(os.Stdin, os.Stdout, os.Stderr))'
    if ignore_status:
        dispatch = 'runBatch(os.Stdin, os.Stdout, os.Stderr)\n\t\treturn'
    fallthrough = ENTRY
    if extra_output:
        fallthrough = ('\tif len(os.Args) == 3 && os.Args[1] == "--batch" {\n'
                       '\t\trunBatch(os.Stdin, os.Stdout, os.Stderr)\n\t}\n' + ENTRY)
    path.write_text(original.replace(ENTRY, f'\tif {condition} && os.Args[1] == "--batch" {{\n'
                                     f'\t\t{dispatch}\n\t}}\n{fallthrough}'))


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
            f'C5 expected failures {failing}, got: {result}; failed tests: {sorted(failed)}')


def check_red(source):
    verify(source, BATCH)
    path = source / 'main.go'
    original = path.read_text()
    install(path, original, ignore_status=True)
    verify(source, ('mixed-batch',))
    install(path, original, allow_extra=True)
    verify(source, ('extra-args',))
    install(path, original, extra_output=True)
    verify(source, ('extra-args',))
    install(path, original)
    reference = path.read_text()
    for condition, case in (
        ('len(os.Args) == 2 && os.Args[1] == "AA-123"', 'legacy-valid'),
        ('len(os.Args) == 2 && os.Args[1] == "--batchx"', 'legacy-invalid'),
        ('len(os.Args) == 1', 'legacy-no-args'),
        ('len(os.Args) == 3 && os.Args[1] == "AA-123"', 'legacy-extra-args'),
    ):
        path.write_text(reference.replace(ENTRY, f'\tif {condition} {{ os.Exit(42) }}\n{ENTRY}'))
        verify(source, (case,))
    # Keep the exit code and stdout unchanged so only a stderr assertion catches this.
    path.write_text(reference.replace(ENTRY, '\tif len(os.Args) == 1 {\n'
                                      '\t\tos.Stderr.WriteString("usage changed\\n")\n'
                                      f'\t\tos.Exit(2)\n\t}}\n{ENTRY}'))
    verify(source, ('legacy-no-args',))
    path.write_text(reference)
    verify(source, ())


def build(source, binary):
    result = subprocess.run(['go', 'build', '-o', binary, '.'], cwd=source,
                            capture_output=True, timeout=30, env=ENV)
    require(result.returncode == 0, f'C5 CLI build failed: {result.stderr!r}')


def invoke(binary, args):
    result = subprocess.run([binary, *args], input=b'AA-123\r\n',
                            capture_output=True, timeout=5, env=ENV)
    return result.returncode, result.stdout, result.stderr


def check_legacy(source, baseline, temp):
    before, after = temp / 'catalog-c4', temp / 'catalog-c5'
    build(baseline, before)
    build(source, after)
    near_batch = (
        ('--batchx',), ('--Batch',), ('--BATCH',), ('-batch',), ('---batch',),
        (' --batch',), ('--batch ',), ('--batch\n',), ('--batch\t',), ('--batch\r',),
        ('--batch=',), ('--batch=true',), ('--batch=false',),
        ('--batch', 'AA-123'), ('AA-123', '--batch'), ('--batch', '--help'),
        ('--batch', '--batch'), ('--batch', ''), ('', '--batch'),
    )
    for args in (*cli_args(), *near_batch):
        if args == ('--batch',):
            continue
        expected, actual = invoke(before, args), invoke(after, args)
        require(actual == expected, f'C5 changed legacy CLI for {args!r}: {actual!r}, want {expected!r}')


def check_wiring(source, binary):
    # Replace the two shared entrypoints only in the archived scratch tree.
    for filename, name in (('code.go', 'validCatalogCode'), ('batch.go', 'runBatch')):
        path = source / filename
        code = path.read_text()
        anchor = f'func {name}('
        require(code.count(anchor) == 1, f'expected one {name} declaration')
        path.write_text(code.replace(anchor, f'func rehearsalOriginal_{name}('))
    probe = source / 'catalog_c5_probe.go'
    require(not probe.exists(), 'C5 probe would overwrite source')
    probe.write_text('''package main

import (
    "io"
    "os"
)

func validCatalogCode(code string) bool { return code == "probe-only" }

func runBatch(input io.Reader, stdout, stderr io.Writer) int {
    if input != os.Stdin || stdout != os.Stdout || stderr != os.Stderr { return 24 }
    if _, err := io.Copy(stdout, input); err != nil { return 1 }
    io.WriteString(stderr, "batch probe")
    return 23
}
''')
    build(source, binary)
    for args, expected in (
        (('--batch',), (23, b'AA-123\r\n', b'batch probe')),
        (('probe-only',), (0, b'probe-only\n', b'')),
        (('AA-123',), (1, b'', b'invalid catalog code: expected AA-123\n')),
    ):
        actual = invoke(binary, args)
        require(actual == expected, f'C5 shared dispatch mismatch for {args!r}: {actual!r}, want {expected!r}')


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
                if args.value == 'c5-red':
                    test = test.replace('status != tc.status', '(tc.name != "mixed-batch" && status != tc.status)')
                elif args.value == 'c5-red-stderr':
                    test = test.replace(' || diagnostic.String() != tc.diagnostic', '')
                (repo / TEST).write_text(test)
            else:
                path = repo / 'main.go'
                install(path, path.read_text(), extra_output=args.value == 'c5-green')
                if args.value == 'c5-green-streams':
                    path.write_text(path.read_text().replace(
                        'runBatch(os.Stdin, os.Stdout, os.Stderr)',
                        'runBatch(os.Stdin, struct{ *os.File }{os.Stdout}, os.Stderr)'))
        else:
            with snapshot(repo, args.value) as candidate:
                if args.stage == 'red':
                    check_red(candidate)
                else:
                    # The green candidate's parent is red; red's parent is accepted C4.
                    with snapshot(repo, f'{args.value}^^') as baseline, \
                            tempfile.TemporaryDirectory(prefix='catalog-c5-build-') as temp:
                        check_legacy(candidate, baseline, Path(temp))
                        verify(candidate, ())
                        check_wiring(candidate, Path(temp) / 'catalog-probe')
    except (ValueError, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
