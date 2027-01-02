"""The five schema 2 profiles, their validator and the generated batch formulas. No Docker and no Gas City.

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
import re
import shutil
import signal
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
LUNA_PROFILE = ROOT / 'profiles/luna-pilot-v1.json'
CODEX_PROFILE = ROOT / 'profiles/codex-pilot-v1.json'
HAIKU_PROFILE = ROOT / 'profiles/haiku-pilot-v1.json'
GENERATOR = V2 / 'render-batch-formulas.py'
GUARD = '/opt/factory/pilot-workflow/cursor-guard'
CLAUDE_GUARD = '/opt/factory/pilot-workflow/claude-guard'
SINGLE_BEAD_FIXTURE = ROOT / 'infra/tests/cursor-agent-pilot-fixture'
DENIED = '--disallowedTools=Agent,Task,Workflow,Skill'
# The start_command of Gas City 1.5.1's control-dispatcher, from `gc config show` in both images on December 29.
DISPATCHER = (
    'sh -c \'export GC_WORKFLOW_TRACE="${GC_WORKFLOW_TRACE:-${GC_CONTROL_DISPATCHER_TRACE_DEFAULT:-${GC_CITY}/.gc/runtime/control-dispatcher-trace.log}}"; '
    'trace_dir="${GC_WORKFLOW_TRACE%/*}"; if [ "$trace_dir" = "$GC_WORKFLOW_TRACE" ]; then trace_dir="."; elif [ -z "$trace_dir" ]; '
    'then trace_dir="/"; fi; mkdir -p "$trace_dir"; exec "${GC_BIN:-gc}" convoy control --serve --follow {{.Agent}}\'')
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
[agent.option_defaults]
model = "{probe}"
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
    'codex': {'ok': True, 'name': 'codex', 'builtin_ancestor': 'codex', 'resolved': {
        **{key: json.loads(CODEX_PROFILE.read_text())['provider'][key] for key in ('command', 'args', 'option_defaults')},
        'env': None, 'resume_command': '/opt/factory/pilot-workflow/codex-guard resume '
        '--dangerously-bypass-approvals-and-sandbox --model gpt-6-luna -c model_reasoning_effort=medium {{.SessionKey}}',
        'permission_modes': {'auto-edit': '--sandbox workspace-write --ask-for-approval never',
                             'suggest': '--ask-for-approval untrusted --sandbox read-only',
                             'unrestricted': '--dangerously-bypass-approvals-and-sandbox'}}},
    'claude': {'ok': True, 'name': 'claude', 'builtin_ancestor': 'claude', 'resolved': {
        'command': CLAUDE_GUARD, 'args': [DENIED], 'env': None, 'resume_command': '',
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
            # The manual probe is on Cursor: it runs the profile's model in a Cursor city, Composer beside Claude.
            return self.config.format(city=self.root / 'city', daemon=self.daemon, agents=self.agents,
                                      provider=self.route, model=self.model,
                                      probe=self.model if self.route == 'cursor' else 'composer-2.5')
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

    def test_the_replay_formula_is_not_in_the_profile(self):
        """It has the batch's limits and none of its own, so no profile changes to allow it."""
        self.assertNotIn('catalog-replay', self.profile['formulas'])
        self.validate(PROFILE.read_bytes())
        self.profile['formulas']['catalog-replay'] = {'max_attempts_per_step': 2, 'gate_timeout': '168h'}
        self.refused('profile/config mismatch: formulas')

    def test_the_short_formulas_are_installed_and_not_in_the_profile(self):
        """1 to 4 beads have the batch's limits and none of their own, like the replay formula."""
        for count in range(1, 5):
            name = f'catalog-batch-{count}'
            with self.subTest(name=name):
                self.profile = json.loads(PROFILE.read_text())
                self.assertNotIn(name, self.profile['formulas'])
                self.validate(PROFILE.read_bytes())
                self.profile['formulas'][name] = {'max_attempts_per_step': 2, 'gate_timeout': '168h'}
                self.refused('profile/config mismatch: formulas')

    def test_rejects_a_missing_short_formula(self):
        for count in range(1, 9):
            with self.subTest(count=count):
                path = self.root / f'pack/formulas/catalog-batch-{count}.formula.toml'
                text = path.read_text()
                path.unlink()
                self.profile = json.loads(PROFILE.read_text())
                self.refused('profile/config mismatch: installed formulas')
                path.write_text(text)
                self.validate(PROFILE.read_bytes())

    def test_rejects_an_installed_formula_the_validator_does_not_name(self):
        formulas = self.root / 'pack/formulas'
        replay = formulas / 'catalog-replay.formula.toml'
        for name in ('catalog-replay-2.formula.toml', 'catalog-batch-0.formula.toml', 'catalog-batch-9.formula.toml',
                     'other.formula.toml', 'notes'):
            with self.subTest(name=name):
                (formulas / name).write_text(replay.read_text())
                self.refused('profile/config mismatch: installed formulas')
                (formulas / name).unlink()
                self.validate(PROFILE.read_bytes())
        replay.unlink()
        self.refused('profile/config mismatch: installed formulas')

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
            # A short formula is held to the same gate, limits, routing and shape as a longer one.
            ('catalog-batch-1', 'max_attempts = 2', 'max_attempts = 3', 'catalog-batch-1/b1-red gate'),
            ('catalog-batch-1', 'timeout = "168h"', 'timeout = "2m"', 'catalog-batch-1/b1-red gate'),
            ('catalog-batch-1', 'check-batch', 'check-green', 'catalog-batch-1/b1-red gate'),
            ('catalog-batch-1', 'needs = ["b1-red"]', 'needs = []', 'catalog-batch-1/b1-green routing'),
            ('catalog-batch-1', 'needs = ["b1-red", "b1-green"]', 'needs = ["b1-green"]', 'catalog-batch-1 scope'),
            ('catalog-batch-1', '[vars.bead_1]\nrequired = true\n', '', 'catalog-batch-1 variables'),
            ('catalog-batch-2', '"gc.on_fail" = "abort_scope"', '"gc.on_fail" = "continue"',
             'catalog-batch-2/b1-red routing'),
            ('catalog-batch-3', 'needs = ["b2-green"]', 'needs = []', 'catalog-batch-3/b3-red routing'),
            ('catalog-batch-4', 'max_attempts = 2', 'max_attempts = 3', 'catalog-batch-4/b1-red gate'),
            # The replay formula is one batch green step: any other gate, limit, role, tree or shape is refused.
            ('catalog-replay', 'max_attempts = 2', 'max_attempts = 3', 'catalog-replay/green gate'),
            ('catalog-replay', 'timeout = "168h"', 'timeout = "2m"', 'catalog-replay/green gate'),
            ('catalog-replay', 'check-batch', 'check-green', 'catalog-replay/green gate'),
            ('catalog-replay', '"gc.on_fail" = "abort_scope"', '"gc.on_fail" = "continue"',
             'catalog-replay/green routing'),
            ('catalog-replay', '"gc.run_target" = "pilot-implementer"', '"gc.run_target" = "pilot-test-author"',
             'catalog-replay/green routing'),
            ('catalog-replay', '"gc.work_dir" = "/factory/pilot-runs/{{run}}/{{bead}}/green"',
             '"gc.work_dir" = "/factory/pilot-runs/{{run}}/{{bead}}/red"', 'catalog-replay/green routing'),
            ('catalog-replay', '"gc.scope_ref" = "replay"', '"gc.scope_ref" = "other"',
             'catalog-replay/green routing'),
            ('catalog-replay', 'id = "green"\ntitle = "{{bead}} green"\nneeds = []',
             'id = "green"\ntitle = "{{bead}} green"\nneeds = ["replay"]', 'catalog-replay/green routing'),
            ('catalog-replay', 'needs = ["green"]', 'needs = []', 'catalog-replay scope'),
            ('catalog-replay', '"gc.kind" = "scope"', '"gc.kind" = "task"', 'catalog-replay scope'),
            ('catalog-replay', '[vars.bead]\nrequired = true\n', '', 'catalog-replay variables'),
            ('catalog-replay', '[vars.bead]\nrequired = true\n', '[vars.bead]\nrequired = false\n',
             'catalog-replay variables'),
            ('catalog-replay', 'id = "green"', 'id = "implement"', 'catalog-replay step IDs'),
        )
        for name, old, new, label in cases:
            with self.subTest(label=label, new=new):
                shutil.rmtree(self.root / 'pack/formulas')
                shutil.copytree(V2 / 'formulas', self.root / 'pack/formulas')
                self.formula(name, old, new)
                self.refused('profile/config mismatch: ' + label)

    def test_rejects_a_replay_formula_with_a_second_worker_step(self):
        path = self.root / 'pack/formulas/catalog-replay.formula.toml'
        step = path.read_text().split('\n[[steps]]\n')[2]
        path.write_text(path.read_text() + '\n[[steps]]\n' + step.replace('id = "green"', 'id = "red"', 1))
        self.refused('profile/config mismatch: catalog-replay step IDs')

    def test_rejects_worker_text_that_is_not_the_steps_own(self):
        """Step IDs, routing and gates stay right, so only the text check can refuse these."""
        # Every installed count and the replay, each edited in its last green step, so that no step goes uncompared.
        formulas = [(f'catalog-batch-{count}', f'b{count}-green', f'{{{{bead_{count}}}}}') for count in range(1, 9)]
        for name, step, bead in [*formulas, ('catalog-replay', 'green', '{{bead}}')]:
            path = self.root / f'pack/formulas/{name}.formula.toml'
            text = path.read_text()
            self.validate(PROFILE.read_bytes())
            for kind, old, new in (
                    ('context-pack role', f'packs/{bead}.implementer.json', f'packs/{bead}.test-author.json'),
                    ('context-pack bead', f'packs/{bead}.implementer.json', 'packs/{{bead_9}}.implementer.json'),
                    ('bead', f'Bead {bead}, green', 'Bead {{bead_9}}, green'),
                    ('stage', f'Bead {bead}, green stage', f'Bead {bead}, red stage'),
                    ('worktree bead', f'Work only in /factory/pilot-runs/{{{{run}}}}/{bead}/green.',
                     'Work only in /factory/pilot-runs/{{run}}/{{bead_9}}/green.'),
                    ('worktree stage', f'Work only in /factory/pilot-runs/{{{{run}}}}/{bead}/green.',
                     f'Work only in /factory/pilot-runs/{{{{run}}}}/{bead}/red.'),
                    ('title', f'title = "{bead} green"', f'title = "{bead} red"')):
                with self.subTest(name=name, kind=kind):
                    path.write_text(text)
                    self.formula(name, old, new)
                    self.refused(f'profile/config mismatch: {name}/{step} text')
            path.write_text(text)
            self.validate(PROFILE.read_bytes())

    def test_rejects_a_key_the_generator_does_not_write(self):
        """Gas City 1.5.1 gives the worker a step's description_file instead of its description."""
        for name in ('catalog-batch-1', 'catalog-batch-8', 'catalog-replay'):
            path = self.root / f'pack/formulas/{name}.formula.toml'
            text = path.read_text()
            for where, old, new in (
                    ('worker step', 'description = """', 'description_file = "other.md"\ndescription = """'),
                    ('worker step, other case', 'description = """',
                     'Description_File = "other.md"\ndescription = """'),
                    ('scope step', 'needs = [', 'description_file = "other.md"\nneeds = ['),
                    ('formula', '[requires]', 'extends = ["other"]\n\n[requires]')):
                with self.subTest(name=name, where=where):
                    path.write_text(text)
                    self.formula(name, old, new)
                    self.refused(f'profile/config mismatch: {name} keys')
            path.write_text(text)
            self.validate(PROFILE.read_bytes())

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
    """The validator accepts four profiles, each with one provider, one model and one planner model, and no
    other combination.

    The controls are test_accepts_the_checked_in_profile above and in the Auto, Luna and Haiku classes below.
    Each case first makes the city agree with the profile, so only the pinned pair can refuse it.
    """
    PAIR = 'profile/config mismatch: provider and model pair'

    def each_profile(self):
        for path, environment in ((PROFILE, {}), (AUTO_PROFILE, {}), (LUNA_PROFILE, {}),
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
        profiles = [PROFILE, AUTO_PROFILE, LUNA_PROFILE, HAIKU_PROFILE]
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
                if theirs['name'] == self.route:  # The Cursor profiles differ in the model alone.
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
            for model in {'composer-2.5', 'auto', 'gpt-6-luna-medium', 'claude-haiku-5-5'} - {mine}:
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
                  'luna-pilot-v1': ('gpt-6-luna-medium-fast', 'gpt-6-luna', 'gpt-6-luna-none', 'gpt-6-luna-low',
                                    'gpt-6-luna-high', 'gpt-6-luna-xhigh', 'gpt-6-luna-max', 'GPT-6 Luna Medium',
                                    'composer-2.5', 'auto', '', None),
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
        cases = {'composer-pilot-v2': cursor, 'auto-pilot-v1': cursor, 'luna-pilot-v1': cursor,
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

    def test_rejects_altered_arguments(self):
        cursor = (['-f', '--trust', '--model', 'composer-2.5-fast'], ['-f', '--trust', '--cloud'], ['-f'],
                  ['--trust', '-f'], [], None)
        cases = {'composer-pilot-v2': cursor,
                 'auto-pilot-v1': (*cursor, ['-f', '--trust', '--model', 'composer-2.5'],
                                   ['-f', '--trust', '--model', 'auto']),
                 'luna-pilot-v1': (*cursor, ['-f', '--trust', '--model', 'composer-2.5'],
                                   ['-f', '--trust', '--model', 'gpt-6-luna-medium']),
                 'haiku-pilot-v1': ([DENIED, '--model', 'claude-opus-5-6'], [DENIED, '--fallback-model', 'opus'],
                                    [DENIED, '--effort', 'max'], [DENIED, '--settings', '{"env": {}}'],
                                    ['--disallowedTools=Agent,Task,Workflow'],
                                    ['--disallowedTools', 'Agent,Task,Workflow,Skill'], [], None)}
        for name in self.each_profile():
            for args in cases[name]:
                with self.subTest(profile=name, args=args):
                    self.reset()
                    self.profile['provider']['args'] = args
                    self.city_agrees()
                    self.refused(self.PAIR)

    def test_every_agent_on_the_worker_provider_runs_the_profile_model(self):
        reason = 'profile/config mismatch: options of an agent on the worker provider'
        for name in self.each_profile():
            extra = f'[[agent]]\nname = "extra"\nprovider = "{self.route}"\n'
            options = '[agent.option_defaults]\nmodel = "%s"\n'
            # Controls: the approved model, and no options, as in the agent Gas City names after the provider.
            for agents in (extra, extra + options % self.model):
                with self.subTest(profile=name, agents=agents):
                    self.agents = agents
                    self.validate()
            for agents in (extra + options % 'another-model', extra + options % self.model + 'effort = "max"\n',
                           extra + '[agent.option_defaults]\n', extra + 'args = ["--model", "another-model"]\n',
                           extra + '[agent.env]\nANTHROPIC_MODEL = "another-model"\n'):
                with self.subTest(profile=name, agents=agents):
                    self.agents = agents
                    self.refused(reason)
            self.agents = ''
            probe = 'provider = "cursor"\nmax_active_sessions = 0\n[agent.option_defaults]\nmodel = "{probe}"'
            self.assertIn(probe, CONFIG)
            for model in (self.model, 'another-model', *sorted({'composer-2.5', 'auto', 'gpt-6-luna-medium'} - {self.model})):
                with self.subTest(profile=name, probe=model):
                    self.config = CONFIG.replace(probe, probe.replace('"cursor"', f'"{self.route}"')
                                                 .replace('{probe}', model))
                    self.validate() if model == self.model else self.refused(reason)
            self.config = CONFIG

    def test_only_the_dispatcher_has_its_own_start_command(self):
        command = json.dumps(DISPATCHER)
        dispatcher = (f'[[agent]]\nname = "control-dispatcher"\nstart_command = {command}\nprompt_mode = "none"\n'
                      'process_names = ["gc"]\nmax_active_sessions = 1\n')
        # A started city has a second one, for its rig.
        rig = dispatcher.replace('start_command', 'dir = "pilot"\nstart_command')
        for name in self.each_profile():
            for agents in (dispatcher, dispatcher + rig):
                with self.subTest(profile=name, control=agents):
                    self.agents = agents
                    self.validate()
            for agents in (rig, dispatcher + rig * 2, dispatcher + rig.replace('"pilot"', '"other"'),
                           dispatcher + rig.replace(command, '"claude --model opus"'),
                           dispatcher + rig + '[agent.env]\nGC_BIN = "claude"\n',
                           '[[agent]]\nname = "extra"\nstart_command = "claude --model opus"\n',
                           dispatcher + '[[agent]]\nname = "extra"\nstart_command = "claude"\nprocess_names = ["gc"]\n',
                           dispatcher * 2, dispatcher + '[[agent]]\nname = "control-dispatcher"\n',
                           dispatcher + f'provider = "{self.route}"\n',
                           dispatcher.replace('["gc"]', '["gc", "claude"]'),
                           dispatcher.replace(command, '"claude --model opus"'),
                           dispatcher.replace(command, json.dumps(DISPATCHER.replace('exec ', 'claude; exec '))),
                           dispatcher.replace(f'start_command = {command}\n', ''),
                           dispatcher + 'args = ["--model", "opus"]\n', dispatcher + '[agent.env]\nGC_BIN = "claude"\n'):
                with self.subTest(profile=name, agents=agents):
                    self.agents = agents
                    self.refused('profile/config mismatch: an agent has its own start_command')
            self.agents = ''

    def test_rejects_another_profile_name(self):
        for name in self.each_profile():
            for renamed in ('composer-pilot-v1', 'composer-pilot-v3', 'auto-pilot-v2', 'luna-pilot-v2', 'haiku-pilot-v2', 'opus-pilot-v1', '', None, 2):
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


class LunaValidator(ValidatorCase):
    """luna-pilot-v1: the Composer route with GPT-6 Luna at medium effort for both workers and the planner."""
    CHECKED_IN = LUNA_PROFILE

    def test_accepts_the_checked_in_profile(self):
        raw = LUNA_PROFILE.read_bytes()
        self.assertEqual(self.validate(raw), {
            'profile': 'luna-pilot-v1', 'profile_schema_version': 2, 'profile_sha256': hashlib.sha256(raw).hexdigest(),
            'provider': 'cursor', 'requested_model': 'gpt-6-luna-medium',
            'superpowers_revision': self.profile['superpowers_revision']})
        self.assertEqual(self.asked, [('config', 'show'), ('config', 'explain', '--provider', 'cursor', '--json')])

    def test_equals_the_composer_profile_but_for_its_name_and_model(self):
        composer = PROFILE.read_text().replace('"composer-pilot-v2"', '"luna-pilot-v1"')
        self.assertEqual(self.profile, json.loads(composer.replace('"composer-2.5"', '"gpt-6-luna-medium"')))

    def test_rejects_a_city_still_on_composer_or_auto(self):
        for model in ('composer-2.5', 'auto'):
            with self.subTest(model=model):
                self.reset()
                self.model = model
                self.refused('profile/config mismatch: pilot-test-author options')
                self.reset()
                self.explained['cursor']['resolved']['option_defaults']['model'] = model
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
            'name': 'claude', 'builtin_ancestor': 'claude', 'command': CLAUDE_GUARD, 'args': [DENIED],
            'option_defaults': {'model': 'claude-haiku-5-5', 'permission_mode': 'unrestricted', 'effort': 'low'}})
        # The cursor-smoke probe still names Cursor, so its provider is checked as well.
        self.assertEqual(self.asked, [('config', 'show'), ('config', 'explain', '--provider', 'claude', '--json'),
                                      ('config', 'explain', '--provider', 'cursor', '--json')])

    def test_differs_from_the_composer_profile_only_in_worker_and_planner_routes(self):
        composer = json.loads(PROFILE.read_text())
        self.assertEqual({key for key in composer if composer[key] != self.profile[key]},
                         {'name', 'provider', 'roles', 'planner'})
        self.assertEqual(self.profile['planner'],
                         {'mode': 'one-shot', 'provider': 'claude', 'model': 'claude-haiku-5-5', 'timeout': '10m'})

    def test_rejects_another_planner(self):
        for change in (dict(provider='cursor'), dict(model='composer-2.5')):
            with self.subTest(change=change):
                self.reset()
                self.profile['planner'].update(change)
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
        for args in ([DENIED, '--effort', 'max'], None):
            self.explained['claude']['resolved']['args'] = args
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


class CodexRoute(ValidatorCase):
    CHECKED_IN = CODEX_PROFILE
    ENVIRONMENT = {'CLAUDE_CODE_EFFORT_LEVEL': 'max'}

    def test_exact_gc_launch(self):
        self.assertEqual(self.validate()['requested_model'], 'gpt-6-luna')
        city = tomllib.loads((V2 / 'codex/city.toml').read_text())
        route = city['providers']['codex']
        self.assertEqual(route['args'], self.profile['provider']['args'])
        self.assertEqual(route['resume_command'], self.profile['provider']['command'] + ' resume {{.SessionKey}}')
        for key, value in (('resume_command', ''), ('resume_command', 'codex resume {{.SessionKey}}'),
                           ('permission_modes', None), ('env', {'OPENAI_BASE_URL': 'override'})):
            self.reset()
            self.explained['codex']['resolved'][key] = value
            self.refused('profile/config mismatch: provider launch overrides')

    def test_rejects_agreed_but_unapproved_route(self):
        for field in ('args', 'model', 'effort', 'permission_mode'):
            self.reset()
            provider = self.profile['provider']
            if field == 'args':
                provider['args'].extend(['-c', 'service_tier=priority'])
            else:
                provider['option_defaults'][field] = 'other'
            self.city_agrees()
            self.refused('profile/config mismatch: provider and model pair')


class ImageSources(unittest.TestCase):
    """What build-image.sh installs agrees with the profiles. The built image is checked by the
    validator itself against the real Gas City; this catches a drift before a build."""

    def setUp(self):
        self.profile = json.loads(HAIKU_PROFILE.read_text())
        self.city = tomllib.loads((V2 / 'haiku/city.toml').read_text())

    def test_the_city_template_routes_both_workers_as_the_profile_says(self):
        declared = self.profile['provider']
        claude = self.city['providers']['claude']
        # Gas City adds permission_mode from the built-in; the template states the model and the effort.
        self.assertEqual(claude, {
            'base': 'builtin:claude', 'command': declared['command'], 'args': declared['args'],
            'option_defaults': {key: declared['option_defaults'][key] for key in ('model', 'effort')}})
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

    def build(self, *args):
        """Run build-image.sh with a docker that keeps the staged files and then fails the build.

        It stands in as far as a Haiku build copying the CLI, which its checksum check then refuses.
        """
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        script = (V2 / 'build-image.sh').read_text()
        base_id, = re.findall(r'^base_id=(sha256:[0-9a-f]{64})$', script, re.M)
        docker = root / 'docker'
        docker.write_text(f'''#!/bin/sh
echo "$1" >> "{root}/calls"
case "$1 $2" in
    'image inspect') case "$*" in *Architecture*) echo arm64 ;; *) echo {base_id} ;; esac ;;
    create*) echo "$*" > "{root}/created"; echo source ;;
    cp*) echo not-claude > "$4" ;;
    rm*) ;;
    build*) cp -R . "{root}/staged"; exit 1 ;;
    *) exit 1 ;;
esac
''')
        docker.chmod(0o755)
        done = subprocess.run(['bash', str(V2 / 'build-image.sh'), *args], capture_output=True, text=True, timeout=60,
                              env={**os.environ, 'PATH': f'{root}{os.pathsep}{os.environ["PATH"]}'})
        calls = root / 'calls'
        return done, calls.read_text().split() if calls.exists() else [], root / 'staged'

    def test_the_default_build_installs_the_composer_profile(self):
        done, calls, staged = self.build('test:tag')
        self.assertEqual((done.returncode, calls), (1, ['image', 'build']), done.stderr)
        committed = subprocess.run(['git', 'show', 'HEAD:profiles/composer-pilot-v2.json'], cwd=ROOT, check=True,
                                   capture_output=True).stdout
        self.assertEqual([path.name for path in (staged / 'factory/profiles').iterdir()], ['active.json'])
        self.assertEqual((staged / 'factory/profiles/active.json').read_bytes(), committed)
        self.assertEqual(json.loads(committed)['name'], 'composer-pilot-v2')
        self.assertEqual((staged / 'factory/gc-cursor-hooks.json').read_bytes(), (V2 / 'gc-cursor-hooks.json').read_bytes())
        self.assertFalse((staged / 'claude').exists())
        self.assertFalse((staged / 'factory/pilot-workflow/claude-guard').exists())
        self.assertFalse((staged / 'factory/city-template/city.toml').exists())
        self.assertEqual({path.name: os.readlink(path) for path in (staged / 'bin').iterdir()},
                         {tool: f'/usr/local/go/bin/{tool}' for tool in ('go', 'gofmt')})
        self.assertEqual(list((staged / 'factory/city-template').rglob('agent.toml')), [])

    def test_a_commit_from_before_the_go_links_or_the_fixed_path_is_refused_before_the_build(self):
        for commit, reason in (('8d10bbdb380e5dfe36f2b74814487f7aad15f00c5b79ae33f7cf7ef03cb456ef', 'the go links'),
                               ('8a36ef133745de9d1aa6909b936397731135a5998f52c0c59a2c55376ba62214', 'the fixed PATH')):
            with self.subTest(commit=commit):
                done, calls, _ = self.build('test:tag', commit)
                self.assertEqual((done.returncode, 'build' in calls), (1, False), done.stderr)  # It would move the tag.
                self.assertIn(f'predates {reason}', done.stderr)

    def test_an_auto_build_installs_the_auto_profile(self):
        done, calls, staged = self.build('--auto', 'test:tag')
        self.assertEqual((done.returncode, calls), (1, ['image', 'build']), done.stderr)
        self.assertEqual([path.name for path in (staged / 'factory/profiles').iterdir()], ['active.json'])
        template = staged / 'factory/city-template'
        for installed, source in ((staged / 'factory/profiles/active.json', 'profiles/auto-pilot-v1.json'),
                                  (staged / 'factory/gc-cursor-hooks.json', 'infra/pilot-profile/v2/gc-cursor-hooks.json'),
                                  (template / 'city.toml', 'infra/pilot-profile/v2/auto/city.toml'),
                                  *((template / 'agents' / name / 'agent.toml',
                                     f'infra/pilot-profile/v2/auto/agents/{name}/agent.toml')
                                    for name in ('pilot-test-author', 'pilot-implementer', 'cursor-smoke'))):
            with self.subTest(source=source):
                committed = subprocess.run(['git', 'show', 'HEAD:' + source], cwd=ROOT, check=True,
                                           capture_output=True).stdout
                self.assertEqual(installed.read_bytes(), committed)
        self.assertFalse((staged / 'claude').exists())
        self.assertFalse((staged / 'factory/pilot-workflow/claude-guard').exists())

    def test_a_luna_build_installs_the_luna_profile_and_the_auto_city_on_luna(self):
        done, calls, staged = self.build('--luna', 'test:tag')
        self.assertEqual((done.returncode, calls), (1, ['image', 'build']), done.stderr)
        committed = subprocess.run(['git', 'show', 'HEAD:profiles/luna-pilot-v1.json'], cwd=ROOT, check=True,
                                   capture_output=True).stdout
        self.assertEqual([path.name for path in (staged / 'factory/profiles').iterdir()], ['active.json'])
        self.assertEqual((staged / 'factory/profiles/active.json').read_bytes(), committed)
        profile = json.loads(committed)
        self.assertEqual((staged / 'factory/gc-cursor-hooks.json').read_bytes(), (V2 / 'gc-cursor-hooks.json').read_bytes())
        template = staged / 'factory/city-template'
        city = tomllib.loads((template / 'city.toml').read_text())
        self.assertEqual(city['providers'], {'cursor': {
            'base': 'builtin:cursor', 'command': GUARD, 'option_defaults': {'model': 'gpt-6-luna-medium'}}})
        self.assertEqual(city['workspace']['max_active_sessions'], profile['max_active_sessions'])
        self.assertEqual(city['orders']['skip'], profile['skipped_orders'])
        for name, role in profile['roles'].items():
            agent = tomllib.loads((template / 'agents' / name / 'agent.toml').read_text())
            self.assertEqual({'provider': agent['provider'], 'model': agent['option_defaults']['model'],
                              'wake_mode': agent['wake_mode'], 'work_dir': agent['work_dir']}, role)
        probe = tomllib.loads((template / 'agents/cursor-smoke/agent.toml').read_text())
        self.assertEqual((probe['option_defaults'], probe['max_active_sessions']), ({'model': 'gpt-6-luna-medium'}, 0))
        for path in (template / 'city.toml', *template.rglob('agent.toml')):
            with self.subTest(path=path.name):
                self.assertNotRegex(path.read_text(), r'(?i)\bauto\b')
        self.assertFalse((staged / 'claude').exists())
        self.assertFalse((staged / 'factory/pilot-workflow/claude-guard').exists())

    def test_a_haiku_build_copies_the_cli_from_the_named_image(self):
        done, calls, _ = self.build('--haiku', 'claude:local', 'test:tag')
        self.assertEqual((done.returncode, calls), (1, ['image', 'image', 'create', 'cp', 'rm']), done.stderr)
        self.assertIn('is not the pinned Claude Code', done.stderr)

    def test_a_haiku_build_without_a_claude_image_stops_before_docker(self):
        done, calls, _ = self.build('--haiku', '', 'test:tag')
        self.assertEqual((done.returncode, done.stderr, calls),
                         (1, 'build-image: --haiku needs a CLAUDE_IMAGE\n', []))

    def test_an_empty_or_repeated_option_stops_before_docker(self):
        for args in (('',), ('', 'HEAD'), ('--auto',), ('--auto', ''), ('--haiku',), ('--haiku', 'claude:local', ''),
                     ('--auto', '--auto'), ('--auto', '--auto', 'HEAD'), ('--auto', '--haiku', 'claude:local', 'test:tag'),
                     ('--haiku', 'claude:local', '--auto', 'test:tag'),
                     ('--haiku', 'claude:local', '--haiku', 'claude:local', 'test:tag'),
                     ('--haiku', '--auto', 'test:tag'), ('--other', 'HEAD'), ('--luna',), ('--luna', ''),
                     ('--luna', '--luna'), ('--luna', '--auto', 'test:tag'), ('--auto', '--luna', 'test:tag'),
                     ('--luna', '--haiku', 'claude:local', 'test:tag'),
                     ('--haiku', 'claude:local', '--luna', 'test:tag')):
            with self.subTest(args=args):
                done, calls, _ = self.build(*args)
                self.assertEqual((done.returncode, calls), (1, []), done.stderr)
                self.assertRegex(done.stderr, r'\Abuild-image: (usage: |--haiku needs a CLAUDE_IMAGE)')


class RehearsalLaunchCheck(unittest.TestCase):
    """The launch check of the installed-* rehearsals, against launches the real Gas City made."""

    @classmethod
    def setUpClass(cls):
        loader = SourceFileLoader('lane_b_batch', str(ROOT / 'infra/tests/catalog-batch/lane-b-batch'))
        cls.batch = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(cls.batch)
        loader = SourceFileLoader('lane_b_worker', str(ROOT / 'infra/tests/catalog-batch/lane-b-worker'))
        cls.worker = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(cls.worker)
        cls.fixture = (ROOT / 'infra/tests/claude-pilot-fixture').read_text()

    def check(self, profile, **launch):
        rehearsal = self.batch.Rehearsal.__new__(self.batch.Rehearsal)
        rehearsal.profile = profile
        rehearsal.launched_by_profile([launch])

    def refused(self, profile, **launch):
        with self.assertRaisesRegex(self.batch.Failure, f'not launched as {profile} says'):
            self.check(profile, **launch)

    def test_codex_launch_and_project_session_start(self):
        route = self.batch.PROFILES['codex-pilot-v1']
        row = dict(comm='codex', credentials=[], effort_variable=None)
        self.check('codex-pilot-v1', **row, argv=route['argv'])
        for extra in ('resume', '-mfast', '-c'):
            self.refused('codex-pilot-v1', **row, argv=[extra, *route['argv']])
        settings = (V2 / 'codex/hooks.json').read_text()
        with unittest.mock.patch.object(Path, 'read_bytes', return_value=settings.encode()) as read, \
                unittest.mock.patch.object(self.worker.subprocess, 'run') as run:
            self.worker.start_session('codex', route['argv'])
        read.assert_called_once_with()
        self.assertIn('prime --hook --hook-format codex', run.call_args.args[0][-1])
        event = json.loads(run.call_args.kwargs['input'])
        self.assertEqual((event['hook_event_name'], event['source']), ('SessionStart', 'startup'))
        self.assertTrue(event['session_id'])

    def test_accepts_the_recorded_composer_launches_and_refuses_altered_ones(self):
        # The argument lists Gas City gave the Composer baseline's workers on December 7.
        calls = ROOT / 'docs/evidence/2026-12-07-guard-diagnosis/final-rate-limit/probe/calls.jsonl'
        recorded = [json.loads(line)['argv'] for line in calls.read_text().splitlines()]
        self.assertEqual(len(recorded), 3)
        good = {'comm': 'cursor-agent', 'credentials': [], 'effort_variable': None}
        for *flags, _prompt in recorded:
            self.check('composer-pilot-v2', argv=[*flags, '[omitted]'], **good)
        for argv in (['-f', '--trust', '--model', 'auto', '[omitted]'], ['-f', '--trust', '[omitted]'],
                     ['--model', 'composer-2.5', '[omitted]'], [*flags, '--model', 'auto', '[omitted]'],
                     [*flags, '--effort', 'max', '[omitted]'], [*flags, '--cloud', '[omitted]'],
                     [*flags, '[omitted]', '[omitted]'], flags):
            with self.subTest(argv=argv):
                self.refused('composer-pilot-v2', argv=argv, **good)
        for change in ({'comm': 'claude'}, {'credentials': ['CURSOR_API_KEY']}, {'effort_variable': 'low'}):
            with self.subTest(change=change):
                self.refused('composer-pilot-v2', argv=[*flags, '[omitted]'], **{**good, **change})

    # A Haiku worker's arguments in Gas City's order, and what a fake may record of them.
    HAIKU = [DENIED, '--dangerously-skip-permissions', '--effort', 'low', '--model', 'claude-haiku-5-5',
             '--settings', '/city/settings.json', '--session-id', '7e5df28e-4936-4d6f-a677-a3fd12f3bd38',
             'Do the bead.\n--model\nlow\nclaude-secret']
    SHOWN = [*HAIKU[:6], '--settings', '[omitted]', '--session-id', '[omitted]', '[omitted]']
    STARTED = {'comm': 'claude', 'credentials': [], 'effort_variable': 'low'}

    def test_accepts_an_auto_launch_and_refuses_altered_ones(self):
        flags = ['-f', '--trust', '--model', 'auto']
        good = {'comm': 'cursor-agent', 'credentials': [], 'effort_variable': None}
        self.check('auto-pilot-v1', argv=[*flags, '[omitted]'], **good)
        for argv in (['-f', '--trust', '--model', 'composer-2.5', '[omitted]'], ['-f', '--trust', '[omitted]'],
                     ['--model', 'auto', '[omitted]'], [*flags, '--model', 'composer-2.5', '[omitted]'],
                     [*flags, '--effort', 'max', '[omitted]'], [*flags, '--cloud', '[omitted]'],
                     [*flags, '[omitted]', '[omitted]'], flags):
            with self.subTest(argv=argv):
                self.refused('auto-pilot-v1', argv=argv, **good)
        for change in ({'comm': 'claude'}, {'credentials': ['CURSOR_API_KEY']}, {'effort_variable': 'low'}):
            with self.subTest(change=change):
                self.refused('auto-pilot-v1', argv=[*flags, '[omitted]'], **{**good, **change})

    def test_accepts_a_luna_launch_and_refuses_altered_ones(self):
        flags = ['-f', '--trust', '--model', 'gpt-6-luna-medium']
        good = {'comm': 'cursor-agent', 'credentials': [], 'effort_variable': None}
        self.check('luna-pilot-v1', argv=[*flags, '[omitted]'], **good)
        for model in ('composer-2.5', 'auto', 'gpt-6-luna-medium-fast', 'gpt-6-luna-high'):
            with self.subTest(model=model):
                self.refused('luna-pilot-v1', argv=[*flags[:-1], model, '[omitted]'], **good)
                self.refused('luna-pilot-v1', argv=[*flags, '--model', model, '[omitted]'], **good)

    def test_accepts_the_recorded_haiku_launch_and_refuses_altered_ones(self):
        shown, good = self.SHOWN, self.STARTED
        self.check('haiku-pilot-v1', argv=shown, **good)
        # Gas City's second start of a session whose first one died has no session ID. Recorded on December 29.
        retried = [*shown[:8], shown[-1]]
        self.check('haiku-pilot-v1', argv=retried, **good)
        for argv in (retried[1:], [*retried[:5], 'claude-opus-5-6', *retried[6:]], [*retried[:6], retried[-1]],
                     [*retried[:-1], '--resume', *retried[-2:]], [*shown[:8], '--resume', *shown[9:]],
                     [*shown[:9], shown[-1]],
                     shown[1:], ['--disallowedTools=Agent,Task,Workflow', *shown[1:]], [*shown[:3], 'max', *shown[4:]],
                     [*shown[:5], 'claude-opus-5-6', *shown[6:]], [*shown[:6], *shown[8:]], shown[:-1],
                     [*shown[:-1], '--fallback-model', *shown[-2:]], [*shown, '[omitted]']):
            with self.subTest(argv=argv):
                self.refused('haiku-pilot-v1', argv=argv, **good)
        # Offline, so not even the subscription login may be there.
        for change in ({'comm': 'cursor-agent'}, {'credentials': ['ANTHROPIC_API_KEY']},
                       {'credentials': ['CLAUDE_CODE_OAUTH_TOKEN']},
                       {'credentials': ['CURSOR_API_KEY']}, {'effort_variable': None}):
            with self.subTest(change=change):
                self.refused('haiku-pilot-v1', argv=shown, **{**good, **change})

    def test_the_login_case_requires_exactly_the_login(self):
        rehearsal = self.batch.Rehearsal.__new__(self.batch.Rehearsal)
        rehearsal.profile = 'haiku-pilot-v1'
        rehearsal.credentials = [self.batch.LOGIN_VARIABLE]
        launch = {**self.STARTED, 'argv': self.SHOWN}
        rehearsal.launched_by_profile([{**launch, 'credentials': ['CLAUDE_CODE_OAUTH_TOKEN']}])
        for credentials in ([], ['ANTHROPIC_API_KEY'], ['ANTHROPIC_API_KEY', 'CLAUDE_CODE_OAUTH_TOKEN']):
            with self.subTest(credentials=credentials), self.assertRaisesRegex(self.batch.Failure, 'not launched as'):
                rehearsal.launched_by_profile([{**launch, 'credentials': credentials}])

    def test_the_login_and_stockroom_cases_pin_every_docker_command_to_their_engine(self):
        elsewhere = {'DOCKER_CONTEXT': 'elsewhere', 'DOCKER_HOST': 'tcp://example.invalid:2376'}
        for case, expected in (('installed-login', ('desktop-linux', None)),
                               ('installed-stockroom-blocked', ('desktop-linux', None)),
                               ('installed-single', tuple(elsewhere.values()))):
            seen = []

            def note(*_args, **_kwargs):
                seen.append((os.environ.get('DOCKER_CONTEXT'), os.environ.get('DOCKER_HOST')))
                return 'pass'

            patch = unittest.mock.patch
            with self.subTest(case=case), tempfile.TemporaryDirectory() as scratch, \
                    patch.dict(os.environ, elsewhere), patch.object(self.batch, 'command', note), \
                    patch.object(self.batch, 'build_inputs'), patch.object(self.batch.Rehearsal, 'run', note):
                self.batch.main(['--evidence', scratch, '--python-dependencies', scratch,
                                 '--profile', 'haiku-pilot-v1', case])
                self.assertEqual(seen, [expected] * 2)  # Finding the image, and the case itself.

    def find_texts(self, root, *closed):
        read, *found = subprocess.run([sys.executable, '-I', '-c', self.batch.FIND_TEXTS, root, *closed], input='planted',
                                      capture_output=True, text=True, check=True).stdout.splitlines()
        return int(read), found

    @unittest.skipIf(os.getuid() == 0, 'root can list every directory')
    def test_the_leak_search_reports_a_directory_it_cannot_list(self):
        with tempfile.TemporaryDirectory() as root:
            closed = Path(root, 'closed')
            closed.mkdir()
            Path(root, 'clean').write_text('nothing')
            self.assertEqual(self.find_texts(root), (1, []))
            Path(closed, 'file').write_text('a planted text')
            self.assertEqual(self.find_texts(root), (2, [f'{closed}/file']))
            closed.chmod(0o300)
            try:
                self.assertEqual(self.find_texts(root), (1, [f'cannot list {closed}']))
                self.assertEqual(self.find_texts(root, str(closed)), (1, []))
            finally:
                closed.chmod(0o700)

    def test_the_login_case_searches_the_evidence_as_it_is_kept(self):
        for late, result in (('nothing', 'pass'), ('a planted text', 'fail')):
            with self.subTest(late=late), tempfile.TemporaryDirectory() as evidence:
                rehearsal = self.batch.Rehearsal.__new__(self.batch.Rehearsal)
                rehearsal.case, rehearsal.profile, rehearsal.container = 'installed-login', 'haiku-pilot-v1', 'none'
                rehearsal.name = 'none'
                rehearsal.evidence, rehearsal.texts = Path(evidence), ('planted',)
                rehearsal.case_installed_login = lambda _image: None
                rehearsal.lines = lambda _path: [{'argv': self.SHOWN, **self.STARTED}]
                # Written by the last save, after the case made its own searches.
                rehearsal.save_evidence = lambda: Path(evidence, 'stage.log').write_text(late)
                nothing = subprocess.CompletedProcess([], 0, b'', b'')  # Docker shows nothing left to remove.
                with unittest.mock.patch.object(self.batch.subprocess, 'run', return_value=nothing), \
                        contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(rehearsal.run('image'), result)

    def test_an_installed_case_checks_every_launch_after_its_last_run(self):
        composer = {'argv': ['-f', '--trust', '--model', 'composer-2.5', '[omitted]'], 'comm': 'cursor-agent',
                    'credentials': [], 'effort_variable': None}
        haiku = {'argv': self.SHOWN, **self.STARTED}
        auto = {**composer, 'argv': ['-f', '--trust', '--model', 'auto', '[omitted]']}
        luna = {**composer, 'argv': ['-f', '--trust', '--model', 'gpt-6-luna-medium', '[omitted]']}
        for case, profile, good in (('installed-full', 'composer-pilot-v2', composer),
                                    ('installed-full', 'auto-pilot-v1', auto),
                                    ('installed-single', 'composer-pilot-v2', composer),
                                    ('installed-single', 'auto-pilot-v1', auto),
                                    ('installed-full', 'luna-pilot-v1', luna),
                                    ('installed-single', 'luna-pilot-v1', luna),
                                    ('installed-full', 'haiku-pilot-v1', haiku),
                                    ('installed-single', 'haiku-pilot-v1', haiku),
                                    ('installed-login', 'haiku-pilot-v1', haiku)):
            for last, result in ((good, 'pass'), ({**good, 'comm': 'other'}, 'fail'), (None, 'fail')):
                with self.subTest(case=case, profile=profile, result=result):
                    rehearsal = self.batch.Rehearsal.__new__(self.batch.Rehearsal)
                    rehearsal.case, rehearsal.profile, rehearsal.evidence, rehearsal.container = case, profile, '', None
                    launches = []
                    # The full batch reads the batch worker's log, a single bead the log of its provider's fake.
                    log = ('/tmp/lane-b/worker.jsonl' if case == 'installed-full' else
                           f"/tmp/lane-b/{self.batch.PROFILES[profile]['provider']}-launches.jsonl")
                    rehearsal.lines = lambda path: launches if path == log else []
                    # The last run of the case starts one more worker, after any check of its own.
                    setattr(rehearsal, 'case_' + case.replace('-', '_'),
                            lambda _image: launches.extend([{'event': 'launch', **row} for row in (good, last) if last]))
                    with contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(rehearsal.run('image'), result)

    def test_installed_single_needs_a_launch_record_from_the_blocked_run(self):
        profiles = self.batch.PROFILES
        for profile, route in profiles.items():
            row = {'comm': route['comm'], 'argv': route['argv'], 'credentials': [],
                   'effort_variable': route['effort_variable']}
            for recorded, result in ((True, 'pass'), (False, 'fail')):
                with self.subTest(profile=profile, recorded=recorded), \
                        contextlib.redirect_stdout(io.StringIO()) as stdout:
                    self.assertEqual(self.installed_single(profile, row, recorded).run('image'), result,
                                     stdout.getvalue())
                    if not recorded:
                        self.assertIn('no launch of the blocked run was recorded', stdout.getvalue())

    def test_any_config_drift_fails_the_rehearsal(self):
        seat = "'pilot-implementer-ff-wisp-7jt'"
        for line, drifted in (('Draining session \'pilot-test-author-ff-wisp-cbh\': orphaned', False),
                              (f'Draining session {seat}: config-drift', True),
                              (f'Skipping config-drift drain for {seat}: live assigned work found', True)):
            with self.subTest(line=line), tempfile.TemporaryDirectory() as evidence, \
                    unittest.mock.patch.object(self.batch.subprocess, 'check_output', return_value=f'started\n{line}\n'):
                rehearsal = self.batch.Rehearsal.__new__(self.batch.Rehearsal)
                rehearsal.container, rehearsal.evidence = 'none', Path(evidence)
                with self.assertRaisesRegex(self.batch.Failure, 'drifted') if drifted else contextlib.nullcontext():
                    rehearsal.no_config_drift()
                self.assertIn(line, Path(evidence, 'city.log').read_text())

    def installed_single(self, profile, row, blocked_recorded):
        """A rehearsal whose factory answers installed-single as a passing image would.

        The two good launches are always recorded. The blocked run's launch is recorded only if asked for.
        """
        rehearsal = self.batch.Rehearsal.__new__(self.batch.Rehearsal)
        rehearsal.case, rehearsal.profile, rehearsal.evidence, rehearsal.container = 'installed-single', profile, '', None
        launches, runs = [], []
        log = f"/tmp/lane-b/{self.batch.PROFILES[profile]['provider']}-launches.jsonl"
        base = self.batch.BASE
        manifest = {'profile': profile, 'formula': 'catalog-cli', 'base': base,
                    'provider': self.batch.PROFILES[profile]['provider']}
        forged = []
        changed = []

        def pilot_run(command, *args, **_):
            if command == 'prepare':
                runs.append(f'run-{len(runs)}')
                return 0, runs[-1], ''
            if command == 'launch':
                if len(runs) == 1:
                    launches.extend({'role': role, **row} for role in ('pilot-test-author', 'pilot-implementer'))
                elif blocked_recorded:
                    launches.append({'role': 'pilot-test-author', **row})
                return 0, json.dumps({'task': 'help', 'base': base, 'manifest_sha256': 'digest'}), ''
            if command == 'status':
                shown = ('the brief contradicts [31mthe example' + ' again' * 80)[:400]
                return 0, f'  worker reported blocked: {shown}' if args[0] == runs[-1] else '', ''
            if changed:
                return 3, '', changed[-1]
            if forged:
                return 3, '', 'green gate rejected implementation worktree'
            return 0, f'Run {runs[0]}: pass\nVerified commit: {base}', ''

        def x(*command, **_):
            script = command[2] if command[:2] == ('sh', '-ec') else ''
            if 'Unapproved' in script:
                forged.append(True)
            elif 'reset -q --hard' in script:
                forged.clear()
            if command[0] == 'cat':
                return json.dumps(manifest if command[1].endswith('manifest.json') else {'commit': base})
            return ''

        @contextlib.contextmanager
        def change(path, _edit):
            changed.append('manifest changed since launch' if path.endswith('manifest.json')
                           else 'configuration changed since launch')
            try:
                yield
            finally:
                changed.pop()

        def refused(label, reason, *actions, **_):
            self.assertEqual(reason, changed[-1])

        rehearsal.pilot_run, rehearsal.x, rehearsal.changed, rehearsal.refused = pilot_run, x, change, refused
        rehearsal.sha256 = lambda _path: 'digest'
        rehearsal.lines = lambda path: list(launches) if path == log else []
        for name in ('start_installed', 'launch_refused', 'seat_free', 'wait_failed', 'no_config_drift'):
            setattr(rehearsal, name, lambda *_: None)
        return rehearsal

    def test_cursor_fixture_records_a_direct_launch_under_any_name_and_nothing_when_sourced(self):
        block, = re.findall(r'^if \[\[ -d /tmp/lane-b .*?^fi\n', SINGLE_BEAD_FIXTURE.read_text(), re.M | re.S)
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            # This host has no /proc: a file stands in for the process name.
            (temp / 'comm').write_text('some-other-name\n')
            for name in ('direct', 'sourced'):
                (temp / name).mkdir()
            script = temp / 'fixture'
            script.write_text(block.replace('/tmp/lane-b', str(temp / 'direct')).replace('/proc/$$/comm', str(temp / 'comm')))
            subprocess.run(['bash', str(script), '-f', 'the prompt'], check=True, capture_output=True)
            row = json.loads((temp / 'direct/cursor-launches.jsonl').read_text())
            self.assertEqual((row['comm'], row['argv']), ('some-other-name', ['-f', '[omitted]']))
            self.refused('composer-pilot-v2', **{key: value for key, value in row.items() if key != 'role'})
            script.write_text(script.read_text().replace(str(temp / 'direct'), str(temp / 'sourced')))
            subprocess.run(['bash', '-c', 'source "$1"', 'claude', str(script)], check=True, capture_output=True)
            self.assertEqual(list((temp / 'sourced').iterdir()), [])

    def recorders(self):
        """The argument filters of the batch worker and of the two single-bead fixtures."""
        def filtered(fixture):
            program, = re.findall(r'argv: \((\$ARGS\.positional \| .*?)\)\}\'', fixture, re.S)
            return lambda args: json.loads(subprocess.run(['jq', '-nc', '--args', program, '--', *args],
                                                          check=True, capture_output=True, text=True).stdout)

        return (('worker', self.worker.shown), ('fixture', filtered(self.fixture)),
                ('cursor fixture', filtered(SINGLE_BEAD_FIXTURE.read_text())))

    def test_both_fake_workers_record_every_flag_and_no_prompt_or_session(self):
        flags, rest = self.HAIKU[:6], self.HAIKU[6:]
        for name, record in self.recorders():
            with self.subTest(name=name):
                self.assertEqual(record(self.HAIKU), self.SHOWN)
                self.assertEqual(record(['-f', '--trust', '--model', 'composer-2.5', 'the prompt']),
                                 ['-f', '--trust', '--model', 'composer-2.5', '[omitted]'])
                self.assertEqual(record(['--session-id=7e5d', '--model', 'the prompt', '--x y', '--settings={"a": 1}\nb']),
                                 ['--session-id=[omitted]', '--model', '[omitted]', '[omitted]', '--settings=[omitted]'])
            for extra in (['--model', 'claude-opus-5-6'], ['--model=claude-opus-5-6'], ['--effort=high'],
                          ['--permission-mode=plan'], ['--fallback-model', 'opus'], ['--fallback-model=opus'],
                          ['--cloud'], ['-c'], ['--allowedTools=Agent'], ['a second prompt']):
                with self.subTest(name=name, extra=extra):
                    self.refused('haiku-pilot-v1', argv=record([*flags, *extra, *rest]), **self.STARTED)
            auto = ['-f', '--trust', '--model', 'auto']
            cursor = {'comm': 'cursor-agent', 'credentials': [], 'effort_variable': None}
            self.check('auto-pilot-v1', argv=record([*auto, 'the prompt']), **cursor)
            for extra in (['--model', 'composer-2.5'], ['--model=composer-2.5'], ['--cloud'], ['a second prompt']):
                with self.subTest(name=name, auto=extra):
                    self.refused('auto-pilot-v1', argv=record([*auto, *extra, 'the prompt']), **cursor)

    def test_both_fake_workers_record_the_same_credentials(self):
        for fixture in (self.fixture, SINGLE_BEAD_FIXTURE.read_text()):
            names, = re.findall(r"grep -E '\^\(([A-Z_|]+)\)\$'", fixture)
            self.assertEqual(sorted(names.split('|')), sorted(self.worker.CREDENTIALS))
        self.assertIn('CURSOR_API_KEY', self.worker.CREDENTIALS)

    def test_both_fake_workers_fail_as_claude_without_a_session_start_hook(self):
        function, = re.findall(r'^gc\(\) \{\n.*?^\}\n', self.fixture, re.M | re.S)

        def fixture(args):
            settings = args[args.index('--settings') + 1] if '--settings' in args else ''
            # The pilot fixture reports its session start through a pipe, under the same shell options.
            subprocess.run(['bash', '-c', f"set -euo pipefail\nsettings=$1\n{function}"
                            "echo '{}' | gc --city /city prime --hook >/dev/null\necho claimed", '_', settings],
                           check=True, capture_output=True, timeout=30)

        def hooks(*commands, **matcher):
            return {'hooks': {'SessionStart': [
                {**matcher, 'hooks': [{'type': 'command', 'command': c} for c in commands]}]}}

        with tempfile.TemporaryDirectory() as scratch:
            ran, path = Path(scratch, 'ran'), Path(scratch, 'settings.json')
            args = ['--model', 'claude-haiku-5-5', '--settings', str(path), 'the prompt']
            for name, start in (('worker', lambda args: self.worker.start_session('claude', args)), ('fixture', fixture)):
                with self.subTest(name=name, control=True):
                    for matcher in ({}, {'matcher': ''}, {'matcher': '*'}, {'matcher': 'startup'},
                                    {'matcher': 'startup|resume'}):
                        settings = hooks(f'cat >> "{ran}"', f'echo second >> "{ran}"', **matcher)
                        settings['hooks']['SessionStart'] += hooks(f'echo resumed >> "{ran}"',
                                                                   matcher='resume')['hooks']['SessionStart']
                        path.write_text(json.dumps(settings))
                        start(args)
                        self.assertIn('SessionStart', ran.read_text())
                        self.assertIn('second', ran.read_text())
                        self.assertNotIn('resumed', ran.read_text())
                        ran.unlink()
                for settings in ({}, {'hooks': {}}, {'hooks': {'UserPromptSubmit': hooks('true')['hooks']['SessionStart']}},
                                 {'hooks': {'SessionStart': []}}, {'hooks': {'SessionStart': [{'hooks': []}]}}, hooks('false'),
                                 hooks('true', matcher='resume'), hooks('true', matcher='resume|clear')):
                    with self.subTest(name=name, settings=settings):
                        path.write_text(json.dumps(settings))
                        with self.assertRaises((ValueError, subprocess.CalledProcessError)):
                            start(args)
                with self.subTest(name=name, settings='not passed'):
                    with self.assertRaises((ValueError, subprocess.CalledProcessError)):
                        start(args[:2])


class StockroomRehearsal(unittest.TestCase):
    """What lane-b-batch does around its cases, with stand-ins for Docker, benchmark-run and the worker."""

    @classmethod
    def setUpClass(cls):
        loader = SourceFileLoader('lane_b_batch', str(ROOT / 'infra/tests/catalog-batch/lane-b-batch'))
        cls.batch = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(cls.batch)

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.temp = Path(scratch.name).resolve()

    def rehearsal(self, case='installed-stockroom-pass', profile='auto-pilot-v1'):
        rehearsal = self.batch.Rehearsal.__new__(self.batch.Rehearsal)
        rehearsal.case, rehearsal.profile, rehearsal.name = case, profile, 'case-1'
        rehearsal.evidence = rehearsal.scratch = self.temp
        rehearsal.state, rehearsal.container = self.temp / 'state', None
        return rehearsal

    def torn_down(self, evidence=None, fault=None, case=lambda _image: None, snapshot='good'):
        """Run a case that left a factory, its two volumes and a snapshot job. Returns (result, left, output).

        `self.calls` gets each command of the teardown that changes something."""
        rehearsal = self.rehearsal('good')
        rehearsal.project, rehearsal.container = 'case-1', 'case-1-city-1'
        rehearsal.case_good = case
        rehearsal.save_evidence = evidence or (lambda: None)
        project = 'label=com.docker.compose.project=case-1'
        # Each container, and the filters that find it. The job of a snapshot has no Compose label.
        city = {project, 'label=com.docker.compose.service=city', 'volume=case-1_city-data', 'volume=case-1_city-home'}
        containers = {'case-1-city-1': city, 'snapshot-job': {'volume=case-1_city-data'}}
        volumes = ['case-1_city-data', 'case-1_city-home', 'gascity-factory-auto-v5_city-data']
        running, self.calls = {'case-1-city-1', 'snapshot-job'}, []

        def take_snapshot(argv):
            """volume-snapshot.sh, which wants the city's container stopped and no other on its volumes."""
            self.calls.append(['snapshot'])
            if snapshot == 'timeout':
                raise subprocess.TimeoutExpired(argv, 900)
            if snapshot == 'fails' or running or set(containers) != {'case-1-city-1'}:
                return subprocess.CompletedProcess(argv, 1)
            given = dict(zip(argv[2::2], argv[3::2]))
            self.assertEqual((given['--project'], given['--archive-image'], argv[-1]), ('case-1', 'image', '--archive-home'))
            target = Path(given['--backup-dir'])
            self.assertEqual(target, self.temp / 'volumes-snapshot')
            target.mkdir(exist_ok=True)
            manifest = {'volumes': {}, 'archive_sha256': {}}
            for role in ('data', 'home'):
                (target / f'city-{role}.tar.gz').write_bytes(role.encode())
                manifest['volumes'][role] = {'name': f'case-1_city-{role}'}
                manifest['archive_sha256'][role] = hashlib.sha256(role.encode()).hexdigest()
            if snapshot == 'wrong hash':
                (target / 'city-home.tar.gz').write_bytes(b'cut short')
            if snapshot == 'another volume':
                manifest['volumes']['home']['name'] = 'case-2_city-home'
            (target / 'manifest.json').write_text(json.dumps(manifest))
            return subprocess.CompletedProcess(argv, 0)

        def docker(argv, **_kwargs):
            if argv[0] == 'bash':
                return take_snapshot(argv)
            args, out = argv[1:], []
            if args[0] == 'stop' or 'rm' in args:
                self.calls.append(args)
            if fault and (failed := fault(args)):
                if failed == 'timeout':
                    raise subprocess.TimeoutExpired(argv, 180)
                return subprocess.CompletedProcess(argv, 1, b'', b'no')
            if args[0] == 'ps':
                wanted = {value for flag, value in zip(args, args[1:]) if flag == '--filter'}
                out = [name for name, filters in containers.items() if wanted <= filters]
            elif args[0] == 'stop':
                running.discard(args[1])
            elif args[:2] == ['rm', '-f']:
                containers.pop(args[2], None)
                running.discard(args[2])
            elif args[:2] == ['volume', 'ls']:
                out = volumes
            elif args[:3] == ['volume', 'rm', '-f']:
                self.assertRegex(args[3], r'\Acase-1_')
                if not any(f'volume={args[3]}' in filters for filters in containers.values()):
                    volumes.remove(args[3])
            return subprocess.CompletedProcess(argv, 0, '\n'.join(out).encode(), b'')

        said = io.StringIO()
        with unittest.mock.patch.object(self.batch.subprocess, 'run', docker), contextlib.redirect_stdout(said):
            result = rehearsal.run('image')
        return result, sorted([*containers, *volumes[:-1]]), said.getvalue()

    def test_teardown_removes_everything_whatever_the_evidence_does(self):
        self.assertEqual(self.torn_down()[:2], ('pass', []))
        for error in (subprocess.TimeoutExpired(['docker', 'cp'], 60), shutil.Error('No space left on device')):
            def evidence(error=error):
                raise error
            with self.subTest(error=error):
                result, left, said = self.torn_down(evidence)
                self.assertEqual((result, left), ('fail', []), said)
                self.assertIn('FAILED: evidence', said)

        def stopped(*_args):
            raise SystemExit(143)
        for interrupted in ({'case': stopped}, {'evidence': stopped}):
            removed = []
            with self.subTest(interrupted=interrupted), self.assertRaises(SystemExit):
                self.torn_down(fault=lambda args: removed.append(args) if 'rm' in args else None, **interrupted)
            self.assertIn(['volume', 'rm', '-f', 'case-1_city-home'], removed)

    def test_an_interrupt_during_teardown_waits_until_everything_is_removed(self):
        def stop(*_args):
            raise SystemExit(143)
        removed = []

        def fault(args):
            if 'rm' in args:
                removed.append(args)
                if len(removed) == 1:
                    os.kill(os.getpid(), signal.SIGTERM)
        before = signal.signal(signal.SIGTERM, stop)
        try:
            with self.assertRaises(SystemExit):
                self.torn_down(fault=fault)
        finally:
            signal.signal(signal.SIGTERM, before)
        self.assertEqual([args[-1] for args in removed],
                         ['snapshot-job', 'case-1-city-1', 'case-1_city-data', 'case-1_city-home'])

    def test_a_leftover_fails_the_case_and_is_named_with_its_removal(self):
        for label, fault, words in (
            ('a container that stays', lambda args: args[:3] == ['rm', '-f', 'case-1-city-1'] and 'timeout',
             ['case-1-city-1', 'com.docker.compose.project=case-1', 'rm -f case-1-city-1']),
            ('a volume that stays', lambda args: args[:4] == ['volume', 'rm', '-f', 'case-1_city-home'] and 'failed',
             ["volumes ['case-1_city-home']", 'volume rm case-1_city-home']),
            ('containers not listed', lambda args: args[0] == 'ps' and 'failed',
             ['are kept', 'ps -aq --filter label=com.docker.compose.project=case-1']),
            ('volumes not listed', lambda args: args[:2] == ['volume', 'ls'] and 'timeout',
             ['volumes unknown', 'volume rm case-1_city-data case-1_city-home']),
        ):
            with self.subTest(label):
                result, _left, said = self.torn_down(fault=fault)
                self.assertEqual(result, 'fail', said)
                for word in words:
                    self.assertIn(word, said)
        # One removal that does not answer leaves the others to be tried.
        _result, left, _said = self.torn_down(fault=lambda args: args[:3] == ['rm', '-f', 'case-1-city-1'] and 'timeout')
        self.assertEqual(left, ['case-1-city-1', 'case-1_city-data', 'case-1_city-home'])

    def test_a_volume_goes_only_after_its_verified_snapshot(self):
        self.assertEqual(self.torn_down()[:2], ('pass', []))
        self.assertEqual([args[:2] for args in self.calls],
                         [['rm', '-f'], ['stop', 'case-1-city-1'], ['snapshot'], ['rm', '-f'],
                          ['volume', 'rm'], ['volume', 'rm']])
        for snapshot, why in (('fails', 'volume-snapshot.sh exit 1'), ('timeout', 'TimeoutExpired'),
                              ('wrong hash', 'city-home.tar.gz does not match'), ('another volume', 'other volumes')):
            with self.subTest(snapshot):
                result, left, said = self.torn_down(snapshot=snapshot)
                self.assertEqual((result, left), ('fail', ['case-1-city-1', 'case-1_city-data', 'case-1_city-home']))
                self.assertNotIn(['volume', 'rm'], [args[:2] for args in self.calls])
                for word in (why, "['case-1_city-data', 'case-1_city-home']", 'stop case-1-city-1 && bash',
                             'volume-snapshot.sh', '--project case-1 --archive-image image --archive-home',
                             'volume rm case-1_city-data case-1_city-home'):
                    self.assertIn(word, said)

    def test_a_stopped_benchmark_run_is_given_time_to_clean_up(self):
        program = self.temp / 'benchmark-run'
        program.write_text('''import os, signal, sys, time
from pathlib import Path
here = Path(__file__).parent
def stop(*_args):
    time.sleep(1)
    (here / 'restarted').touch()
    sys.exit(143)
signal.signal(signal.SIGTERM, signal.SIG_IGN if (here / 'deaf').exists() else stop)
(here / 'pid').write_text(str(os.getpid()))
time.sleep(60)
''')

        def interrupted(rehearsal):
            def stop(*_args):
                raise SystemExit(143)
            before = signal.signal(signal.SIGALRM, stop)
            try:
                signal.alarm(3)
                rehearsal.benchmark_run('collect', timeout=50)
            finally:
                signal.alarm(0)
                signal.signal(signal.SIGALRM, before)

        for label, call, raised in (
            ('the time limit', lambda r: r.benchmark_run('collect', timeout=3), subprocess.TimeoutExpired),
            ('an interrupt', interrupted, SystemExit),
        ):
            with self.subTest(label), unittest.mock.patch.object(self.batch, 'BENCHMARK_RUN', program), \
                    contextlib.redirect_stdout(io.StringIO()), self.assertRaises(raised):
                (self.temp / 'restarted').unlink(missing_ok=True)
                call(self.rehearsal())
            self.assertTrue((self.temp / 'restarted').exists(), f'{label}: it was killed before it could clean up')
        # One that ignores the stop is killed, after the wait.
        (self.temp / 'deaf').touch()
        with unittest.mock.patch.object(self.batch, 'BENCHMARK_RUN', program), \
                unittest.mock.patch.object(self.batch, 'STOP_SECONDS', 1), \
                contextlib.redirect_stdout(io.StringIO()) as said, self.assertRaises(subprocess.TimeoutExpired):
            self.rehearsal().benchmark_run('collect', timeout=3)
        self.assertIn('killed benchmark-run collect', said.getvalue())
        with self.assertRaises(ProcessLookupError):
            os.kill(int((self.temp / 'pid').read_text()), 0)

    def test_a_built_image_is_checked_before_anything_is_replaced_or_launched(self):
        image = 'sha256:' + 'a' * 64
        for start, extra in (('start_factory', ()), ('start_installed', ('worker',)), ('start_with_login', ('token',))):
            rehearsal, calls = self.rehearsal(profile='composer-pilot-v2'), []

            def docker(*args, **_kwargs):
                calls.append(args[:2])
                return json.dumps({'io.gascity.source-commit': 'c0ffee'} if args[0] == 'image'
                                  else {'name': 'auto-pilot-v1'})

            rehearsal.docker = docker
            with self.subTest(start=start), contextlib.redirect_stdout(io.StringIO()) as said, \
                    unittest.mock.patch.object(self.batch.subprocess, 'run', side_effect=AssertionError('started')), \
                    self.assertRaisesRegex(self.batch.Failure, 'does not run composer-pilot-v2'):
                getattr(rehearsal, start)(image, *extra)
            self.assertEqual(calls, [('image', 'inspect'), ('run', '--rm')])
            self.assertIn(f'image {image}, built from commit c0ffee', said.getvalue())

    def test_the_copied_solutions_have_the_same_modes_under_any_umask(self):
        before = os.umask(0o077)
        try:
            self.batch.stockroom_solutions(self.temp / 'stockroom')
        finally:
            os.umask(before)
        paths = [self.temp / 'stockroom', *(self.temp / 'stockroom').rglob('*')]
        self.assertEqual({(path.is_dir(), path.stat().st_mode & 0o777) for path in paths},
                         {(True, 0o755), (False, 0o644)})

    def test_the_retry_check_reads_the_pack_that_the_bead_names(self):
        verdicts = [('B1', 'red', 1, 'quality', 'red:already-satisfied'), ('B1', 'red', 2, 'pass', 'red:pass')]
        run = self.batch.RUN

        def row(iteration, check, named=f'{run}/packs/B1.test-author.json'):
            previous = {'previous_attempt': {'check': check}} if check else {}
            return {'key': f'B1/red/{iteration}', 'description': f'Read {named}.', 'pack': named and previous or None}

        first = {**row(1, None), 'pack': {'role': 'test-author'}}
        second = {**row(2, 'red:already-satisfied'), 'pack': {'previous_attempt': {'check': 'red:already-satisfied'}}}
        rehearsal = self.rehearsal()
        rehearsal.worker = lambda event: [first, second]
        rehearsal.stockroom_retries(verdicts)
        for label, bad in (('the retry pack names no failure', {**second, 'pack': {'role': 'test-author'}}),
                           ('the bead names no pack', {**second, 'description': 'Read it.', 'pack': None}),
                           ('the bead names another pack', {**second, 'description': f'{run}/packs/B1.implementer.json'})):
            rehearsal.worker = lambda event, bad=bad: [first, bad]
            with self.subTest(label), self.assertRaises(self.batch.Failure):
                rehearsal.stockroom_retries(verdicts)

    def refused_only_by(self, reason, check):
        """check() fails for this reason, and passes once the guard that gives it is switched off and no other."""
        require = self.batch.require
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(self.batch.Failure, reason):
                check()
            with unittest.mock.patch.object(self.batch, 'require', lambda condition, why: (
                    None if re.search(reason, why) else require(condition, why))):
                check()

    def test_what_every_stockroom_worker_received_is_checked(self):
        run = self.batch.RUN
        rows = []
        for key, role, files, rule in (
            ('B1/red/1', 'test-author', ['internal/cli/nonzero_test.go'], 'use the package name of the directory your file goes in'),
            ('B1/green/1', 'implementer', ['internal/cli/args.go', 'internal/cli/cli.go'],
             '`may_edit` lists the only files you may change or create'),
        ):
            rows.append({'key': key, 'prompt': rule, 'context': '', 'title': key, 'shown': 'catalog-batch-1',
                         'description': f'Read {run}/packs/B1.{role}.json. Work only in {run}/{key[:-2]}.',
                         'pack': {'bead_id': 'B1', 'role': role, 'may_edit': files}})
        rows.append({**rows[1], 'key': 'B1/green/2'})
        rehearsal = self.rehearsal()
        rehearsal.verdicts = lambda: [('B1', 'red', 1), ('B1', 'green', 1), ('B1', 'green', 2)]

        def check(received=rows, package='package cli'):
            rehearsal.x, rehearsal.worker = lambda *_args: package, lambda _event: received
            rehearsal.stockroom_received('base')

        check()
        pack = rows[1]['pack']
        for index, label, changed, reason in (
            (index, *fault) for index in (1, 2) for fault in (  # The first attempt, and the retry.
                ('no such attempt', {'key': 'B1/green/3'}, 'not one worker for each attempt'),
                ('no rule', {'prompt': 'Write code.'}, 'was not told'),
                ('another tree', {'description': rows[1]['description'].replace('B1/green', 'B2/green')}, 'names another pack or tree'),
                ('another pack', {'description': rows[1]['description'].replace('B1.impl', 'B2.impl')}, 'names another pack or tree'),
                ("another bead's pack", {'pack': {**pack, 'bead_id': 'B2'}}, 'for another bead, role or files'),
                ("the other role's pack", {'pack': {**pack, 'role': 'test-author'}}, 'for another bead, role or files'),
                ('another file', {'pack': {**pack, 'may_edit': ['main.go']}}, 'for another bead, role or files'),
                ('Catalog in the pack', {'pack': {**pack, 'note': 'as in Catalog'}}, 'was told of Catalog'),
                ('package main in the pack', {'pack': {**pack, 'note': 'package main'}}, 'was told of Catalog'),
                ('Catalog in the bead', {'title': 'catalog B1'}, 'was told of Catalog'),
                ('Catalog in what gc shows', {'shown': 'catalog-batch-1: Catalog'}, 'more of Catalog than the name'),
            )):
            with self.subTest(label, key=rows[index]['key']):
                received = [*rows[:index], {**rows[index], **changed}, *rows[index + 1:]]
                self.refused_only_by(reason, lambda received=received: check(received))
        with self.subTest('the retry is missing'):
            self.refused_only_by('not one worker for each attempt', lambda: check(rows[:2]))
        with self.subTest('another package'):
            self.refused_only_by('is not in package cli', lambda: check(package='package main'))

    def test_each_task_gets_its_own_solutions(self):
        self.batch.stockroom_solutions(self.temp / 'stockroom')
        names = {path.relative_to(self.temp / 'stockroom').as_posix() for path in (self.temp / 'stockroom').glob('*/*/*')}
        both = {f'{task}/{bead}/{stage}' for task, beads in (('D1', 1), ('D7', 3), ('D8', 4))
                for bead in (f'B{number}' for number in range(1, beads + 1)) for stage in ('red', 'green')}
        faults = {f"{expected.get('task', 'D1')}/{key.rpartition('/')[0].partition('/')[0]}/{action.removeprefix('solution:')}"
                  for expected in self.batch.STOCKROOM_CASES.values() for key, action in expected['script'].items()
                  if action.startswith('solution:')}
        self.assertEqual(names, both | faults)
        ledger = 'internal/ledger/ledger.go'
        good, bad = ((self.temp / 'stockroom/D8/B3' / name / ledger).read_text() for name in ('green', 'green-commit-says-nothing'))
        self.assertIn('\treturn l.Abort(line)\n', bad)
        self.assertNotIn('return l.Abort(line)', good)

    def test_every_guard_of_the_pack_check_refuses_its_own_fault(self):
        """Real packs of D7's reference chain, rendered as a launch renders them, with a second try of B2's code."""
        chain = load(ROOT / 'infra/tests/test_bead_judge.py', 'judge_tests').StockroomChain(self.temp / 'D7.git', 'D7')
        batch, git = self.batch, chain.repo.git
        rehearsal, rows = self.rehearsal('installed-stockroom-d7'), {'launch': [], 'received': [], 'verdict': []}
        rejected = chain.beads['B1'][1]  # Any commit that is not the tip at the second try.
        for bead, (parent, red, green) in chain.beads.items():
            for stage, start, commit in (('red', parent, red), ('green', red, green)):
                output = self.temp / f'{bead}-{stage}.json'
                subprocess.run([sys.executable, '-B', str(ROOT / 'infra/planner/commit_packs.py'), '--run-mode', '--repo',
                                str(chain.repo.path), '--commit', start, '--bead', bead, '--role', batch.ROLES[stage],
                                '--run-id', 'r', '--spec', str(chain.spec), '--output', str(output), str(chain.plan)],
                               check=True, capture_output=True)
                tries = [('quality', rejected), ('pass', commit)] if (bead, stage) == ('B2', 'green') else [('pass', commit)]
                for number, (result, judged) in enumerate(tries, 1):
                    same = {'bead': bead, 'stage': stage, 'iteration': number}
                    digest = hashlib.sha256(output.read_bytes()).hexdigest()
                    rows['launch'].append({**same, 'parent': start, 'pack_sha256': digest, 'attempt': f'{bead}-{stage}-{number}'})
                    rows['received'].append({'key': f'{bead}/{stage}/{number}', 'pack_sha256': digest,
                                             'pack': json.loads(output.read_bytes())})
                    rows['verdict'].append({**same, 'class': result, 'commit': judged})
        clock = {'seconds': 7.0, 'before_tree': 1.0, 'render': 4.0}

        def check(sources=lambda commit, path, text: text, sha256=lambda path: Path(path).stem, times=None, **changed):
            now = {**rows, **changed}

            def x(*args):
                self.assertEqual(args[:3], ('git', '-C', '/factory/pilot'))
                text = git(*args[3:])
                return sources(*args[4].split(':'), text) if args[3] == 'show' else text

            rehearsal.x, rehearsal.sha256 = x, sha256
            rehearsal.ledger, rehearsal.worker = lambda kind: now[kind], lambda event: now[event]
            rehearsal.stage_log = lambda _event: times or [{'attempt': row['attempt'], **clock} for row in rows['launch']]
            rehearsal.stockroom_packs(chain.base)

        with contextlib.redirect_stdout(io.StringIO()) as said:
            check()
        self.assertIn('the slowest prepare took 7.0 s, 1.0 s of it before the tree was made and 4.0 s for the pack', said.getvalue())

        def replaced(kind, index, **fields):
            return {kind: [{**row, **fields} if number == index % len(rows[kind]) else row for number, row in enumerate(rows[kind])]}

        def with_pack(change, index=-1):
            pack = json.loads(json.dumps(rows['received'][index]['pack']))
            change(pack)
            return replaced('received', index, pack=pack)

        def excerpt(change, symbol):
            """One excerpt of the last implementer's pack changed. The accepted test is the whole file, without a symbol."""
            return with_pack(lambda pack: change(next(item for item in pack['excerpts'] if item['symbol'] == symbol)))

        def first_line(item):
            start = item['lines'].split('-')[0]
            item.update(lines=f'{start}-{start}', text=item['text'].splitlines(keepends=True)[0])

        def interface(change, start='type Totals'):
            return with_pack(lambda pack: change(next(
                item for item in pack['interfaces']['available'] if item['declaration'].startswith(start))))

        def omit(pack, named):
            item = pack['excerpts'].pop()
            pack['omitted'] += [f"{item['path']}: {item['symbol'] or 'whole file'}"] if named else []

        def otherwise(commit, path, text):
            """B1's accepted commit with one declaration in another form. It is not the tip of any launch that shows it."""
            return text.replace('func NewTotals() *', 'func NewTotals()  *') if commit == chain.beads['B1'][2] else text

        second = [row['key'] for row in rows['received']].index('B2/green/2')
        old = rows['launch'][-2]['parent']
        slow = [{'attempt': row['attempt'], **clock} for row in rows['launch']]
        parent, code = 'was not rendered from the last accepted commit', 'does not hold exactly the code its bead reads'
        declared = 'does not show exactly what earlier beads declared'
        for label, changed, reason in (
            ('one pack is missing', {'received': rows['received'][:-1]}, 'not one pack and verdict for each launch'),
            ("another attempt's verdict", replaced('verdict', -1, iteration=2), 'not one pack and verdict for each launch'),
            ('rendered from an older commit', with_pack(lambda pack: pack.update(parent_commit=old)), parent),
            ('launched from an older commit', replaced('launch', -1, parent=old), parent),
            ('the retry is rendered from the rejected commit', with_pack(lambda pack: pack.update(parent_commit=rejected), second), parent),
            ('the worker read other bytes', replaced('received', -1, pack_sha256='0' * 64), 'read other bytes than its launch recorded'),
            ('the retry read other bytes', replaced('received', second, pack_sha256='0' * 64), 'read other bytes than its launch recorded'),
            ('the kept copy was changed', {'sha256': lambda path: '0' * 64}, 'the copy of the pack of .* was changed'),
            ('no excerpts', with_pack(lambda pack: pack.update(excerpts=[])), code),
            ('an excerpt is gone', with_pack(lambda pack: omit(pack, False)), code),
            ('an excerpt is omitted by name', with_pack(lambda pack: omit(pack, True)), code),
            ('an omission of what it holds', with_pack(lambda pack: pack['omitted'].append('main.go: main')), code),
            ('the first line of the accepted test', excerpt(first_line, ''), code),
            ('the first line of a function', excerpt(first_line, 'runCommand'), code),
            ('another blob', excerpt(lambda item: item.update(blob='0' * 40), 'runCommand'), code),
            ('other text', excerpt(lambda item: item.update(text='func runCommand() {}\n'), 'runCommand'), code),
            ('no interface', with_pack(lambda pack: pack['interfaces']['available'].pop()), declared),
            ('an empty declaration', interface(lambda item: item.update(declaration='')), declared),
            ('a declaration without its field', interface(lambda item: item.update(declaration='type Totals struct {')), declared),
            ('the planned form as the real one', interface(lambda item: item.update(declaration=item.pop('planned_declaration'))), declared),
            ('silent about the difference', interface(lambda item: item.pop('planned_declaration')), declared),
            ('other lines', interface(lambda item: item.update(lines='1-3')), declared),
            ('declared otherwise when it was accepted', {'sources': otherwise}, declared),
            ('a launch without a time', {'times': slow[1:]}, 'not one time for each launch'),
            ('slow before the tree', {'times': [*slow[1:], {**slow[0], 'seconds': 29.0, 'before_tree': 20.0}]}, 'a prepare took 15 s or more'),
        ):
            with self.subTest(label):
                self.refused_only_by(reason, lambda changed=changed: check(**changed))
        for label, differs in (('nothing', {}), ('the type without its field', {'type Totals struct{}': 'type Totals struct {'})):
            with self.subTest(expected=label), unittest.mock.patch.dict(batch.STOCKROOM_CASES[rehearsal.case], differs=differs):
                self.refused_only_by('the code differs from the plan elsewhere', check)

    def test_a_passing_run_needs_the_same_commits_every_command_and_every_oracle_case(self):
        batch = self.batch
        rows = [{'bead': bead, 'stage': stage, 'class': 'pass', 'commit': f'{bead}-{stage}',
                 **({'commands': batch.ALL_COMPARED} if stage == 'green' else {})}
                for bead in ('B1', 'B2', 'B3') for stage in batch.ROLES]
        failed = {'bead': 'B1', 'stage': 'red', 'class': 'quality', 'commit': 'bad'}
        fewer = [*rows[:3], {**rows[3], 'commands': {**batch.ALL_COMPARED, 'compared': 43}}, *rows[4:]]
        (self.temp / 'collect.1').mkdir()

        def check(ledger=rows, lineage=rows, passed=23, candidate='B3-green'):
            (self.temp / 'collect.1/lineage.out').write_text(json.dumps({'commits': lineage}))
            rehearsal = self.rehearsal('installed-stockroom-d7')
            rehearsal.stockroom_case = lambda _image: (
                {'directory': str(self.temp), 'launch': {'base': 'base'}},
                {'run': 'r', 'evidence': 'collect.1', 'candidate': 'B3-green'})
            rehearsal.ledger = lambda _kind: [failed, *ledger]
            rehearsal.benchmark_run = lambda *_args, **_kwargs: {
                'oracle': 'pass', 'verdict': {'passed': passed, 'total': 23, 'candidate': candidate}}
            rehearsal.stockroom_passes('image')

        with contextlib.redirect_stdout(io.StringIO()) as said:
            check()
        self.assertIn('the oracle passed 23 of 23 cases', said.getvalue())
        for label, changed, reason in (
            ('lineage judged another commit', {'lineage': [*rows[:-1], {**rows[-1], 'commit': 'other'}]}, 'judged other commits'),
            ('lineage compared fewer commands', {'lineage': fewer}, 'judged other commits'),
            ('a middle bead compared fewer commands', {'ledger': fewer, 'lineage': fewer}, 'not every command was compared'),
            ('a bead is missing', {'ledger': rows[:4], 'lineage': rows[:4]}, 'not every command was compared'),
            ('an oracle case failed', {'passed': 22}, 'the oracle:'),
            ('the oracle judged another candidate', {'candidate': 'B2-green'}, 'the oracle:'),
        ):
            with self.subTest(label):
                self.refused_only_by(reason, lambda changed=changed: check(**changed))

    def test_launch_txt_holds_what_launch_printed(self):
        printed = subprocess.CompletedProcess([], 0, b'Workflow bead: x\n{}\n\n', b'')
        rehearsal = self.rehearsal()
        rehearsal.container = 'none'
        with unittest.mock.patch.object(self.batch.subprocess, 'run', return_value=printed):
            status, out, _err = rehearsal.pilot_run('launch', 'r', tee=self.temp / 'launch.txt')
        self.assertEqual((status, out), (0, 'Workflow bead: x\n{}'))
        self.assertEqual((self.temp / 'launch.txt').read_bytes(), printed.stdout)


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
                         for count in range(1, 9)}

    def test_one_formula_per_bead_count(self):
        self.assertEqual(sorted(path.name for path in (V2 / 'formulas').glob('catalog-batch-*')),
                         [f'catalog-batch-{count}.formula.toml' for count in range(1, 9)])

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

    def test_a_bead_has_the_same_steps_however_many_beads_the_batch_has(self):
        """Same gates, attempts, timeouts, routing and worker instructions, from 1 bead to 8."""
        scope, *steps = self.formulas[8]['steps']
        for count, document in self.formulas.items():
            with self.subTest(count=count):
                self.assertEqual(document['steps'][1:], steps[:2 * count])
                self.assertEqual(document['steps'][0], {**scope, 'needs': scope['needs'][:2 * count]})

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


class ReplayFormula(unittest.TestCase):
    def setUp(self):
        self.text = (V2 / 'formulas/catalog-replay.formula.toml').read_text()
        self.document = tomllib.loads(self.text)

    def test_it_is_one_green_step_in_its_own_scope(self):
        scope, green = self.document['steps']
        self.assertEqual((scope['id'], scope['needs'], scope['metadata']['gc.kind']), ('replay', ['green'], 'scope'))
        self.assertEqual((green['id'], green['needs']), ('green', []))
        self.assertEqual(set(self.document['vars']), {'run', 'plan_sha256', 'bead'})
        self.assertNotRegex(self.text, r'\bC[1-9]\b')

    def test_its_step_is_a_batch_green_step(self):
        """Same gate, attempts, role, tree, failure policy and worker instructions as in a batch."""
        batch = (V2 / 'formulas/catalog-batch-5.formula.toml').read_text().replace('{{bead_1}}', '{{bead}}')
        expected = next(step for step in tomllib.loads(batch)['steps'] if step['id'] == 'b1-green')
        expected.update(id='green', needs=[])
        expected['metadata']['gc.scope_ref'] = 'replay'
        self.assertEqual(self.document['steps'][1], expected)
        self.assertEqual(expected['check'], {'max_attempts': 2, 'check': {
            'mode': 'exec', 'path': '/opt/factory/pilot-gates/assets/pilot/check-batch', 'timeout': '168h'}})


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
            replay = copy / 'formulas/catalog-replay.formula.toml'
            replay.write_text(replay.read_text().replace('check-batch', 'check-green'))
            result = self.run_check(generator)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stderr, 'render-batch-formulas: not what the generator writes: '
                             'catalog-batch-6.formula.toml, catalog-batch-8.formula.toml, '
                             'catalog-batch-9.formula.toml, catalog-replay.formula.toml\n')
            self.assertEqual(subprocess.run([sys.executable, str(generator)]).returncode, 0)
            # Rewriting restores 1 to 8 and the replay; the stray file is left for a person to remove.
            (copy / 'formulas/catalog-batch-9.formula.toml').unlink()
            self.assertEqual(self.run_check(generator).returncode, 0)
            replay.unlink()
            result = self.run_check(generator)
            self.assertEqual((result.returncode, result.stderr), (1, 'render-batch-formulas: not what the generator '
                                                                     'writes: catalog-replay.formula.toml\n'))

    def test_usage(self):
        with contextlib.redirect_stderr(io.StringIO()):
            result = subprocess.run([sys.executable, str(GENERATOR), '--help'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)


if __name__ == '__main__':
    unittest.main()
