"""Synthetic canaries for the snapshot-only Catalog exporter."""
import contextlib
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

from test_catalog_oracle import ROOT, approved, run_oracle

EXPORT = ROOT / 'infra/oracle/export_candidate.py'
CONTEXT = os.environ.get('DOCKER_CONTEXT', 'desktop-linux')
OBJECTS = 'pilot/.git/objects'
IMAGE = 'golang:1.27.3-bookworm@sha256:dc0963f32053e4bc451d24d87e3892d42d01021b61f093e98eb95c0352bb84b0'


class ExportFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.snapshot = self.directory / 'city-data.tar.gz'
        self.output = self.directory / 'candidate.bundle'

    def export(self, base='b' * 40, candidate='c' * 40, *, digest=None, output=None, context=CONTEXT):
        if digest is None:
            digest = hashlib.sha256(self.snapshot.read_bytes()).hexdigest()
        result = subprocess.run(['python3', '-I', str(EXPORT), '--context', context,
                                 '--snapshot-sha256', digest, str(self.snapshot),
                                 str(output or self.output), base, candidate],
                                capture_output=True, timeout=100)
        return result.returncode, json.loads(result.stdout), result.stderr

    def archive_entry(self, name, kind=tarfile.REGTYPE, body=b''):
        with tarfile.open(self.snapshot, 'w:gz') as archive:
            entry = tarfile.TarInfo(name)
            entry.type = kind
            entry.size = len(body)
            if kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                entry.linkname = '../not-the-object-store'
            archive.addfile(entry, io.BytesIO(body))
        self.snapshot.chmod(0o600)

    def refuses(self, reason, **kwargs):
        rc, receipt, stderr = self.export(**kwargs)
        self.assertEqual((rc, receipt['reason'], stderr), (3, reason, b''), receipt)
        self.assertFalse(self.output.exists())


class ExportTests(ExportFixture):
    def load_exporter(self):
        with mock.patch.object(sys, 'path', sys.path.copy()):
            return runpy.run_path(str(EXPORT))

    def test_invalid_shas_refuse_before_opening_snapshot(self):
        self.refuses('invalid_sha', base='HEAD', digest='1' * 64)
        self.refuses('no_change', candidate='b' * 40, digest='1' * 64)

    def test_invalid_arguments_refuse_before_opening_snapshot(self):
        self.refuses('invalid_arguments', digest='not-a-sha256')
        self.refuses('invalid_arguments', digest='1' * 64, context='../invalid')

    def test_missing_or_modified_snapshot(self):
        self.refuses('invalid_snapshot', digest='1' * 64)
        self.archive_entry(f'{OBJECTS}/ab/{"c" * 38}', body=b'object')
        self.refuses('snapshot_hash_mismatch', digest='1' * 64)
        self.snapshot.chmod(0o644)
        self.refuses('invalid_snapshot')

    def test_snapshot_does_not_traverse_links_or_unpack_non_objects(self):
        for name, kind in (
            ('pilot/.git', tarfile.SYMTYPE),
            (f'{OBJECTS}/ab/{"c" * 38}', tarfile.LNKTYPE),
            (f'{OBJECTS}/ab/{"c" * 38}', tarfile.CHRTYPE),
            (f'{OBJECTS}/../other', tarfile.REGTYPE),
            (f'/{OBJECTS}/ab/{"c" * 38}', tarfile.REGTYPE),
            (f'{OBJECTS}/info/alternates', tarfile.REGTYPE),
            (f'{OBJECTS}/factory-log.txt', tarfile.REGTYPE),
        ):
            with self.subTest(name=name, kind=kind):
                body = b'synthetic non-object content\n' if kind == tarfile.REGTYPE else b''
                self.archive_entry(name, kind, body)
                self.refuses('invalid_snapshot')

    def test_invalid_output_refused(self):
        self.output.symlink_to('missing')
        rc, receipt, stderr = self.export(digest='1' * 64)
        self.assertEqual((rc, receipt['reason'], stderr), (3, 'invalid_output', b''))
        self.assertTrue(self.output.is_symlink())
        with tempfile.TemporaryDirectory(dir=ROOT / 'infra/oracle') as directory:
            output = Path(directory) / 'uncreated.bundle'
            rc, receipt, stderr = self.export(digest='1' * 64, output=output)
            self.assertEqual((rc, receipt['reason'], stderr), (3, 'invalid_output', b''))
            self.assertFalse(output.exists())

    def test_refuse_output_in_public_directory(self):
        self.directory.chmod(0o755)
        self.refuses('invalid_output', digest='1' * 64)

    def test_refuse_output_below_a_replaceable_ancestor(self):
        shared = self.directory / 'shared'
        shared.mkdir()
        private = shared / 'private'
        private.mkdir(mode=0o700)
        shared.chmod(0o777)
        rc, receipt, stderr = self.export(digest='1' * 64, output=private / 'new.bundle')
        self.assertEqual((rc, receipt['reason'], stderr), (3, 'invalid_output', b''))

    def test_compressed_snapshot_limit_precedes_parsing(self):
        self.archive_entry(f'{OBJECTS}/ab/{"c" * 38}', body=b'object')
        exporter = self.load_exporter()
        digest = hashlib.sha256(self.snapshot.read_bytes()).hexdigest()
        with (mock.patch.dict(exporter['objects_from_snapshot'].__globals__, {
                  'SNAPSHOT_LIMIT': self.snapshot.stat().st_size - 1,
                  'filter_objects': mock.Mock(side_effect=AssertionError('parsed oversized archive')),
              }), tempfile.TemporaryFile() as selected):
            with self.assertRaisesRegex(exporter['Refused'], 'snapshot_limit'):
                exporter['objects_from_snapshot'](self.snapshot, digest, selected, self.directory)

    def test_archive_requires_complete_tar_terminator(self):
        self.archive_entry(f'{OBJECTS}/ab/{"c" * 38}', body=b'object')
        member = gzip.decompress(self.snapshot.read_bytes())[:1024]
        for suffix in (b'', b'incomplete', b'x' * 512, bytes(512), bytes(1024) + b'trailing'):
            with self.subTest(suffix_length=len(suffix)):
                self.snapshot.write_bytes(gzip.compress(member + suffix))
                self.refuses('invalid_snapshot')

    def test_oversize_object_store_is_refused(self):
        self.archive_entry(f'{OBJECTS}/ab/{"c" * 38}', body=b'x' * (24 * 1024 * 1024))
        self.refuses('snapshot_limit')

    def test_failed_helper_cleanup_names_the_context_and_helper(self):
        exporter = self.load_exporter()
        docker = ['docker', '--context', CONTEXT]
        for failure in (subprocess.TimeoutExpired('docker create', 15),
                        subprocess.CalledProcessError(1, 'docker create')):
            with (self.subTest(failure=failure), tempfile.TemporaryFile() as source,
                  mock.patch.object(subprocess, 'run', side_effect=[
                      failure, subprocess.CompletedProcess([], 1, stderr=b'No such container'),
                  ]) as run):
                receipt = {'context': CONTEXT}
                with self.assertRaisesRegex(exporter['Refused'], 'cleanup_failed'):
                    exporter['export_bundle'](docker, source, 'b' * 40, 'c' * 40, receipt)
                create, remove = (call.args[0] for call in run.call_args_list)
                self.assertEqual(receipt['helper'], create[create.index('--name') + 1])
                self.assertEqual(remove, [*docker, 'rm', '-f', receipt['helper']])
                self.assertFalse({'--mount', '-v', '--volume', '--volumes-from'}.intersection(create))

    def run_mocked_export(self, *, real_helper=False, **overrides):
        exporter = self.load_exporter()
        for sig in exporter['STOP_SIGNALS']:
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))
        argv = [str(EXPORT), '--context', CONTEXT, '--snapshot-sha256', '1' * 64,
                str(self.snapshot), str(self.output), 'b' * 40, 'c' * 40]
        with (mock.patch.dict(exporter['export'].__globals__, {
                  'objects_from_snapshot': mock.Mock(), 'docker_json': mock.Mock(return_value={}),
                  'export_bundle': (exporter['export_bundle'] if real_helper else
                                    mock.Mock(return_value=b'synthetic bundle')), **overrides,
              }), mock.patch.object(sys, 'argv', argv),
              contextlib.redirect_stdout(io.StringIO()) as stdout):
            status = exporter['main']()
        return status, json.loads(stdout.getvalue())

    def test_symlink_loop_is_an_output_refusal(self):
        resolve = Path.resolve

        def resolve_loop(path, **kwargs):
            if path == self.directory:
                raise RuntimeError('synthetic symlink loop')
            return resolve(path, **kwargs)

        with mock.patch.object(Path, 'resolve', resolve_loop):
            status, receipt = self.run_mocked_export()
        self.assertEqual((status, receipt['reason']), (3, 'invalid_output'))
        self.assertFalse(self.output.exists())

    def test_image_with_declared_volume_is_refused(self):
        start = mock.Mock()
        status, receipt = self.run_mocked_export(docker_json=mock.Mock(return_value={'Volumes': {'/data': {}}}),
                                                 export_bundle=start)
        self.assertEqual((status, receipt['reason']), (3, 'invalid_sandbox'))
        start.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_helper_mount_or_wrong_bundle_header_is_refused(self):
        exporter = self.load_exporter()
        state = {'Status': 'exited', 'Error': '', 'OOMKilled': False, 'ExitCode': 0}
        for mounts, reason in (([{'Type': 'volume'}], 'invalid_sandbox'), ([], 'invalid_bundle')):
            attach = mock.Mock(return_value=(0, b'# wrong bundle header\n', b''))
            with (self.subTest(reason=reason), tempfile.TemporaryFile() as source,
                  mock.patch.dict(exporter['export_bundle'].__globals__, {
                      'docker_json': mock.Mock(side_effect=[mounts, state]), 'bounded_output': attach,
                  }), mock.patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 0))):
                with self.assertRaisesRegex(exporter['Refused'], reason):
                    exporter['export_bundle'](['docker'], source, 'b' * 40, 'c' * 40, {})
            self.assertEqual(attach.call_count, 0 if mounts else 1)

    def test_stop_signal_preserves_cleanup_failure_and_helper(self):
        def fail_cleanup(command, **_):
            if 'create' in command:
                return subprocess.CompletedProcess([], 0)
            os.kill(os.getpid(), signal.SIGHUP)
            return subprocess.CompletedProcess([], 1, stderr=b'synthetic Docker failure')

        inspect = mock.Mock(side_effect=[{}, [{'Type': 'volume'}]])
        with mock.patch.object(subprocess, 'run', side_effect=fail_cleanup) as run:
            status, receipt = self.run_mocked_export(real_helper=True, docker_json=inspect)
        self.assertEqual((status, receipt['reason'], receipt['context']), (3, 'cleanup_failed', CONTEXT))
        self.assertEqual(receipt['helper'], run.call_args.args[0][-1])
        self.assertFalse(self.output.exists())

    def test_stop_signal_at_successful_link_keeps_success_receipt(self):
        link = os.link

        def link_and_stop(source, destination):
            link(source, destination)
            os.kill(os.getpid(), signal.SIGTERM)

        with mock.patch.object(os, 'link', side_effect=link_and_stop):
            status, receipt = self.run_mocked_export()
        self.assertEqual((status, receipt['reason']), (0, 'exported'))
        self.assertEqual(self.output.read_bytes(), b'synthetic bundle')

    def test_stop_signal_before_link_refuses_without_output(self):
        def stop(*_):
            os.kill(os.getpid(), signal.SIGHUP)

        status, receipt = self.run_mocked_export(export_bundle=stop)
        self.assertEqual((status, receipt['reason']), (3, 'interrupted'))
        self.assertFalse(self.output.exists())

    def test_failed_staging_cleanup_after_link_keeps_success_receipt(self):
        with tempfile.TemporaryDirectory(dir=self.directory) as staged:
            cleanup = mock.MagicMock()
            cleanup.__enter__.return_value = staged
            cleanup.__exit__.side_effect = OSError('synthetic staging cleanup failure')
            with mock.patch.object(tempfile, 'TemporaryDirectory', return_value=cleanup):
                status, receipt = self.run_mocked_export()
        self.assertEqual((status, receipt['reason']), (0, 'exported'))
        self.assertTrue(receipt['staging_cleanup_failed'])
        data = self.output.read_bytes()
        self.assertEqual(data, b'synthetic bundle')
        self.assertEqual(receipt['bundle_sha256'], hashlib.sha256(data).hexdigest())


@unittest.skipUnless(os.getenv('CATALOG_ORACLE_DOCKER') == '1', 'opt-in Docker canaries')
class DockerExport(ExportFixture):
    def archive_like_operator(self, repo):
        # Feed synthetic bytes into tmpfs so GNU tar sees a Linux source.
        # A host bind mount on Docker Desktop does not support tar's xattr reads.
        fixture = self.directory / 'fixture.tar'
        (self.directory / 'factory-log.txt').write_text('synthetic private log')
        with tarfile.open(fixture, 'w') as archive:
            archive.add(repo, arcname='./pilot')
            archive.add(self.directory / 'factory-log.txt', arcname='./factory-log.txt')
        command = ['docker', '--context', CONTEXT, 'run', '--rm', '-i', '--pull', 'never',
                   '--network', 'none', '--read-only', '--tmpfs', '/from:rw,nosuid,nodev,noexec,size=16m',
                   '--entrypoint', '/bin/bash', IMAGE, '-ec',
                   'cd /from; tar -xf -; exec tar --create --file=- --format=pax --sparse '
                   '--numeric-owner --acls --xattrs "--xattrs-include=user.*" --gzip .']
        fd = os.open(self.snapshot, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600)
        with fixture.open('rb') as stdin, os.fdopen(fd, 'wb') as stdout:
            result = subprocess.run(command, stdin=stdin, stdout=stdout, stderr=subprocess.PIPE,
                                    check=True, timeout=25)
        self.assertEqual(result.stderr, b'')

    def test_exact_sha_reaches_oracle_without_accessing_docker_volumes(self):
        repo = self.directory / 'pilot'
        repo.mkdir()
        env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
        env.update(GIT_AUTHOR_NAME='Canary', GIT_COMMITTER_NAME='Canary',
                   GIT_AUTHOR_EMAIL='canary@example.invalid', GIT_COMMITTER_EMAIL='canary@example.invalid',
                   GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)

        def git(*args):
            return subprocess.check_output(['git', '-C', str(repo), *args], env=env, timeout=10).decode().strip()

        git('init', '-q', '--object-format=sha1', '--template=')
        (repo / 'go.mod').write_text('module catalog\n\ngo 1.23\n')
        git('add', 'go.mod')
        git('commit', '-qm', 'base')
        base = git('rev-parse', 'HEAD')
        unused = repo / 'not-committed'
        unused.write_text('synthetic unreachable blob')
        git('hash-object', '-w', unused.name)
        unused.unlink()
        git('gc', '--cruft')
        self.assertTrue(list((repo / '.git/objects/pack').glob('*.mtimes')))
        (repo / 'main.go').write_text('package main\nfunc main(){}\n')
        git('add', 'main.go')
        git('commit', '-qm', 'candidate')
        candidate = git('rev-parse', 'HEAD')
        git('commit', '--allow-empty', '-qm', 'branch tip moved')
        moved_tip = git('rev-parse', 'HEAD')
        git('switch', '-q', '--orphan', 'unrelated')
        git('commit', '--allow-empty', '-qm', 'unrelated')
        unrelated = git('rev-parse', 'HEAD')
        self.archive_like_operator(repo)
        digest = hashlib.sha256(self.snapshot.read_bytes()).hexdigest()

        def volumes():
            return sorted(subprocess.check_output(
                ['docker', '--context', CONTEXT, 'volume', 'ls', '-q'], timeout=10,
            ).splitlines())

        before = volumes()
        self.refuses('missing_commit', base=base, candidate='a' * 40)
        self.refuses('not_descendant', base=base, candidate=unrelated)
        rc, receipt, stderr = self.export(base, candidate)
        self.assertEqual((rc, receipt['reason'], stderr), (0, 'exported', b''), receipt)
        self.assertEqual(before, volumes())
        self.assertEqual(digest, hashlib.sha256(self.snapshot.read_bytes()).hexdigest())
        self.assertEqual(receipt['snapshot_sha256'], digest)
        bundle = self.output.read_bytes()
        self.assertEqual(receipt['bundle_sha256'], hashlib.sha256(bundle).hexdigest())
        self.assertEqual(receipt['bundle_bytes'], len(bundle))
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o600)
        exported = self.directory / 'exported'
        git('init', '--bare', '--object-format=sha1', '--template=', '-q', str(exported))
        git('-C', str(exported), 'bundle', 'unbundle', str(self.output))
        for absent in (moved_tip, unrelated):
            self.assertNotEqual(subprocess.run(
                ['git', '-C', str(exported), 'cat-file', '-e', absent],
                capture_output=True, env=env, timeout=10,
            ).returncode, 0)
        suite = self.directory / 'synthetic.json'
        suite.write_text('[{"args":[],"stdin":"","exit":0,"stdout":"","stderr":""}]')
        suite.chmod(0o600)
        rc, verdict, stderr = run_oracle(*approved(suite), self.output, suite, base, candidate,
                                         env=dict(os.environ, DOCKER_CONTEXT=CONTEXT))
        self.assertEqual((rc, verdict['reason'], stderr), (0, 'pass', b''), verdict)

        # A candidate with a missing reachable blob is not a complete export.
        self.output.unlink()
        blob = git('rev-parse', f'{candidate}:main.go')
        (repo / '.git/objects' / blob[:2] / blob[2:]).unlink()
        self.snapshot.unlink()
        self.archive_like_operator(repo)
        self.refuses('corrupt_objects', base=base, candidate=candidate)
