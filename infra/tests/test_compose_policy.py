"""compose-policy.py on the login overlay: which value counts as the login, and that no environment value is shown.

security-scan-selftest.sh plants the same faults in Compose files and renders them.
"""
import contextlib
import copy
import io
import json
from pathlib import Path
import runpy
import tempfile
import unittest

POLICY = runpy.run_path(str(Path(__file__).with_name('compose-policy.py')))
LOGIN, OTHER = 'policy-login-sentinel', 'policy-sentinel'
STACK = 'compose.yaml + infra/compose-claude-login.yaml'
MARKER = 'planted-login-value'


def rendered(environment, **service):
    return {'__stack__': STACK, 'name': 'policy', 'services': {'city': {
        'cap_drop': ['ALL'], 'security_opt': ['no-new-privileges:true'], 'image': OTHER,
        'environment': environment, **service}}}


class ComposePolicy(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.work = Path(scratch.name)
        self.snapshot = self.work / 'snapshot.json'

    def policy(self, doc, *options):
        (self.work / 'doc.json').write_text(json.dumps(doc))
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(out):
            status = POLICY['main'](['--root', '/repo', '--snapshot', str(self.snapshot), *options,
                                     str(self.work / 'doc.json')])
        return status, out.getvalue()

    def test_accepts_the_login_alone(self):
        good = rendered({'CLAUDE_CODE_OAUTH_TOKEN': LOGIN})
        self.assertEqual(self.policy(good, '--update')[0], 0)
        self.assertEqual(self.policy(good)[0], 0)

    def test_refuses_any_other_value_name_or_place(self):
        login = {'CLAUDE_CODE_OAUTH_TOKEN': LOGIN}
        for doc in (rendered({'CLAUDE_CODE_OAUTH_TOKEN': OTHER}), rendered({'CLAUDE_CODE_OAUTH_TOKEN': None}),
                    rendered({**login, 'OTHER': OTHER}), rendered({'OTHER': LOGIN}), rendered({}),
                    rendered(login, command=['echo', LOGIN]), rendered(login, image=LOGIN)):
            with self.subTest(service=doc['services']['city']):
                self.assertEqual(self.policy(doc, '--update')[0], 1)
                self.assertFalse(self.snapshot.exists())

    def test_shows_no_environment_value_of_either_side(self):
        good = rendered({'CLAUDE_CODE_OAUTH_TOKEN': LOGIN})
        self.policy(good, '--update')
        for environment in ({'CLAUDE_CODE_OAUTH_TOKEN': MARKER}, {'CLAUDE_CODE_OAUTH_TOKEN': LOGIN, 'OTHER': MARKER},
                            [f'CLAUDE_CODE_OAUTH_TOKEN={MARKER}']):
            with self.subTest(environment=environment):
                status, shown = self.policy(rendered(environment))
                self.assertEqual(status, 1)
                self.assertIn('rendered config differs', shown)
                self.assertIn('<redacted>', shown)
                self.assertNotIn(MARKER, shown)
        # Someone wrote the value into the snapshot, too.
        committed = json.loads(self.snapshot.read_text())
        committed[STACK]['services']['city']['environment'] = {'CLAUDE_CODE_OAUTH_TOKEN': MARKER}
        self.snapshot.write_text(json.dumps(committed, indent=2, sort_keys=True) + '\n')
        for doc in (good, rendered({'CLAUDE_CODE_OAUTH_TOKEN': MARKER})):
            status, shown = self.policy(copy.deepcopy(doc))
            self.assertEqual(status, 1)
            self.assertIn('rendered config differs', shown)
            self.assertNotIn(MARKER, shown)
        self.snapshot.write_text(MARKER)
        status, shown = self.policy(good)
        self.assertEqual(status, 1)
        self.assertNotIn(MARKER, shown)


if __name__ == '__main__':
    unittest.main()
