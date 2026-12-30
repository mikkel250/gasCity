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

# The C5 and C6 fixtures dispatch in main() through os.Args, but plans ask tests to call run(),
# so the reference dispatches there. As a program it behaves as the fixtures do.
RUN = 'func run(args []string, out, errOut io.Writer) int {\n'
HELP_CALL = r'io.WriteString(out, "usage: catalog-check CODE\n       catalog-check --batch\n")'
DISPATCH = ('\tif len(args) == 1 && args[0] == "--help" {\n\t\t' + HELP_CALL + '\n\t\treturn 0\n\t}\n'
            '\tif len(args) == 1 && args[0] == "--batch" {\n\t\treturn runBatch(os.Stdin, out, errOut)\n\t}\n')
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
    'batch-exit-ignored': ((('main.go', 'return runBatch(os.Stdin, out, errOut)',
                             'runBatch(os.Stdin, out, errOut)\n\t\treturn 0'),), True),
    'batch-accepts-extra-args': ((('main.go', 'len(args) == 1 && args[0] == "--batch"',
                                   'len(args) > 0 && args[0] == "--batch"'),), True),
    'batch-flag-ignores-case': ((STRINGS_IMPORT, ('main.go', 'args[0] == "--batch"',
                                                  'strings.EqualFold(args[0], "--batch")')), True),
    'batch-flag-prefix': ((STRINGS_IMPORT, ('main.go', 'args[0] == "--batch"',
                                            'strings.HasPrefix(args[0], "--batch")')), True),
    'help-accepts-extra-args': ((('main.go', 'len(args) == 1 && args[0] == "--help"',
                                  'len(args) > 0 && args[0] == "--help"'),), True),
    'help-flag-ignores-case': ((STRINGS_IMPORT, ('main.go', 'args[0] == "--help"',
                                                 'strings.EqualFold(args[0], "--help")')), True),
    'help-aliases': ((('main.go', 'args[0] == "--help"',
                       '(args[0] == "--help" || args[0] == "-h" || args[0] == "-help" || args[0] == "help")'),),
                     True),
    'help-omits-batch': ((('main.go', HELP_CALL, r'io.WriteString(out, "usage: catalog-check CODE\n")'),), True),
    'help-wrong-indent': ((('main.go', HELP_CALL,
                            r'io.WriteString(out, "usage: catalog-check CODE\n  catalog-check --batch\n")'),), True),
    'help-on-stderr': ((('main.go', HELP_CALL, HELP_CALL.replace('(out,', '(errOut,')),), True),
    'help-exits-1': ((('main.go', HELP_CALL + '\n\t\treturn 0', HELP_CALL + '\n\t\treturn 1'),), True),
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
        yield replay, c2, c3, c4
    finally:
        sys.path[:], sys.dont_write_bytecode = previous, bytecode


def seed():
    return {name: (ROOT / 'pilot' / name).read_bytes() for name in SEED_FILES}


def reference():
    """The seed with the reference changes of C1 to C4 applied in order, then the C5 and C6 dispatch."""
    with tempfile.TemporaryDirectory(prefix='catalog-reference-') as temp, fixture_modules() as (
            replay, c2, c3, c4):
        source = Path(temp)
        for name, body in seed().items():
            (source / name).write_bytes(body)
        replay.write_reference_implementation(source)
        c2.put_reader(source)
        c3.put_batch(source, 'reference')
        c4.install(source)
        main = source / 'main.go'
        code = main.read_text()
        if code.count(RUN) != 1:
            raise ValueError(f'reference: expected one anchor in main.go: {RUN!r}')
        main.write_text(code.replace(RUN, RUN + DISPATCH))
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
