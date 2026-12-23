#!/usr/bin/env python3
"""Write offline schema 2 test-author and implementer context packs."""

import argparse
from pathlib import Path
import sys

if __package__:
    from .preflight import plan_arguments, read_plan, target_checkout, validate_schema2
else:
    from preflight import plan_arguments, read_plan, target_checkout, validate_schema2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    plan_arguments(parser)
    parser.add_argument('--output', type=Path, required=True, help='new directory for the rendered packs')
    args = parser.parse_args()
    try:
        checkout = target_checkout(args)
        draft, plan_sha256 = read_plan(args.plan)
        plan, packs, warnings = validate_schema2(args, draft, checkout, plan_sha256)
        if plan['status'] != 'ready':
            raise ValueError('only ready plans have context packs')
        args.output.mkdir()
        for name, data in packs.items():
            with (args.output / name).open('xb') as output:
                output.write(data)
    except (OSError, ValueError, RecursionError) as exc:
        parser.exit(2, f'render packs: {exc}\n')
    for warning in warnings:
        print(f'render packs: warning: {warning}', file=sys.stderr)


if __name__ == '__main__':
    main()
