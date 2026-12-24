#!/usr/bin/env python3
"""Write offline schema 2 test-author and implementer context packs."""

import argparse
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

if __package__:
    from .preflight import plan_arguments, read_plan, target_checkout, validate_schema2
else:
    from preflight import plan_arguments, read_plan, target_checkout, validate_schema2


def write_packs(output, packs):
    with TemporaryDirectory(prefix='.planner-packs-', dir=output.parent) as temp:
        staged = Path(temp) / 'packs'
        staged.mkdir()
        for name, data in packs.items():
            with (staged / name).open('xb') as pack:
                pack.write(data)
        # Reserve a new destination; replacement may only replace our empty directory.
        output.mkdir()
        try:
            staged.replace(output)
        except OSError:
            output.rmdir()
            raise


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
        write_packs(args.output, packs)
    except (OSError, ValueError, RecursionError) as exc:
        parser.exit(2, f'render packs: {exc}\n')
    for warning in warnings:
        print(f'render packs: warning: {warning}', file=sys.stderr)


if __name__ == '__main__':
    main()
