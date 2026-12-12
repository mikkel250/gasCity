#!/usr/bin/env python3
import base64
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / 'infra/option-c/config-pair.py'

spec = importlib.util.spec_from_file_location('option_c_config_pair', SCRIPT)
pair = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(pair)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def meta_for(path: Path) -> dict:
    st = path.lstat()
    return dict(
        uid=st.st_uid,
        gid=st.st_gid,
        mode=stat.S_IMODE(st.st_mode),
        mtime_ns=st.st_mtime_ns,
    )


class CityFixture:
    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix='gc-option-c-city-'))
        self.city = self.root / 'city'
        self._write_runtime(suspended=True)

    def _write_runtime(self, suspended: bool):
        boot = self.city / '.gc/factory-bootstrap-complete'
        boot.parent.mkdir(parents=True, exist_ok=True)
        boot.write_bytes(b'')
        suspend = self.city / '.gc/runtime/suspension-state.json'
        suspend.parent.mkdir(parents=True, exist_ok=True)
        suspend.write_text(json.dumps({'city': {'suspended': suspended}}))

    def write(self, rel: str, content: bytes, mode=0o644):
        path = self.city / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        os.chmod(path, mode)
        os.utime(path, ns=(1_000_000_000, 1_000_000_000))

    def snapshot_unchanged(self) -> dict[str, str]:
        out = {}
        for rel in pair.UNCHANGED_GUARD:
            path = self.city / rel
            if path.is_file():
                out[rel] = sha(path.read_bytes())
        return out

    def build_preimage(self):
        self.write('city.toml', b'name = "first-factory"\n', 0o600)
        self.write('agents/pilot-test-author/agent.toml', b'role = "test"\n')
        self.write('agents/pilot-implementer/agent.toml', b'role = "impl"\n')
        for rel in pair.MANAGED:
            self.write(rel, pair.GUARDED_MATERIAL[rel])

    def manual_backup(self) -> dict:
        live = {rel: pair.read_entry(self.city, rel) for rel in pair.MANAGED}
        files = {rel: pair.encode_entry(live[rel]) for rel in pair.MANAGED}
        return {
            'version': pair.BACKUP_VERSION,
            'kind': 'option-c',
            'files': files,
            'post': pair.post_profile(live),
            'unchanged': self.snapshot_unchanged(),
        }

    def run(self, action: str, backup: dict | None = None, fail_after: str | None = None):
        env = os.environ.copy()
        env['GC_CONFIG_PAIR_CITY'] = str(self.city)
        if fail_after is not None:
            env['GC_CONFIG_PAIR_FAIL_AFTER'] = fail_after
        else:
            env.pop('GC_CONFIG_PAIR_FAIL_AFTER', None)
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), action],
            input=None if backup is None else json.dumps(backup),
            text=True,
            capture_output=True,
            env=env,
        )
        return proc

    def cleanup(self):
        import shutil
        shutil.rmtree(self.root, ignore_errors=True)


class OptionCConfigPairTests(unittest.TestCase):
    def setUp(self):
        self.fix = CityFixture()

    def tearDown(self):
        self.fix.cleanup()

    def test_install_and_rollback_restore_bytes_metadata_and_presence(self):
        self.fix.build_preimage()
        pre_paths = {rel: (self.fix.city / rel).read_bytes() for rel in pair.MANAGED if (self.fix.city / rel).is_file()}
        pre_meta = {rel: meta_for(self.fix.city / rel) for rel in pre_paths}
        backup = self.fix.manual_backup()

        proc = self.fix.run('install', backup)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for rel in pair.FORMULA_PATHS:
            self.assertFalse((self.fix.city / rel).exists())
        self.assertIn(b'[imports.pilot-gates]', (self.fix.city / 'pack.toml').read_bytes())

        proc = self.fix.run('rollback', backup)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for rel, content in pre_paths.items():
            path = self.fix.city / rel
            self.assertTrue(path.is_file())
            self.assertEqual(path.read_bytes(), content)
            self.assertEqual(meta_for(path), pre_meta[rel])
        for rel in pair.MANAGED:
            if rel not in pre_paths:
                self.assertFalse((self.fix.city / rel).exists())

    def test_verify_actions_are_no_write(self):
        self.fix.build_preimage()
        backup = self.fix.manual_backup()
        guarded = {rel: (self.fix.city / rel).read_bytes() if (self.fix.city / rel).is_file() else None
                   for rel in pair.MANAGED}
        proc = self.fix.run('verify-guarded', backup)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        after_guarded = {rel: (self.fix.city / rel).read_bytes() if (self.fix.city / rel).is_file() else None
                         for rel in pair.MANAGED}
        self.assertEqual(guarded, after_guarded)

        self.fix.run('install', backup)
        migrated = {rel: (self.fix.city / rel).read_bytes() if (self.fix.city / rel).is_file() else None
                    for rel in pair.MANAGED}
        proc = self.fix.run('verify-migrated', backup)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        after_migrated = {rel: (self.fix.city / rel).read_bytes() if (self.fix.city / rel).is_file() else None
                          for rel in pair.MANAGED}
        self.assertEqual(migrated, after_migrated)

    def test_refuses_when_not_suspended_or_city_drift(self):
        self.fix.build_preimage()
        backup = self.fix.manual_backup()
        (self.fix.city / '.gc/runtime/suspension-state.json').write_text(
            json.dumps({'city': {'suspended': False}}))
        proc = self.fix.run('install', backup)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('not suspended', proc.stderr.lower())
        self.assertEqual((self.fix.city / 'pack.toml').read_bytes(), pair.GUARDED_MATERIAL[pair.PACK_PATH])

        self.fix._write_runtime(suspended=True)
        self.fix.write('city.toml', b'name = "drift"\n', 0o600)
        proc = self.fix.run('install', backup)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('unchanged', proc.stderr.lower())

    def test_refuses_missing_formula_conflicting_import_and_symlink(self):
        self.fix.build_preimage()
        backup = self.fix.manual_backup()
        (self.fix.city / 'formulas/catalog-cli.formula.toml').unlink()
        proc = self.fix.run('install', backup)
        self.assertNotEqual(proc.returncode, 0)

        self.fix.build_preimage()
        backup = self.fix.manual_backup()
        self.fix.write(
            'pack.toml',
            pair.GUARDED_MATERIAL[pair.PACK_PATH] + b'\n[imports.pilot-gates]\nsource = "/other"\n',
        )
        proc = self.fix.run('install', backup)
        self.assertNotEqual(proc.returncode, 0)

        self.fix.build_preimage()
        backup = self.fix.manual_backup()
        target = self.fix.city / 'pack.toml'
        orig = target.read_bytes()
        target.unlink()
        target.symlink_to('pack.toml.real')
        (self.fix.city / 'pack.toml.real').write_bytes(orig)
        proc = self.fix.run('install', backup)
        self.assertNotEqual(proc.returncode, 0)

    def test_interrupt_and_recover_at_each_write_boundary(self):
        self.fix.build_preimage()
        backup = self.fix.manual_backup()
        pre_snap = {
            rel: (None if not (self.fix.city / rel).is_file() else (self.fix.city / rel).read_bytes())
            for rel in pair.MANAGED
        }
        for step in pair.INSTALL_STEPS:
            self.fix.build_preimage()
            backup = self.fix.manual_backup()
            proc = self.fix.run('install', backup, fail_after=step)
            self.assertNotEqual(proc.returncode, 0, msg=step)
            proc = self.fix.run('recover', backup)
            self.assertEqual(proc.returncode, 0, msg=step)
            for rel in pair.MANAGED:
                path = self.fix.city / rel
                if pre_snap[rel] is None:
                    self.assertFalse(path.exists(), rel)
                else:
                    self.assertEqual(path.read_bytes(), pre_snap[rel], rel)

    def test_recover_refuses_unrecognized_drift(self):
        self.fix.build_preimage()
        backup = self.fix.manual_backup()
        self.fix.run('install', backup, fail_after=pair.INSTALL_STEPS[0])
        path = self.fix.city / 'agents/pilot-test-author/prompt.md'
        path.write_bytes(path.read_bytes() + b'\n# drift\n')
        proc = self.fix.run('recover', backup)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('drift', proc.stderr.lower())

    def test_rollback_and_recover_refuse_drift_on_untouched_prompt_after_interrupt(self):
        self.fix.build_preimage()
        backup = self.fix.manual_backup()
        self.fix.run('install', backup, fail_after=pair.PACK_PATH)
        path = self.fix.city / 'agents/pilot-implementer/prompt.md'
        edited = path.read_bytes() + b'\n# operator mark\n'
        path.write_bytes(edited)
        for action in ('recover', 'rollback'):
            proc = self.fix.run(action, backup)
            self.assertNotEqual(proc.returncode, 0, action)
            self.assertIn('drift', proc.stderr.lower())
            self.assertEqual(path.read_bytes(), edited, action)

    def test_backup_rejects_edited_formula(self):
        self.fix.build_preimage()
        path = self.fix.city / 'formulas/catalog-whitespace.formula.toml'
        path.write_bytes(path.read_bytes() + b'\n# edited\n')
        proc = self.fix.run('backup')
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('preimage', proc.stderr.lower())

    def test_reviewed_guarded_test_author_digest(self):
        content = pair.GUARDED_MATERIAL['agents/pilot-test-author/prompt.md']
        self.assertEqual(
            sha(content),
            '0174d0fa52a9812af54c3fa8e4e5efb304f9e3d21643710ba4990b7c58a43905',
        )

    def test_reviewed_installed_pack_digest(self):
        content = pair.GUARDED_MATERIAL[pair.PACK_PATH]
        self.assertEqual(
            sha(content),
            '4474a298b67cc2c41585e9d86df5128f1c787edb315dc1a7a89284113ccf58ae',
        )

    def test_verify_commands_do_not_create_lock(self):
        self.fix.build_preimage()
        backup = self.fix.manual_backup()
        lock = self.fix.city / '.gc/runtime/option-c-pair.lock'
        self.assertFalse(lock.exists())
        proc = self.fix.run('verify-guarded', backup)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(lock.exists())
        self.fix.run('install', backup)
        lock.unlink(missing_ok=True)
        proc = self.fix.run('verify-migrated', backup)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(lock.exists())

    def test_interrupted_rollback_reports_direction_and_recovers(self):
        self.fix.build_preimage()
        backup = self.fix.manual_backup()
        self.assertEqual(self.fix.run('install', backup).returncode, 0)
        step = 'formulas/catalog-cli.formula.toml'
        proc = self.fix.run('rollback', backup, fail_after=step)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('rollback interrupted', proc.stderr.lower())
        self.assertNotIn('install interrupted', proc.stderr.lower())
        proc = self.fix.run('recover', backup)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        proc = self.fix.run('verify-guarded', backup)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_verify_guarded_requires_suspension(self):
        self.fix.build_preimage()
        backup = self.fix.manual_backup()
        (self.fix.city / '.gc/runtime/suspension-state.json').write_text(
            json.dumps({'city': {'suspended': False}}))
        proc = self.fix.run('verify-guarded', backup)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('not suspended', proc.stderr.lower())

    def test_verify_migrated_rejects_metadata_drift(self):
        self.fix.build_preimage()
        backup = self.fix.manual_backup()
        self.assertEqual(self.fix.run('install', backup).returncode, 0)
        path = self.fix.city / 'agents/pilot-test-author/prompt.md'
        os.chmod(path, 0o600)
        proc = self.fix.run('verify-migrated', backup)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('metadata', proc.stderr.lower())

    def test_bad_backup_refuses_without_mutation(self):
        self.fix.build_preimage()
        backup = self.fix.manual_backup()
        backup['files']['pack.toml']['sha256'] = '0' * 64
        before = (self.fix.city / 'pack.toml').read_bytes()
        proc = self.fix.run('install', backup)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual((self.fix.city / 'pack.toml').read_bytes(), before)

    def run_in_process(self, action, backup):
        with patch.dict(os.environ, {'GC_CONFIG_PAIR_CITY': str(self.fix.city)}), \
             patch('sys.stdin', io.StringIO(json.dumps(backup))), \
             contextlib.redirect_stdout(io.StringIO()):
            pair.main(action)

    def interrupt_mutation(self, action, backup, target, timing, *, operation='replace'):
        replace, unlink, sync_dir = os.replace, Path.unlink, pair.sync_dir
        mutated = False

        def fault(kind, path, perform):
            nonlocal mutated
            if kind != operation or path != target:
                return perform()
            if timing == 'before':
                raise OSError('simulated interruption')
            perform()
            mutated = True
            if timing == 'after':
                raise OSError('simulated interruption')

        def sync(path):
            if mutated and path == target.parent and timing == 'sync':
                raise OSError('simulated interruption during directory sync')
            sync_dir(path)

        with patch.object(pair.os, 'replace', lambda src, dest: fault('replace', dest, lambda: replace(src, dest))), \
             patch.object(Path, 'unlink', lambda path, **kw: fault('unlink', path, lambda: unlink(path, **kw))), \
             patch.object(pair, 'sync_dir', sync), self.assertRaisesRegex(OSError, 'simulated interruption'):
            self.run_in_process(action, backup)

    def assert_recovery(self, backup):
        self.run_in_process('recover', backup)
        for rel, spec in backup['files'].items():
            path = self.fix.city / rel
            if spec['present']:
                self.assertTrue(path.is_file(), rel)
                self.assertEqual(path.read_bytes(), base64.b64decode(spec['content']), rel)
            else:
                self.assertFalse(path.exists(), rel)
        self.assertFalse(pair.interruption_path(self.fix.city).exists())
        with patch.object(pair, 'atomic_write', side_effect=AssertionError('recovery wrote again')), \
             patch.object(pair, 'remove_file', side_effect=AssertionError('recovery removed a file again')):
            self.run_in_process('recover', backup)

    def test_recover_from_install_and_rollback_at_each_managed_mutation(self):
        for action in ('install', 'rollback'):
            for rel in pair.INSTALL_STEPS:
                for timing in ('before', 'after', 'sync'):
                    with self.subTest(action=action, path=rel, timing=timing):
                        self.fix.build_preimage()
                        backup = self.fix.manual_backup()
                        if action == 'rollback':
                            self.run_in_process('install', backup)
                        operation = 'unlink' if action == 'install' and rel in pair.FORMULA_PATHS else 'replace'
                        self.interrupt_mutation(action, backup, self.fix.city / rel, timing, operation=operation)
                        self.assertTrue(pair.interruption_path(self.fix.city).is_file())
                        self.assert_recovery(backup)

    def test_recover_after_recovery_itself_is_interrupted(self):
        for count, rel in enumerate(pair.INSTALL_STEPS, start=1):
            for restore in reversed(pair.INSTALL_STEPS[:count]):
                for timing in ('before', 'after'):
                    with self.subTest(starting_prefix=count, restore=restore, timing=timing):
                        self.fix.build_preimage()
                        backup = self.fix.manual_backup()
                        operation = 'unlink' if rel in pair.FORMULA_PATHS else 'replace'
                        self.interrupt_mutation('install', backup, self.fix.city / rel, 'after', operation=operation)
                        self.interrupt_mutation('recover', backup, self.fix.city / restore, timing)
                        self.assert_recovery(backup)

    def test_recover_across_intent_publication_and_removal(self):
        intent = pair.interruption_path(self.fix.city)
        for action in ('install', 'rollback'):
            for operation in ('replace', 'unlink'):
                for timing in ('before', 'after', 'sync'):
                    with self.subTest(action=action, operation=operation, timing=timing):
                        self.fix.build_preimage()
                        backup = self.fix.manual_backup()
                        if action == 'rollback':
                            self.run_in_process('install', backup)
                        self.interrupt_mutation(action, backup, intent, timing, operation=operation)
                        is_migrated = (action == 'rollback') if operation == 'replace' else (action == 'install')
                        expected = 'verify-migrated' if is_migrated else 'verify-guarded'
                        proc = self.fix.run(expected, backup)
                        if intent.exists():
                            self.assertNotEqual(proc.returncode, 0)
                            self.assertIn('pending migration intent', proc.stderr)
                            self.assert_recovery(backup)
                        else:
                            self.assertEqual(proc.returncode, 0, proc.stderr)
                            if expected == 'verify-migrated':
                                self.run_in_process('rollback', backup)

    def test_partial_backup_cannot_skip_guard(self):
        self.fix.build_preimage()
        backup = self.fix.manual_backup()
        del backup['unchanged']['city.toml']
        self.fix.write('city.toml', b'name = "changed"\n', 0o600)
        before = self.fix.manual_backup()
        proc = self.fix.run('install', backup)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(self.fix.manual_backup(), before)

    def test_dangling_retired_formula_is_drift(self):
        self.fix.build_preimage()
        backup = self.fix.manual_backup()
        self.assertEqual(self.fix.run('install', backup).returncode, 0)
        target = self.fix.city / pair.FORMULA_PATHS[0]
        target.symlink_to('missing-formula')
        for action in ('verify-migrated', 'rollback', 'recover'):
            with self.subTest(action=action):
                self.assertNotEqual(self.fix.run(action, backup).returncode, 0)
                self.assertTrue(target.is_symlink())

    def test_invalid_backup_layout_and_unreviewed_content_refuse(self):
        self.fix.build_preimage()
        backup = self.fix.manual_backup()
        before = pair.snapshot(self.fix.city, pair.MANAGED)
        wrong_post = json.loads(json.dumps(backup))
        wrong_post['post'][pair.PACK_PATH]['meta']['mode'] = 0o600
        wrong_files = json.loads(json.dumps(backup))
        wrong_files['files'][pair.PROMPT_PATHS[0]].update(content='eA==', sha256=sha(b'x'))
        for bad in (wrong_post, wrong_files):
            proc = self.fix.run('install', bad)
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual(pair.snapshot(self.fix.city, pair.MANAGED), before)
            self.assertFalse(pair.interruption_path(self.fix.city).exists())

    def test_parent_symlink_cannot_substitute_matching_directory(self):
        self.fix.build_preimage()
        backup = self.fix.manual_backup()
        formulas = self.fix.city / 'formulas'
        formulas.rename(formulas.with_name('other-formulas'))
        formulas.symlink_to('other-formulas', target_is_directory=True)
        for action in ('backup', 'verify-guarded', 'install'):
            with self.subTest(action=action):
                proc = self.fix.run(action, None if action == 'backup' else backup)
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn('not a plain city directory: formulas', proc.stderr)
        self.assertEqual((self.fix.city / pair.PACK_PATH).read_bytes(), pair.GUARDED_PACK)

    def run_main(self, action, backup, stdout):
        with patch.dict(os.environ, {'GC_CONFIG_PAIR_CITY': str(self.fix.city)}), \
             patch('sys.stdin', io.StringIO(json.dumps(backup))), \
             contextlib.redirect_stdout(stdout):
            pair.main(action)

    def test_noop_completion_syncs_intent_directory_before_reporting(self):
        self.fix.build_preimage()
        backup = self.fix.manual_backup()
        intent_dir = pair.interruption_path(self.fix.city).parent
        real_sync = pair.sync_dir

        def assert_noop(action, changed):
            before = pair.snapshot(self.fix.city, pair.MANAGED)
            calls = []

            def record(path):
                calls.append(path)
                real_sync(path)

            stdout = io.StringIO()
            with patch.object(pair, 'sync_dir', record), \
                 patch.object(pair, 'apply_sequence', side_effect=AssertionError('reapplied')), \
                 patch.object(pair, 'finish', side_effect=AssertionError('finished')):
                self.run_main(action, backup, stdout)
            self.assertEqual(calls, [intent_dir])
            self.assertEqual(pair.snapshot(self.fix.city, pair.MANAGED), before)
            self.assertFalse(pair.interruption_path(self.fix.city).exists())
            reported = json.loads(stdout.getvalue())
            self.assertEqual(reported['action'], action)
            if changed is None:
                self.assertNotIn('changed', reported)
            else:
                self.assertIs(reported['changed'], changed)

        assert_noop('rollback', False)
        assert_noop('recover', None)
        self.run_in_process('install', backup)
        assert_noop('install', False)
        assert_noop('recover', None)

        before = pair.snapshot(self.fix.city, pair.MANAGED)
        stdout = io.StringIO()
        with patch.object(pair, 'sync_dir', side_effect=OSError('intent directory sync failed')), \
             self.assertRaisesRegex(OSError, 'intent directory sync failed'):
            self.run_main('install', backup, stdout)
        self.assertEqual(stdout.getvalue(), '')
        self.assertEqual(pair.snapshot(self.fix.city, pair.MANAGED), before)

    def test_install_checks_formula_ownership_before_retirement(self):
        self.fix.build_preimage()
        before = self.fix.manual_backup()
        read_entry = pair.read_entry
        formula = pair.FORMULA_PATHS[-1]

        def differently_owned(root, rel):
            value = read_entry(root, rel)
            if rel == formula:
                value['meta']['uid'] += 1
            return value

        with patch.object(pair, 'read_entry', differently_owned):
            backup = self.fix.manual_backup()
            with self.assertRaisesRegex(ValueError, 'wrong managed-file writer'):
                self.run_in_process('install', backup)
        self.assertEqual(self.fix.manual_backup(), before)
        self.assertFalse(pair.interruption_path(self.fix.city).exists())

    def test_partial_recovery_requires_original_intent_and_ordered_state(self):
        self.fix.build_preimage()
        backup = self.fix.manual_backup()
        retired = pair.FORMULA_PATHS[0]
        p = self.fix.run('install', backup, fail_after=retired)
        self.assertNotEqual(p.returncode, 0)
        self.assertFalse((self.fix.city / retired).exists())
        current = pair.snapshot(self.fix.city, pair.MANAGED)
        intent = pair.interruption_path(self.fix.city)
        record = intent.read_bytes()
        wrong_backup = json.loads(json.dumps(backup))
        # An absent formula has no live timestamp to compare against the backup.
        wrong_backup['files'][retired]['meta']['mtime_ns'] += 1
        p = self.fix.run('recover', wrong_backup)
        self.assertIn('belongs to a different backup', p.stderr)
        self.assertEqual(pair.snapshot(self.fix.city, pair.MANAGED), current)
        self.assertEqual(intent.read_bytes(), record)
        intent.unlink()
        p = self.fix.run('recover', backup)
        self.assertIn('without matching intent', p.stderr)
        self.assertEqual(pair.snapshot(self.fix.city, pair.MANAGED), current)
        intent.write_bytes(record)
        self.fix.write(pair.PACK_PATH, pair.GUARDED_PACK)
        current = pair.snapshot(self.fix.city, pair.MANAGED)
        p = self.fix.run('recover', backup)
        self.assertIn('not an ordered prefix', p.stderr)
        self.assertEqual(pair.snapshot(self.fix.city, pair.MANAGED), current)
        self.assertEqual(intent.read_bytes(), record)

    def test_recovery_stops_before_next_write_if_suspension_is_lost(self):
        self.fix.build_preimage()
        backup = self.fix.manual_backup()
        proc = self.fix.run('install', backup, fail_after=pair.INSTALL_STEPS[1])
        self.assertNotEqual(proc.returncode, 0)
        atomic_write = pair.atomic_write
        restored = self.fix.city / pair.INSTALL_STEPS[1]

        def lose_suspension(path, content, meta=None, *, staging_token, hold=False):
            atomic_write(path, content, meta, staging_token=staging_token, hold=hold)
            if path == restored:
                self.fix._write_runtime(suspended=False)

        with patch.object(pair, 'atomic_write', lose_suspension), self.assertRaisesRegex(ValueError, 'not suspended'):
            self.run_in_process('recover', backup)
        self.assertTrue(restored.exists())
        self.assertTrue(pair.interruption_path(self.fix.city).exists())
        self.fix._write_runtime(suspended=True)
        self.assert_recovery(backup)

    def test_backup_round_trip_via_subprocess(self):
        self.fix.build_preimage()
        proc = self.fix.run('backup')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        backup = json.loads(proc.stdout)
        self.assertEqual(backup['version'], pair.BACKUP_VERSION)
        proc = self.fix.run('install', backup)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        proc = self.fix.run('verify-migrated', backup)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_pending_bootstrap_marker_is_inside_the_fixture_root(self):
        self.fix.build_preimage()
        backup = self.fix.manual_backup()
        marker = self.fix.root / '.city-bootstrap-pending'
        marker.write_bytes(b'')
        proc = self.fix.run('verify-guarded', backup)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('pending bootstrap', proc.stderr.lower())
        marker.unlink()
        proc = self.fix.run('verify-guarded', backup)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_recover_refuses_unattributed_staging_file(self):
        self.fix.build_preimage()
        backup = self.fix.manual_backup()
        proc = self.fix.run('install', backup, fail_after=pair.INSTALL_STEPS[0])
        self.assertNotEqual(proc.returncode, 0)
        planted = self.fix.city / 'formulas' / (
            '.catalog-cli.formula.toml.option-c-'
            'ffffffffffffffffffffffffffffffff-aaaaaaaa')
        planted.write_bytes(b'not our staging file')
        proc = self.fix.run('recover', backup)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('unattributed staging file', proc.stderr)
        self.assertTrue(planted.is_file())
        self.assertTrue(pair.interruption_path(self.fix.city).is_file())

    def test_recover_clears_unpublished_intent_staging_only(self):
        self.fix.build_preimage()
        backup = self.fix.manual_backup()
        intent = pair.interruption_path(self.fix.city)
        token = 'ab' * 16
        staging = intent.parent / f'.{intent.name}.option-c-{token}-deadbeef'
        staging.write_bytes(b'{"version":3}')
        self.assertFalse(intent.exists())
        recovered = self.fix.run('recover', backup)
        self.assertEqual(recovered.returncode, 0, recovered.stderr)
        self.assertEqual(self.fix.manual_backup(), backup)
        self.assertFalse(intent.exists())
        self.assertEqual([path for path in self.fix.city.rglob('*') if '.option-c-' in path.name], [])

    def test_kill_after_staging_recovers_guarded_bytes_without_leftovers(self):
        self.fix.build_preimage()
        backup = self.fix.manual_backup()
        before = {rel: (self.fix.city / rel).read_bytes() for rel in pair.MANAGED}
        env = os.environ.copy()
        env['GC_CONFIG_PAIR_CITY'] = str(self.fix.city)
        env['GC_CONFIG_PAIR_HOLD_BEFORE_RENAME'] = '1'
        proc = subprocess.Popen(
            [sys.executable, str(SCRIPT), 'install'],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            text=True,
        )
        try:
            assert proc.stdin is not None
            proc.stdin.write(json.dumps(backup))
            proc.stdin.close()
            ready = False
            deadline = time.time() + 20
            while time.time() < deadline:
                staged = [path for path in self.fix.city.rglob('*')
                          if '.option-c-' in path.name and path.is_file() and not path.is_symlink()]
                if pair.interruption_path(self.fix.city).is_file() and staged:
                    ready = True
                    break
                if proc.poll() is not None:
                    err = proc.stderr.read() if proc.stderr else ''
                    self.fail(f'pairing exited {proc.returncode}: {err}')
                time.sleep(0.05)
            self.assertTrue(ready, 'staging file was not created before rename')
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.stdin = None
            proc.communicate(timeout=5)
        self.assertLess(proc.returncode, 0)
        recovered = self.fix.run('recover', backup)
        self.assertEqual(recovered.returncode, 0, recovered.stderr)
        for rel, content in before.items():
            self.assertEqual((self.fix.city / rel).read_bytes(), content, rel)
        self.assertFalse(pair.interruption_path(self.fix.city).exists())
        leftovers = [path for path in self.fix.city.rglob('*') if '.option-c-' in path.name]
        self.assertEqual(leftovers, [])
        verified = self.fix.run('verify-guarded', backup)
        self.assertEqual(verified.returncode, 0, verified.stderr)


if __name__ == '__main__':
    unittest.main()