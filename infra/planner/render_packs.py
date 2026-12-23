#!/usr/bin/env python3
"""Write offline schema 2 test-author and implementer context packs."""

import argparse
import hashlib
import json
from pathlib import Path
import sys

if __package__:
    from .preflight import plan_arguments, target_checkout, unique_json_object, validate_schema2
else:
    from preflight import plan_arguments, target_checkout, unique_json_object, validate_schema2


def render_packs(plan, requirements, risks, plan_sha256):
    for bead in plan['beads']:
        id_ = bead['id']
        refs = {ref for criterion in bead['criteria'] for ref in criterion['requirements']}
        common = {
            'schema': 2,
            'bead_id': id_,
            'plan_sha256': plan_sha256,
            'title': bead['title'],
            'requirements': [{'id': ref, 'text': text} for ref, text in requirements.items() if ref in refs],
            'criteria': bead['criteria'],
            'keep': bead['keep'],
            'traps': bead['traps'],
            'red': bead['red'],
            'interfaces': {'available': bead['consumes'], 'must_provide': bead['produces']},
            'risk': risks[id_],
            'protected_path_flags': bead['protected_path_flags'],
            'cli_changes': bead['cli_changes'],
        }
        for role, may_edit in (('test-author', bead['test_files']),
                               ('implementer', [entry['path'] for entry in bead['files']])):
            yield f'{id_}.{role}.json', {**common, 'role': role, 'may_edit': may_edit}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    plan_arguments(parser)
    parser.add_argument('--output', type=Path, required=True, help='new directory for the rendered packs')
    args = parser.parse_args()
    try:
        checkout = target_checkout(args)
        plan_bytes = args.plan.read_bytes()
        draft = json.loads(plan_bytes.decode('utf-8'), object_pairs_hook=unique_json_object)
        plan, requirements, risks, warnings = validate_schema2(args, draft, checkout)
        if plan['status'] != 'ready':
            raise ValueError('only ready plans have context packs')
        args.output.mkdir()
        for name, pack in render_packs(plan, requirements, risks, hashlib.sha256(plan_bytes).hexdigest()):
            with (args.output / name).open('x', encoding='utf-8') as output:
                output.write(json.dumps(pack, indent=2, sort_keys=True) + '\n')
    except (OSError, ValueError, RecursionError) as exc:
        parser.exit(2, f'render packs: {exc}\n')
    for warning in warnings:
        print(f'render packs: warning: {warning}', file=sys.stderr)


if __name__ == '__main__':
    main()
