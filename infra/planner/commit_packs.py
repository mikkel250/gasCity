#!/usr/bin/env python3
"""Render one bead's context pack for one role, with code copied from a Git commit.

Run it just before the role starts, because a later bead must see the code its dependencies produced.
"""

import argparse
import hashlib
import json
from pathlib import Path
import re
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


class InterfaceDrift(Exception):
    """The commit lacks a declaration the plan relies on, or declares it differently.

    The plan no longer fits the code, so the bead goes back to the planner. No worker failed.
    """


def commit_blobs(repo, commit):
    """Return the ID of every file's blob in a commit that export_commit accepted."""
    entries = git(repo, 'ls-tree', '-r', '-z', '--full-tree', commit).decode('utf-8').split('\0')
    return {path: meta.split(' ')[2] for meta, _, path in (entry.partition('\t') for entry in entries if entry)}


class CommitSource:
    """The files of one exported commit. Every text it returns is a copy of a file's own bytes."""

    def __init__(self, export, blobs):
        self.export = export
        self.blobs = blobs
        self.parsed = {}

    def exists(self, path):
        # The host's file system may ignore case, but the commit doesn't.
        return path in self.blobs

    def data(self, path):
        return (self.export / path).read_bytes()

    def text(self, path, data):
        try:
            return data.decode('utf-8')
        except UnicodeDecodeError:
            raise ValueError(f'cannot copy {path!r} into a pack: it is not UTF-8 text') from None

    def package_files(self, directory):
        """Return the non-test files of the directory's Go package: those that workers build, and the others.

        The others are for another platform or have a build tag that nobody sets.
        """
        paths = sorted(path for path in self.blobs if Path(path).parent.as_posix() == directory and path.endswith('.go')
                       and not path.endswith('_test.go') and not preflight.go_ignores_path(path))
        self.parse(paths)
        built = [path for path in paths if self.parsed[path].get('built')]
        names = {self.parsed[path]['package'] for path in built}
        if len(names) > 1:
            raise ValueError(f'directory {directory!r} has files of several packages: {", ".join(sorted(names))}')
        return built, [path for path in paths if path not in built and self.parsed[path]['package'] in names]

    def parse(self, paths):
        requests = {path: {'Path': str(self.export / path), 'Sources': True}
                    for path in paths if path not in self.parsed}
        self.parsed.update(preflight.parse_go(requests))
        for path in paths:
            if error := self.parsed[path].get('error'):
                raise ValueError(f'cannot parse {path!r}: {error}')

    def declarations(self, path):
        return [(path, source) for source in self.parsed[path].get('sources', ())]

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
    """Return what the commit declares for each consumed declaration, or raise InterfaceDrift."""
    consumed = bead['consumes']
    names = preflight.parse_go({item['declaration']: {'Declaration': item['declaration']} for item in consumed})
    checks, places = {}, {}
    for number, item in enumerate(consumed):
        symbols = [name for name in names[item['declaration']]['symbols'] if not preflight.is_repeatable_go_name(name)]
        for built, paths in zip((True, False), source.package_files(item['package'])):
            found = [place for path in paths for place in source.declarations(path)
                     if not set(symbols).isdisjoint(place[1]['symbols'])]
            declared = {name for _, place in found for name in place['symbols']}
            if built and (missing := [name for name in symbols if name not in declared]):
                raise InterfaceDrift(f'{bead["id"]}: package {item["package"]!r} does not declare {missing[0]!r} in a file that '
                                     f'workers build, but {item["from"]} was to produce {item["declaration"]!r}')
            for path, place in found:
                key = number, built, path, place['start']
                places[key] = place, {name for name in symbols if name in place['symbols']}
                checks[key] = {'Declaration': item['declaration'], 'Found': source.declaration(path, place)}
    available = []
    for key, result in preflight.parse_go(checks).items():
        (number, built, path, _), (place, symbols), item = key, places[key], consumed[key[0]]
        declaration = source.declaration(path, place)
        if error := result.get('error'):
            raise ValueError(f'{bead["id"]}: cannot compare {declaration!r} in {path!r} with the plan: {error}')
        if not symbols <= set(result.get('matches', ())):
            raise InterfaceDrift(
                f'{bead["id"]}: {path!r} declares {declaration!r}, which its syntax does not show to be as planned: '
                f'{item["from"]} was to produce {item["declaration"]!r}'
                + ('' if built else '. Workers do not build that file, so the answer depends on the platform'))
        if built:
            available.append({
                'from': item['from'], 'package': item['package'], 'path': path,
                'lines': f'{source.line(path, place["start"])}-{source.line(path, place["end"] - 1)}',
                'blob': source.blobs[path], 'declaration': declaration})
    return available


def whole_file(source, path):
    data = source.data(path)
    count = data.count(b'\n') + (not data.endswith(b'\n') and data != b'')
    return {'path': path, 'symbol': '', 'lines': f'{min(count, 1)}-{count}', 'blob': source.blobs[path],
            'text': source.text(path, data)}


def read_excerpts(bead, source):
    """Return an excerpt for each `reads` symbol, or the whole file where no symbol is named, in the plan's order."""
    excerpts, seen = [], set()
    for read in bead['reads']:
        path = read['path']
        if not read['symbols']:
            if not source.exists(path):
                raise InterfaceDrift(f'{bead["id"]}: reads path {path!r} is not in the commit')
            if path not in seen:
                seen.add(path)
                excerpts.append(whole_file(source, path))
            continue
        candidates = [path] * source.exists(path)
        source.parse(candidates)
        if not path.endswith('_test.go'):
            # The plan can't know which file of the package an earlier bead's declaration went to. Its tests
            # do go to the files that the plan names.
            built, others = source.package_files(Path(path).parent.as_posix())
            if not candidates or path in built + others:
                candidates += [other for other in built if other != path]
        for symbol in read['symbols']:
            for candidate in candidates:
                if found := [item for item in source.declarations(candidate) if symbol in item[1]['symbols']]:
                    break
            else:
                raise InterfaceDrift(f'{bead["id"]}: reads symbol {symbol!r} of {path!r} is not declared in the commit')
            for where, place in found:
                if (where, place['start']) in seen:
                    continue  # Another symbol of the same group.
                seen.add((where, place['start']))
                excerpts.append({
                    'path': where, 'symbol': ', '.join(place['symbols']),
                    'lines': f'{place["first_line"]}-{place["last_line"]}', 'blob': source.blobs[where],
                    'text': source.lines(where, place['first_line'], place['last_line'])})
    return excerpts


def test_excerpts(bead, source):
    for path in bead['test_files']:
        if not source.exists(path):
            raise ValueError(f'{bead["id"]}: the commit has no {path!r}; render the implementer pack from the '
                             'commit of the accepted tests')
    return [whole_file(source, path) for path in bead['test_files']]


def fit_pack(pack, excerpts):
    """Return the pack's bytes with as many leading excerpts as fit, naming the others in `omitted`."""
    for count in range(len(excerpts), -1, -1):
        omitted = [f'{item["path"]}: {item["symbol"] or "whole file"}' for item in excerpts[count:]]
        data = (json.dumps({**pack, 'excerpts': excerpts[:count], 'omitted': omitted}, indent=2, sort_keys=True)
                + '\n').encode('utf-8')
        if len(data) <= PACK_LIMIT_BYTES:
            return data, omitted
    raise ValueError(f'{pack["bead_id"]}: {pack["role"]} context pack exceeds 32 KiB without excerpts '
                     f'({len(data)} bytes); the bead is too big')


def commit_pack(plan, plain_packs, bead_id, role, run_id, commit, source):
    """Return one pack's bytes and the names of the excerpts it had no room for."""
    bead = next((bead for bead in plan['beads'] if bead['id'] == bead_id), None)
    if bead is None:
        raise ValueError(f'the plan has no bead {bead_id!r}')
    # Preflight already wrote everything that comes from the plan and the spec.
    pack = json.loads(plain_packs[f'{bead_id}.{role}.json'])
    pack['interfaces']['available'] = available_interfaces(bead, source)
    pack.update(run_id=run_id, parent_commit=commit, commands=COMMANDS)
    # Excerpts are dropped from the end, so the accepted tests go last of all.
    accepted_tests = test_excerpts(bead, source) if role == 'implementer' else []
    return fit_pack(pack, accepted_tests + read_excerpts(bead, source))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    preflight.plan_arguments(parser, checkout=False)
    parser.add_argument('--repo', type=Path, required=True, help='Git repository that holds both commits')
    parser.add_argument('--commit', required=True, help='full ID of the commit the role starts from: for an '
                                                        'implementer, the accepted tests')
    parser.add_argument('--bead', required=True)
    parser.add_argument('--role', choices=ROLES, required=True)
    parser.add_argument('--run-id', required=True)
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
            data, omitted = commit_pack(plan, packs, args.bead, args.role, args.run_id, args.commit, source)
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
