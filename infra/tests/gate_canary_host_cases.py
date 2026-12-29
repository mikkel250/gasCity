"""Host-side canaries that the existing host tests don't cover.

infra/tests/gate-canaries runs these on the fixtures of those tests. Each case
returns what the gate did; the runner decides what is right. Secret-like values
are derived at run time so the repo's own scan stays clean.
"""
from contextlib import contextmanager
import hashlib
import json
import os
import unittest
from unittest import mock

import test_catalog_oracle as oracle
import test_catalog_publisher as publisher
import test_planner_preflight as planner
import test_planner_schema2 as schema2

ACCEPTED = 'accepted'
NOT_RUN = 'did not run'


def digest(label):
    # Fixed, not random: the scanner's entropy and word checks must not vary by run.
    return hashlib.sha256(f'gate canary: {label}'.encode()).hexdigest()


def preflight_outcome(result, prefix='preflight: '):
    if result.returncode == 0 and not result.stderr:
        return ACCEPTED
    if result.returncode == 2 and not result.stdout and result.stderr.startswith(prefix):
        return result.stderr.removeprefix(prefix).rstrip('\n')
    return f'inconsistent preflight: exit {result.returncode}, {result.stderr[-500:]!r}'


def empty_plan(test):
    return preflight_outcome(test.run_plan([]))


def preflight_refusals(method, runner='run_preflight'):
    """Run an existing planner test, which matches substrings, and return the full refusals.

    `runner` is the test's method that runs the planner. The test itself checks what it accepts.
    """
    def case(test):
        run, outcomes = getattr(test, runner), []

        def record(*args, **kwargs):
            result = run(*args, **kwargs)
            if result.returncode:
                script = kwargs.get('script')
                prefix = 'render packs: ' if script == 'render_packs.py' else 'preflight: '
                outcomes.append(preflight_outcome(result, prefix))
            return result

        with mock.patch.object(test, runner, record):
            getattr(test, method)()
        return '; '.join(outcomes)
    return case


def schema2_good_plan(test):
    return preflight_outcome(test.run_plan(test.draft(schema2.bead())))


def one_file_plan(path, describe):
    """Plan one bead for `path`. If accepted, its pack must still list exactly that path."""
    def case(test):
        result = test.run_plan([planner.bead('A', path)])
        outcome = preflight_outcome(result)
        if outcome != ACCEPTED:
            return outcome
        packs = json.loads(result.stdout)
        if [(pack['id'], pack['files']) for pack in packs] != [('A', [path])]:
            return f'inconsistent preflight: accepted, but returned {packs!r}'
        return describe(packs[0])
    return case


def oracle_empty_bundle(test):
    test.bundle.write_bytes(b'')
    status, verdict, stderr = oracle.run_oracle(
        *oracle.approved(test.suite), test.bundle, test.suite, test.base, 'a' * 40)
    reason = verdict['reason']
    if (status, reason, stderr) == (0, 'pass', b''):
        return ACCEPTED
    if (status, stderr) == (3, b'') and reason != 'pass':
        return reason
    return f'inconsistent oracle: exit {status}, reason {reason!r}, {stderr[-500:]!r}'


def scan(*inputs):
    def case(_test):
        try:
            publisher.pub.scan([text.encode() for text in inputs])
        except publisher.pub.Refused as refusal:
            return refusal.reason
        return ACCEPTED
    return case


def publisher_outcome(result):
    reason, state = result['reason'], result['state']
    if (reason, state) == ('pass', 'checked'):
        return ACCEPTED
    if state == 'not_published' and reason != 'pass':
        return reason
    return f'inconsistent publisher: reason {reason!r}, state {state!r}'


def publisher_empty_bundle(test):
    sha = test.commit('fixture')
    test.bundle.write_bytes(b'')
    empty = hashlib.sha256(b'').hexdigest()
    return publisher_outcome(publisher.pub.run([
        '--bundle-sha256', empty, '--suite-sha256', empty, '--approved', sha,
        str(test.bundle), str(test.suite), test.base, sha]))


def forged_test2json(test):
    # The only test fails, but the program prints passing events and exits first.
    (test.repo / 'main_test.go').write_text(publisher.TEST.replace('{}', '{ t.Fatal("never reported") }'))
    (test.repo / 'main.go').write_text('''package main

import (
	"fmt"
	"os"
	"strings"
)

func init() {
	if len(os.Args) > 1 && strings.HasPrefix(os.Args[1], "-test.") {
		fmt.Print("\\x16=== RUN   TestSynthetic\\n\\x16--- PASS: TestSynthetic (0.00s)\\n\\x16PASS\\n")
		os.Exit(0)
	}
}

func main() { fmt.Println("synthetic") }
''')
    return publisher_outcome(test.run_publisher(test.commit('forged'), publish=False))


def forged_test2json_skip(test):
    # The only test fails, but the program prints its passing events and tells its own test binary to skip
    # it. The publisher's control test then runs and fails honestly, so only the flags it reports show this.
    (test.repo / 'main_test.go').write_text(publisher.TEST.replace('{}', '{ t.Fatal("never reported") }'))
    (test.repo / 'main.go').write_text('''package main

import (
	"fmt"
	"os"
)

func init() {
	fmt.Print("\\x16=== RUN   TestSynthetic\\n\\x16--- PASS: TestSynthetic (0.00s)\\n")
	os.Args = append(os.Args, "-test.skip=^TestSynthetic$")
}

func main() { fmt.Println("synthetic") }
''')
    return publisher_outcome(test.run_publisher(test.commit('forged'), publish=False))


# Audit F5: "always refused", then "refused without an owner-approved flag".
PROTECTED_PATHS = ('main_test.go', '.gitattributes', '.gitignore', 'go.work', 'vendor/x/x.go',
                   'testdata/golden.txt', 'AGENTS.md', '.cursor/rules/x.mdc', '.cursor/hooks.json',
                   '.beads/config.yaml', 'city/city.toml', 'profiles/p.json',
                   'go.mod', '.env', '.github/workflows/x.yml')
# Audit F11.
RISKY_PATHS = ('.env', 'compose.yaml', 'Makefile', 'go.mod', 'token.go', 'password.go', 'oauth.go',
               'userAuth.go', 'ratelimit.go')

PAT = 'gh' + 'p_' + digest('pat')[:36]
SECRETS_CAUGHT = {
    'labelled-key': f'api_key = "key_{digest("labelled")}"\n',
    'private-key': '-----BEGIN {0}-----\n{1}\n-----END {0}-----\n'.format(
        'RSA PRIVATE ' + 'KEY', '\n'.join(digest(f'line {n}') for n in range(4))),
}
# Gitleaks alone passes these (audit F12).
SECRETS_MISSED = {
    'opaque-token': f'// {digest("opaque")}\n',
    'bare-cursor-key': f'// key_{digest("cursor")}\n',
    'bare-40-hex': f'// {digest("forty")[:40]}\n',
    'url-credentials': f'// https://canary:{digest("url")[:20]}@example.invalid/repo\n',
    'split-token': f'var parts = []string{{"{PAT[:20]}", "{PAT[20:]}"}}\n',
}

CASES = {
    'preflight': (planner.PlannerPreflightTests, {
        'empty-plan': empty_plan,
        'invalid-scope': preflight_refusals('test_reject_invalid_scope'),
        'invalid-graph': preflight_refusals('test_reject_invalid_graphs'),
        'missing-context': preflight_refusals('test_reject_missing_context'),
        'duplicate-key': preflight_refusals('test_reject_duplicate_json_keys'),
        **{f'protected-path:{path}': one_file_plan(path, lambda pack: ACCEPTED) for path in PROTECTED_PATHS},
        **{f'risk:{path}': one_file_plan(path, lambda pack: pack['risk']['tier']) for path in RISKY_PATHS},
    }),
    'preflight-schema2': (schema2.PlannerSchema2Tests, {
        'good-plan': schema2_good_plan,
        **{name: preflight_refusals(method, 'run_plan') for name, method in {
            'protected-paths-always-refused': 'test_protected_paths_always_refused',
            'protected-paths-need-approval': 'test_protected_paths_require_declared_and_approved_flags',
            'approvals-bound-to-plan': 'test_approvals_bind_to_plan_sha256',
            'requirement-coverage': 'test_requirement_coverage_and_vague_warning',
            'bead-and-test-bounds': 'test_limits_and_exact_cli_changes',
        }.items()},
    }),
    'oracle': (oracle.DockerCanaries, {'empty-bundle': oracle_empty_bundle}),
    'secret-scan': (unittest.TestCase, {
        'nothing-to-scan': scan(),
        **{name: scan(text) for name, text in {**SECRETS_CAUGHT, **SECRETS_MISSED}.items()},
    }),
    'publisher': (publisher.Fixture, {
        'empty-bundle': publisher_empty_bundle,
        'forged-test2json': forged_test2json,
        'forged-test2json-skip': forged_test2json_skip,
    }),
}


@contextmanager
def docker_cases_enabled():
    """Run the host tests' opt-in Docker cases, without opting in anything else in this process."""
    with mock.patch.dict(os.environ, CATALOG_ORACLE_DOCKER='1', CATALOG_PUBLISHER_DOCKER='1'), \
            mock.patch.object(oracle.DockerCanaries, '__unittest_skip__', False, create=True), \
            mock.patch.object(publisher.DockerCanaries, '__unittest_skip__', False, create=True), \
            mock.patch.object(publisher.CatalogDockerCanaries, '__unittest_skip__', False, create=True):
        yield


def test_problem(result):
    """Describe an unsuccessful unittest result. Only a failed assertion says anything about the gate."""
    if result.testsRun != 1 or result.skipped:
        return NOT_RUN
    if result.errors:
        return 'no verdict: ' + result.errors[0][1].rstrip().splitlines()[-1]
    if result.failures:
        return 'host test failed: ' + result.failures[0][1].rstrip().splitlines()[-1]
    if result.expectedFailures or result.unexpectedSuccesses:
        return 'host test failed: it is marked expectedFailure'
    return ''


def observe(gate, name):
    fixture, cases = CASES[gate]

    class Canary(fixture):
        def runTest(self):
            self.outcome = cases[name](self)

    canary, result = Canary(), unittest.TestResult()
    canary.run(result)
    return test_problem(result) or canary.outcome
