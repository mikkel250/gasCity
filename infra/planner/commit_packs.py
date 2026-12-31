#!/usr/bin/env python3
"""Render one bead's context pack for one role, with code copied from a Git commit.

Run it just before the role starts, because a later bead must see the code its dependencies produced.
"""

import argparse
from bisect import bisect_right
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

if __package__:
    from . import preflight
    from .context_packs import PACK_LIMIT_BYTES
    from .runner import Refused, export_commit, git
else:
    import preflight
    from context_packs import PACK_LIMIT_BYTES
    from runner import Refused, export_commit, git


ROLES = ('test-author', 'implementer')
COMMANDS = ['go test ./...']
INTERFACE_DRIFT_STATUS = 3
CUT = '\n[...]\n'
GONE = ' (gone at this commit)'
# Go's printer can take minutes on nested code of the size a worker may commit, and well under a second on this much.
PRINT_LIMIT_BYTES = 4096


class InterfaceDrift(Exception):
    """The commit lacks a consumed declaration, in the files that workers build.

    The plan no longer fits the code, so the bead goes back to the planner. No worker failed.
    """


def commit_blobs(repo, commit):
    """Return the ID of every file's blob in a commit that export_commit accepted."""
    entries = git(repo, 'ls-tree', '-r', '-z', '--full-tree', commit).decode('utf-8').split('\0')
    return {path: meta.split(' ')[2] for meta, _, path in (entry.partition('\t') for entry in entries if entry)}


class CommitSource(preflight.GoPackages):
    """The files of one exported commit. Every text it returns is a copy of a file's own bytes."""

    def __init__(self, export, blobs):
        super().__init__(export, blobs)
        self.blobs = blobs

    def data(self, path):
        return (self.export / path).read_bytes()

    def text(self, path, data):
        try:
            return data.decode('utf-8')
        except UnicodeDecodeError:
            raise ValueError(f'cannot copy {path!r} into a pack: it is not UTF-8 text') from None

    def line(self, path, offset):
        return self.data(path).count(b'\n', 0, offset) + 1

    def lines(self, path, first, last):
        # Go starts a line after each LF only, and the last line may have none.
        lines = self.data(path).split(b'\n')
        return self.text(path, b'\n'.join(lines[first - 1:last]) + b'\n' * (last < len(lines)))

    def declaration(self, path, source):
        """Return the declaration without its doc comment and body."""
        return self.text(path, self.data(path)[source['start']:source['end']])


def available_interfaces(bead, source):
    """Return what the commit declares for each consumed name, or raise InterfaceDrift if it declares no such name.

    Whether a type is as planned is not decided here: the bead judge did that when it accepted the producing
    commit (green:produces), apart from the forms the README lists. Where the text differs from the plan's, the
    pack shows both. It requires every planned declaration by the same rule as this function does.
    """
    consumed = bead['consumes']
    plans = preflight.parse_go({number: {'Declaration': item['declaration'], 'Print': True}
                                for number, item in enumerate(consumed)})
    available, copies = [], {}
    for number, item in enumerate(consumed):
        found, missing = source.declares(item['package'], plans[number])
        if missing:
            raise InterfaceDrift(f'{bead["id"]}: package {item["package"]!r} does not declare {plans[number]["kind"]} '
                                 f'{min(missing)!r} in a file that workers build, but {item["from"]} was to produce '
                                 f'{item["declaration"]!r}')
        for path, place in found:
            declaration = source.declaration(path, place)
            if len(declaration.encode('utf-8')) <= PRINT_LIMIT_BYTES:
                copies[len(available), number] = {'Declaration': declaration, 'Print': True}
            available.append({
                'from': item['from'], 'package': item['package'], 'path': path,
                'lines': f'{source.line(path, place["start"])}-{source.line(path, place["end"] - 1)}',
                'blob': source.blobs[path], 'declaration': declaration,
                'planned_declaration': item['declaration']})
    for (index, number), copy in preflight.parse_go(copies).items():
        if copy.get('printed') == plans[number]['printed']:
            del available[index]['planned_declaration']
    return available


def whole_file(source, path):
    data = source.data(path)
    count = data.count(b'\n') + (not data.endswith(b'\n') and data != b'')
    return {'path': path, 'symbol': '', 'lines': f'{min(count, 1)}-{count}', 'blob': source.blobs[path],
            'text': source.text(path, data)}


def read_excerpts(bead, source):
    """Return an excerpt for each `reads` symbol, or the whole file where no symbol is named, in the plan's order.

    Return the names of those that are gone too. An accepted commit may have renamed or removed them, and the size
    rule may drop an excerpt anyway, so that stops no launch.
    """
    excerpts, seen, gone = [], set(), []
    for read in bead['reads']:
        path = read['path']
        if not read['symbols']:
            if not source.exists(path):
                gone.append(f'{path}: whole file{GONE}')
            elif path not in seen:
                seen.add(path)
                excerpts.append(whole_file(source, path))
            continue
        candidates = [path] * source.exists(path)
        source.parse(candidates)
        if not path.endswith('_test.go'):
            # The plan can't know which file of the package an earlier bead's declaration went to. Its tests
            # do go to the files that the plan names.
            built = source.package_files(Path(path).parent.as_posix())
            # A named file that workers don't build may be a program of its own, such as a generator.
            if not candidates or built and source.parsed[path]['package'] == source.parsed[built[0]]['package']:
                candidates += [other for other in built if other != path]
        for symbol in read['symbols']:
            for candidate in candidates:
                if found := [item for item in source.declarations(candidate) if symbol in item[1]['symbols']]:
                    break
            else:
                gone.append(f'{path}: {symbol}{GONE}')
                continue
            for where, place in found:
                if (where, place['start']) in seen:
                    continue  # Another symbol of the same group.
                seen.add((where, place['start']))
                excerpts.append({
                    'path': where, 'symbol': ', '.join(place['symbols']),
                    'lines': f'{place["first_line"]}-{place["last_line"]}', 'blob': source.blobs[where],
                    'text': source.lines(where, place['first_line'], place['last_line'])})
    return excerpts, list(dict.fromkeys(gone))


def test_excerpts(bead, source):
    for path in bead['test_files']:
        if not source.exists(path):
            raise ValueError(f'{bead["id"]}: the commit has no {path!r}; render the implementer pack from the '
                             'commit of the accepted tests')
    return [whole_file(source, path) for path in bead['test_files']]


def cut(text, count):
    """Return the text without its middle: `count` of its characters, and a mark where the others were."""
    head = (count + 1) // 2
    return text[:head] + CUT + text[len(text) - (count - head):]


def fit_pack(pack, excerpts, gone=()):
    """Return the pack's bytes with as many leading excerpts as fit, naming the others in `omitted` after those gone.

    If it is too big without any, the middle of the previous attempt's output goes as well.
    """
    def fill(count, output=None):
        omitted = [*gone, *(f'{item["path"]}: {item["symbol"] or "whole file"}' for item in excerpts[count:])]
        filled = {**pack, 'excerpts': excerpts[:count], 'omitted': omitted}
        if output is not None:
            filled['previous_attempt'] = {**pack['previous_attempt'], 'output': output}
        return (json.dumps(filled, indent=2, sort_keys=True) + '\n').encode('utf-8'), omitted

    def largest(counts, make):
        """Return what make gives for the last of these counts that fits, or None. The size only grows with the count."""
        fitting = bisect_right(counts, PACK_LIMIT_BYTES, key=lambda count: len(make(count)[0]))
        return make(counts[fitting - 1]) if fitting else None

    # An excerpt always takes more room than its name.
    fitted = largest(range(len(excerpts) + 1), fill)
    if fitted is None and 'previous_attempt' in pack:
        output = pack['previous_attempt']['output']
        # There may be room for the check's name but not for the mark.
        fitted = (largest(range(len(output)), lambda count: fill(0, cut(output, count)))
                  or largest([''], lambda text: fill(0, text)))
    if fitted is None:
        raise ValueError(f'{pack["bead_id"]}: {pack["role"]} context pack exceeds 32 KiB without excerpts '
                         f'({len(fill(0)[0])} bytes); the bead is too big')
    return fitted


def read_previous_attempt(path):
    """Return the failed check and the gate's output, as the caller took them from its records."""
    previous = json.loads(path.read_bytes())
    if not (isinstance(previous, dict) and previous.keys() == {'check', 'output'} and previous['check']
            and all(isinstance(value, str) for value in previous.values())):
        raise ValueError('the previous attempt must be a JSON object with the texts `check` and `output`')
    return previous


def commit_pack(plan, plain_packs, bead_id, role, run_id, commit, source, previous=None):
    """Return one pack's bytes and the names of the excerpts it lacks: those gone, then those it had no room for."""
    bead = next((bead for bead in plan['beads'] if bead['id'] == bead_id), None)
    if bead is None:
        raise ValueError(f'the plan has no bead {bead_id!r}')
    # Preflight already wrote everything that comes from the plan and the spec.
    pack = json.loads(plain_packs[f'{bead_id}.{role}.json'])
    pack['interfaces']['available'] = available_interfaces(bead, source)
    pack.update(run_id=run_id, parent_commit=commit, commands=COMMANDS)
    if previous:
        pack['previous_attempt'] = previous
    # Excerpts are dropped from the end, so the accepted tests go last of all.
    accepted_tests = test_excerpts(bead, source) if role == 'implementer' else []
    excerpts, gone = read_excerpts(bead, source)
    return fit_pack(pack, accepted_tests + excerpts, gone)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    preflight.plan_arguments(parser, checkout=False)
    parser.add_argument('--repo', type=Path, required=True, help='Git repository that holds both commits')
    parser.add_argument('--commit', required=True, help='full ID of the commit the role starts from: for an '
                                                        'implementer, the accepted tests')
    parser.add_argument('--bead', required=True)
    parser.add_argument('--role', choices=ROLES, required=True)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--previous-attempt', type=Path,
                        help='JSON with the check that the last attempt failed and the output of the gate')
    parser.add_argument('--output', type=Path, required=True, help='new file for the pack')
    args = parser.parse_args()
    try:
        if not preflight.BEAD_ID.fullmatch(args.run_id):
            raise ValueError(f'invalid run ID: {args.run_id!r}')
        draft, plan_sha256 = preflight.read_plan(args.plan)
        base = draft.get('base_commit') if isinstance(draft, dict) else None
        for name, commit in (('base_commit', base), ('--commit', args.commit)):
            if not isinstance(commit, str) or not re.fullmatch(r'[0-9a-f]{40}', commit):
                raise ValueError(f'{name} must be a full Git commit ID')
        previous = read_previous_attempt(args.previous_attempt) if args.previous_attempt else None
        with TemporaryDirectory(prefix='planner-commit-pack-') as temp:
            checkout, export = Path(temp).resolve() / 'base', Path(temp).resolve() / 'commit'
            export_commit(args.repo, base, checkout)
            plan, packs, warnings = preflight.validate_schema2(args, draft, checkout, plan_sha256)
            if plan['status'] != 'ready':
                raise ValueError('only ready plans have context packs')
            export_commit(args.repo, args.commit, export)
            if git(args.repo, 'merge-base', base, args.commit).strip() != base.encode():
                raise ValueError(f'commit {args.commit} does not descend from the plan base {base}')
            source = CommitSource(export, commit_blobs(args.repo, args.commit))
            data, omitted = commit_pack(plan, packs, args.bead, args.role, args.run_id, args.commit, source, previous)
        with args.output.open('xb') as file:
            file.write(data)
    except InterfaceDrift as exc:
        parser.exit(INTERFACE_DRIFT_STATUS, f'commit packs: interface_drift: {exc}\n')
    except (OSError, ValueError, RecursionError, Refused) as exc:
        parser.exit(2, f'commit packs: {exc}\n')
    for warning in warnings:
        print(f'commit packs: warning: {warning}', file=sys.stderr)
    print(json.dumps({'bead_id': args.bead, 'role': args.role, 'parent_commit': args.commit, 'omitted': omitted,
                      'pack_sha256': hashlib.sha256(data).hexdigest()}, sort_keys=True))


if __name__ == '__main__':
    main()
