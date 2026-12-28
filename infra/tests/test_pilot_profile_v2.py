"""The v2 profile, its validator and the generated batch formulas. No Docker and no Gas City.

    python3 -m unittest infra/tests/test_pilot_profile_v2.py
"""
import contextlib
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
GENERATOR = V2 / 'render-batch-formulas.py'
GUARD = '/opt/factory/pilot-workflow/cursor-guard'
CONFIG = '''
[workspace]
max_active_sessions = 2
[orders]
skip = ["mol-dog-stale-db"]
{daemon}
[[agent]]
name = "cursor-smoke"
max_active_sessions = 0
[[agent]]
name = "pilot-test-author"
description = "Write only the test"
provider = "cursor"
work_dir = "/factory/pilot-seats/test-author"
wake_mode = "fresh"
sleep_after_idle = "2m"
prompt_template = "{city}/agents/pilot-test-author/prompt.md"
[agent.option_defaults]
model = "composer-2.5"
[[agent]]
name = "pilot-implementer"
provider = "cursor"
work_dir = "/factory/pilot-seats/implementer"
wake_mode = "fresh"
prompt_template = "{city}/agents/pilot-implementer/prompt.md"
[agent.option_defaults]
model = "composer-2.5"
'''
PROVIDER = {'ok': True, 'name': 'cursor', 'builtin_ancestor': 'cursor', 'resolved': {
    'command': GUARD, 'args': ['-f', '--trust'], 'env': None, 'resume_command': '', 'permission_modes': None,
    'option_defaults': {'mcp_approval': 'prompt', 'model': 'composer-2.5'}}}


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Validator(unittest.TestCase):
    """Each rejection is paired with the accepted control in test_accepts_the_checked_in_profile."""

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
        self.profile = json.loads(PROFILE.read_text())
        self.validator.REVISION.write_text(self.profile['superpowers_revision'] + '\n')
        self.daemon = ''
        self.config = CONFIG
        self.provider = json.loads(json.dumps(PROVIDER))
        self.validator.gc_output = self.gc_output
        (self.root / 'city').mkdir()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root / 'city')

    def gc_output(self, *args):
        if args == ('config', 'show'):
            return self.config.format(city=self.root / 'city', daemon=self.daemon)
        self.assertEqual(args, ('config', 'explain', '--provider', self.profile['provider']['name'], '--json'))
        return json.dumps(self.provider)

    def validate(self, raw=None):
        self.validator.PROFILE.write_bytes(json.dumps(self.profile).encode() if raw is None else raw)
        return self.validator.validate()

    def refused(self, reason):
        with self.assertRaises(ValueError) as caught:
            self.validate()
        self.assertEqual(str(caught.exception), reason)

    def formula(self, name, old, new):
        path = self.root / 'pack/formulas' / f'{name}.formula.toml'
        text = path.read_text()
        self.assertIn(old, text)
        path.write_text(text.replace(old, new))

    def test_accepts_the_checked_in_profile(self):
        raw = PROFILE.read_bytes()
        identity = self.validate(raw)
        self.assertEqual(identity['profile'], 'composer-pilot-v2')
        self.assertEqual(identity['profile_schema_version'], 2)
        self.assertEqual(identity['provider'], 'cursor')
        self.assertEqual(identity['requested_model'], 'composer-2.5')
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

    def test_rejects_an_installed_formula_the_validator_does_not_name(self):
        formulas = self.root / 'pack/formulas'
        replay = formulas / 'catalog-replay.formula.toml'
        for name in ('catalog-replay-2.formula.toml', 'catalog-batch-9.formula.toml', 'other.formula.toml', 'notes'):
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
        self.provider['resolved']['command'] = '/opt/cursor-agent/cursor-agent'
        self.refused('profile/config mismatch: provider ancestry and executable')
        self.provider = json.loads(json.dumps(PROVIDER))
        self.provider['resolved']['env'] = {'CURSOR_API_KEY': 'x'}
        self.refused('profile/config mismatch: provider launch overrides')

    def test_reads_the_provider_name_from_the_profile(self):
        """A profile for another CLI is checked against that provider, not against Cursor."""
        self.profile['provider'].update(name='claude', builtin_ancestor='claude',
                                        command='/opt/factory/pilot-workflow/claude-guard')
        self.provider.update(name='claude', builtin_ancestor='claude')
        self.provider['resolved']['command'] = '/opt/factory/pilot-workflow/claude-guard'
        # The checked-in roles still name Cursor, so validation gets past the provider and stops there.
        self.refused('profile/config mismatch: pilot-test-author routing')

    def use_model(self, model):
        """Name one model everywhere, so only the rule about model names can refuse it."""
        self.profile = json.loads(PROFILE.read_text().replace('"model": "composer-2.5"', f'"model": {json.dumps(model)}'))
        self.profile['planner']['model'] = 'composer-2.5'
        self.provider['resolved']['option_defaults']['model'] = model
        self.config = CONFIG.replace('model = "composer-2.5"', f'model = {json.dumps(model)}')

    def test_rejects_a_fast_or_empty_model(self):
        self.use_model('composer-fast-2.6')  # control: another name, set the same way, is accepted
        self.assertEqual(self.validate()['requested_model'], 'composer-fast-2.6')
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
            # Rewriting restores 5 to 8 and the replay; the stray file is left for a person to remove.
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
