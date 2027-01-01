"""Packet builder checks. Synthetic trees only; no Docker, no model."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from infra.reviewer import packet
from infra.tests.reviewer import fixture

ROOT = Path(__file__).resolve().parents[2]
BUILDER = ROOT / 'infra' / 'reviewer' / 'packet.py'
sys.path.insert(0, str(ROOT / 'benchmark'))
import admit  # noqa: E402  makes the trees of the dev tasks


class PacketTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def inputs(self, **changes):
        return fixture.write_inputs(self.work, **changes)

    def refusal(self, error=packet.Refused, **changes):
        with self.assertRaises(error) as caught:
            packet.build(*self.inputs(**changes))
        return caught.exception

    def test_whole_packet_holds_exactly_the_listed_inputs(self):
        built = packet.build(*self.inputs())
        self.assertEqual(len(built), 1)
        only = built[0]
        self.assertIsNone(only['bead'])
        self.assertEqual(only['requirements'], ['R1', 'R2', 'R3'])
        self.assertEqual([(file['source'], file['path']) for file in only['files']], [
            ('spec', 'spec.md'), ('plan', 'plan.json'),
            ('diff', 'internal/ledger/hold.go'), ('diff', 'internal/ledger/hold_test.go'),
            ('diff', 'internal/render/render.go'), ('diff', 'internal/render/render_test.go'),
            ('code', 'internal/ledger/hold.go'), ('test', 'internal/ledger/hold_test.go'),
            ('code', 'internal/render/render.go'), ('test', 'internal/render/render_test.go'),
            # Unchanged, named by the plan's reads.
            ('code', 'internal/ledger/ledger.go'),
        ])
        self.assertEqual(packet.packet_text(only, 'spec', 'spec.md'), fixture.SPEC)
        self.assertEqual(packet.packet_text(only, 'code', 'internal/ledger/hold.go'), fixture.HOLD_CANDIDATE)
        # A reviewer may call a test file code; the path decides.
        self.assertEqual(packet.packet_text(only, 'code', 'internal/ledger/hold_test.go'), fixture.HOLD_TEST)
        self.assertIsNone(packet.packet_text(only, 'code', 'main.go'))
        plan = json.loads(packet.packet_text(only, 'plan', 'plan.json'))
        self.assertEqual([set(bead) for bead in plan['beads']],
                         [{'id', 'title', 'criteria', 'files', 'test_files'}] * 2)
        self.assertNotIn('TRAP-TEXT-NOT-FOR-REVIEWERS', packet.render(only))

    def test_diff_numbers_lines_of_the_new_file(self):
        diff = packet.numbered_diff('a.go', 'one\ntwo\nthree\n', 'one\n2\nthree\nfour')
        self.assertEqual(diff, (
            '--- a/a.go\n+++ b/a.go\n@@ -1,3 +1,4 @@\n'
            '    1  one\n'
            '      -two\n'
            '    2 +2\n'
            '    3  three\n'
            '    4 +four\n\\ No newline at end of file\n'
        ))
        self.assertEqual(packet.numbered_diff('new.go', None, 'x\n'),
                         '--- /dev/null\n+++ b/new.go\n@@ -0,0 +1,1 @@\n    1 +x\n')
        self.assertEqual(packet.numbered_diff('old.go', 'x\n', None),
                         '--- a/old.go\n+++ /dev/null\n@@ -1,1 +0,0 @@\n      -x\n')
        built = packet.build(*self.inputs())[0]
        self.assertIn('   11 +\treturn now <= h.Expiry\n', packet.packet_text(built, 'diff', 'internal/ledger/hold.go'))

    def test_same_inputs_give_the_same_bytes_and_load_back(self):
        first = packet.build(*self.inputs())
        second = packet.build(self.work / 'spec.md', self.work / 'plan.json',
                              self.work / 'base', self.work / 'candidate')
        self.assertEqual(packet.canonical(first[0]), packet.canonical(second[0]))
        summary = packet.write_packets(self.work / 'out', first)
        loaded, digest = packet.load(self.work / 'out' / 'packet.json')
        self.assertEqual(loaded, first[0])
        self.assertEqual(digest, summary[0]['sha256'])
        self.assertEqual(os.stat(self.work / 'out' / 'packet.json').st_mode & 0o777, 0o600)
        # Any edit, even to spacing, is a different packet.
        pretty = self.work / 'pretty.json'
        pretty.write_text(json.dumps(loaded, indent=1))
        with self.assertRaises(packet.Refused) as caught:
            packet.load(pretty)
        self.assertEqual(caught.exception.reason, 'invalid_packet')

    def large(self, marker, lines):
        return 'package big\n\n' + ''.join(f'// {marker} line {number:06d} of generated filler text\n'
                                           for number in range(lines))

    def test_oversized_packet_splits_by_bead(self):
        candidate = {**fixture.CANDIDATE_FILES,
                     'internal/ledger/hold.go': fixture.HOLD_CANDIDATE + self.large('ledger', 700),
                     'internal/render/render.go': fixture.RENDER_CANDIDATE + self.large('render', 700)}
        built = packet.build(*self.inputs(candidate=candidate))
        self.assertEqual([item['bead'] for item in built], ['B1', 'B2'])
        self.assertEqual([item['requirements'] for item in built], [['R1', 'R2'], ['R3']])
        for item in built:
            self.assertLessEqual(packet.rendered_bytes(item), packet.PACKET_LIMIT_BYTES)
        first = packet.render(built[0])
        self.assertIn('ledger line 000699', first)
        self.assertNotIn('render line', first)
        self.assertNotIn('internal/render/render.go', first)
        # Nothing was cut: both halves of the change are present in full.
        self.assertEqual(packet.packet_text(built[1], 'code', 'internal/render/render.go'),
                         candidate['internal/render/render.go'])
        names = [entry['path'] for entry in packet.write_packets(self.work / 'out', built)]
        self.assertEqual(names, ['packet-B1.json', 'packet-B2.json'])

    def test_one_bead_too_large_cannot_be_reviewed(self):
        candidate = {**fixture.CANDIDATE_FILES,
                     'internal/ledger/hold.go': fixture.HOLD_CANDIDATE + self.large('ledger', 1400)}
        error = self.refusal(packet.CannotReview, candidate=candidate)
        self.assertEqual((error.reason, error.detail), ('packet_too_large', 'B1'))
        # A single file past the limit is caught before it is compared line by line.
        candidate['internal/ledger/hold.go'] = self.large('ledger', 4000)
        error = self.refusal(packet.CannotReview, candidate=candidate)
        self.assertEqual(error.reason, 'packet_too_large')

    def test_single_bead_plan_too_large_cannot_be_reviewed(self):
        candidate = {**fixture.CANDIDATE_FILES,
                     'internal/ledger/hold.go': fixture.HOLD_CANDIDATE + self.large('ledger', 1400)}
        candidate.pop('internal/render/render_test.go')
        candidate['internal/render/render.go'] = fixture.RENDER_BASE
        error = self.refusal(packet.CannotReview, candidate=candidate, beads=fixture.default_beads()[:1])
        self.assertEqual((error.reason, error.detail), ('packet_too_large', 'B1'))

    def test_split_refuses_a_change_no_bead_owns(self):
        candidate = {**fixture.CANDIDATE_FILES, 'main.go': 'package main\n\nfunc main() { println() }\n',
                     'internal/ledger/hold.go': fixture.HOLD_CANDIDATE + self.large('ledger', 700),
                     'internal/render/render.go': fixture.RENDER_CANDIDATE + self.large('render', 700)}
        error = self.refusal(packet.CannotReview, candidate=candidate)
        self.assertEqual((error.reason, error.detail), ('unowned_change', 'main.go'))

    def test_forbidden_inputs_are_refused(self):
        oracle = {'args': ['balance'], 'stdin': '', 'exit': 0, 'stdout': 'x\n', 'stderr': ''}
        case = json.dumps([oracle])
        gate = {'stage': 'red', 'result': 'pass'}
        event = {'type': 'system', 'subtype': 'init', 'model': 'm'}
        message = {'role': 'assistant', 'content': 'sample transcript'}
        transcript = json.dumps(event) + '\n' + json.dumps(message) + '\n'
        added = {
            'oracle suite by name': ({'suite.json': '[]\n'}, 'oracle_file'),
            'reference patch': ({'reference.patch': 'diff\n'}, 'oracle_file'),
            'seed patch in a subdirectory': ({'internal/seed.patch': 'diff\n'}, 'oracle_file'),
            'wrong solution': ({'wrong/a.patch': 'diff\n'}, 'oracle_file'),
            'name spelled in another case': ({'Suite.JSON': '[]\n'}, 'oracle_file'),
            'review corpus key': ({'C1/answer-key/notes.txt': 'x\n'}, 'oracle_file'),
            'review corpus answer': ({'answer.json': '{}\n'}, 'oracle_file'),
            'corrected version': ({'clean.patch': 'diff\n'}, 'oracle_file'),
            'wrong version': ({'wrong.patch': 'diff\n'}, 'oracle_file'),
            'review corpus answer under another name': (
                {'notes.txt': '{"id": "C1", "category": "boundary-value", "planted": []}'}, 'oracle_file'),
            'oracle cases under another name': ({'notes.txt': case}, 'oracle_file'),
            'oracle cases wrapped': ({'cases.json': json.dumps({'cases': [oracle]})}, 'oracle_file'),
            'oracle case with BOM': ({'notes.txt': '\ufeff' + case}, 'oracle_file'),
            'oracle cases in JSONL': ({'notes.txt': (json.dumps(oracle) + '\n') * 2}, 'oracle_file'),
            'single oracle case': ({'notes.txt': json.dumps(oracle)}, 'oracle_file'),
            'nested oracle cases': ({'notes.txt': json.dumps({'wrap': {'A': [None, oracle]}})}, 'oracle_file'),
            'oracle suite cut off mid-line': ({'notes.txt': '[' + json.dumps(oracle) + ',{"args":'}, 'oracle_file'),
            'only oracle case cut off': ({'notes.txt': '{"args":["balance"],"stdout":'}, 'unclassified_content'),
            'oracle case in prose': ({'notes.txt': 'Output: ' + json.dumps(oracle)}, 'oracle_file'),
            'gate result array': ({'notes.txt': json.dumps([gate])}, 'gate_file'),
            'gate result JSONL': ({'notes.txt': '{}\n' + json.dumps(gate)}, 'gate_file'),
            'Go test JSONL': ({'notes.txt': '{"Action":"pass","Package":"test"}\n'}, 'gate_file'),
            'agent event array': ({'notes.txt': json.dumps([event])}, 'transcript'),
            'role and content array': ({'notes.txt': json.dumps([message])}, 'transcript'),
            'messages object': ({'notes.txt': json.dumps({'messages': [message]})}, 'transcript'),
            'unknown structured content': ({'notes.txt': '{"opaque": [1, 2]}'}, 'unclassified_content'),
            'unknown JSON array': ({'notes.txt': '[1, 2]'}, 'unclassified_content'),
            'oversized unknown array with BOM': (
                {'notes.txt': '\ufeff[1, 2]' + ' ' * (2 * packet.PACKET_LIMIT_BYTES)}, 'unclassified_content'),
            'fenced string array': ({'notes.txt': '```json\n["opaque"]\n```'}, 'unclassified_content'),
            'duplicate JSON key': ({'notes.txt': '{"opaque": 1, "opaque": 2}'}, 'unclassified_content'),
            'unreadable JSON file': ({'notes.json': 'unrecognized representation'}, 'unclassified_content'),
            'oracle verdict': ({'out.json': '{"reason": "pass", "suite_sha256": "00", "passed": 3}'}, 'gate_file'),
            'gate ledger': ({'ledger.json': '{"gates": {"red": "pass"}, "run_id": "r"}'}, 'gate_file'),
            'attempt count': ({'run.json': '{"bead": "B1", "attempts": 2}'}, 'gate_file'),
            'another review': ({'review.json': '{"verdict": "request_changes", "findings": []}'}, 'gate_file'),
            'factory state': ({'.gc/state.toml': 'x = 1\n'}, 'gate_file'),
            'bead store': ({'.beads/issues.db': 'x\n'}, 'gate_file'),
            'transcript by extension': ({'session.jsonl': 'hello\n'}, 'transcript'),
            'transcript by content': ({'worker.log': transcript}, 'transcript'),
            'transcript cut off mid-line': ({'worker.log': transcript + '{"type":"assist'}, 'transcript'),
            # The two shapes infra/pilot-workflow/check writes.
            'gate script pass': ({'artifacts/red.json': json.dumps(
                {'stage': 'red', 'result': 'pass', 'commit': '0' * 40, 'bead': 'B1'}, indent=2)}, 'gate_file'),
            'gate script failure': ({'artifacts/green.json': json.dumps(
                {'stage': 'green', 'result': 'fail', 'reason': 'tests failed', 'bead': 'B1'}, indent=2)}, 'gate_file'),
            'single stream event': ({'event.json': '{"type": "result", "subtype": "success"}'}, 'transcript'),
            'agent directory': ({'.cursor/chat.txt': 'reasoning\n'}, 'transcript'),
        }
        for label, (files, reason) in added.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as work:
                with self.assertRaises(packet.Refused) as caught:
                    packet.build(*fixture.write_inputs(work, candidate={**fixture.CANDIDATE_FILES, **files}))
                self.assertEqual(caught.exception.reason, reason)
                self.assertNotIsInstance(caught.exception, packet.CannotReview)

    def test_every_dev_reference_builds(self):
        tasks = sorted((ROOT / 'benchmark' / 'dev').glob('*/reference.patch'))
        self.assertEqual(len(tasks), 9)
        for reference in tasks:
            task = reference.parent
            with self.subTest(task.name), tempfile.TemporaryDirectory() as work:
                base, candidate = Path(work) / 'base', Path(work) / 'candidate'
                seed = [path for path in [task / 'seed.patch'] if path.exists()]
                admit.make_tree(base, seed)
                admit.make_tree(candidate, [*seed, reference])
                for bead in json.loads((task / 'plan.json').read_text())['beads']:
                    for path in bead['test_files']:  # the reference has no tests; the workers would write them
                        (candidate / path).write_text('package stub\n')
                built = packet.build(task / 'spec.md', task / 'plan.json', base, candidate)
                self.assertTrue(all(packet.rendered_bytes(only) <= packet.PACKET_LIMIT_BYTES for only in built))

    def test_go_source_may_hold_braces_and_quotes_but_no_protected_json(self):
        oracle = '{"args": ["balance"], "stdin": "", "exit": 0, "stdout": "x", "stderr": ""}'
        gate, message = '{"stage": "red", "result": "pass"}', '{"role": "assistant", "content": "x"}'
        answer = '{"kind": "defect", "category": "weak-test", "planted": [1]}'
        head = 'package cli\n\nvar names = []string{"check", "balance"}\nvar sizes = map[string]int{"a": 1}\n'
        accepted = {
            'plain Go': head + 'var table = []row{\n\t{"a", 1},\n\t{"b": 2},\n}\n',
            'after a comment': '// A note on "x".\n' + head,
            'patterns in strings': head + 'const a, b, c, d = "[", "{", `[A-Z]{2}-[0-9]+`, "{x}"\n// [x] and {y}\n',
            'quotes and braces in strings': head + 'const a, b = "say \\"x\\" {", `{x "y"}`\n\nvar r = \'"\'\n',
        }
        refused = {
            'oracle case': (head + f'const c = `{oracle}`\n', 'oracle_file'),
            'oracle case in a damaged list': (head + f'const c = `{{"cases": [{oracle}, {{"args":`\n', 'oracle_file'),
            'oracle case with a repeated key': (head + f'const c = `{oracle[:-1]}, "exit": 1}}`\n', 'oracle_file'),
            'corpus answer': (head + f'const c = `{answer}`\n', 'oracle_file'),
            'answer of a clean change': (head + 'const c = `{"schema": 1, "id": "C01", "kind": "clean"}`\n', 'oracle_file'),
            'task record': (head + 'const c = `{"schema": 1, "id": "D1", "base_tree": "x"}`\n', 'oracle_file'),
            'oracle case with generated input': (head + 'const c = `{"args": [], "exit": 0, "stdin_gen": {}}`\n', 'oracle_file'),
            'oracle case with a hash': (head + 'const c = `{"args": [], "exit": 0, "stderr_sha256": "x"}`\n', 'oracle_file'),
            'oracle case under a repeated key': (head + f'const c = `{{"cases": [{oracle}], "cases": []}}`\n', 'oracle_file'),
            'gate record as Go code': (head + 'var g = map[string]string{"stage": "red", "result": "pass"}\n', 'gate_file'),
            'oracle case in an escaped string': (head + 'const c = "' + oracle.replace('"', '\\"') + '"\n', 'oracle_file'),
            'oracle case with a trailing comma': (head + f'const c = `{oracle[:-1]},}}`\n', 'unclassified_content'),
            'cut-off list': (head + 'const c = `[{"args": ["balance"]},`\n', 'unclassified_content'),
            'cut-off oracle case': (head + f'const c = `{oracle[:30]}`\n', 'unclassified_content'),
            'cut-off case over line comments': (head + '// {\n// "args": ["balance"],\n', 'unclassified_content'),
            'cut-off case in a block comment': (head + f'/* {oracle[:30]} */\n', 'unclassified_content'),
            'unknown JSON in a raw string': (head + 'const c = `{"sku": "AB-123"}`\n', 'unclassified_content'),
            'a literal that does not end': (head + 'const c = `x\n', 'unclassified_content'),
            'a comment that does not end': (head + '/* x\n', 'unclassified_content'),
            'a number too long for Python': (head + 'var n = row{"a": ' + '9' * 5000 + '}\n', 'unclassified_content'),
            'gate record': (head + f'const c = `{gate}`\n', 'gate_file'),
            'transcript': (head + f'/*\n{message}\n*/\n', 'transcript'),
            'a suite that is only named Go': (f'[{oracle}]\n', 'oracle_file'),
            'a cut-off suite that is only named Go': ('{"args": ["balance"], "stdout":\n', 'unclassified_content'),
            'damaged JSON before the package clause': ('{"opaque": \npackage cli\n', 'unclassified_content'),
            'damaged JSON with the word package in it': ('{"opaque": "package cli\n', 'unclassified_content'),
        }
        for label, text in accepted.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as work:
                files = {**fixture.CANDIDATE_FILES, 'internal/cli/names.go': text}
                packet.build(*fixture.write_inputs(work, candidate=files))
                # The same text is refused in any other file.
                files = {**fixture.CANDIDATE_FILES, 'internal/cli/names.txt': text}
                with self.assertRaises(packet.Refused):
                    packet.build(*fixture.write_inputs(Path(work) / 'other', candidate=files))
        for label, (text, reason) in refused.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as work:
                files = {**fixture.CANDIDATE_FILES, 'internal/cli/names.go': text}
                with self.assertRaises(packet.Refused) as caught:
                    packet.build(*fixture.write_inputs(work, candidate=files))
                self.assertEqual(caught.exception.reason, reason)

    def test_go_source_that_takes_long_to_rule_out_is_refused(self):
        for length in (2 * packet.PACKET_LIMIT_BYTES - 100, 4 * packet.PACKET_LIMIT_BYTES):
            with self.subTest(length):
                started = time.monotonic()
                self.assertEqual(packet.go_content('{"a":' * (length // 5)), 'unclassified_content')
                self.assertLess(time.monotonic() - started, 5)

    def test_only_go_files_short_enough_for_a_packet_get_the_go_rule(self):
        go = 'package cli\n\nvar names = []string{"a", "b"}\n'
        self.assertIsNone(packet.source_content('names.go', go))
        self.assertEqual(packet.source_content('names.txt', go), 'unclassified_content')
        padding = '// padding\n' * (2 * packet.PACKET_LIMIT_BYTES // 11)
        self.assertEqual(packet.source_content('names.go', go + padding), 'unclassified_content')

    def test_load_checks_protected_json_in_a_go_diff(self):
        built = packet.build(*self.inputs())[0]
        case = '{"args": [], "stdin": "", "exit": 0,\n"stdout": "sample", "stderr": ""}'
        go = f'package cli\n\nvar names = []string{{"a", "b"}}\n\nconst c = `{case}`\n'
        path = self.work / 'packet.json'
        for label, text in (('removed', packet.numbered_diff('c.go', go, None)),
                            ('added', packet.numbered_diff('c.go', None, go))):
            with self.subTest(label):
                path.write_bytes(packet.canonical(
                    {**built, 'files': [*built['files'], {'source': 'diff', 'path': 'c.go', 'text': text}]}))
                with self.assertRaises(packet.Refused) as caught:
                    packet.load(path)
                self.assertEqual(caught.exception.reason, 'oracle_file')

    def test_load_checks_damaged_json_on_both_sides_of_a_diff(self):
        built = packet.build(*self.inputs())[0]
        cut = '{"args": ["balance"],\n"stdout":'
        plain = 'package cli\n\nvar names = []string{"a", "b"}\n' + '\n' * 9 + 'const c = `\n'
        quoted, clean = plain + cut + '\n`\n', plain + 'x\n`\n'
        path = self.work / 'packet.json'

        def refusal(name, old, new, shown):
            files = [*built['files'], {'source': 'diff', 'path': name, 'text': packet.numbered_diff(name, old, new)}]
            if shown is not None:
                files.append({'source': 'code', 'path': name, 'text': shown})
            path.write_bytes(packet.canonical({**built, 'files': files}))
            try:
                packet.load(path)
            except packet.Refused as exc:
                return exc.reason
            return None

        self.assertIsNone(refusal('c.go', clean, clean.replace('"b"', '"c"'), clean.replace('"b"', '"c"')))
        self.assertIsNone(refusal('c.go', clean, None, None))
        self.assertIsNone(refusal('c.go', None, clean.rstrip('\n'), clean.rstrip('\n')))
        for label, arguments in (('removed', ('c.go', quoted, clean, clean)), ('added', ('c.go', clean, quoted, quoted)),
                                 ('deleted', ('c.go', quoted, None, None)),
                                 # The changed line is far from the JSON, so no hunk shows it.
                                 ('unchanged', ('c.go', quoted, quoted.replace('"b"', '"c"'), quoted.replace('"b"', '"c"'))),
                                 ('a diff of another file', ('c.go', clean, clean.replace('"b"', '"c"'), clean)),
                                 ('a diff without its file', ('c.go', clean, clean.replace('"b"', '"c"'), None)),
                                 ('not Go', ('c.txt', cut, 'x\n', 'x\n')), ('added, not Go', ('c.txt', 'x\n', cut, 'x\n'))):
            with self.subTest(label):
                self.assertEqual(refusal(*arguments), 'unclassified_content')

    def test_the_file_before_a_diff_is_recovered_from_the_file_after_it(self):
        lines = [f'line {number}\n' for number in range(40)]
        changed = ['new\n', *lines[:10], *lines[12:25], 'x\n', *lines[26:39], 'end']
        for old, new in ((lines, changed), (changed, lines), ([], lines), (lines, []), (lines[:-1] + ['last'], lines)):
            old, new = ''.join(old), ''.join(new)
            diff = packet.numbered_diff('a.go', old, new)
            self.assertEqual(packet.text_before(diff, new).removesuffix('\n'), old.removesuffix('\n'))
        self.assertIsNone(packet.text_before(packet.numbered_diff('a.go', 'a\n', 'b\n'), 'c\n'))

    def test_load_checks_plan_view_and_diff_content(self):
        built = packet.build(*self.inputs())[0]
        plan = next(file for file in built['files'] if file['source'] == 'plan')
        case = {'args': [], 'stdin': '', 'exit': 0, 'stdout': 'sample output', 'stderr': ''}
        cases = json.dumps([case], indent=2)
        removed = packet.numbered_diff('notes.txt', cases, None)
        added = packet.numbered_diff('notes.txt', None, cases)
        plan_view = json.loads(plan['text'])
        plan_view['beads'][0]['title'] = json.dumps(case)
        path = self.work / 'packet.json'
        for label, files, reason in (
                ('removed diff', [*built['files'], {'source': 'diff', 'path': 'notes.txt', 'text': removed}], 'oracle_file'),
                ('added diff', [*built['files'], {'source': 'diff', 'path': 'notes.txt', 'text': added}], 'oracle_file'),
                ('unknown plan field', [built['files'][0], {**plan, 'text': '{"beads": [], "secret": []}'},
                                        *built['files'][2:]], 'unclassified_content'),
                ('JSON in a plan string', [built['files'][0], {**plan, 'text': json.dumps(plan_view)},
                                           *built['files'][2:]], 'oracle_file')):
            with self.subTest(label):
                path.write_bytes(packet.canonical({**built, 'files': files}))
                with self.assertRaises(packet.Refused) as caught:
                    packet.load(path)
                self.assertEqual(caught.exception.reason, reason)

    def test_forbidden_file_removed_by_the_candidate_is_refused(self):
        error = self.refusal(base={**fixture.BASE_FILES, 'suite.json': '[]\n'})
        self.assertEqual(error.reason, 'oracle_file')

    def test_forbidden_base_content_is_refused_before_sizing(self):
        path = 'old-cases.txt'
        case = {'args': [], 'stdin': '', 'exit': 0, 'stdout': 'sample output', 'stderr': ''}
        # Large enough to fail packet sizing if the preflight skips the base text.
        base = {**fixture.BASE_FILES, path: json.dumps(case) + ' ' * (2 * packet.PACKET_LIMIT_BYTES)}
        for label, candidate in (
                ('deleted', fixture.CANDIDATE_FILES),
                ('rewritten', {**fixture.CANDIDATE_FILES, path: 'No old cases here.\n'})):
            with self.subTest(label):
                error = self.refusal(base=base, candidate=candidate)
                self.assertEqual((error.reason, error.detail), ('oracle_file', path))

    def test_forbidden_reads_and_operator_inputs_are_refused(self):
        beads = fixture.default_beads()
        beads[0]['reads'].append({'path': '.gc/gate-output.txt', 'symbols': []})
        self.assertEqual(self.refusal(beads=beads).reason, 'gate_file')
        beads = fixture.default_beads()
        beads[0]['reads'].append({'path': 'docs/log.txt', 'symbols': []})
        candidate = {**fixture.CANDIDATE_FILES, 'docs/log.txt': '{"type":"user","message":{}}\n{"role":"assistant"}\n'}
        base = {**fixture.BASE_FILES, 'docs/log.txt': candidate['docs/log.txt']}
        self.assertEqual(self.refusal(beads=beads, base=base, candidate=candidate).reason, 'transcript')
        spec, plan, base, candidate = fixture.write_inputs(self.work / 'named')
        suite = spec.with_name('suite.json')
        spec.rename(suite)
        with self.assertRaises(packet.Refused) as caught:
            packet.build(suite, plan, base, candidate)
        self.assertEqual(caught.exception.reason, 'oracle_file')

    def test_unchanged_forbidden_file_outside_the_packet_is_not_read(self):
        extra = {'testdata/suite.json': '[]\n'}
        built = packet.build(*self.inputs(base={**fixture.BASE_FILES, **extra},
                                          candidate={**fixture.CANDIDATE_FILES, **extra}))
        self.assertNotIn('suite.json', packet.render(built[0]))

    def test_unsupported_trees_and_inputs_are_refused(self):
        spec, plan, base, candidate = self.inputs()
        (candidate / 'link.go').symlink_to(candidate / 'main.go')
        with self.assertRaises(packet.Refused) as caught:
            packet.build(spec, plan, base, candidate)
        self.assertEqual((caught.exception.reason, caught.exception.detail), ('unsupported_tree', 'link.go'))
        (candidate / 'link.go').unlink()
        (candidate / '.git').mkdir()
        with self.assertRaises(packet.Refused) as caught:
            packet.build(spec, plan, base, candidate)
        self.assertEqual(caught.exception.reason, 'unsupported_tree')
        (candidate / '.git').rmdir()
        with self.assertRaises(packet.Refused) as caught:
            packet.build(spec, plan, base, base)
        self.assertEqual(caught.exception.reason, 'no_change')
        (candidate / 'internal/ledger/hold_test.go').unlink()
        with self.assertRaises(packet.Refused) as caught:
            packet.build(spec, plan, base, candidate)
        self.assertEqual(caught.exception.reason, 'missing_test_file')

    def test_missing_or_unlistable_tree_is_refused(self):
        spec, plan, base, candidate = self.inputs()
        for label, trees in {'missing base': (self.work / 'no-such', candidate),
                             'missing candidate': (base, self.work / 'no-such'),
                             'base is a file': (spec, candidate)}.items():
            with self.subTest(label):
                status, result = self.run_builder('--spec', spec, '--plan', plan, '--base', trees[0],
                                                  '--candidate', trees[1], '--output', self.work / 'out')
                self.assertEqual((status, result['status'], result['reason']), (3, 'refused', 'unreadable_input'))
                self.assertFalse((self.work / 'out').exists())
        if os.geteuid() == 0:
            self.skipTest('root can list any directory')
        (base / 'internal').chmod(0)
        self.addCleanup((base / 'internal').chmod, 0o755)
        with self.assertRaises(PermissionError):
            packet.build(spec, plan, base, candidate)

    def test_read_that_no_tree_has_is_refused(self):
        beads = fixture.default_beads()
        beads[0]['reads'].append({'path': 'internal/gone.go', 'symbols': []})
        error = self.refusal(beads=beads)
        self.assertEqual((error.reason, error.detail), ('missing_read_file', 'internal/gone.go'))
        # One the candidate deleted is still shown, as its diff.
        built = packet.build(*fixture.write_inputs(self.work / 'deleted', beads=beads,
                                                   base={**fixture.BASE_FILES, 'internal/gone.go': 'package x\n'}))
        self.assertIn('-package x', packet.packet_text(built[0], 'diff', 'internal/gone.go'))

    def test_split_refuses_a_bead_that_changed_nothing(self):
        candidate = {**fixture.CANDIDATE_FILES,
                     'internal/ledger/hold.go': fixture.HOLD_CANDIDATE + self.large('ledger', 700),
                     'internal/render/render.go': fixture.RENDER_CANDIDATE + self.large('render', 700),
                     'internal/idle/idle_test.go': 'package idle\n'}
        beads = [*fixture.default_beads(),
                 fixture.bead('B3', 'main.go', 'internal/idle/idle_test.go', ['R3'])]
        base = {**fixture.BASE_FILES, 'internal/idle/idle_test.go': 'package idle\n'}
        error = self.refusal(packet.CannotReview, candidate=candidate, base=base, beads=beads)
        self.assertEqual((error.reason, error.detail), ('bead_without_change', 'B3'))

    def test_executable_bit_change_is_in_the_diff(self):
        spec, plan, base, candidate = self.inputs()
        (base / 'main.go').chmod(0o755)
        (candidate / 'internal/ledger/hold_test.go').chmod(0o755)
        built = packet.build(spec, plan, base, candidate)[0]
        self.assertEqual(packet.packet_text(built, 'diff', 'main.go'),
                         'old mode 100755\nnew mode 100644\n--- a/main.go\n+++ b/main.go\n')
        self.assertTrue(packet.packet_text(built, 'diff', 'internal/ledger/hold_test.go')
                        .startswith('new file mode 100755\n--- /dev/null\n'))
        self.assertNotIn(' mode ', packet.packet_text(built, 'diff', 'internal/ledger/hold.go'))
        # A mode change alone is a change.
        spec, plan, base, _ = fixture.write_inputs(self.work / 'alone', base=fixture.CANDIDATE_FILES)
        candidate = fixture.write_tree(self.work / 'alone' / 'mode-only', fixture.CANDIDATE_FILES)
        (candidate / 'main.go').chmod(0o755)
        only = packet.build(spec, plan, base, candidate)[0]
        self.assertIn('old mode 100644\nnew mode 100755\n', packet.packet_text(only, 'diff', 'main.go'))

    def test_very_repetitive_file_is_diffed_in_bounded_time(self):
        # Exact matching of these takes minutes.
        code = ('from infra.reviewer import packet\n'
                'diff = packet.numbered_diff("a", "\\n" * 40000, "\\n" * 40001)\n'
                'assert diff.count("\\n") > 3\n')
        subprocess.run([sys.executable, '-B', '-c', code], cwd=ROOT, timeout=30, check=True)

    def test_build_never_returns_a_packet_the_runner_refuses(self):
        error = self.refusal(candidate={**fixture.CANDIDATE_FILES, 'odd\nname.go': 'package main\n'})
        self.assertEqual((error.reason, error.detail), ('invalid_packet', 'invalid file path'))

    def test_criterion_without_requirements_is_an_invalid_plan(self):
        beads = fixture.default_beads()
        beads[1]['criteria'][0]['requirements'] = []
        self.assertEqual(self.refusal(beads=beads).reason, 'invalid_plan')

    def test_packets_are_not_written_inside_the_repository(self):
        spec, plan, base, candidate = self.inputs()
        output = ROOT / 'infra' / 'reviewer' / 'packet-output-test'
        self.addCleanup(shutil.rmtree, output, ignore_errors=True)
        status, result = self.run_builder('--spec', spec, '--plan', plan, '--base', base,
                                          '--candidate', candidate, '--output', output)
        self.assertEqual((status, result['status'], result['reason']), (3, 'refused', 'invalid_output'))
        self.assertFalse(output.exists())

    def test_binary_change_cannot_be_reviewed(self):
        spec, plan, base, candidate = self.inputs()
        (candidate / 'internal/ledger/hold.go').write_bytes(b'package ledger\n\xff\xfe\n')
        with self.assertRaises(packet.CannotReview) as caught:
            packet.build(spec, plan, base, candidate)
        self.assertEqual(caught.exception.reason, 'binary_file')

    def test_plan_must_be_ready_and_match_the_spec(self):
        spec, plan, base, candidate = self.inputs()
        draft = json.loads(plan.read_text())
        for label, change in {
            'other spec': {'spec_sha256': '0' * 64}, 'blocked': {'status': 'blocked'},
            'schema 1': {'schema': 1}, 'no beads': {'beads': []},
            'unknown requirement': {'beads': [fixture.bead('B1', 'main.go', 'main_test.go', ['R9'])]},
            'path escape': {'beads': [fixture.bead('B1', '../main.go', 'main_test.go', ['R1'])]},
        }.items():
            with self.subTest(label):
                plan.write_text(json.dumps({**draft, **change}))
                with self.assertRaises(packet.Refused) as caught:
                    packet.build(spec, plan, base, candidate)
                self.assertEqual(caught.exception.reason, 'invalid_plan')

    def run_builder(self, *arguments):
        done = subprocess.run([sys.executable, '-I', str(BUILDER), *map(str, arguments)],
                              capture_output=True, text=True, timeout=60, check=False)
        return done.returncode, json.loads(done.stdout)

    def test_command_reports_built_cannot_review_and_refused(self):
        spec, plan, base, candidate = self.inputs()
        common = ('--spec', spec, '--plan', plan, '--base', base)
        status, result = self.run_builder(*common, '--candidate', candidate, '--output', self.work / 'out')
        self.assertEqual((status, result['status']), (0, 'built'))
        self.assertEqual([entry['path'] for entry in result['packets']], ['packet.json'])
        packet.load(self.work / 'out' / 'packet.json')

        (candidate / 'internal/ledger/hold.go').write_text(self.large('ledger', 4000))
        status, result = self.run_builder(*common, '--candidate', candidate, '--output', self.work / 'large')
        self.assertEqual((status, result['status'], result['reason']), (2, 'cannot_review', 'packet_too_large'))
        self.assertFalse((self.work / 'large').exists())

        (candidate / 'suite.json').write_text('[]\n')
        status, result = self.run_builder(*common, '--candidate', candidate, '--output', self.work / 'forbidden')
        self.assertEqual((status, result['status'], result['reason']), (3, 'refused', 'oracle_file'))
        self.assertFalse((self.work / 'forbidden').exists())


if __name__ == '__main__':
    unittest.main()
