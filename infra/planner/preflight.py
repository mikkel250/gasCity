#!/usr/bin/env python3
"""Validate a drafted bead plan and print ordered context packs without dispatching."""

import argparse
from collections import defaultdict
from graphlib import CycleError, TopologicalSorter
import heapq
import itertools
import json
from pathlib import Path
import re
import stat
import sys
import unicodedata


RISK_WORDS = {
    'auth': {'auth', 'authentication', 'authorization', 'login', 'session', 'sessions'},
    'billing': {'billing', 'payment', 'payments'},
    'security': {'security', 'credential', 'credentials', 'secret', 'secrets'},
    'migrations': {'migration', 'migrations', 'schema'},
    'ci-infra': {'ci', 'infra', 'docker', 'dockerfile', 'deploy', 'deployment', 'github'},
}
DIFFICULT_FLAGS = {'auth', 'billing', 'security'}


def file_parts(checkout, bead_id, path):
    parts = path.split('/')
    if (any(part in {'', '.', '..'} or part.casefold() == '.git' for part in parts)
            or re.search(r'[\\:\x00-\x1f\x7f]', path) or path != path.strip()):
        raise ValueError(f'{bead_id}: invalid file path {path!r}')
    current = checkout
    for index, part in enumerate(parts):
        current /= part
        try:
            mode = current.lstat().st_mode
        except FileNotFoundError:
            break  # A draft may name files and directories that don't exist yet.
        if stat.S_ISLNK(mode):
            raise ValueError(f'{bead_id}: symlink in file path {path!r}')
        if index == len(parts) - 1 and not stat.S_ISREG(mode):
            raise ValueError(f'{bead_id}: not a file: {path!r}')
        if index < len(parts) - 1 and not stat.S_ISDIR(mode):
            raise ValueError(f'{bead_id}: file used as directory in {path!r}')
    return tuple(
        unicodedata.normalize('NFC', unicodedata.normalize('NFD', part).casefold())
        for part in parts
    )


def string_list(bead, key):
    values = bead.get(key)
    if not isinstance(values, list) or not all(isinstance(v, str) and v.strip() for v in values):
        raise ValueError(f'{bead["id"]}: {key} must be a list of nonblank strings')
    if len(set(values)) != len(values):
        raise ValueError(f'{bead["id"]}: duplicate entries in {key}')
    return sorted(values)


def risk(files, shared):
    words = set(re.findall(r'[a-z0-9]+', '/'.join(files).lower()))
    flags = {flag for flag, tokens in RISK_WORDS.items() if words & tokens}
    if len(files) > 1:
        flags.add('multiple-files')
    if shared:
        flags.add('shared-files')
    tier = 'complex' if flags else 'routine'
    if flags & DIFFICULT_FLAGS:
        tier = 'difficult'
    return {'tier': tier, 'flags': sorted(flags)}


def preflight(draft, checkout):
    if not isinstance(draft, list) or not draft:
        raise ValueError('plan must be a nonempty array of beads')
    beads = {}
    owners = defaultdict(set)
    for bead in draft:
        if not isinstance(bead, dict):
            raise ValueError('each bead must be an object')
        bead_id = bead.get('id')
        if not isinstance(bead_id, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', bead_id):
            raise ValueError(f'invalid bead id: {bead_id!r}')
        if bead_id in beads:
            raise ValueError(f'duplicate bead: {bead_id}')
        for key in ('acceptance', 'context'):
            if not isinstance(bead.get(key), str) or not bead[key].strip():
                raise ValueError(f'{bead_id}: {key} must be nonblank text')
        files = string_list(bead, 'files')
        if not files:
            raise ValueError(f'{bead_id}: files must not be empty')
        for path in files:
            parts = file_parts(checkout, bead_id, path)
            if bead_id in owners[parts]:
                raise ValueError(f'{bead_id}: duplicate file path (case or Unicode alias): {path!r}')
            owners[parts].add(bead_id)
        beads[bead_id] = dict(id=bead_id, needs=string_list(bead, 'needs'), files=files,
                              acceptance=bead['acceptance'], context=bead['context'])

    for bead in beads.values():
        for dependency in bead['needs']:
            if dependency not in beads:
                raise ValueError(f'{bead["id"]}: unknown dependency {dependency!r}')
    graph = TopologicalSorter({bead_id: bead['needs'] for bead_id, bead in beads.items()})
    try:
        graph.prepare()
    except CycleError as exc:
        raise ValueError(f'dependency cycle: {" -> ".join(exc.args[1])}') from exc

    ready = list(graph.get_ready())
    heapq.heapify(ready)
    ancestors = {}
    while ready:
        bead_id = heapq.heappop(ready)
        needs = beads[bead_id]['needs']
        ancestors[bead_id] = set(needs).union(*(ancestors[parent] for parent in needs))
        graph.done(bead_id)
        for next_id in graph.get_ready():
            heapq.heappush(ready, next_id)

    shared = set()
    for parts, ids in sorted(owners.items()):
        if any(parts[:i] in owners for i in range(1, len(parts))):
            raise ValueError(f'{"/".join(parts)!r}: scope uses a path as both file and directory')
        for a, b in itertools.combinations(sorted(ids), 2):
            if a not in ancestors[b] and b not in ancestors[a]:
                raise ValueError(f'unordered overlap: {a} and {b} both list {"/".join(parts)!r}')
        if len(ids) > 1:
            shared.update(ids)
    return [{**beads[id_], 'risk': risk(beads[id_]['files'], id_ in shared)} for id_ in ancestors]


def unique_json_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f'duplicate JSON key: {key!r}')
        obj[key] = value
    return obj


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--checkout', type=Path, required=True, help='root of the target checkout')
    parser.add_argument('plan', type=Path, help='JSON bead draft')
    args = parser.parse_args()
    try:
        checkout = args.checkout.resolve(strict=True)
        if not checkout.is_dir():
            raise ValueError('checkout must be a directory')
        draft = json.loads(args.plan.read_text(encoding='utf-8'), object_pairs_hook=unique_json_object)
        packs = preflight(draft, checkout)
    except (OSError, ValueError, RecursionError) as exc:
        parser.exit(2, f'preflight: {exc}\n')
    print(json.dumps(packs, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
