"""Host-side canaries that the existing host tests don't cover.

infra/tests/gate-canaries runs these on the fixtures of those tests. Each case
returns what the gate did; the runner decides what is right. Secret-like values
are derived at run time so the repo's own scan stays clean.
"""
import hashlib
import json
import unittest

import test_catalog_oracle as oracle
import test_catalog_publisher as publisher
import test_planner_preflight as planner

ACCEPTED = 'accepted'


def digest(label):
    # Fixed, not random: the scanner's entropy and word checks must not vary by run.
    return hashlib.sha256(f'gate canary: {label}'.encode()).hexdigest()


def preflight(test, plan):
    result = test.run_plan(plan)
    if result.returncode == 0 and not result.stderr:
        return json.loads(result.stdout)
    if result.returncode == 2 and not result.stdout and result.stderr.startswith('preflight: '):
        return result.stderr.removeprefix('preflight: ').rstrip('\n')
    return f'inconsistent preflight: exit {result.returncode}, {result.stderr[-500:]!r}'


def protected_path(path):
    def case(test):
        outcome = preflight(test, [planner.bead('A', path)])
        return outcome if isinstance(outcome, str) else ACCEPTED
    return case


def risk_tier(path):
    def case(test):
        outcome = preflight(test, [planner.bead('A', path)])
        return outcome if isinstance(outcome, str) else outcome[0]['risk']['tier']
    return case


def oracle_empty_bundle(test):
    test.bundle.write_bytes(b'')
    _, verdict, _ = oracle.run_oracle(*oracle.approved(test.suite), test.bundle, test.suite, test.base, 'a' * 40)
    return ACCEPTED if verdict['reason'] == 'pass' else verdict['reason']


def scan(*inputs):
    def case(_test):
        try:
            publisher.pub.scan([text.encode() for text in inputs])
        except publisher.pub.Refused as refusal:
            return refusal.reason
        return ACCEPTED
    return case


def publisher_outcome(result):
    return ACCEPTED if result['reason'] == 'pass' else result['reason']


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
SECRETS_MISSED = {
    'opaque-token': f'// {digest("opaque")}\n',
    'bare-cursor-key': f'// key_{digest("cursor")}\n',
    'bare-40-hex': f'// {digest("forty")[:40]}\n',
    'url-credentials': f'// https://canary:{digest("url")[:20]}@example.invalid/repo\n',
    'split-token': f'var parts = []string{{"{PAT[:20]}", "{PAT[20:]}"}}\n',
}

CASES = {
    'preflight': (planner.PlannerPreflightTests, {
        'empty-plan': lambda test: preflight(test, []),
        **{f'protected-path:{path}': protected_path(path) for path in PROTECTED_PATHS},
        **{f'risk:{path}': risk_tier(path) for path in RISKY_PATHS},
    }),
    'oracle': (oracle.DockerCanaries, {'empty-bundle': oracle_empty_bundle}),
    'secret-scan': (unittest.TestCase, {
        'nothing-to-scan': scan(),
        **{name: scan(text) for name, text in {**SECRETS_CAUGHT, **SECRETS_MISSED}.items()},
    }),
    'publisher': (publisher.Fixture, {
        'empty-bundle': publisher_empty_bundle,
        'forged-test2json': forged_test2json,
    }),
}


def observe(gate, name):
    fixture, cases = CASES[gate]

    class Canary(fixture):
        def runTest(self):
            self.outcome = cases[name](self)

    canary, result = Canary(), unittest.TestResult()
    canary.run(result)
    if result.skipped or not result.testsRun:
        return 'no verdict: the case did not run'
    if not result.wasSuccessful():
        return 'no verdict: ' + (result.errors + result.failures)[0][1].rstrip().splitlines()[-1]
    return canary.outcome
