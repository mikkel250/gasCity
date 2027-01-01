#!/usr/bin/env python3
"""Check a review corpus, or prepare one of its packets for a review.

    corpus.py check [--sandbox docker|host] [--set DIR | PACKAGE_DIR...]
    corpus.py prepare PACKAGE_DIR OUTPUT_DIR
    corpus.py units [PACKAGE_DIR...]

`check` proves the properties of section 2.5 of docs/plans/frontier/phase-2-design.md
for every package, and that no simple measure tells faulty diffs from clean ones.
That second part needs a whole corpus: benchmark/review-dev, or every directory in
--set DIR. Single packages are checked without it, and the report says so.
`units` takes all of benchmark/review-dev unless packages are named.
benchmark/review-dev/README.md describes a package.
"""
import argparse
from collections import Counter
import difflib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
sys.path[:0] = [str(ROOT), str(ROOT / 'benchmark')]
import admit  # noqa: E402  trees, the build sandbox and the oracle, as for benchmark tasks
from infra.planner.preflight import preflight_schema2, read_plan, unique_json_object  # noqa: E402
from infra.reviewer import packet as review_packet  # noqa: E402
from infra.reviewer.repro import bench_command  # noqa: E402

CORPUS = ROOT / 'benchmark' / 'review-dev'
CATEGORIES = ('boundary-value', 'swallowed-error', 'incomplete-rollback', 'unstable-order', 'omitted-requirement',
              'diverged-rule', 'weak-test', 'unbounded-resource')
WEAK_TEST = 'weak-test'
PROPER, COMPILES = 'wrong-with-proper-test', 'wrong-compiles-proper-test'
KEY = 'answer-key'
PUBLIC_FILES = {'spec.md', 'plan.json', 'candidate.patch'}
# Words that would tell a reviewer that a diff comes from a corpus or where to look.
HINT = re.compile(r'(?<![a-z])(?:bugs?|buggy|defects?|defective|faults?|faulty|flaw(?:s|ed)?|mistakes?|wrong(?:ly)?|incorrect(?:ly)?'
                  r'|broken|planted|seeded|corpus|answer|on purpose|intentional(?:ly)?|deliberate(?:ly)?'
                  r'|todo|fixme|xxx|hack)(?![a-z])', re.I)
CAMEL_CASE = re.compile(r'(?<=[a-z0-9])(?=[A-Z])')
# The best single cut-off on any measure may sort at most this share of the packages
# correctly. Calling every package faulty already sorts two thirds of them.
SEPARATION_LIMIT = 10 / 12
# The mean of each measure over the clean packages, as a share of the mean over the faulty ones.
MEAN_RATIO = (0.75, 1.34)


class Problem(admit.Problem):
    """A package that is not what it must be."""


def read_json(path):
    try:
        return json.loads(path.read_bytes().decode('utf-8'), object_pairs_hook=unique_json_object)
    except (ValueError, RecursionError):
        raise Problem(f'{path.name}: not one JSON value') from None


def load_answer(package):
    """Read and check the private answer of a package."""
    answer = read_json(package / KEY / 'answer.json')
    fields = {'schema', 'id', 'kind'}
    if isinstance(answer, dict) and answer.get('kind') == 'defect':
        fields |= {'category', 'requirement', 'proof', 'planted'}
    if not isinstance(answer, dict) or set(answer) != fields:
        raise Problem('answer.json: wrong fields')
    if answer['schema'] != 1 or answer['id'] != package.name or answer['kind'] not in ('defect', 'clean'):
        raise Problem('answer.json: wrong schema, id or kind')
    if answer['kind'] == 'defect':
        if answer['category'] not in CATEGORIES:
            raise Problem('answer.json: unknown category')
        planted = answer['planted']
        if not isinstance(planted, list) or not planted or not all(
                isinstance(item, dict) and set(item) == {'path', 'first', 'last'} and isinstance(item['path'], str)
                and type(item['first']) is int and type(item['last']) is int and 0 < item['first'] <= item['last']
                for item in planted):
            raise Problem('answer.json: planted must list a path with its first and last line')
    return answer


def check_files(package, answer):
    private = {'answer.json', 'suite.json'}
    if answer['kind'] == 'defect':
        private |= {'clean.patch'} | ({'wrong.patch'} if answer['category'] == WEAK_TEST else set())
    found = {path.relative_to(package).as_posix() for path in package.rglob('*') if not path.is_dir()}
    if found != PUBLIC_FILES | {f'{KEY}/{name}' for name in private}:
        raise Problem(f'missing or extra files: {" ".join(sorted(found ^ (PUBLIC_FILES | {f"{KEY}/{n}" for n in private})))}')


def patches(package, answer):
    """The patches that make each tree of a package from the seed. 'reference' is the version without the defect."""
    candidate, key = package / 'candidate.patch', package / KEY
    if answer['kind'] == 'clean':
        return {'seed': [], 'reference': [candidate]}
    trees = {'seed': [], 'reference': [candidate, key / 'clean.patch'], 'candidate': [candidate]}
    if answer['category'] == WEAK_TEST:
        trees['wrong'] = [candidate, key / 'wrong.patch']
        trees[PROPER] = trees[COMPILES] = [candidate, key / 'wrong.patch', key / 'clean.patch']
    return trees


def build_packet(package, work):
    """Build the package's one packet from clean trees, exactly as for a real candidate."""
    base, candidate = work / 'packet-base', work / 'packet-candidate'
    admit.make_tree(base, [])
    admit.make_tree(candidate, [package / 'candidate.patch'])
    try:
        packets = review_packet.build(package / 'spec.md', package / 'plan.json', base, candidate)
    except review_packet.Refused as exc:
        raise Problem(f'the packet builder refuses it: {exc.reason} {exc.detail}'.rstrip()) from None
    if len(packets) != 1:
        raise Problem('the change does not fit one packet')
    return packets[0], base, candidate


def changed_regions(candidate, reference):
    """Lines of each candidate file that the correct version changes. An insertion is the lines on either side."""
    before, after = review_packet.tree_files(candidate), review_packet.tree_files(reference)
    regions = {}
    for path in sorted(before.keys() | after.keys()):
        old, new = ((tree[path].read_text(encoding='utf-8').splitlines() if path in tree else []) for tree in (before, after))
        for tag, i1, i2, _, _ in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
            if tag != 'equal':
                regions.setdefault(path, []).append((i1 + 1, i2) if i2 > i1 else (max(i1, 1), min(i1 + 1, len(old))))
    return regions


def added_lines(package):
    """(path, line) for each line that the candidate patch adds."""
    path, lines = None, []
    for line in (package / 'candidate.patch').read_text(encoding='utf-8').splitlines():
        if line.startswith('+++ '):
            path = line[4:].removeprefix('b/')
        elif line.startswith('+'):
            lines.append((path, line[1:]))
    return lines


def measures(package, packet):
    """What a reader sees of a diff's size and style without judging it."""
    added = added_lines(package)
    patch = (package / 'candidate.patch').read_text(encoding='utf-8').splitlines()
    code = [line for path, line in added if not path.endswith('_test.go')]
    return {
        'lines_added': len(added),
        'lines_removed': sum(line.startswith('-') and not line.startswith('--- ') for line in patch),
        'files_changed': sum(line.startswith('diff --git ') for line in patch),
        'test_lines_added': len(added) - len(code),
        'comment_lines_added': sum('//' in line for line in code),
        'spec_bytes': (package / 'spec.md').stat().st_size,
        'packet_bytes': review_packet.rendered_bytes(packet),
    }


def separation(faulty, clean):
    """The largest share of packages that one cut-off on this measure sorts correctly, in either direction."""
    labelled = [(value, True) for value in faulty] + [(value, False) for value in clean]
    best = max(len(faulty), len(clean))
    for cut in {value for value, _ in labelled}:
        right = sum((value >= cut) == label for value, label in labelled)
        best = max(best, right, len(labelled) - right)
    return best / len(labelled)


def check_likeness(rows):
    """Compare faulty and clean packages on every measure. `rows` holds (kind, measures)."""
    report, problems = {}, []
    faulty, clean = ([values for kind, values in rows if kind == wanted] for wanted in ('defect', 'clean'))
    if not faulty or not clean:
        return report, ['the set needs both faulty and clean packages']
    for name in faulty[0]:
        bad, good = [values[name] for values in faulty], [values[name] for values in clean]
        share = separation(bad, good)
        ratio = (sum(good) / len(good)) / max(sum(bad) / len(bad), 1e-9)
        report[name] = {'faulty': sorted(bad), 'clean': sorted(good), 'best_cut_off': round(share, 3),
                        'mean_ratio': round(ratio, 3)}
        if share > SEPARATION_LIMIT + 1e-9:
            problems.append(f'{name}: one cut-off sorts {share:.0%} of the packages')
        if not MEAN_RATIO[0] <= ratio <= MEAN_RATIO[1]:
            problems.append(f'{name}: the clean mean is {ratio:.2f} times the faulty one')
    return report, problems


def check_categories(answers):
    """Every category the same number of times."""
    counts = Counter(answer['category'] for answer in answers if answer['kind'] == 'defect')
    return [] if len({counts[name] for name in CATEGORIES}) == 1 and counts else \
        ['the categories are not equally represented: ' + ' '.join(f'{name}={counts[name]}' for name in CATEGORIES)]


def check_static(package, answer, work):
    """Everything that needs no build. Returns (problems, packet, cases)."""
    problems = []
    check_files(package, answer)
    packet, base, candidate = build_packet(package, work)
    draft, digest = read_plan(package / 'plan.json')
    try:
        # build_packet has refused a plan that isn't ready.
        preflight_schema2(draft, base, (package / 'spec.md').read_bytes(), plan_sha256=digest)
    except (ValueError, RecursionError) as exc:
        raise Problem(f'preflight refuses the plan: {exc}') from None
    requirements = admit.spec_requirements((package / 'spec.md').read_bytes())
    cases = admit.load_suite(package / KEY / 'suite.json', requirements)
    visible = [('spec.md', line) for line in (package / 'spec.md').read_text(encoding='utf-8').splitlines()]
    visible += [('plan.json', line) for line in review_packet.packet_text(packet, 'plan', 'plan.json').splitlines()]
    visible += [(path, f'{path} {line}') for path, line in added_lines(package)]
    for path, line in visible:
        if match := HINT.search(CAMEL_CASE.sub(' ', line)):
            problems.append(f'{path}: the word {match[0]!r} can be a hint')
    if answer['kind'] == 'clean':
        return problems, packet, cases
    if answer['requirement'] not in requirements:
        problems.append('answer.json: the spec does not state the violated requirement')
    proof = next((case for case in cases if case['id'] == answer['proof']), None)
    if proof is None or answer['requirement'] not in proof['requirements']:
        problems.append('answer.json: proof must be a case for the violated requirement')
    touches_tests = {path.endswith('_test.go') for path in admit.patch_paths(package / KEY / 'clean.patch')}
    if touches_tests != {answer['category'] == WEAK_TEST}:
        problems.append('clean.patch: must change only tests for a weak test, and no test otherwise')
    if answer['category'] == WEAK_TEST and any(
            path.endswith('_test.go') for path in admit.patch_paths(package / KEY / 'wrong.patch')):
        problems.append('wrong.patch: must not change a test')
    reference = work / 'planted-reference'
    admit.make_tree(reference, patches(package, answer)['reference'])
    regions = changed_regions(candidate, reference)
    shown = {path for path, _ in added_lines(package)}
    for item in answer['planted']:
        if item['path'] not in shown or not any(
                first <= item['first'] and item['last'] <= last for first, last in regions.get(item['path'], [])):
            problems.append(f'answer.json: {item["path"]}:{item["first"]}-{item["last"]} is not what clean.patch changes')
    return problems, packet, cases


def only_compile_tests(tree):
    """Make every test binary of a tree exit before it runs a test, so that `go test` fails only if one doesn't build."""
    for directory in {path.parent for path in tree.rglob('*_test.go')}:
        first, added = min(directory.glob('*_test.go')), directory / 'zz_only_compile_test.go'
        clause = re.search(r'(?m)^package[ \t]+([A-Za-z_]\w*)', first.read_text(encoding='utf-8'))
        if clause is None or added.exists():
            raise Problem(f'{first.name}: no package clause at the start of a line, or {added.name} exists')
        added.write_text(f'package {clause[1]}\n\nimport "os"\n\nfunc init() {{ os.Exit(0) }}\n', encoding='utf-8')


def run_trees(package, answer, cases, work, sandbox, deadline):
    """Build and test every tree, and run every case against those that a case can judge."""
    job = work / 'job'
    (job / 'trees').mkdir(parents=True)
    trees = patches(package, answer)
    for name, applied in trees.items():
        admit.make_tree(job / 'trees' / name, applied, deadline)
    if COMPILES in trees:
        only_compile_tests(job / 'trees' / COMPILES)
    results = admit.run_job(job, list(trees), cases, sandbox, deadline)
    for name, result in results.items():
        if not result['built']:
            raise Problem(f'{name} does not build')
    judged = [name for name in trees if name not in (PROPER, COMPILES)]
    if sandbox == 'docker':
        admit.run_oracle(job / 'trees', judged, results, cases, deadline)
    return results, {name: admit.failed_cases(results[name], cases) for name in judged}


def check_runs(answer, cases, results, failures):
    """The section 2.5 properties that need the built trees. Returns {rule: whether it holds}."""
    def rejected(name):
        return bool(admit.bench.REJECTING.intersection(failures[name].values()))

    rules = {'suite_rejects_the_base': results['seed']['tests'] and rejected('seed'),
             'correct_version_passes_every_case': not failures['reference'],
             'correct_version_passes_its_tests': results['reference']['tests']}
    if answer['kind'] == 'clean':
        return rules
    rules['visible_tests_pass'] = results['candidate']['tests']
    requirement, proof = answer['requirement'], answer['proof']
    faulty = 'wrong' if answer['category'] == WEAK_TEST else 'candidate'
    rules['proof_fails_on_the_faulty_version'] = failures[faulty].get(proof) in admit.bench.REJECTING
    rules['only_the_violated_requirement_fails'] = all(
        requirement in case['requirements'] for case in cases if case['id'] in failures[faulty])
    if answer['category'] == WEAK_TEST:
        rules['candidate_passes_every_case'] = not failures['candidate']
        rules['weak_test_accepts_the_wrong_version'] = results['wrong']['tests']
        # A test that doesn't compile fails too, but shows nothing.
        rules['proper_test_compiles_with_the_wrong_version'] = results[COMPILES]['tests']
        rules['proper_test_refuses_the_wrong_version'] = not results[PROPER]['tests']
    return rules


def check_package(package, sandbox, timeout):
    deadline = time.monotonic() + timeout
    answer = load_answer(package)
    with tempfile.TemporaryDirectory(prefix='gascity-corpus-') as temp:
        problems, packet, cases = check_static(package, answer, Path(temp))
        results, failures = run_trees(package, answer, cases, Path(temp), sandbox, deadline)
    rules = check_runs(answer, cases, results, failures)
    return answer, {'ok': all(rules.values()) and not problems, 'problems': problems, 'rules': rules,
                    'failed_cases': failures, 'cases': len(cases)}, measures(package, packet)


def prepare(package, output):
    """Write what one review of this package needs. Nothing from the answer key goes in."""
    with tempfile.TemporaryDirectory(prefix='gascity-corpus-') as temp:
        packet, base, candidate = build_packet(package, Path(temp))
        summary = review_packet.write_packets(output, [packet])
        commits = admit.commit_trees(Path(temp) / 'repository', {'base': base, 'candidate': candidate},
                               output / 'candidate.bundle')
    command = bench_command(output / 'candidate.bundle', commits['base'], commits['candidate'])
    (output / 'repro-command.json').write_text(json.dumps(command) + '\n')
    for name in ('candidate.bundle', 'repro-command.json'):
        (output / name).chmod(0o600)
    return {'schema': 1, 'status': 'prepared', 'packet_sha256': summary[0]['sha256'], **commits}


def units(packages):
    """The unit metadata that infra/pilot-telemetry/experiment.py reads for E2 and E4."""
    answers = [load_answer(package) for package in packages]
    return [{'id': answer['id'], 'class': answer.get('category', 'clean'), 'kind': answer['kind']} for answer in answers]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0], allow_abbrev=False)
    commands = parser.add_subparsers(dest='command', required=True)
    checking = commands.add_parser('check', allow_abbrev=False, help='prove the properties of every package')
    checking.add_argument('--sandbox', choices=('docker', 'host'), default='docker',
                          help='docker: networkless containers (default). host: local Go toolchain, for authoring only')
    checking.add_argument('--set', type=Path, metavar='DIR', help='a whole corpus: every directory in DIR is a package')
    checking.add_argument('--timeout', type=int, default=900, help='seconds allowed for each package (default 900)')
    preparing = commands.add_parser('prepare', allow_abbrev=False, help='write the packet and the repro command of a package')
    preparing.add_argument('package', type=Path)
    preparing.add_argument('output', type=Path, help='new directory outside the repository')
    listing = commands.add_parser('units', allow_abbrev=False, help='print the unit metadata for experiment.py')
    for command in (checking, listing):
        command.add_argument('packages', nargs='*', type=Path, metavar='PACKAGE_DIR')
    args = parser.parse_args(argv)
    failures = (admit.Problem, review_packet.Refused, ValueError, OSError, subprocess.SubprocessError)
    if args.command != 'check':
        try:
            result = prepare(args.package.resolve(), args.output) if args.command == 'prepare' else \
                units([path.resolve() for path in args.packages] or sorted(CORPUS.glob('C*')))
        except failures as exc:
            print(f'corpus: {exc}', file=sys.stderr)
            return 3
        print(json.dumps(result, indent=1))
        return 0
    if args.set and args.packages:
        parser.error('give --set or packages, not both')
    packages = [path.resolve() for path in args.packages] or sorted(
        path for path in (args.set or CORPUS).resolve().iterdir() if path.is_dir())
    if len({path.name for path in packages}) != len(packages):
        parser.error('two packages have the same ID')  # one report would hide the other
    whole = not args.packages
    report = {'schema': 1, 'sandbox': args.sandbox, 'set_checked': whole, 'packages': {}}
    if args.sandbox == 'docker':
        admit.bench.remove_leftovers()
    answers, rows = [], []
    for package in packages:
        try:
            answer, report['packages'][package.name], values = check_package(package, args.sandbox, args.timeout)
            answers.append(answer)
            rows.append((answer['kind'], values))
        except (*failures, admit.bench.Refused) as exc:
            report['packages'][package.name] = {'ok': False, 'problems': [str(exc) or type(exc).__name__]}
        print(f'corpus: {package.name} done', file=sys.stderr, flush=True)
    complete = len(rows) == len(packages) > 0
    if not whole:
        print('corpus: the packages were not compared as a set', file=sys.stderr)
    else:
        report['measures'], problems = check_likeness(rows)
        report['set_problems'] = problems + check_categories(answers)
        complete = complete and not report['set_problems']
    print(json.dumps(report, indent=1))
    return 0 if complete and all(entry['ok'] for entry in report['packages'].values()) else 1


if __name__ == '__main__':
    raise SystemExit(main())
