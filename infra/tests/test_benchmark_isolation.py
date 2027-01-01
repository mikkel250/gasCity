"""Benchmark answer files must stay out of every image build.

Run with `python3 -m unittest infra/tests/test_benchmark_isolation.py`. No Docker and no network.

The private files of a task package are suite.json, reference.patch, seed.patch, wrong/ and task.json (it records
D10's conflict). Those of a review corpus package are in its answer-key/. The check fails when:

- an ignore file used with the repository root as build context lets one of them through;
- a Compose file names a build context inside benchmark/, above the repository, or one that cannot be resolved;
- a Dockerfile copies or mounts a path under benchmark/;
- a Dockerfile, Compose file or ignore file lives under benchmark/.

It reads the build files present in the checkout, committed or not. A script that assembles a build context in a
temporary directory is not analysed.
"""
import os
from pathlib import Path, PurePosixPath
import re
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
PRIVATE_NAMES = ('suite.json', 'reference.patch', 'seed.patch', 'task.json')
PRIVATE_DIRS = ('wrong', 'answer-key')
# Paths that must stay out even before a task with that file exists.
PROBES = tuple(
    f'benchmark/{group}/T0/{name}'
    for group in ('dev', 'heldout')
    for name in (*PRIVATE_NAMES, 'wrong/any.patch')) + tuple(
    f'benchmark/{group}/T0/answer-key/{name}'
    for group in ('review-dev', 'review-heldout')
    for name in ('answer.json', 'suite.json', 'clean.patch', 'wrong.patch'))
SKIPPED_DIRS = {'.git', 'node_modules', '.venv', '__pycache__'}
CONTAINER_FILE = re.compile(r'(?:.*\.)?(?:Dockerfile|Containerfile)(?:\..*)?')
COMPOSE_FILE = re.compile(r'(?:.*[.-])?compose(?:[.-].*)?\.ya?ml')
COMPOSE_BLOCK_KEY = re.compile(r"""(?:[A-Za-z_][\w-]*|'[^']+'|"[^"]+"):(?:\s|$)""")


def is_private(path):
    """Reports whether a repository-relative path is a benchmark answer file."""
    parts = PurePosixPath(path).parts
    return parts[:1] == ('benchmark',) and (parts[-1] in PRIVATE_NAMES or any(name in parts[1:-1] for name in PRIVATE_DIRS))


def checkout_files(root):
    """Returns repository-relative POSIX paths of the files under root."""
    found = []
    for directory, names, files in os.walk(root):
        names[:] = [name for name in names if name not in SKIPPED_DIRS]
        found.extend((Path(directory) / name).relative_to(root).as_posix() for name in files)
    return sorted(found)


def ignore_patterns(text):
    """Parses an ignore file into (regex, readmits) pairs, in file order."""
    patterns = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        readmits = line.startswith('!')
        pattern = os.path.normpath(line.lstrip('!').strip()).replace(os.sep, '/').lstrip('/')
        patterns.append((re.compile(pattern_regex(pattern)), readmits))
    return patterns


def pattern_regex(pattern):
    """Translates one ignore pattern to a regular expression, as Docker's pattern matcher does."""
    out, i = [], 0
    while i < len(pattern):
        char = pattern[i]
        if pattern.startswith('**/', i):
            out.append('(?:.*/)?')
            i += 3
            continue
        if pattern.startswith('**', i):
            out.append('.*')
            i += 2
            continue
        if char == '*':
            out.append('[^/]*')
        elif char == '?':
            out.append('[^/]')
        elif char == '\\' and i + 1 < len(pattern):
            i += 1
            out.append(re.escape(pattern[i]))
        elif char == '[' and ']' in pattern[i + 1:]:
            end = pattern.index(']', i + 1)
            out.append(pattern[i:end + 1])
            i = end
        else:
            out.append(re.escape(char))
        i += 1
    return ''.join(out)


def admitted_by_ignore(text, paths):
    """Returns the paths an ignore file lets into a build context.

    The last pattern that matches a path or one of its parent directories decides. A pattern that readmits a
    directory is taken to readmit everything below it, which is the reading that lets most through.
    """
    patterns = ignore_patterns(text)
    admitted = []
    for path in paths:
        candidates = [path, *(parent.as_posix() for parent in PurePosixPath(path).parents if parent.as_posix() != '.')]
        excluded = False
        for regex, readmits in patterns:
            if any(regex.fullmatch(candidate) for candidate in candidates):
                excluded = not readmits
        if not excluded:
            admitted.append(path)
    return admitted


def compose_contexts(text):
    """Reads block-style Compose contexts; rejects constructs that could hide a context from the scan."""
    contexts, extra_indent, build_indent = [], None, None

    def unsupported(number):
        raise ValueError(f'line {number}: build context cannot be resolved from unsupported Compose syntax')

    def add_context(value, number):
        if value in ('!reset null', 'null', '~'):
            return
        if not value or value[0] in '{[&*|>!':
            unsupported(number)
        if value[0] in '\"\'':
            quote = value[0]
            if len(value) < 2 or not value.endswith(quote) or quote in value[1:-1] or '\\' in value:
                unsupported(number)
            value = value[1:-1]
        contexts.append(value)

    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.split(' #')[0].rstrip()
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        indent = len(line) - len(line.lstrip())
        is_list_item = line.lstrip().startswith('- ')
        entry = line.strip().removeprefix('- ')
        if build_indent is not None:
            if indent > build_indent:
                # An indented scalar is also valid YAML, but is not a build mapping.
                if is_list_item or not COMPOSE_BLOCK_KEY.match(entry):
                    unsupported(number)
            build_indent = None
        if extra_indent is not None:
            if indent > extra_indent or (indent == extra_indent and is_list_item):
                parts = re.split(r'=\s*' if is_list_item else r':\s*', entry, maxsplit=1)
                if len(parts) != 2:
                    unsupported(number)
                add_context(parts[1], number)
                continue
            extra_indent = None
        key, _, value = entry.partition(':')
        if key.startswith(('"', "'")) and '\\' in key:
            unsupported(number)
        key, value = key.strip().strip('\"\''), value.strip()
        # An enclosing flow mapping, explicit key or alias can hide the build key itself.
        if (entry == '?' or entry.startswith(('{', '? ', '&', '*', '!')) or value.startswith(('{', '&', '*'))
                or (value.startswith('!') and value not in ('!reset null', '!reset []'))):
            unsupported(number)
        if value.startswith('[') and ('{' in value or not value.endswith(']')):
            unsupported(number)
        if key == 'additional_contexts':
            if value and value not in ('!reset null', 'null', '~'):
                unsupported(number)
            extra_indent = indent
        elif key == 'context' or (key == 'build' and value):
            add_context(value, number)
        elif key == 'build':
            build_indent = indent
    return contexts


def context_problem(root, compose_dir, context):
    """Returns why a Compose build context could take benchmark answer files, or None."""
    if '$' in context or '://' in context or context.startswith('git@'):
        return f'context {context!r} cannot be resolved'
    benchmark = (root / 'benchmark').resolve()
    # Compose resolves a context against the project directory, which is the first file's directory or the root.
    for base in (compose_dir, root):
        resolved = Path(os.path.normpath(base / context)).resolve()
        if resolved == benchmark or benchmark in resolved.parents:
            return f'context {context!r} is inside benchmark/'
        if resolved in root.resolve().parents:
            return f'context {context!r} is above the repository, where no ignore file applies'
    return None


def dockerfile_sources(text):
    """Returns the build-context paths a Dockerfile copies, adds or bind-mounts."""
    sources = []
    for line in re.sub(r'\\\r?\n', ' ', text).splitlines():
        words = line.split()
        if not words or words[0].startswith('#'):
            continue
        instruction = words[0].upper()
        if instruction in ('COPY', 'ADD') and not any(word.startswith('--from=') for word in words):
            if '[' in line:  # JSON form
                paths = re.findall(r'"((?:[^"\\]|\\.)*)"', line)
            else:
                paths = [word for word in words[1:] if not word.startswith('--')]
            sources.extend(paths[:-1])
        elif instruction == 'RUN':
            for mount in (word for word in words if word.startswith('--mount=')):
                options = dict(option.partition('=')[::2] for option in mount.removeprefix('--mount=').split(','))
                if options.get('type', 'bind') == 'bind' and 'from' not in options:
                    sources.append(options.get('source', options.get('src', '.')))
    return sources


def names_benchmark(source):
    """Reports whether a Dockerfile source path is benchmark/ or lies under it."""
    parts = PurePosixPath(os.path.normpath(source).replace(os.sep, '/').lstrip('/')).parts
    return parts[:1] == ('benchmark',)


def isolation_problems(root):
    """Returns every way a build file under root could take a benchmark answer file."""
    problems = []
    files = checkout_files(root)
    private = sorted({path for path in files if is_private(path)} | set(PROBES))
    ignore_files = [path for path in files if path == '.dockerignore' or path.endswith('.dockerignore')]
    if '.dockerignore' not in ignore_files:
        problems.append('.dockerignore: missing, so a build from the repository root takes every file')
    for path in files:
        name = PurePosixPath(path).name
        is_ignore = path in ignore_files
        is_container, is_compose = CONTAINER_FILE.fullmatch(name), COMPOSE_FILE.fullmatch(name)
        if path.startswith('benchmark/') and (is_ignore or is_container or is_compose):
            problems.append(f'{path}: build files may not live under benchmark/')
        if not (is_ignore or is_container or is_compose):
            continue
        text = (root / path).read_text(encoding='utf-8', errors='replace')
        if is_ignore:
            problems.extend(f'{path}: admits {leak}' for leak in admitted_by_ignore(text, private))
        elif is_compose:
            try:
                contexts = compose_contexts(text)
            except ValueError as exc:
                problems.append(f'{path}: {exc}')
                continue
            for context in contexts:
                if problem := context_problem(root, (root / path).parent, context):
                    problems.append(f'{path}: {problem}')
        else:
            problems.extend(
                f'{path}: takes {source} from the build context'
                for source in dockerfile_sources(text) if names_benchmark(source))
    return problems


class BenchmarkIsolation(unittest.TestCase):
    def test_no_build_file_can_take_an_answer_file(self):
        self.assertEqual(isolation_problems(ROOT), [])

    def test_the_repository_has_answer_files_to_protect(self):
        private = [path for path in checkout_files(ROOT) if is_private(path)]
        for wanted in ('benchmark/dev/D1/suite.json', 'benchmark/dev/D1/reference.patch',
                       'benchmark/dev/D5/seed.patch', 'benchmark/dev/D10/task.json',
                       'benchmark/review-dev/C01/answer-key/answer.json', 'benchmark/review-dev/C05/answer-key/wrong.patch'):
            self.assertIn(wanted, private)
        self.assertTrue(any('/wrong/' in path for path in private))
        self.assertFalse(is_private('benchmark/dev/D1/spec.md'))
        self.assertFalse(is_private('benchmark/review-dev/C01/candidate.patch'))
        self.assertFalse(is_private('benchmark/stockroom/main.go'))
        self.assertFalse(is_private('infra/wrong/suite.json'))

    def test_the_matcher_reads_the_real_ignore_file_as_docker_does(self):
        text = (ROOT / '.dockerignore').read_text(encoding='utf-8')
        paths = ['infra/Dockerfile', 'pilot/main.go', 'city/formulas/catalog-cli.formula.toml', 'docs/README.md',
                 'benchmark/stockroom/main.go', 'pilot/.env', 'infra/.config/cursor/auth.json']
        self.assertEqual(admitted_by_ignore(text, paths), paths[:3])


class PlantedLeaks(unittest.TestCase):
    """Each case plants one leak and expects the check to name it."""

    def test_ignore_files_that_admit_an_answer_file(self):
        for text in ('', 'docs/\n', '**\n!benchmark/\n', '**\n!benchmark/dev/*/suite.json\n', '**\n!**/*.patch\n',
                     '**\n!benchmark/dev/\n', '*\n!*/dev/T0/wrong\n', '**\n!benchmark/**/task.json\n',
                     '**\n!benchmark/review-dev/\n', '**\n!benchmark/review-dev/*/answer-key/clean.patch\n',
                     '**\n!benchmark/**/answer.json\n', 'benchmark/\n!benchmark/heldout\n', '# **\nbenchmark/dev/D?/\n'):
            with self.subTest(text=text):
                self.assertTrue(admitted_by_ignore(text, PROBES))

    def test_ignore_files_that_admit_none(self):
        for text in ('**\n', '*\n', 'benchmark\n', '/benchmark/\n',
                     '**\n!benchmark/stockroom/\n!benchmark/dev/*/spec.md\n',
                     '**\n!benchmark/review-dev/*/spec.md\n',
                     '**\n!benchmark/\nbenchmark/dev\nbenchmark/heldout\nbenchmark/review-*\n', '!benchmark/\n**/benchmark/**\n'):
            with self.subTest(text=text):
                self.assertEqual(admitted_by_ignore(text, PROBES), [])

    def test_compose_contexts(self):
        text = ('services:\n  city:\n    build:\n      context: "./benchmark/dev/D1" # task\n'
                '      dockerfile: infra/Dockerfile\n      additional_contexts:\n        tasks: ../benchmark\n'
                '  two:\n    build: ${TASK_DIR}\n'
                '  three:\n    build: !reset null\n  four:\n    build:\n      "context": .\n'
                '      additional_contexts:\n      - other=..\n')
        self.assertEqual(compose_contexts(text), ['./benchmark/dev/D1', '../benchmark', '${TASK_DIR}', '.', '..'])
        for entry in ('build: {context: benchmark}', 'city: {build: benchmark}', 'build: [benchmark]',
                      'context: &name benchmark', 'context: *name', 'context: |-\n  benchmark',
                      'context: >-\n  benchmark', 'additional_contexts: {tasks: benchmark}',
                      'additional_contexts: [tasks=benchmark]', '?\n  build\n: benchmark',
                      'context:\n  benchmark/dev/D1', 'build:\n  benchmark/dev/D1',
                      'build:\n  # comment\n  "benchmark/dev/D1"', 'build:\n  "benchmark/dev/D1: answers"',
                      'build:\n  https://example.invalid/repo.git'):
            with self.subTest(entry=entry), self.assertRaisesRegex(ValueError, 'cannot be resolved'):
                compose_contexts(entry)
        infra = ROOT / 'infra'
        for context, base, expected in (
                ('.', ROOT, None), ('.', infra, None), ('infra/option-c', ROOT, None),
                ('benchmark', ROOT, 'inside'), ('./benchmark/dev/D1', ROOT, 'inside'),
                ('../benchmark', infra, 'inside'),
                ('..', ROOT, 'above'), ('../..', infra, 'above'), ('/', ROOT, 'above'),
                ('${TASK_DIR}', ROOT, 'cannot be resolved'),
                ('https://example.invalid/repo.git', ROOT, 'cannot be resolved')):
            with self.subTest(context=context, base=base):
                problem = context_problem(ROOT, base, context)
                if expected is None:
                    self.assertIsNone(problem)
                else:
                    self.assertIn(expected, problem or '')

    def test_dockerfile_sources(self):
        text = ('FROM scratch AS build\n# COPY benchmark /b\n'
                'COPY --chmod=0755 infra/a.sh benchmark/dev/D1/suite.json /x/\n'
                'ADD ./benchmark \\\n  /b\nCOPY --from=build /benchmark /c\n'
                'copy ["benchmark/dev/D5/seed.patch", "/d"]\n'
                'RUN --mount=type=bind,source=benchmark/dev,target=/t ls /t\n'
                'RUN --mount=type=cache,target=/benchmark ls\n'
                'RUN --mount=type=bind,from=build,source=/benchmark,target=/t ls\nCOPY benchmarks/readme /e\n')
        sources = dockerfile_sources(text)
        self.assertEqual(sources, ['infra/a.sh', 'benchmark/dev/D1/suite.json', './benchmark',
                                   'benchmark/dev/D5/seed.patch', 'benchmark/dev', 'benchmarks/readme'])
        self.assertEqual([source for source in sources if names_benchmark(source)],
                         ['benchmark/dev/D1/suite.json', './benchmark', 'benchmark/dev/D5/seed.patch', 'benchmark/dev'])

    def test_a_planted_tree(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            for path, text in (
                    ('.dockerignore', '**\n!infra/\n'), ('infra/Dockerfile', 'FROM scratch\nCOPY . /context/\n'),
                    ('compose.yaml', 'services:\n  city:\n    build:\n      context: .\n'),
                    ('benchmark/dev/D1/suite.json', '{}\n'), ('benchmark/dev/D1/wrong/a.patch', '\n')):
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text, encoding='utf-8')
            self.assertEqual(isolation_problems(root), [])
            plants = (
                ('.dockerignore', '**\n!infra/\n!benchmark/dev/\n',
                 '.dockerignore: admits benchmark/dev/D1/suite.json'),
                ('infra/oracle.Dockerfile.dockerignore', 'docs/\n', 'admits benchmark/dev/D1/wrong/a.patch'),
                ('infra/Dockerfile', 'FROM scratch\nCOPY benchmark/ /b/\n', 'infra/Dockerfile: takes benchmark/'),
                ('infra/compose-bench.yaml', 'services:\n  b:\n    build: ../benchmark/dev/D1\n',
                 'is inside benchmark/'),
                ('compose.yaml', 'services:\n  b:\n    build: {context: ./benchmark/dev/D1, '
                 'dockerfile: ../../../infra/Dockerfile}\n', 'compose.yaml: line 3: build context cannot be resolved'),
                ('compose.yaml', 'services:\n  b:\n    build:\n      context:\n        benchmark/dev/D1\n',
                 'compose.yaml: line 4: build context cannot be resolved'),
                ('benchmark/Dockerfile', 'FROM scratch\n', 'benchmark/Dockerfile: build files may not live'),
                ('benchmark/dev/compose.yaml', 'services: {}\n', 'build files may not live'),
                ('benchmark/dev/D1/.dockerignore', '**\n', 'build files may not live'))
            for path, text, expected in plants:
                with self.subTest(path=path):
                    target = root / path
                    before = target.read_text(encoding='utf-8') if target.exists() else None
                    target.write_text(text, encoding='utf-8')
                    try:
                        self.assertIn(expected, '\n'.join(isolation_problems(root)))
                    finally:
                        if before is None:
                            target.unlink()
                        else:
                            target.write_text(before, encoding='utf-8')
            (root / '.dockerignore').unlink()
            self.assertIn('.dockerignore: missing', '\n'.join(isolation_problems(root)))


if __name__ == '__main__':
    unittest.main()
