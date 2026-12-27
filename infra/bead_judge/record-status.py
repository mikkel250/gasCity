#!/usr/bin/env python3
"""Used by judge.py as `go test -exec`. Records how one test binary ended.

go test reports a failed assertion, a panic, a signal and a hang the same way,
and a shell cannot tell os.Exit(137) from SIGKILL. The record is one file:
"started", then "exit N", "signal N" or "hung 0", each followed by the seconds
the binary ran. A binary that outlasts the limit is killed here, because go
test's own kill comes a minute after the test timeout.
"""
import os
import subprocess
import sys
import tempfile
import time


def main(records, limit, *command):
    try:
        record, _ = tempfile.mkstemp(dir=records)
        os.write(record, b'started\n')
    except OSError:
        return 125
    started = time.monotonic()
    try:
        binary = subprocess.Popen(command)
    except OSError:
        return 126  # No end record: the binary never ran.
    try:
        status = binary.wait(timeout=float(limit))
        end, code = ('exit', status) if status >= 0 else ('signal', -status)
    except subprocess.TimeoutExpired:
        binary.kill()
        binary.wait()
        end, code, status = 'hung', 0, 124
    try:
        os.write(record, f'{end} {code} {time.monotonic() - started:.3f}\n'.encode())
    except OSError:
        pass  # The missing end record says so.
    return status if status >= 0 else 128 - status


if __name__ == '__main__':
    raise SystemExit(main(*sys.argv[1:]))
