#!/usr/bin/env python3
"""Fake edits and behavior checks for the offline native C1 rehearsal."""
import argparse
from pathlib import Path

from replay import (FIXTURES, TEST, check_green, check_red, snapshot,
                    write_bypassing_implementation, write_reference_implementation)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('edit', 'check'))
    parser.add_argument('stage', choices=('red', 'green'))
    parser.add_argument('args', nargs='*')
    cmd = parser.parse_args()
    repo = Path.cwd()
    if cmd.action == 'edit':
        mode, = cmd.args
        if cmd.stage == 'red':
            test = (FIXTURES / f'{TEST}.fixture').read_bytes()
            if mode == 'c1-red':
                test = (b'package main\nimport "testing"\n'
                        b'func TestCatalogC1(t *testing.T) { _ = validCatalogCode("AB-123") }\n')
            (repo / TEST).write_bytes(test)
        elif mode == 'c1-green':
            write_bypassing_implementation(repo)
        else:
            write_reference_implementation(repo)
        return
    sha, seed = cmd.args
    try:
        with snapshot(repo, sha) as candidate:
            if cmd.stage == 'red':
                check_red(candidate)
            else:
                with snapshot(repo, seed) as baseline:
                    check_green(candidate, baseline)
    except ValueError as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
