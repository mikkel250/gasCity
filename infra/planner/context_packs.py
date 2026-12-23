"""Assemble and size-check the offline schema 2 context packs."""

import json


PACK_LIMIT_BYTES = 32 * 1024


def context_pack_files(plan, requirements, risks, plan_sha256):
    files = {}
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
            pack = {**common, 'role': role, 'may_edit': may_edit}
            data = (json.dumps(pack, indent=2, sort_keys=True) + '\n').encode('utf-8')
            if len(data) > PACK_LIMIT_BYTES:
                raise ValueError(f'{id_}: {role} context pack exceeds 32 KiB ({len(data)} bytes)')
            files[f'{id_}.{role}.json'] = data
    return files
