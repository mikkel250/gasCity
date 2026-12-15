import json
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
import unittest

_REPO = Path(__file__).resolve().parents[2]
_RUNNER = _REPO / 'infra/operator/live-stopped-preflight-run.sh'


class PreflightResultTests(unittest.TestCase):
    def run_exit_trap(self, end=None, *, active_volume=False, wrong_label=False,
                      bad_journal=False, postcheck_ok=True, store_exit=0,
                      store_state=None, post_remove_exit=0, quiescence_exit=0,
                      auto_start=True, store_job_status='exited'):
        # Exercise the runner's real EXIT trap without executing any live setup.
        runner = _RUNNER.read_text()
        start = runner.index('\nno_live_users() {\n')
        stop = runner.index('\n[[ -r $probe_src ]]', start)
        if store_state is None:
            store_state = 'exited 0'
        if end is None:
            end = runner[runner.index('\nprobe_rc=0\n', stop):]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            events = [] if bad_journal else [
                {'seq': 10, 'type': 'controller.started'},
                {'seq': 11, 'type': 'storage.binding.not_configured'},
            ]
            observations = json.dumps({'check': 'journal', 'events': events}) + '\n'
            (root / 'observations.jsonl').write_text(observations)
            (root / 'fake-observations.jsonl').write_text(observations)
            (root / 'expected.json').write_text('{}\n')
            (root / 'fake-postcheck.json').write_text(json.dumps({'ok': postcheck_ok}) + '\n')
            setup = f'source "{_REPO}/infra/option-c/suspended-event-audit.sh"\n' + r'''
set -euo pipefail
root=$1
volume_in_use=$2
job_label=$3
probe_src=$4
repo=$5
store_exit=$6
post_remove_exit=$7
quiescence_exit=$8
store_state=$9
phase=store-probe
cid=controller
job=$(printf '%064d' 1)
post_id=$(printf '%064d' 2)
post=
nonce=test
D=(fake_docker)
label=io.gascity.stopped-preflight
anchor=10
head=11
guarded=test-image
data=data
home=home
expected_stopped_state='exited 2026-12-13T21:08:42.030437092Z 2026-12-13T21:08:57.190849585Z'
store_job_status=''' + repr(store_job_status) + r'''
store_status_seen_running=0
job_fixture='[{"State":{"Status":"created"},"Image":"test-image","Config":{"User":"factory","Labels":{"io.gascity.stopped-preflight":"test"},"Entrypoint":["/usr/bin/timeout"],"Cmd":["-k","2","100","bash","-euc"]},"HostConfig":{"NetworkMode":"none","ReadonlyRootfs":true,"Privileged":false,"CapDrop":["ALL"],"SecurityOpt":["no-new-privileges:true"],"LogConfig":{"Type":"none"},"PortBindings":{},"Tmpfs":{"/tmp":"rw,nosuid,nodev,mode=1777,size=64m"}},"Mounts":[{"Type":"volume","Name":"data","Destination":"/factory","RW":true}]}]'
docker() { printf '%s\n' 'Real Docker is disallowed in this test' >&2; return 99; }
fake_docker() {
    if [[ $1 == inspect && $2 == "$job" ]]; then printf '%s\n' "$job_fixture"; return 0; fi
    if [[ $1 == inspect && $2 == "$post_id" ]]; then
        printf '%s\n' '[{"State":{"Status":"created"},"Image":"test-image","Config":{"User":"factory","Labels":{"io.gascity.stopped-preflight":"post-test"},"Entrypoint":["/usr/bin/timeout"],"Cmd":["-k","2","40","bash","-euc"]},"HostConfig":{"NetworkMode":"none","ReadonlyRootfs":true,"Privileged":false,"CapDrop":["ALL"],"SecurityOpt":["no-new-privileges:true"],"LogConfig":{"Type":"none"},"PortBindings":{},"Tmpfs":{"/tmp":"rw,nosuid,nodev,mode=1777,size=64m"}},"Mounts":[{"Type":"volume","Name":"data","Destination":"/factory","RW":false}]}]'
        return 0
    fi
    case "$1:$2:${3-}" in
        inspect:-f:*ExitCode*)
            if [[ ${4-} == "$job" ]]; then printf '%s\n' "$store_state"; return 0; fi
            printf '%s\n' "$store_state" ;;
        inspect:-f:*State.Status*)
            if [[ ${4-} == "$job" ]]; then
                if [[ $store_job_status == running_once && store_status_seen_running -eq 0 ]]; then
                    store_status_seen_running=1
                    printf '%s\n' running
                    return 0
                fi
                printf '%s\n' exited
                return 0
            fi
            printf '%s\n' "$expected_stopped_state" ;;
        inspect:-f:*Config.Labels*)
            if [[ $4 == "$post_id" ]]; then printf '%s\n' "$job_label"
            elif [[ $4 == "$job" ]]; then printf '%s\n' "$nonce"
            else printf '%s\n' "$nonce"; fi ;;
        ps:-q:*)
            if [[ $volume_in_use == yes ]]; then printf '%s\n' unexpected-user; fi
            return "$quiescence_exit" ;;
        create:-i:*) printf '%s\n' "$post_id" ;;
        start:-ai:*)
            if [[ $3 == "$job" ]]; then
                printf '%s\n' "$(<"$root/fake-observations.jsonl")"
                return "$store_exit"
            fi
            [[ $3 == "$post_id" ]] && printf '%s\n' "$(<"$root/fake-postcheck.json")" ;;
        rm:-f:*)
            if [[ $3 == "$post_id" && $post_remove_exit != 0 ]]; then return "$post_remove_exit"; fi
            printf '%s\n' "$3" >> "$root/removed" ;;
        *) printf 'Unexpected fake Docker call: %s\n' "$1" >&2; return 99 ;;
    esac
}
'''
            if auto_start:
                setup += 'GC_STOPPED_PREFLIGHT_AUTO_START=1\n'
            setup += 'GC_STOPPED_PREFLIGHT_STORE_QUIESCE_SECONDS=5\n'
            call = subprocess.run(
                ['bash', '-c', setup + runner[start:stop] + '\n' + end,
                 'preflight-test', tmp, 'yes' if active_volume else 'no',
                 'unrelated' if wrong_label else 'post-test', str(_RUNNER), str(_REPO),
                 str(store_exit), str(post_remove_exit), str(quiescence_exit), store_state or 'exited 0'],
                cwd=_REPO, capture_output=True, text=True, timeout=15,
                stdin=subprocess.DEVNULL if not auto_start else None,
            )
            evidence = root / 'result.json'
            self.assertTrue(evidence.is_file(), call.stderr)
            return call, json.loads(evidence.read_text()), (root / 'removed').read_text().splitlines()

    def test_late_journal_failure_cannot_publish_passed(self):
        call, result, _ = self.run_exit_trap('phase=journal\nexit 7')
        self.assertEqual(call.returncode, 7, call.stderr)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['phase'], 'journal')
        self.assertEqual(result['exit_code'], 7)
        self.assertNotIn('postcheck_readonly', result)

    def test_store_start_exit_preserved_when_container_did_not_start(self):
        call, result, removed = self.run_exit_trap(store_exit=125, store_state='created 0')
        self.assertEqual(call.returncode, 125, call.stderr)
        self.assertEqual(result['phase'], 'store-probe')
        self.assertEqual(result['exit_code'], 125)
        self.assertCountEqual(removed, [f'{1:064d}', f'{2:064d}'])

    def test_store_state_mismatch_stops_even_when_attachment_exits_zero(self):
        call, result, removed = self.run_exit_trap(store_state='created 0')
        self.assertEqual(call.returncode, 1, call.stderr)
        self.assertEqual(result['phase'], 'store-probe')
        self.assertCountEqual(removed, [f'{1:064d}', f'{2:064d}'])

    def test_rejected_journal_still_runs_postcheck_before_exit(self):
        call, result, removed = self.run_exit_trap(bad_journal=True)
        self.assertNotEqual(call.returncode, 0)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['phase'], 'journal')
        self.assertCountEqual(removed, [f'{1:064d}', f'{2:064d}'])

    def test_postcheck_drift_cannot_publish_passed_even_if_postcheck_process_exits_zero(self):
        call, result, removed = self.run_exit_trap(postcheck_ok=False)
        self.assertNotEqual(call.returncode, 0)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['phase'], 'postcheck')
        self.assertCountEqual(removed, [f'{1:064d}', f'{2:064d}'])

    def test_lost_exclusivity_cannot_publish_passed(self):
        call, result, _ = self.run_exit_trap('phase=final-verification\ntrue', active_volume=True)
        self.assertNotEqual(call.returncode, 0)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['phase'], 'final-quiescence')

    def test_cleanup_refuses_unowned_postcheck_and_cannot_publish_passed(self):
        call, result, removed = self.run_exit_trap(wrong_label=True)
        self.assertNotEqual(call.returncode, 0)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['phase'], 'probe-cleanup')
        self.assertEqual(removed, [f'{1:064d}'])
        self.assertNotIn('probe_removed', result)

    def test_first_cleanup_exit_preserved_and_other_job_removed(self):
        call, result, removed = self.run_exit_trap(post_remove_exit=23)
        self.assertEqual(call.returncode, 23, call.stderr)
        self.assertEqual(result['phase'], 'probe-cleanup')
        self.assertEqual(result['exit_code'], 23)
        self.assertEqual(removed, [f'{1:064d}'])

    def test_cleanup_failure_does_not_replace_earlier_body_exit(self):
        call, result, removed = self.run_exit_trap('phase=postcheck\npost=$post_id\nexit 7', post_remove_exit=23)
        self.assertEqual(call.returncode, 7, call.stderr)
        self.assertEqual(result['phase'], 'postcheck')
        self.assertEqual(result['exit_code'], 7)
        self.assertEqual(removed, [f'{1:064d}'])

    def test_volume_query_exit_preserved_at_final_quiescence(self):
        call, result, _ = self.run_exit_trap('phase=postcheck\ntrue', quiescence_exit=69)
        self.assertEqual(call.returncode, 69, call.stderr)
        self.assertEqual(result['phase'], 'final-quiescence')
        self.assertEqual(result['exit_code'], 69)

    def test_success_publishes_passed_only_after_both_jobs_removed(self):
        call, result, removed = self.run_exit_trap(store_state='exited 0')
        self.assertEqual(call.returncode, 0, call.stderr)
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(result['checks'], ['journal'])
        self.assertCountEqual(removed, [f'{1:064d}', f'{2:064d}'])

    def test_non_tty_without_auto_start_rejects_supervised_start(self):
        call, _, _ = self.run_exit_trap(
            end='pause_for_supervised_start store-probe "$job" "$root/job-inspected.json"\n',
            auto_start=False,
        )
        self.assertNotEqual(call.returncode, 0)
        self.assertIn('GC_STOPPED_PREFLIGHT_AUTO_START=1', call.stderr)

    def test_running_store_probe_quiesces_before_postcheck(self):
        call, result, removed = self.run_exit_trap(store_job_status='running_once')
        self.assertEqual(call.returncode, 0, call.stderr)
        self.assertEqual(result['status'], 'passed')
        self.assertCountEqual(removed, [f'{1:064d}', f'{2:064d}'])

    def test_inspect_job_state_status_uses_container_id_not_dash_f(self):
        """Regression: inspect -f must target the store job container id (${4-} in fake_docker)."""
        runner = _RUNNER.read_text()
        anchor = runner.index('ensure_owned_store_probe_stopped()')
        snippet = runner[anchor:runner.index('write_result()', anchor)]
        self.assertIn("inspect -f '{{.State.Status}}' \"$job\"", snippet)


class ControllerHealthcheckParityTests(unittest.TestCase):
    def setUp(self):
        command = ['CMD', 'curl', '-fsS', '--max-time', '2', '-o', '/dev/null',
                   'http://127.0.0.1:8372/v0/city/first-factory/status']
        self.render = dict(test=command, interval='5s', timeout='5s', retries=12, start_period='45s')
        self.inspect = dict(Test=command, Interval=5_000_000_000, Timeout=5_000_000_000,
                            Retries=12, StartPeriod=45_000_000_000)

    def run_gate(self):
        # Exercise the actual early parity gate. No Docker daemon or probes are used.
        runner = _RUNNER.read_text()
        start = runner.index('\ninspect_stopped_controller() {\n')
        end = runner.index('\n[[ -r $probe_src ]]', start)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'candidate.compose.json').write_text(json.dumps({
                'services': {'city': {'healthcheck': self.render}},
            }))
            (root / 'inspect.json').write_text(json.dumps([{
                'Id': 'fixture-controller', 'Name': '/gascity-factory-city-1',
                'Image': 'fixture-guarded', 'State': {'Status': 'exited'},
                'Config': {
                    'Labels': {'com.docker.compose.project': 'gascity-factory',
                               'com.docker.compose.service': 'city', 'com.docker.compose.oneoff': 'False'},
                    'User': 'factory', 'Entrypoint': None, 'Cmd': ['sh', '/opt/factory/start-city.sh'],
                    'Healthcheck': self.inspect,
                },
                'HostConfig': {'NetworkMode': 'gascity-factory_default', 'Init': True, 'Privileged': False,
                               'CapDrop': ['ALL'], 'SecurityOpt': ['no-new-privileges:true'],
                               'RestartPolicy': {'Name': 'no'}},
                'Mounts': [{'Type': 'volume', 'Name': name, 'Destination': dest, 'RW': True}
                           for name, dest in [('fixture-data', '/factory'), ('fixture-home', '/home/factory')]],
            }]))
            setup = r'''
set -euo pipefail
install=$1
cid=fixture-controller
guarded=fixture-guarded
data=fixture-data
home=fixture-home
D=(fake_docker)
fake_docker() {
    [[ $1 == inspect && $2 == "$cid" ]] || return 99
    printf '%s\n' "$(<"$install/inspect.json")"
}
'''
            return subprocess.run(
                ['bash', '-c', setup + runner[start:end] + '\ninspect_stopped_controller\n',
                 'healthcheck-parity-test', tmp],
                cwd=_REPO, capture_output=True, text=True, timeout=10,
            )

    def test_accepts_matching_command_and_timings(self):
        call = self.run_gate()
        self.assertEqual(call.returncode, 0, call.stderr)
        self.inspect['StartInterval'] = 0
        call = self.run_gate()
        self.assertEqual(call.returncode, 0, call.stderr)

    def test_compares_explicit_start_interval_in_nanoseconds(self):
        self.render['start_interval'] = '1.5s'
        self.inspect['StartInterval'] = 1_500_000_000
        call = self.run_gate()
        self.assertEqual(call.returncode, 0, call.stderr)
        self.inspect['StartInterval'] -= 1
        self.assertNotEqual(self.run_gate().returncode, 0)

    def test_rejects_drift_even_with_matching_command(self):
        baseline = self.inspect.copy()
        for field in ('Interval', 'Timeout', 'Retries', 'StartPeriod', 'StartInterval'):
            with self.subTest(field=field):
                self.inspect = {**baseline, field: baseline.get(field, 0) + 1}
                self.assertNotEqual(self.run_gate().returncode, 0)

    def test_rejects_command_drift(self):
        self.inspect['Test'] = ['CMD-SHELL', 'true']
        self.assertNotEqual(self.run_gate().returncode, 0)

    def test_rejects_missing_or_malformed_render_fields(self):
        baseline = self.render.copy()
        for field in ('test', 'interval', 'timeout', 'retries', 'start_period', 'start_interval'):
            with self.subTest(field=field):
                self.render = {**baseline, field: None}
                self.assertNotEqual(self.run_gate().returncode, 0)
                if field != 'start_interval':
                    del self.render[field]
                    self.assertNotEqual(self.run_gate().returncode, 0)
        for interval in (5, 'unparsed', '5s\n', '0s', '0.0000000001s', '9007199.254740992s'):
            with self.subTest(interval=interval):
                self.render = {**baseline, 'interval': interval}
                self.assertNotEqual(self.run_gate().returncode, 0)


_INIT_TRIO = [
    {'Kind': 0, 'Path': '/usr'},
    {'Kind': 0, 'Path': '/usr/sbin'},
    {'Kind': 1, 'Path': '/usr/sbin/docker-init'},
]


class ProtectedImageDriftTests(unittest.TestCase):
    def run_gate(self, body, *, api_exit=0, http_status=200, endpoint=None, raw=False):
        # Source just the drift gate, with neither Docker nor a real HTTP client.
        runner = _RUNNER.read_text()
        start = runner.index('\nvalidate_protected_image_drift() {\n')
        stop = runner.index('\nno_live_users() {\n', start)
        with TemporaryDirectory(dir='/tmp') as tmp, socket.socket(socket.AF_UNIX) as sock:
            sock_path = Path(tmp) / 'engine.sock'
            sock.bind(str(sock_path))
            setup = r'''
set -euo pipefail
root=$1
fixture_endpoint=$2
api_exit=$3
payload=$4
http_status=$5
docker_context=fixture-context
cid=$(printf '%064d' 1)
D=(fake_docker)
fake_docker() {
    [[ "$*" == 'context inspect fixture-context --format {{.Endpoints.docker.Host}}' ]] || return 99
    printf '%s\n' "$fixture_endpoint"
}
curl() {
    [[ ${@: -4:1} == --unix-socket && ${@: -3:1} == "$root/engine.sock" &&
       ${@: -1} == "http://localhost/containers/$cid/changes" ]] || return 99
    printf '%s\n%s' "$payload" "$http_status"
    return "$api_exit"
}
'''
            call = subprocess.run(
                ['bash', '-c', setup + runner[start:stop] + '\nrecord_protected_image_drift\n',
                 'drift-gate-test', tmp, endpoint or f'unix://{sock_path}', str(api_exit),
                 body if raw else json.dumps(body), str(http_status)],
                cwd=_REPO, capture_output=True, text=True, timeout=10,
            )
            evidence = Path(tmp) / 'protected-image-drift.json'
            filtered = json.loads(evidence.read_text()) if evidence.exists() and evidence.stat().st_size else None
            return call, filtered

    def test_accepts_no_protected_changes(self):
        for body in ([], None, [{'Kind': 0, 'Path': '/tmp/unrelated'}]):
            with self.subTest(body=body):
                call, filtered = self.run_gate(body)
                self.assertEqual(call.returncode, 0, call.stderr)
                self.assertEqual(filtered, [])

    def test_accepts_exact_init_changes_in_any_order_and_keeps_filtered_evidence(self):
        for entries in (_INIT_TRIO, _INIT_TRIO[::-1]):
            with self.subTest(entries=entries):
                call, filtered = self.run_gate([{'Kind': 0, 'Path': '/tmp/unrelated'}, *entries])
                self.assertEqual(call.returncode, 0, call.stderr)
                self.assertEqual(filtered, entries)

    def test_rejects_partial_init_trio(self):
        call, filtered = self.run_gate(_INIT_TRIO[:2])
        self.assertEqual(call.returncode, 1, call.stderr)
        self.assertEqual(filtered, _INIT_TRIO[:2])

    def test_rejects_unexpected_protected_changes(self):
        for entries in (
            _INIT_TRIO[:2],
            _INIT_TRIO + _INIT_TRIO[:1],
            _INIT_TRIO[:2] + [{'Kind': 0, 'Path': '/usr/sbin/docker-init'}],
            _INIT_TRIO + [{'Kind': 0, 'Path': '/usr/bin'}],
            _INIT_TRIO + [{'Kind': 2, 'Path': '/opt/factory/config.toml'}],
        ):
            with self.subTest(entries=entries):
                call, filtered = self.run_gate(entries)
                self.assertEqual(call.returncode, 1, call.stderr)
                self.assertEqual(filtered, entries)

    def test_preserves_spaces_and_newlines_in_unallowed_paths(self):
        for suffix in (' other', '\nother'):
            with self.subTest(suffix=suffix):
                entries = _INIT_TRIO[:2] + [{'Kind': 1, 'Path': '/usr/sbin/docker-init' + suffix}]
                call, filtered = self.run_gate(entries)
                self.assertEqual(call.returncode, 1, call.stderr)
                self.assertEqual(filtered, entries)

    def test_refuses_invalid_engine_responses(self):
        for response in ('', '[] []', '[', '{}', '[{"Kind":9,"Path":"/tmp/unrelated"}]',
                         '[{"Kind":0,"Path":"usr"}]'):
            with self.subTest(response=response):
                call, filtered = self.run_gate(response, raw=True)
                self.assertNotEqual(call.returncode, 0)
                self.assertIsNone(filtered)

    def test_api_failure_does_not_accept_even_an_expected_body(self):
        call, filtered = self.run_gate(_INIT_TRIO, api_exit=47)
        self.assertEqual(call.returncode, 47, call.stderr)
        self.assertIsNone(filtered)

    def test_rejects_http_redirect_even_with_expected_body(self):
        call, filtered = self.run_gate(_INIT_TRIO, http_status=302)
        self.assertEqual(call.returncode, 1, call.stderr)
        self.assertIsNone(filtered)

    def test_declines_non_unix_docker_endpoint(self):
        call, filtered = self.run_gate([], endpoint='tcp://127.0.0.1:2375')
        self.assertEqual(call.returncode, 1, call.stderr)
        self.assertIsNone(filtered)


if __name__ == '__main__':
    unittest.main()
