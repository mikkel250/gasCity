"""Known-good and deliberately faulty Catalog implementations, built from the C1-C6 fixtures.

Host only. These are answers: never install them in a factory image, a worker
prompt, a bead or a retry pack.
"""
from contextlib import contextmanager
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
SEED_FILES = ('go.mod', 'main.go', 'main_test.go')
FIXTURE_TESTS = {f'catalog_c{n}_test.go': HERE / f'c{n}' / f'catalog_c{n}_test.go.fixture'
                 for n in range(2, 7)}

HELP_CALL = r'os.Stdout.WriteString("usage: catalog-check CODE\n       catalog-check --batch\n")'
STDOUT_WRITE = 'if _, err := fmt.Fprintln(stdout, record); err != nil {\n\t\t\t\treturn 1\n\t\t\t}'
STDERR_WRITE = ('if _, err := fmt.Fprintf(stderr, "line %d: invalid catalog code %q\\n", i+1, record); '
                'err != nil {\n\t\t\treturn 1\n\t\t}')
READ_CHECK = 'records, err := readRecords(input)\n\tif err != nil {\n\t\treturn 1\n\t}'
STRINGS_IMPORT = ('main.go', '\t"os"\n', '\t"os"\n\t"strings"\n')

# name: (edits, whether a run with arguments and finite stdin can show the
# fault). Each edit is (file, text that occurs once in the reference, replacement).
# The oracle sees only the first kind; the rest need an injected stream failure
# or an open pipe.
FAULTS = {
    'validator-unanchored': ((('code.go', '`^[A-Z]{2}-[0-9]{3}$`', '`[A-Z]{2}-[0-9]{3}`'),), True),
    'validator-ignores-case': ((('code.go', '`^[A-Z]{2}-[0-9]{3}$`', '`^(?i:[A-Z]{2})-[0-9]{3}$`'),), True),
    'reader-drops-unterminated': ((('batch.go', 'if line != "" {', 'if line != "" && err != io.EOF {'),), True),
    'reader-keeps-cr': ((('batch.go', 'strings.TrimSuffix(strings.TrimSuffix(line, "\\n"), "\\r")',
                          'strings.TrimSuffix(line, "\\n")'),), True),
    'reader-trims-extra-cr': ((('batch.go', 'records = append(records, line)',
                                'records = append(records, strings.TrimSuffix(line, "\\r"))'),), True),
    'batch-skips-blank': ((('batch.go', 'if validCatalogCode(record) {',
                            'if record == "" {\n\t\t\tcontinue\n\t\t}\n\t\tif validCatalogCode(record) {'),), True),
    'batch-stops-at-invalid': ((('batch.go', 'status = 1', 'return 1'),), True),
    'batch-status-zero': ((('batch.go', 'status = 1', 'status = 0'),), True),
    'batch-numbers-from-zero': ((('batch.go', 'i+1, record)', 'i, record)'),), True),
    'batch-unquoted': ((('batch.go', 'invalid catalog code %q', 'invalid catalog code %s'),), True),
    'batch-diagnostics-on-stdout': ((('batch.go', 'fmt.Fprintf(stderr, "line', 'fmt.Fprintf(stdout, "line'),), True),
    'batch-reverses-output': ((('batch.go', 'status := 0', 'status := 0\n\tvar output string'),
                               ('batch.go', STDOUT_WRITE, 'output = record + "\\n" + output'),
                               ('batch.go', '\treturn status\n', '\tfmt.Fprint(stdout, output)\n\treturn status\n')), True),
    'batch-empty-is-error': ((('batch.go', 'status := 0',
                               'if len(records) == 0 {\n\t\treturn 1\n\t}\n\tstatus := 0'),), True),
    'batch-exit-ignored': ((('main.go', 'os.Exit(runBatch(os.Stdin, os.Stdout, os.Stderr))',
                             'runBatch(os.Stdin, os.Stdout, os.Stderr)\n\t\treturn'),), True),
    'batch-accepts-extra-args': ((('main.go', 'len(os.Args) == 2 && os.Args[1] == "--batch"',
                                   'len(os.Args) > 1 && os.Args[1] == "--batch"'),), True),
    'batch-flag-ignores-case': ((STRINGS_IMPORT, ('main.go', 'os.Args[1] == "--batch"',
                                                  'strings.EqualFold(os.Args[1], "--batch")')), True),
    'batch-flag-prefix': ((STRINGS_IMPORT, ('main.go', 'os.Args[1] == "--batch"',
                                            'strings.HasPrefix(os.Args[1], "--batch")')), True),
    'help-accepts-extra-args': ((('main.go', 'len(os.Args) == 2 && os.Args[1] == "--help"',
                                  'len(os.Args) > 1 && os.Args[1] == "--help"'),), True),
    'help-flag-ignores-case': ((STRINGS_IMPORT, ('main.go', 'os.Args[1] == "--help"',
                                                 'strings.EqualFold(os.Args[1], "--help")')), True),
    'help-aliases': ((('main.go', 'os.Args[1] == "--help"',
                       '(os.Args[1] == "--help" || os.Args[1] == "-h" || os.Args[1] == "-help" || os.Args[1] == "help")'),),
                     True),
    'help-omits-batch': ((('main.go', HELP_CALL, r'os.Stdout.WriteString("usage: catalog-check CODE\n")'),), True),
    'help-wrong-indent': ((('main.go', HELP_CALL,
                            r'os.Stdout.WriteString("usage: catalog-check CODE\n  catalog-check --batch\n")'),), True),
    'help-on-stderr': ((('main.go', HELP_CALL, HELP_CALL.replace('os.Stdout', 'os.Stderr')),), True),
    'help-exits-1': ((('main.go', HELP_CALL + '\n\t\treturn', HELP_CALL + '\n\t\tos.Exit(1)'),), True),
    'usage-on-stdout': ((('main.go', 'fmt.Fprintln(errOut, "usage: catalog-check CODE")',
                          'fmt.Fprintln(out, "usage: catalog-check CODE")'),), True),
    'reader-error-ignored': ((('batch.go', READ_CHECK, 'records, _ := readRecords(input)'),), False),
    'reader-error-after-first-record-ignored': ((('batch.go', READ_CHECK, READ_CHECK.replace(
        'err != nil', 'err != nil && len(records) <= 1')),), False),
    'stdout-error-ignored': ((('batch.go', STDOUT_WRITE, 'fmt.Fprintln(stdout, record)'),), False),
    'stdout-error-after-first-record-ignored': ((('batch.go', STDOUT_WRITE, STDOUT_WRITE.replace(
        'err != nil', 'err != nil && i == 0')),), False),
    'stderr-error-ignored': ((('batch.go', STDERR_WRITE, STDERR_WRITE.partition('; err')[0].removeprefix(
        'if _, err := ')),), False),
    'stderr-error-after-first-record-ignored': ((('batch.go', STDERR_WRITE, STDERR_WRITE.replace(
        'err != nil', 'err != nil && i == 0')),), False),
    'help-reads-stdin': ((('main.go', HELP_CALL, 'os.Stdin.Read(make([]byte, 1))\n\t\t' + HELP_CALL),), False),
}
CLI_FAULTS = tuple(name for name, (_, cli) in FAULTS.items() if cli)


@contextmanager
def fixture_modules():
    """Import the rehearsal editors the way their container mounts name them."""
    paths = [str(HERE.parent / 'catalog-c1'), str(HERE)]
    previous, bytecode = sys.path[:], sys.dont_write_bytecode
    sys.path[:0] = paths
    sys.dont_write_bytecode = True
    try:
        import replay
        from c2 import native as c2
        from c3 import native as c3
        from c4 import native as c4
        from c5 import native as c5
        from c6 import native as c6
        yield replay, c2, c3, c4, c5, c6
    finally:
        sys.path[:], sys.dont_write_bytecode = previous, bytecode


def seed():
    return {name: (ROOT / 'pilot' / name).read_bytes() for name in SEED_FILES}


def reference():
    """The seed with the reference change of every bead, C1 to C6, applied in order."""
    with tempfile.TemporaryDirectory(prefix='catalog-reference-') as temp, fixture_modules() as (
            replay, c2, c3, c4, c5, c6):
        source = Path(temp)
        for name, body in seed().items():
            (source / name).write_bytes(body)
        replay.write_reference_implementation(source)
        c2.put_reader(source)
        c3.put_batch(source, 'reference')
        c4.install(source)
        main = source / 'main.go'
        c5.install(main, main.read_text())
        c6.install(main, main.read_text())
        return {path.name: path.read_bytes() for path in sorted(source.iterdir())}


def faulty(name, good):
    """Return a copy of the reference tree `good` with one named fault."""
    files = {path: body.decode() for path, body in good.items()}
    for path, before, after in FAULTS[name][0]:
        if files[path].count(before) != 1:
            raise ValueError(f'fault {name}: expected one anchor in {path}: {before!r}')
        files[path] = files[path].replace(before, after)
    return {path: body.encode() for path, body in files.items()}


def fixture_tests():
    return {name: path.read_bytes() for name, path in FIXTURE_TESTS.items()}
