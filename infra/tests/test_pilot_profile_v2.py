"""The three schema 2 profiles, their validator and the generated batch formulas. No Docker and no Gas City.

    python3 -m unittest infra/tests/test_pilot_profile_v2.py
"""
import contextlib
import hashlib
from importlib.machinery import SourceFileLoader
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
import unittest.mock

ROOT = Path(__file__).resolve().parents[2]
V2 = ROOT / 'infra/pilot-profile/v2'
PROFILE = ROOT / 'profiles/composer-pilot-v2.json'
AUTO_PROFILE = ROOT / 'profiles/auto-pilot-v1.json'
HAIKU_PROFILE = ROOT / 'profiles/haiku-pilot-v1.json'
GENERATOR = V2 / 'render-batch-formulas.py'
GUARD = '/opt/factory/pilot-workflow/cursor-guard'
CLAUDE_GUARD = '/opt/factory/pilot-workflow/claude-guard'
CONFIG = '''
[workspace]
max_active_sessions = 2
[orders]
skip = ["mol-dog-stale-db"]
{daemon}
[[agent]]
name = "cursor-smoke"
provider = "cursor"
max_active_sessions = 0
[[agent]]
name = "pilot-test-author"
description = "Write only the test"
provider = "{provider}"
work_dir = "/factory/pilot-seats/test-author"
wake_mode = "fresh"
sleep_after_idle = "2m"
prompt_template = "{city}/agents/pilot-test-author/prompt.md"
[agent.option_defaults]
model = "{model}"
[[agent]]
name = "pilot-implementer"
provider = "{provider}"
work_dir = "/factory/pilot-seats/implementer"
wake_mode = "fresh"
prompt_template = "{city}/agents/pilot-implementer/prompt.md"
[agent.option_defaults]
model = "{model}"
{agents}'''
# What `gc config explain --provider NAME --json` answered in the batch image on December 27 (the fields read here).
EXPLAINED = {
    'cursor': {'ok': True, 'name': 'cursor', 'builtin_ancestor': 'cursor', 'resolved': {
        'command': GUARD, 'args': ['-f', '--trust'], 'env': None, 'resume_command': '', 'permission_modes': None,
        'option_defaults': {'mcp_approval': 'prompt', 'model': 'composer-2.5'}}},
    'claude': {'ok': True, 'name': 'claude', 'builtin_ancestor': 'claude', 'resolved': {
        'command': CLAUDE_GUARD, 'args': None, 'env': None, 'resume_command': '',
        'permission_modes': {'auto-edit': '--permission-mode acceptEdits', 'full-auto': '--permission-mode dontAsk',
                             'plan': '--permission-mode plan', 'unrestricted': '--dangerously-skip-permissions'},
        'option_defaults': {'effort': 'low', 'model': 'claude-haiku-5-5', 'permission_mode': 'unrestricted'}}},
}


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ValidatorCase(unittest.TestCase):
    """A fake city that resolves to what the checked-in profile declares."""
    CHECKED_IN = PROFILE
    ENVIRONMENT = {}

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.validator = load(V2 / 'validate-profile.py', 'validate_profile_v2')
        self.validator.PROFILE = self.root / 'active.json'
        # Only where the validator reads from changes. The paths it expects in the files stay the installed ones.
        self.validator.FORMULAS = self.root / 'pack/formulas'
        self.validator.REVISION = self.root / 'superpowers-revision'
        shutil.copytree(V2 / 'formulas', self.root / 'pack/formulas')
        self.profile = json.loads(self.CHECKED_IN.read_text())
        self.validator.REVISION.write_text(self.profile['superpowers_revision'] + '\n')
        self.validator.ENVIRONMENT = dict(self.ENVIRONMENT)
        self.daemon = self.agents = ''
        self.config = CONFIG
        self.explained = json.loads(json.dumps(EXPLAINED))
        self.follow_the_city()
        self.asked = []
        self.validator.gc_output = self.gc_output
        (self.root / 'city').mkdir()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root / 'city')

    def gc_output(self, *args):
        self.asked.append(args)
        if args == ('config', 'show'):
            return self.config.format(city=self.root / 'city', daemon=self.daemon, agents=self.agents,
                                 provider=self.route, model=self.model)
        self.assertEqual((args[:3], args[4:]), (('config', 'explain', '--provider'), ('--json',)))
        return json.dumps(self.explained[args[3]])

    def validate(self, raw=None):
        self.asked = []
        self.validator.PROFILE.write_bytes(json.dumps(self.profile).encode() if raw is None else raw)
        return self.validator.validate()

    def reset(self):
        self.profile = json.loads(self.CHECKED_IN.read_text())
        self.explained = json.loads(json.dumps(EXPLAINED))
        self.follow_the_city()
        self.agents = ''

    def follow_the_city(self):
        """The checked-in profile's city routes and models its workers, and its Cursor provider, as it declares."""
        self.route = self.profile['provider']['name']
        self.model = self.profile['provider']['option_defaults']['model']
        if self.route == 'cursor':
            self.explained['cursor']['resolved']['option_defaults']['model'] = self.model

    def city_agrees(self):
        """Make the fake city resolve to whatever the profile now declares, so only a pinned rule can refuse it."""
        declared = self.profile['provider']
        self.route, self.model = declared['name'], declared['option_defaults']['model']
        self.explained[self.route]['resolved'].update(
            {key: declared[key] for key in ('command', 'args', 'option_defaults')})
        for role in self.profile['roles'].values():
            role.update(provider=self.route, model=self.model)

    def refused(self, reason):
        with self.assertRaises(ValueError) as caught:
            self.validate()
        self.assertEqual(str(caught.exception), reason)

    def formula(self, name, old, new):
        path = self.root / 'pack/formulas' / f'{name}.formula.toml'
        text = path.read_text()
        self.assertIn(old, text)
        path.write_text(text.replace(old, new))


class Validator(ValidatorCase):
    """Each rejection is paired with the accepted control in test_accepts_the_checked_in_profile."""

    def test_accepts_the_checked_in_profile(self):
        raw = PROFILE.read_bytes()
        identity = self.validate(raw)
        self.assertEqual(identity['profile'], 'composer-pilot-v2')
        self.assertEqual(identity['profile_schema_version'], 2)
        self.assertEqual(identity['provider'], 'cursor')
        self.assertEqual(identity['requested_model'], 'composer-2.5')
        self.assertEqual(identity['profile_sha256'], hashlib.sha256(raw).hexdigest())
        # The Composer route asks Gas City what it always did, and nothing about Claude.
        self.assertEqual(self.asked, [('config', 'show'), ('config', 'explain', '--provider', 'cursor', '--json')])
        self.assertEqual(self.profile['max_attempts_per_step'], 2)
        self.assertEqual(self.profile['worker_wall_time'], '30m')
        self.assertEqual(self.profile['gate_timeout'], '168h')
        self.assertEqual(self.profile['planner'],
                         {'mode': 'one-shot', 'provider': 'cursor', 'model': 'composer-2.5', 'timeout': '10m'})
        for name in ('catalog-cli', 'catalog-whitespace'):
            self.assertEqual(self.profile['formulas'][name], {'max_attempts_per_step': 1, 'gate_timeout': '2m'})

    def test_rejects_a_different_attempt_budget(self):
        for value in (1, 3, '2', 2.0):
            with self.subTest(value=value):
                self.profile['max_attempts_per_step'] = value
                self.refused('profile/config mismatch: max_attempts_per_step')

    def test_rejects_a_different_worker_wall_time(self):
        for value in (None, '31m', '1800s', ''):
            with self.subTest(value=value):
                self.profile['worker_wall_time'] = value
                self.refused('profile/config mismatch: worker_wall_time')

    def test_rejects_a_different_gate_timeout(self):
        self.profile['gate_timeout'] = '2m'
        self.refused('profile/config mismatch: gate_timeout')

    def test_rejects_a_different_limit_for_one_formula(self):
        for name, key, value in (('catalog-batch-6', 'max_attempts_per_step', 3),
                                 ('catalog-batch-8', 'gate_timeout', '2m'),
                                 ('catalog-cli', 'max_attempts_per_step', 2),
                                 ('catalog-whitespace', 'gate_timeout', '168h')):
            with self.subTest(name=name, key=key):
                self.profile = json.loads(PROFILE.read_text())
                self.profile['formulas'][name][key] = value
                self.refused('profile/config mismatch: formulas')

    def test_rejects_a_missing_or_extra_formula(self):
        del self.profile['formulas']['catalog-batch-7']
        self.refused('profile/config mismatch: formulas')
        self.profile = json.loads(PROFILE.read_text())
        self.profile['formulas']['catalog-batch-9'] = {'max_attempts_per_step': 2, 'gate_timeout': '168h'}
        self.refused('profile/config mismatch: formulas')

    def test_rejects_an_installed_formula_that_disagrees(self):
        cases = (
            ('catalog-batch-6', 'max_attempts = 2', 'max_attempts = 3', 'catalog-batch-6/b1-red gate'),
            ('catalog-batch-5', 'timeout = "168h"', 'timeout = "2m"', 'catalog-batch-5/b1-red gate'),
            ('catalog-cli', 'max_attempts = 1', 'max_attempts = 2', 'catalog-cli/write-test gate'),
            ('catalog-whitespace', 'timeout = "2m"', 'timeout = "168h"', 'catalog-whitespace/write-test gate'),
            ('catalog-batch-6', '"gc.on_fail" = "abort_scope"', '"gc.on_fail" = "continue"',
             'catalog-batch-6/b1-red routing'),
            ('catalog-batch-6', 'needs = ["b2-green"]', 'needs = []', 'catalog-batch-6/b3-red routing'),
            ('catalog-batch-6', 'check-batch', 'check-red', 'catalog-batch-6/b1-red gate'),
            ('catalog-batch-6', '[vars.plan_sha256]\nrequired = true\n', '', 'catalog-batch-6 variables'),
        )
        for name, old, new, label in cases:
            with self.subTest(label=label, new=new):
                shutil.rmtree(self.root / 'pack/formulas')
                shutil.copytree(V2 / 'formulas', self.root / 'pack/formulas')
                self.formula(name, old, new)
                self.refused('profile/config mismatch: ' + label)

    def test_rejects_auto_reap_closed_bead_worktrees(self):
        self.daemon = '[daemon]\nauto_reap_closed_bead_worktrees = false\n'
        self.validate()
        self.daemon = '[daemon]\nauto_reap_closed_bead_worktrees = true\n'
        self.refused('profile/config mismatch: auto_reap_closed_bead_worktrees must stay off')

    def test_rejects_another_planner(self):
        for key, value in (('mode', 'worker'), ('model', 'composer-2.5-fast'), ('timeout', '1h'), ('provider', 'x')):
            with self.subTest(key=key):
                self.profile = json.loads(PROFILE.read_text())
                self.profile['planner'][key] = value
                self.refused('profile/config mismatch: planner')

    def test_rejects_a_provider_that_is_not_the_one_gas_city_resolves(self):
        self.explained['cursor']['resolved']['command'] = '/opt/cursor-agent/cursor-agent'
        self.refused('profile/config mismatch: provider ancestry and executable')
        self.reset()
        self.explained['cursor']['resolved']['env'] = {'CURSOR_API_KEY': 'x'}
        self.refused('profile/config mismatch: provider launch overrides')
        self.reset()
        self.explained['cursor']['resolved']['permission_modes'] = {'unrestricted': '--model composer-2.5-fast'}
        self.refused('profile/config mismatch: provider launch overrides')

    def test_ignores_the_claude_effort_variable(self):
        """Only a route that states an effort reads it from the environment."""
        self.validator.ENVIRONMENT = {'CLAUDE_CODE_EFFORT_LEVEL': 'max'}
        self.validate()

    def use_model(self, model):
        """Name one model everywhere, so only the rule about model names can refuse it."""
        self.profile = json.loads(PROFILE.read_text().replace('"model": "composer-2.5"', f'"model": {json.dumps(model)}'))
        self.profile['planner']['model'] = 'composer-2.5'
        self.explained['cursor']['resolved']['option_defaults']['model'] = model
        self.config = CONFIG.replace('model = "{model}"', f'model = {json.dumps(model)}')

    def test_rejects_a_fast_or_empty_model(self):
        self.use_model('composer-fast-2.6')  # control: not a speed mode, so only the approved pair refuses it
        self.refused('profile/config mismatch: provider and model pair')
        for model in ('composer-2.5-fast', 'composer-2.5-Fast', 'COMPOSER-2.5-FAST', 'composer-2.5-fast ',
                      'composer-2.5-FAST\t', '', ' '):
            with self.subTest(model=model):
                self.use_model(model)
                self.refused('unsupported model slug')

    def test_limits_each_gas_city_call_to_15_seconds(self):
        gas_city = load(V2 / 'validate-profile.py', 'validate_profile_v2_gc')
        run = unittest.mock.Mock(return_value='answer')
        with unittest.mock.patch.object(gas_city.subprocess, 'check_output', run):
            self.assertEqual(gas_city.gc_output('config', 'show'), 'answer')
            self.assertEqual(run.call_args.args, (['gc', 'config', 'show'],))
            self.assertEqual(run.call_args.kwargs.get('timeout'), 15)
            run.side_effect = subprocess.TimeoutExpired('gc', 15)
            with self.assertRaises(ValueError) as caught:
                gas_city.gc_output('config', 'show')
        self.assertEqual(str(caught.exception), 'profile/config mismatch: gc timed out')

    def test_rejects_the_v1_profile(self):
        with self.assertRaises(ValueError) as caught:
            self.validate((ROOT / 'profiles/composer-pilot-v1.json').read_bytes())
        self.assertEqual(str(caught.exception), 'invalid profile fields')

    def test_rejects_an_invalid_name_and_a_symlink(self):
        self.profile['name'] = '../active'
        self.refused('invalid profile name')
        target = self.root / 'real.json'
        target.write_bytes(PROFILE.read_bytes())
        self.validator.PROFILE.unlink()
        self.validator.PROFILE.symlink_to(target)
        with self.assertRaises(ValueError) as caught:
            self.validator.validate()
        self.assertEqual(str(caught.exception), 'profile must not be a symlink')


class Routes(ValidatorCase):
    """The validator accepts three profiles, each with one provider, one model and one planner model, and no
    other combination.

    The controls are test_accepts_the_checked_in_profile above and in the Auto and Haiku classes below.
    Each case first makes the city agree with the profile, so only the pinned pair can refuse it.
    """
    PAIR = 'profile/config mismatch: provider and model pair'

    def each_profile(self):
        for path, environment in ((PROFILE, {}), (AUTO_PROFILE, {}),
                                  (HAIKU_PROFILE, {'CLAUDE_CODE_EFFORT_LEVEL': 'low'})):
            self.CHECKED_IN = path
            self.validator.ENVIRONMENT = dict(environment)
            self.reset()
            yield path.stem

    def test_the_city_agreeing_with_the_checked_in_profiles_is_accepted(self):
        for name in self.each_profile():
            with self.subTest(profile=name):
                self.city_agrees()
                self.assertEqual(self.validate()['profile'], name)

    def test_rejects_a_mixed_pair(self):
        profiles = [PROFILE, AUTO_PROFILE, HAIKU_PROFILE]
        for name in self.each_profile():
            for path in profiles:
                if path.stem == name:
                    continue
                theirs = json.loads(path.read_text())['provider']
                with self.subTest(profile=name, other=path.stem, mixed='model'):
                    self.reset()
                    self.profile['provider']['option_defaults']['model'] = theirs['option_defaults']['model']
                    self.city_agrees()
                    self.refused(self.PAIR)
                with self.subTest(profile=name, other=path.stem, mixed='whole provider under the other name'):
                    self.reset()
                    self.profile['provider'] = json.loads(json.dumps(theirs))
                    self.city_agrees()
                    self.validator.ENVIRONMENT = {'CLAUDE_CODE_EFFORT_LEVEL': 'low'}
                    self.refused(self.PAIR)
                self.reset()
                if theirs['name'] == self.route:  # Composer and Auto differ in the model alone.
                    continue
                with self.subTest(profile=name, other=path.stem, mixed='provider'):
                    mine = self.profile['provider']['option_defaults']['model']
                    self.profile['provider'] = json.loads(json.dumps(theirs))
                    self.profile['provider']['option_defaults']['model'] = mine
                    self.city_agrees()
                    self.refused(self.PAIR)
                with self.subTest(profile=name, other=path.stem, mixed='provider name alone'):
                    self.reset()
                    self.profile['provider']['name'] = theirs['name']
                    self.city_agrees()
                    self.refused(self.PAIR)

    def test_rejects_another_profiles_planner_model(self):
        for name in self.each_profile():
            mine = self.profile['planner']['model']
            for model in {'composer-2.5', 'auto', 'claude-haiku-5-5'} - {mine}:
                with self.subTest(profile=name, model=model):
                    self.profile['planner']['model'] = model
                    self.refused('profile/config mismatch: planner')

    def test_rejects_a_missing_planner(self):
        for name in self.each_profile():
            with self.subTest(profile=name):
                del self.profile['planner']
                self.refused('invalid profile fields')

    def test_rejects_an_altered_model(self):
        models = {'composer-pilot-v2': ('composer-2.5-fast', 'composer-2', 'composer-3', 'auto', '', None),
                  'auto-pilot-v1': ('auto-fast', 'Auto', 'composer-2.5', 'sonnet-5.6', '', None),
                  'haiku-pilot-v1': ('claude-haiku-5-5-fast', 'claude-haiku-5', 'haiku', 'claude-sonnet-5-5',
                                     'claude-opus-5-6', '', None)}
        for name in self.each_profile():
            for model in models[name]:
                with self.subTest(profile=name, model=model):
                    self.reset()
                    self.profile['provider']['option_defaults']['model'] = model
                    self.city_agrees()
                    # A speed mode or no name at all is refused before the pair is looked at.
                    speed_or_unnamed = not model or model.endswith('-fast')
                    self.refused('unsupported model slug' if speed_or_unnamed else self.PAIR)

    def test_rejects_altered_options(self):
        cursor = ({'mcp_approval': 'allow'}, {'effort': 'low'}, {'mcp_approval': None})
        cases = {'composer-pilot-v2': cursor, 'auto-pilot-v1': cursor,
                 'haiku-pilot-v1': ({'effort': 'max'}, {'effort': 'medium'}, {'effort': None},
                                    {'permission_mode': 'plan'}, {'mcp_approval': 'prompt'})}
        for name in self.each_profile():
            for change in cases[name]:
                with self.subTest(profile=name, change=change):
                    self.reset()
                    options = self.profile['provider']['option_defaults']
                    for key, value in change.items():
                        options.pop(key, None) if value is None else options.update({key: value})
                    self.city_agrees()
                    self.refused(self.PAIR)

    def test_rejects_another_profile_name(self):
        for name in self.each_profile():
            for renamed in ('composer-pilot-v1', 'composer-pilot-v3', 'auto-pilot-v2', 'haiku-pilot-v2', 'opus-pilot-v1', '', None, 2):
                with self.subTest(profile=name, renamed=renamed):
                    self.profile['name'] = renamed
                    self.refused('invalid profile name')


class AutoValidator(ValidatorCase):
    """auto-pilot-v1: the Composer route with Cursor Auto for both workers and the planner."""
    CHECKED_IN = AUTO_PROFILE

    def test_accepts_the_checked_in_profile(self):
        raw = AUTO_PROFILE.read_bytes()
        self.assertEqual(self.validate(raw), {
            'profile': 'auto-pilot-v1', 'profile_schema_version': 2, 'profile_sha256': hashlib.sha256(raw).hexdigest(),
            'provider': 'cursor', 'requested_model': 'auto',
            'superpowers_revision': self.profile['superpowers_revision']})
        self.assertEqual(self.asked, [('config', 'show'), ('config', 'explain', '--provider', 'cursor', '--json')])

    def test_equals_the_composer_profile_but_for_its_name_and_model(self):
        composer = PROFILE.read_text().replace('"composer-pilot-v2"', '"auto-pilot-v1"')
        self.assertEqual(self.profile, json.loads(composer.replace('"composer-2.5"', '"auto"')))

    def test_rejects_a_city_still_on_composer(self):
        self.model = 'composer-2.5'
        self.refused('profile/config mismatch: pilot-test-author options')
        self.reset()
        self.explained['cursor']['resolved']['option_defaults']['model'] = 'composer-2.5'
        self.refused('profile/config mismatch: provider')


class HaikuValidator(ValidatorCase):
    """haiku-pilot-v1 in a city that also keeps the guarded Cursor provider for the manual probe."""
    CHECKED_IN = HAIKU_PROFILE
    ENVIRONMENT = {'CLAUDE_CODE_EFFORT_LEVEL': 'low'}

    def test_accepts_the_checked_in_profile(self):
        raw = HAIKU_PROFILE.read_bytes()
        identity = self.validate(raw)
        self.assertEqual(identity, {
            'profile': 'haiku-pilot-v1', 'profile_schema_version': 2, 'profile_sha256': hashlib.sha256(raw).hexdigest(),
            'provider': 'claude', 'requested_model': 'claude-haiku-5-5',
            'superpowers_revision': self.profile['superpowers_revision']})
        self.assertEqual(self.profile['provider'], {
            'name': 'claude', 'builtin_ancestor': 'claude', 'command': CLAUDE_GUARD, 'args': None,
            'option_defaults': {'model': 'claude-haiku-5-5', 'permission_mode': 'unrestricted', 'effort': 'low'}})
        # The cursor-smoke probe still names Cursor, so its provider is checked as well.
        self.assertEqual(self.asked, [('config', 'show'), ('config', 'explain', '--provider', 'claude', '--json'),
                                      ('config', 'explain', '--provider', 'cursor', '--json')])

    def test_differs_from_the_composer_profile_only_in_the_worker_route(self):
        composer = json.loads(PROFILE.read_text())
        self.assertEqual({key for key in composer if composer[key] != self.profile[key]}, {'name', 'provider', 'roles'})
        self.assertEqual(self.profile['planner'],
                         {'mode': 'one-shot', 'provider': 'cursor', 'model': 'composer-2.5', 'timeout': '10m'})

    def test_rejects_another_planner(self):
        """The only planner is the host's Composer runner; the profile records that one."""
        self.profile['planner'].update(provider='claude', model='claude-haiku-5-5')
        self.refused('profile/config mismatch: planner')

    def test_rejects_an_effort_the_environment_does_not_pin(self):
        for value in (None, 'max', 'medium', 'LOW', ''):
            with self.subTest(value=value):
                self.validator.ENVIRONMENT = {} if value is None else {'CLAUDE_CODE_EFFORT_LEVEL': value}
                self.refused('profile/config mismatch: CLAUDE_CODE_EFFORT_LEVEL in the environment')

    def test_rejects_a_city_that_resolves_another_effort_or_model(self):
        for key, value in (('effort', 'max'), ('model', 'claude-opus-5-6'), ('permission_mode', 'plan')):
            with self.subTest(key=key):
                self.reset()
                self.explained['claude']['resolved']['option_defaults'][key] = value
                self.refused('profile/config mismatch: provider')
        self.reset()
        del self.explained['claude']['resolved']['option_defaults']['effort']
        self.refused('profile/config mismatch: provider')
        self.reset()
        self.explained['claude']['resolved']['args'] = ['--effort', 'max']
        self.refused('profile/config mismatch: provider')

    def test_rejects_a_claude_provider_outside_its_guard(self):
        for command in ('/opt/claude/claude', GUARD, 'claude'):
            with self.subTest(command=command):
                self.explained['claude']['resolved']['command'] = command
                self.refused('profile/config mismatch: provider ancestry and executable')
        self.reset()
        self.explained['claude']['builtin_ancestor'] = 'codex'
        self.refused('profile/config mismatch: provider ancestry and executable')

    def test_rejects_launch_overrides(self):
        for change in ({'unrestricted': '--dangerously-skip-permissions --model claude-opus-5-6'},
                       {'yolo': '--effort max'}):
            with self.subTest(change=change):
                self.reset()
                self.explained['claude']['resolved']['permission_modes'].update(change)
                self.refused('profile/config mismatch: provider launch overrides')
        for key, value in (('permission_modes', None), ('env', {'ANTHROPIC_BASE_URL': 'x'}),
                           ('resume_command', 'claude --resume')):
            with self.subTest(key=key):
                self.reset()
                self.explained['claude']['resolved'][key] = value
                self.refused('profile/config mismatch: provider launch overrides')

    def test_rejects_a_role_on_another_provider_or_with_its_own_options(self):
        self.model = 'composer-2.5'
        self.refused('profile/config mismatch: pilot-test-author options')
        self.reset()
        self.route = 'cursor'
        self.refused('profile/config mismatch: pilot-test-author routing')
        self.reset()
        self.model = 'claude-haiku-5-5"\neffort = "max'
        self.refused('profile/config mismatch: pilot-test-author options')

    def test_rejects_an_agent_on_an_unguarded_or_unapproved_provider(self):
        self.explained['cursor']['resolved']['command'] = '/opt/cursor-agent/cursor-agent'
        self.refused('profile/config mismatch: cursor provider executable')
        self.reset()
        self.explained['cursor']['ok'] = False
        self.refused('profile/config mismatch: cursor provider executable')
        self.reset()
        self.agents = '[[agent]]\nname = "extra"\nprovider = "codex"\n'
        self.refused('profile/config mismatch: an agent names an unapproved provider')


class HaikuImageSources(unittest.TestCase):
    """What build-image.sh --haiku installs agrees with the profile. The built image is checked by the
    validator itself against the real Gas City; this catches a drift before a build."""

    def setUp(self):
        self.profile = json.loads(HAIKU_PROFILE.read_text())
        self.city = tomllib.loads((V2 / 'haiku/city.toml').read_text())

    def test_the_city_template_routes_both_workers_as_the_profile_says(self):
        declared = self.profile['provider']
        claude = self.city['providers']['claude']
        # Gas City adds permission_mode from the built-in; the template states the model and the effort.
        self.assertEqual(claude, {'base': 'builtin:claude', 'command': declared['command'], 'option_defaults': {
            key: declared['option_defaults'][key] for key in ('model', 'effort')}})
        self.assertEqual(self.city['providers']['cursor']['command'], GUARD)
        self.assertEqual(set(self.city['providers']), {'claude', 'cursor'})
        self.assertEqual(self.city['workspace']['max_active_sessions'], self.profile['max_active_sessions'])
        self.assertEqual(self.city['orders']['skip'], self.profile['skipped_orders'])
        for name, role in self.profile['roles'].items():
            agent = tomllib.loads((V2 / 'haiku/agents' / name / 'agent.toml').read_text())
            self.assertEqual({'provider': agent['provider'], 'model': agent['option_defaults']['model'],
                              'wake_mode': agent['wake_mode'], 'work_dir': agent['work_dir']}, role)
            self.assertEqual(agent['option_defaults'], {'model': declared['option_defaults']['model']})

    def test_the_image_pins_the_effort_variable_the_validator_requires(self):
        dockerfile = (V2 / 'Dockerfile.haiku').read_text()
        self.assertIn(f"CLAUDE_CODE_EFFORT_LEVEL={self.profile['provider']['option_defaults']['effort']}\n", dockerfile)
        self.assertNotIn('CLAUDE_CODE_EFFORT_LEVEL', (V2 / 'Dockerfile').read_text())

    def test_the_auto_city_template_routes_both_workers_as_the_auto_profile_says(self):
        profile = json.loads(AUTO_PROFILE.read_text())
        city = tomllib.loads((V2 / 'auto/city.toml').read_text())
        self.assertEqual(city['providers'], {'cursor': {
            'base': 'builtin:cursor', 'command': GUARD, 'option_defaults': {'model': 'auto'}}})
        self.assertEqual(city['workspace']['max_active_sessions'], profile['max_active_sessions'])
        self.assertEqual(city['orders']['skip'], profile['skipped_orders'])
        for name, role in profile['roles'].items():
            agent = tomllib.loads((V2 / 'auto/agents' / name / 'agent.toml').read_text())
            self.assertEqual({'provider': agent['provider'], 'model': agent['option_defaults']['model'],
                              'wake_mode': agent['wake_mode'], 'work_dir': agent['work_dir']}, role)
        probe = tomllib.loads((V2 / 'auto/agents/cursor-smoke/agent.toml').read_text())
        self.assertEqual((probe['option_defaults'], probe['max_active_sessions']), ({'model': 'auto'}, 0))

    def test_the_default_build_installs_the_composer_profile(self):
        script = (V2 / 'build-image.sh').read_text()
        self.assertIn("profile=composer-pilot-v2 claude_image=''\n", script)
        self.assertEqual(script.count('profile=haiku-pilot-v1'), 1)
        self.assertEqual(script.count('profile=auto-pilot-v1\n'), 1)
        self.assertIn('if [[ ${1:-} == --auto ]]; then', script)
        self.assertIn('elif [[ ${1:-} == --haiku ]]; then', script)


class RehearsalLaunchCheck(unittest.TestCase):
    """The launch check of the installed-* rehearsals, against launches the real Gas City made."""

    @classmethod
    def setUpClass(cls):
        loader = SourceFileLoader('lane_b_batch', str(ROOT / 'infra/tests/catalog-batch/lane-b-batch'))
        cls.batch = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(cls.batch)

    def check(self, profile, **launch):
        rehearsal = self.batch.Rehearsal.__new__(self.batch.Rehearsal)
        rehearsal.profile = profile
        rehearsal.launched_by_profile([launch])

    def refused(self, profile, **launch):
        with self.assertRaisesRegex(self.batch.Failure, f'not launched as {profile} says'):
            self.check(profile, **launch)

    def test_accepts_the_recorded_composer_launches_and_refuses_altered_ones(self):
        # The argument lists Gas City gave the Composer baseline's workers on December 7.
        calls = ROOT / 'docs/evidence/2026-12-07-guard-diagnosis/final-rate-limit/probe/calls.jsonl'
        recorded = [json.loads(line)['argv'] for line in calls.read_text().splitlines()]
        self.assertEqual(len(recorded), 3)
        good = {'comm': 'cursor-agent', 'credentials': [], 'effort_variable': None}
        for *flags, _prompt in recorded:
            self.check('composer-pilot-v2', argv=[*flags, '[omitted]'], **good)
        for argv in (['-f', '--trust', '--model', 'auto'], ['-f', '--trust'], ['--model', 'composer-2.5'],
                     [*flags, '--model', 'auto'], [*flags, '--effort', 'max']):
            with self.subTest(argv=argv):
                self.refused('composer-pilot-v2', argv=argv, **good)
        for change in ({'comm': 'claude'}, {'credentials': ['CURSOR_API_KEY']}, {'effort_variable': 'low'}):
            with self.subTest(change=change):
                self.refused('composer-pilot-v2', argv=flags, **{**good, **change})

    def test_accepts_an_auto_launch_and_refuses_altered_ones(self):
        flags = ['-f', '--trust', '--model', 'auto']
        good = {'comm': 'cursor-agent', 'credentials': [], 'effort_variable': None}
        self.check('auto-pilot-v1', argv=[*flags, '[omitted]'], **good)
        for argv in (['-f', '--trust', '--model', 'composer-2.5'], ['-f', '--trust'], [*flags, '--model', 'composer-2.5']):
            with self.subTest(argv=argv):
                self.refused('auto-pilot-v1', argv=argv, **good)
        for change in ({'comm': 'claude'}, {'credentials': ['CURSOR_API_KEY']}):
            with self.subTest(change=change):
                self.refused('auto-pilot-v1', argv=flags, **{**good, **change})

    def test_accepts_the_recorded_haiku_launch_and_refuses_altered_ones(self):
        # As recorded in the Haiku image on December 27.
        flags = ['--dangerously-skip-permissions', '--effort', 'low', '--model', 'claude-haiku-5-5']
        good = {'comm': 'claude', 'credentials': [], 'effort_variable': 'low'}
        self.check('haiku-pilot-v1', argv=[*flags, '[omitted]'], **good)
        self.check('haiku-pilot-v1', argv=flags, **{**good, 'credentials': ['CLAUDE_CODE_OAUTH_TOKEN']})
        for argv in ([*flags[:2], 'max', *flags[3:]], [*flags[:4], 'claude-opus-5-6'], flags[:3]):
            with self.subTest(argv=argv):
                self.refused('haiku-pilot-v1', argv=argv, **good)
        for change in ({'comm': 'cursor-agent'}, {'credentials': ['ANTHROPIC_API_KEY']}, {'effort_variable': None}):
            with self.subTest(change=change):
                self.refused('haiku-pilot-v1', argv=flags, **{**good, **change})


class ComposerCityWithClaude(ValidatorCase):
    """The same rule from the other side: a Composer city that adds a Claude agent."""

    def test_rejects_an_agent_on_an_unguarded_claude_provider(self):
        self.agents = '[[agent]]\nname = "extra"\nprovider = "claude"\n'
        self.validate()  # Guarded: that guard refuses Claude under this profile.
        self.assertEqual(self.asked[-1], ('config', 'explain', '--provider', 'claude', '--json'))
        self.explained['claude']['resolved']['command'] = '/opt/claude/claude'
        self.refused('profile/config mismatch: claude provider executable')


class BatchFormulas(unittest.TestCase):
    def setUp(self):
        self.formulas = {count: tomllib.loads((V2 / f'formulas/catalog-batch-{count}.formula.toml').read_text())
                         for count in range(5, 9)}

    def test_one_formula_per_bead_count(self):
        self.assertEqual(sorted(path.name for path in (V2 / 'formulas').glob('catalog-batch-*')),
                         [f'catalog-batch-{count}.formula.toml' for count in range(5, 9)])

    def test_beads_run_one_at_a_time_red_then_green(self):
        for count, document in self.formulas.items():
            with self.subTest(count=count):
                steps = document['steps'][1:]
                self.assertEqual(len(steps), 2 * count)
                self.assertEqual(steps[0]['needs'], [])
                for previous, step in zip(steps, steps[1:]):
                    self.assertEqual(step['needs'], [previous['id']])
                self.assertEqual([step['metadata']['factory.stage'] for step in steps], ['red', 'green'] * count)
                self.assertEqual([step['metadata']['factory.bead'] for step in steps],
                                 [f'{{{{bead_{index}}}}}' for index in range(1, count + 1) for _ in range(2)])

    def test_every_step_has_two_attempts_the_backstop_and_abort_scope(self):
        for count, document in self.formulas.items():
            for step in document['steps'][1:]:
                with self.subTest(count=count, step=step['id']):
                    self.assertEqual(step['check'], {'max_attempts': 2, 'check': {
                        'mode': 'exec', 'path': '/opt/factory/pilot-gates/assets/pilot/check-batch',
                        'timeout': '168h'}})
                    self.assertEqual(step['metadata']['gc.on_fail'], 'abort_scope')

    def test_bead_ids_and_the_plan_hash_are_variables(self):
        for count, document in self.formulas.items():
            with self.subTest(count=count):
                text = (V2 / f'formulas/catalog-batch-{count}.formula.toml').read_text()
                self.assertEqual(set(document['vars']),
                                 {'run', 'plan_sha256', *(f'bead_{index}' for index in range(1, count + 1))})
                self.assertNotRegex(text, r'\bC[1-9]\b')
                self.assertIn('/factory/pilot-runs/{{run}}/packs/{{bead_1}}.test-author.json', text)
                self.assertIn('/factory/pilot-runs/{{run}}/packs/{{bead_1}}.implementer.json', text)

    def test_the_gate_script_only_starts_the_gate(self):
        script = V2 / 'assets/pilot/check-batch'
        self.assertEqual(script.read_text(), '#!/bin/sh\nexec /opt/factory/pilot-workflow/batch-stage gate\n')
        self.assertTrue(os.access(script, os.X_OK))


class Generator(unittest.TestCase):
    def run_check(self, generator):
        return subprocess.run([sys.executable, str(generator), '--check'], capture_output=True, text=True)

    def test_checked_in_formulas_are_what_the_generator_writes(self):
        result = self.run_check(GENERATOR)
        self.assertEqual((result.returncode, result.stderr), (0, ''))

    def test_check_refuses_an_edited_missing_or_extra_formula(self):
        with tempfile.TemporaryDirectory() as scratch:
            copy = Path(scratch) / 'v2'
            copy.mkdir()
            shutil.copy(GENERATOR, copy)
            shutil.copytree(V2 / 'formulas', copy / 'formulas')
            generator = copy / GENERATOR.name
            self.assertEqual(self.run_check(generator).returncode, 0)
            edited = copy / 'formulas/catalog-batch-6.formula.toml'
            edited.write_text(edited.read_text().replace('max_attempts = 2', 'max_attempts = 3', 1))
            (copy / 'formulas/catalog-batch-8.formula.toml').unlink()
            (copy / 'formulas/catalog-batch-9.formula.toml').write_text('formula = "catalog-batch-9"\n')
            result = self.run_check(generator)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stderr, 'render-batch-formulas: not what the generator writes: '
                             'catalog-batch-6.formula.toml, catalog-batch-8.formula.toml, '
                             'catalog-batch-9.formula.toml\n')
            self.assertEqual(subprocess.run([sys.executable, str(generator)]).returncode, 0)
            # Rewriting restores 5 to 8; the stray file is left for a person to remove.
            (copy / 'formulas/catalog-batch-9.formula.toml').unlink()
            self.assertEqual(self.run_check(generator).returncode, 0)

    def test_usage(self):
        with contextlib.redirect_stderr(io.StringIO()):
            result = subprocess.run([sys.executable, str(GENERATOR), '--help'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)


if __name__ == '__main__':
    unittest.main()
