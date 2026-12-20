#!/usr/bin/env python3
"""Render the native topology for the fake-Cursor Catalog rehearsal only."""
import argparse
import json
import re
import sys

FORMULA = 'catalog-batch-rehearsal'
GATE = '../assets/pilot/check-catalog-batch-rehearsal'


def render(packs, bead=None, through=None):
    q = json.dumps
    ids = [pack['id'] for pack in packs]
    if ids != [f'C{i}' for i in range(1, 7)]:
        raise ValueError('expected the ordered six-bead Catalog fixture')
    if bead is not None:
        packs, ids = [packs[ids.index(bead)]], [bead]
    elif through is not None:
        end = ids.index(through) + 1
        packs, ids = packs[:end], ids[:end]
    lines = [f'formula = {q(FORMULA)}', '[requires]', 'formula_compiler = ">=2.0.0"',
             '[vars.run]', 'required = true', '[[steps]]', 'id = "batch"',
             'title = "Catalog batch rehearsal"',
             f'needs = {q([f"{i.lower()}-{stage}" for i in ids for stage in ("red", "green")])}',
             'metadata = { "gc.kind" = "scope", "gc.scope_name" = "batch", "gc.scope_role" = "body" }']
    for index, pack in enumerate(packs):
        name = ids[index]
        if (not pack['files'] or any(not re.fullmatch(r'[a-z]+\.go', p) for p in pack['files'])
                or not set(pack['needs']) <= set(ids[:index])):
            raise ValueError(f'invalid Catalog context pack: {name}')
        previous = ids[index - 1:index] if index else []
        prereqs = sorted(set(pack['needs']) | set(previous))
        description = '\n'.join(f'{key.title()}: {q(pack[key])}'
                                for key in ('acceptance', 'context', 'files'))
        for stage, role, needs in (
            ('red', 'test-author', [f'{n.lower()}-green' for n in prereqs]),
            ('green', 'implementer', [f'{name.lower()}-red']),
        ):
            work_dir = '/factory/catalog-rehearsals/{{run}}/' + f'{name}/{stage}'
            lines.extend([
                '[[steps]]', f'id = "{name.lower()}-{stage}"', f'title = "{name} {stage} fixture"',
                f'description = {q(description)}', f'needs = {q(needs)}',
                'metadata = { ' + ', '.join(f'{q(k)} = {q(v)}' for k, v in {
                    'gc.run_target': f'pilot-{role}', 'gc.work_dir': work_dir,
                    'gc.scope_ref': 'batch', 'gc.scope_role': 'member', 'gc.on_fail': 'abort_scope',
                    'catalog.files': q(pack['files']),
                }.items()) + ' }',
                '[steps.check]', 'max_attempts = 1', '[steps.check.check]',
                'mode = "exec"', f'path = {q(GATE)}', 'timeout = "2m"',
            ])
    return '\n'.join(lines) + '\n'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument('--bead', choices=('C1', 'C2'))
    selection.add_argument('--through', choices=('C3', 'C4', 'C5'))
    args = parser.parse_args()
    print(render(json.load(sys.stdin), args.bead, args.through), end='')
