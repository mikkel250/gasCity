"""The reviewer's interface to the oracle sandbox.

A sandbox is a callable. It takes a list of cases, each in the oracle's case
format plus an "id", and returns a dict from each id to "match" (the candidate
produced exactly the stated exit status and output) or "differ", or "no_build" for a
confirmed candidate build failure. It raises
SandboxError when it cannot give an answer for every case.

`command_sandbox` adapts an operator command to that interface. The command is
bound to one candidate by its own arguments. It reads

    {"schema": 1, "cases": [{"id": "F1", "args": [], "stdin": "", "exit": 0, "stdout": "", "stderr": ""}]}

on stdin, and prints

    {"schema": 1, "results": {"F1": "match"}}

with exit status 0, or a build_failed verdict with exit status 1. The stated outputs are a reviewer's claim, not oracle
cases, but the command must still compare them on the host and keep them out
of any container, as the oracle does with its own. `bench_command` is the
command that runs them in the benchmark oracle's sandbox.
"""
import json
from pathlib import Path
import subprocess
import sys

BENCH = Path(__file__).resolve().parents[1] / 'oracle' / 'bench.py'


class SandboxError(Exception):
    pass


def bench_command(bundle, base, candidate):
    """The benchmark oracle's `repro`, bound to one candidate commit of a Git bundle and the base it descends from."""
    return [sys.executable, '-I', '-B', str(BENCH), 'repro', str(Path(bundle).resolve()), base, candidate]


def command_sandbox(argv, timeout=300):  # infra/oracle/bench.py's REPRO_CALLER_SECONDS is this limit
    # fix_round also uses the findings validator, which imports SandboxError.
    from infra.reviewer import fix_round
    from infra.planner.preflight import unique_json_object

    def run(cases):
        request = json.dumps({'schema': 1, 'cases': cases}).encode()
        try:
            done = subprocess.run(argv, input=request, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise SandboxError('the sandbox command timed out') from None
        except OSError:
            raise SandboxError('the sandbox command could not start') from None
        try:
            answer = json.loads(done.stdout, object_pairs_hook=unique_json_object)
            return fix_round.repro_results(done.returncode, answer, [case['id'] for case in cases])
        except (ValueError, RecursionError, fix_round.NoResult):
            # Neither stream belongs in diagnostics: it may contain oracle material.
            if done.returncode:
                raise SandboxError(f'the sandbox command returned exit status {done.returncode}') from None
            raise SandboxError('the sandbox command returned no complete verdict') from None
    return run
