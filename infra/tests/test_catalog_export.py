"""Synthetic canaries for the host-side candidate export."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
import uuid

from test_catalog_oracle import ROOT, run_oracle

EXPORT = ROOT / 'infra/oracle/export_candidate.py'
IMAGE = 'golang:1.27.3-bookworm@sha256:dc0963f32053e4bc451d24d87e3892d42d01021b61f093e98eb95c0352bb84b0'
CONTEXT = os.environ.get('DOCKER_CONTEXT', 'desktop-linux')


def run_export(path, base='b' * 40, candidate='c' * 40, **kwargs):
    result = subprocess.run(['python3', '-I', str(EXPORT), '--context', CONTEXT,
                             *kwargs.get('options', []), str(path), base, candidate],
                            capture_output=True, timeout=100)
    return result.returncode, json.loads(result.stdout), result.stderr


class ExportInputs(unittest.TestCase):
    def test_invalid_options_and_shas_fail_before_docker(self):
        for base, candidate, options, reason in (
            ('HEAD', 'c' * 40, [], 'invalid_sha'),
            ('c' * 40, 'c' * 40, [], 'no_change'),
            ('b' * 40, 'c' * 40, ['--project', '../x'], 'invalid_source'),
        ):
            rc, receipt, stderr = run_export('unused', base, candidate, options=options)
            self.assertEqual((rc, receipt['reason'], stderr), (3, reason, b''))

    def test_refuse_existing_symlink(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'existing'
            path.symlink_to('missing')
            rc, receipt, stderr = run_export(path)
            self.assertEqual((rc, receipt['reason'], stderr), (3, 'invalid_output', b''))
            self.assertTrue(path.is_symlink())

    def test_refuse_new_output_in_private_checkout_directory(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'infra/oracle') as root:
            directory = Path(root)
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
            path = directory / 'uncreated.bundle'
            rc, receipt, stderr = run_export(path)
            self.assertEqual((rc, receipt['reason'], stderr), (3, 'invalid_output', b''))
            self.assertFalse(path.exists())


class ExportReceipt(unittest.TestCase):
    def setUp(self):
        with mock.patch.object(sys, 'path', sys.path.copy()):
            self.exporter = runpy.run_path(str(EXPORT))
        mocks = mock.patch.dict(self.exporter['export'].__globals__, {
            'volume_identity': mock.Mock(return_value={'CreatedAt': 'synthetic'}),
            'docker_json': mock.Mock(return_value={}),
            'export_bundle': mock.Mock(return_value=b'synthetic bundle'),
        })
        mocks.start()
        self.addCleanup(mocks.stop)
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.output = self.directory / 'candidate.bundle'
        self.args = SimpleNamespace(base='b' * 40, candidate='c' * 40, context=CONTEXT,
                                    project='synthetic', output=self.output)

    def test_cleanup_error_after_link_keeps_success_receipt(self):
        stage = mock.MagicMock()
        stage.__enter__.return_value = self.enterContext(tempfile.TemporaryDirectory(dir=self.directory))
        stage.__exit__.side_effect = OSError('synthetic cleanup failure')
        receipt = {}
        with mock.patch.object(tempfile, 'TemporaryDirectory', return_value=stage):
            self.exporter['export'](self.args, receipt)
        self.assertEqual(self.output.read_bytes(), b'synthetic bundle')
        self.assertTrue(receipt['staging_cleanup_failed'])
        self.assertEqual(receipt['bundle_bytes'], len(b'synthetic bundle'))

    def test_stop_signal_at_successful_link_keeps_success_receipt(self):
        import contextlib
        import io

        link = os.link

        def link_and_stop(source, destination):
            link(source, destination)
            os.kill(os.getpid(), signal.SIGTERM)

        for sig in self.exporter['STOP_SIGNALS']:
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))
        with mock.patch.object(os, 'link', side_effect=link_and_stop), mock.patch.object(
            sys, 'argv', [str(EXPORT), str(self.output), self.args.base, self.args.candidate]
        ), contextlib.redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(self.exporter['main'](), 0)
        self.assertEqual(json.loads(stdout.getvalue())['reason'], 'exported')
        self.assertEqual(self.output.read_bytes(), b'synthetic bundle')


@unittest.skipUnless(os.getenv('CATALOG_ORACLE_DOCKER') == '1', 'opt-in Docker canaries')
class DockerExport(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.output = self.directory / 'candidate.bundle'
        self.project = 'gascity-export-test-' + uuid.uuid4().hex
        self.volume = self.project + '_city-data'
        self.docker('volume', 'create', '--label', f'com.docker.compose.project={self.project}',
                    '--label', 'com.docker.compose.volume=city-data',
                    '--label', 'org.gascity.fixture=catalog-export', self.volume)
        self.base, self.candidate, self.unrelated = self.helper(r'''
set -eu
export GIT_AUTHOR_NAME=Canary GIT_AUTHOR_EMAIL=canary@example.invalid
export GIT_COMMITTER_NAME=$GIT_AUTHOR_NAME GIT_COMMITTER_EMAIL=$GIT_AUTHOR_EMAIL
mkdir /factory/pilot
cd /factory/pilot
git init -q --object-format=sha1
printf 'module catalog\n\ngo 1.23\n' > go.mod
git add go.mod
git commit -qm base
git rev-parse HEAD
printf 'package main\nfunc main(){}\n' > main.go
git add main.go
git commit -qm candidate
git rev-parse HEAD
git commit --allow-empty -qm 'branch tip moved'
git switch -q --orphan unrelated
printf 'unreachable' > unrelated.txt
git add unrelated.txt
git commit -qm unrelated
git rev-parse HEAD
chmod -R go-rwx .git
git config core.hooksPath /should-not-be-used
git config core.fsmonitor /should-not-be-used
chown -R 10001:10001 /factory/pilot
''').decode().splitlines()

    def docker(self, *args):
        return subprocess.check_output(['docker', '--context', CONTEXT, *args], timeout=25)

    def helper(self, script, *, readonly=False):
        suffix = ',readonly' if readonly else ''
        return self.docker('run', '--rm', '--pull', 'never', '--network', 'none',
                           '--mount', f'type=volume,src={self.volume},dst=/factory{suffix}',
                           '--entrypoint', '/bin/bash', IMAGE, '-c', script)

    def export(self, candidate=None):
        return run_export(self.output, self.base, candidate or self.candidate,
                          options=['--project', self.project])

    def test_exact_sha_reaches_oracle_without_writing_volume(self):
        snapshot = 'find /factory -printf "%p %m %U %G %T@ %C@\\n" | sort; find /factory -type f -exec sha256sum {} + | sort'
        before = self.helper(snapshot, readonly=True)
        rc, receipt, stderr = self.export()
        self.assertEqual((rc, receipt['reason'], stderr), (0, 'exported', b''), receipt)
        self.assertEqual(before, self.helper(snapshot, readonly=True))
        bundle = self.output.read_bytes()
        self.assertEqual(receipt['bundle_sha256'], hashlib.sha256(bundle).hexdigest())
        self.assertEqual(receipt['bundle_bytes'], len(bundle))
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o600)
        suite = self.directory / 'synthetic.json'
        suite.write_text('[{"args":[],"stdin":"","exit":0,"stdout":"","stderr":""}]')
        suite.chmod(0o600)
        rc, verdict, stderr = run_oracle(self.output, suite, self.base, self.candidate,
                                         env=dict(os.environ, DOCKER_CONTEXT=CONTEXT))
        self.assertEqual((rc, verdict['reason'], stderr), (0, 'pass', b''), verdict)

    def test_alternates_leave_no_output(self):
        self.helper("printf '/nonexistent\\n' > /factory/pilot/.git/objects/info/alternates")
        rc, receipt, stderr = self.export()
        self.assertEqual((rc, receipt['reason'], stderr), (3, 'invalid_source', b''), receipt)
        self.assertFalse(self.output.exists())

    def test_missing_and_unrelated_candidates_leave_no_output(self):
        for candidate, reason in (('a' * 40, 'missing_commit'), (self.unrelated, 'not_descendant')):
            rc, receipt, stderr = self.export(candidate)
            self.assertEqual((rc, receipt['reason'], stderr), (3, reason, b''), receipt)
            self.assertFalse(self.output.exists())


if __name__ == '__main__':
    unittest.main()
