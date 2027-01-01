#!/usr/bin/env python3
"""Build review packets from a candidate tree, its base tree, the spec and the plan."""

import argparse
from collections import Counter
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
from tempfile import TemporaryDirectory

if not __package__:  # run as a script, possibly with -I
    sys.path.append(str(Path(__file__).resolve().parents[2]))
from infra.planner import preflight  # noqa: E402
from infra.planner.scope import normalized_parts  # noqa: E402

CHECKOUT = Path(__file__).resolve().parents[2]
# Applies to the rendered text that follows PACKET START, not to packet.json.
PACKET_LIMIT_BYTES = 96 * 1024
PACKET_FILE_LIMIT_BYTES = 4 * 1024 * 1024
SOURCES = ('spec', 'plan', 'diff', 'code', 'test')
SPEC_PATH = 'spec.md'
PLAN_PATH = 'plan.json'
LINE = re.compile(r'[^\n]*\n|[^\n]+')
# Above this many equal line pairs, exact matching of one file can run for hours.
EXACT_MATCH_PAIRS = 1_000_000

# Names that mark oracle material (section 2.2), factory and gate state, or
# agent conversations. Matched on any path component, ignoring case and
# Unicode aliases.
FORBIDDEN_NAMES = {
    'suite.json': 'oracle_file', 'reference.patch': 'oracle_file', 'seed.patch': 'oracle_file',
    'wrong': 'oracle_file',
    # The private half of a review corpus package (corpus.py), and its files on their own.
    'answer-key': 'oracle_file', 'answer.json': 'oracle_file', 'clean.patch': 'oracle_file',
    'wrong.patch': 'oracle_file',
    '.gc': 'gate_file', '.beads': 'gate_file',
    '.cursor': 'transcript', '.claude': 'transcript', '.codex': 'transcript', '.grok': 'transcript',
    '.pi': 'transcript', '.agents': 'transcript',
}
# An oracle case has args, exit and some form of its streams. A stream can be generated, or given by its hash.
ORACLE_STREAM_KEYS = frozenset({'stdin', 'stdin_gen', 'stdout', 'stdout_sha256', 'stderr', 'stderr_sha256'})
# Keys of an oracle verdict, a gate ledger, a batch manifest or another review's findings file.
RESULT_KEYS = frozenset({'suite_sha256', 'gate', 'gates', 'verdict', 'findings', 'attempts', 'oracle'})
JSON_OBJECT_START = re.compile(r'\{[ \t\r\n]*"')
JSON_START = re.compile(r'(?P<object>\{)[ \t\r\n]*"|(?m:^[ \t]*\ufeff?(?P<array>\[)[ \t\r\n]*(?=[{"\[]))')
JSON_DECODER = json.JSONDecoder(object_pairs_hook=preflight.unique_json_object)


def every_value(pairs):
    """An object in which a repeated key hides nothing from json_nodes."""
    value = dict(pairs)
    return value if len(value) == len(pairs) else {**value, '': [item for _, item in pairs]}


GO_JSON_DECODER = json.JSONDecoder(object_pairs_hook=every_value)
# Characters go_content may read in tries that fail. The stockroom files and dev references need under 5,000.
GO_WASTED_LIMIT = 1_000_000
GO_PACKAGE = re.compile(r'\ufeff?\s*package [A-Za-z_]\w*')
# A comment, a literal, or the start of one that does not end.
GO_TOKEN = re.compile(r'''//[^\n]*|/\*[\s\S]*?\*/|`[^`]*`|"(?:[^"\\\n]|\\[^\n])*"|'(?:[^'\\\n]|\\[^\n])+'|/\*|[`"']''')
GO_ESCAPE = re.compile(r'\\([^\n])')
HUNK = re.compile(r'^@@ -\d+,\d+ \+(\d+),(\d+) @@')
DIFF_ROW = re.compile(r'^(?: {6}-|(?P<current>[ 0-9]{5}[0-9]* [ +]))')


class Refused(Exception):
    """An input is invalid or forbidden. Nothing was built."""

    def __init__(self, reason, detail=''):
        super().__init__(reason, detail)
        self.reason = reason
        self.detail = detail


class CannotReview(Refused):
    """The inputs are valid but no faithful packet fits. A human must look."""


def forbidden_name(path):
    for part in normalized_parts(path):
        if part in FORBIDDEN_NAMES:
            return FORBIDDEN_NAMES[part]
        if part.endswith('.jsonl'):
            return 'transcript'
    return None


def json_nodes(value):
    pending = [value]
    while pending:
        node = pending.pop()
        yield node
        if isinstance(node, dict):
            pending.extend(reversed(node.values()))
        elif isinstance(node, list):
            pending.extend(reversed(node))


def protected_json_kind(value):
    for node in json_nodes(value):
        if not isinstance(node, dict):
            continue
        keys = node.keys()
        if ({'args', 'exit'} <= keys and ORACLE_STREAM_KEYS & keys
                or 'planted' in keys or 'id' in keys and node.get('kind') in ('defect', 'clean')  # a corpus answer
                or {'schema', 'id'} <= keys and {'base_tree', 'conflict'} & keys):  # a task record
            return 'oracle_file'
        if RESULT_KEYS & keys or {'stage', 'result'} <= keys or {'Action', 'Package'} <= keys:
            return 'gate_file'
        if ({'role', 'content'} <= keys
                or ('type' in keys and {'subtype', 'message', 'session_id'} & keys)):
            return 'transcript'
    return None


def forbidden_content(text, whole=True):
    """Refuse JSON-shaped material even when it cannot be decoded or identified.

    A whole file that starts with a brace or bracket is taken for JSON. In a part of one, such as the Go pattern
    "[A-Z]+", a quote, brace or bracket must follow.
    """
    text = text.lstrip('\ufeff \t\r\n')
    offset = 0
    if not whole or not text.startswith(('[', '{')):
        match = JSON_START.search(text)
        if match is None:
            return None
        offset = match.start(match.lastgroup)
    while True:
        try:
            value, end = JSON_DECODER.raw_decode(text, offset)
        except (ValueError, RecursionError):
            # A truncated array may still contain a complete first object. Try
            # it once for a diagnostic; do not retry every nested start.
            if text[offset] == '[' and (match := JSON_OBJECT_START.search(text, offset + 1)):
                try:
                    value, _ = JSON_DECODER.raw_decode(text, match.start())
                except (ValueError, RecursionError):
                    pass
                else:
                    if reason := protected_json_kind(value):
                        return reason
            return 'unclassified_content'
        if reason := protected_json_kind(value):
            return reason
        match = JSON_OBJECT_START.search(text, end)
        if match is None:
            return 'unclassified_content'
        offset = match.start()


def go_content(text):
    """Refuse protected JSON in Go code, where a brace before a quote is ordinary.

    Unlike forbidden_content, this passes what it cannot decode or identify:
    []string{"a", "b"} is no JSON, and map[string]int{"a": 1} holds some. So
    source_content gives literals and comments the strict rule as well. Every
    object start is tried, so a protected object inside a damaged one is found.
    In ordinary Go a try fails within a few characters. Text too long for any
    packet gets the strict rule, and text that takes long to rule out is refused.
    """
    if len(text) > 2 * PACKET_LIMIT_BYTES:
        return forbidden_content(text)
    offset = wasted = 0
    while match := JSON_OBJECT_START.search(text, offset):
        offset = match.start() + 1
        try:
            value, offset = GO_JSON_DECODER.raw_decode(text, match.start())
        except json.JSONDecodeError as exc:
            wasted += exc.pos - match.start()
            if wasted > GO_WASTED_LIMIT:
                return 'unclassified_content'
            continue
        except (RecursionError, ValueError):  # nested too deep, or a number too long for Python
            return 'unclassified_content'
        if reason := protected_json_kind(value):
            return reason
    return None


def go_quoted(text):
    """What the literals and comments of a Go file say, or None if this is not the text of one.

    Line comments that follow each other are one text, because JSON can span them.
    """
    if not GO_PACKAGE.match(GO_TOKEN.sub(' ', text)):
        return None
    quoted, end = [], None
    for match in GO_TOKEN.finditer(text):
        token = match[0]
        if token in ('/*', '`', '"', "'"):
            return None
        if token.startswith('//'):
            if end is not None and not text[end:match.start()].strip():
                quoted[-1] += '\n' + token[2:]
            else:
                quoted.append(token[2:])
            end = match.end()
            continue
        end = None
        if token.startswith('/*'):
            quoted.append(token[2:-2])
        elif token[0] == '`':
            quoted.append(token[1:-1])
        elif token[0] == '"':
            quoted.append(GO_ESCAPE.sub(lambda escape: {'n': '\n', 't': '\t'}.get(escape[1], escape[1]), token[1:-1]))
    return quoted


def source_content(path, text):
    """The content rule for one whole file. In Go, only the code between literals and comments gets the lenient rule."""
    if path.endswith('.go') and len(text) <= 2 * PACKET_LIMIT_BYTES and (quoted := go_quoted(text)) is not None:
        return go_content(text) or next(filter(None, (forbidden_content(part, whole=False) for part in quoted)), None)
    return forbidden_content(text)


def check_plan_text(text):
    """Only the builder's public plan fields are safe to send as JSON."""
    try:
        plan = JSON_DECODER.decode(text.strip())
    except (ValueError, RecursionError):
        return 'unclassified_content'
    if reason := protected_json_kind(plan):
        return reason
    try:
        preflight.shape(plan, 'plan', ('beads',))
        for bead in preflight.array(plan['beads'], 'beads', minimum=1):
            preflight.shape(bead, 'bead', ('id', 'title', 'criteria', 'files', 'test_files'))
            for key in ('id', 'title'):
                preflight.field_text(bead[key], key)
            preflight.texts(bead['test_files'], 'test_files')
            for file in preflight.array(bead['files'], 'files'):
                preflight.shape(file, 'file', ('path', 'action'))
                for key in ('path', 'action'):
                    preflight.field_text(file[key], key)
            for criterion in preflight.array(bead['criteria'], 'criteria', minimum=1):
                preflight.shape(criterion, 'criterion', ('id', 'requirements', 'given', 'expect'))
                for key in ('id', 'given', 'expect'):
                    preflight.field_text(criterion[key], key)
                preflight.texts(criterion['requirements'], 'requirements', minimum=1)
    except ValueError:
        return 'unclassified_content'
    for node in json_nodes(plan):
        if isinstance(node, str) and (reason := forbidden_content(node)):
            return reason
    return None


def text_before(diff, current):
    """The whole file before a numbered diff, from the file after it, or None if the two do not fit."""
    after, before, at = LINE.findall(current), [], 0
    for line in LINE.findall(diff):
        if match := HUNK.match(line):
            start = int(match[1]) - (match[2] != '0')
            if start < at:
                return None
            before += after[at:start]
            at = start
        elif match := DIFF_ROW.match(line):
            row = line[match.end():]
            if match['current']:
                if at >= len(after) or after[at].removesuffix('\n') != row.removesuffix('\n'):
                    return None
                at += 1
            if not match[0].endswith('+'):
                before.append(row)
    return ''.join(before + after[at:])


def diff_content(path, text, current):
    """Check both sides of each numbered hunk, without the diff columns. `current` is the file's text in the packet."""
    check = go_content if path.endswith('.go') else forbidden_content
    if reason := check(text):
        return reason
    before, after = [], []
    for line in LINE.findall(text):
        if match := DIFF_ROW.match(line):
            if not match[0].endswith('+'):
                before.append(line[match.end():])
            if match['current']:
                after.append(line[match.end():])
        elif line.startswith('@@ '):
            if reason := check(''.join(before)) or check(''.join(after)):
                return reason
            before, after = [], []
    if reason := check(''.join(before)) or check(''.join(after)):
        return reason
    if not path.endswith('.go'):
        return None
    # A hunk can start inside a literal, so only the whole file shows what is code. The packet holds the file
    # after the change, which is checked as such, and the diff gives the one before.
    old = text_before(text, current)
    return 'unclassified_content' if old is None else source_content(path, old)


def check_allowed(path, text, source=None, current=''):
    reason = forbidden_name(path)
    if not reason:
        if (source, path) == ('plan', PLAN_PATH):
            reason = check_plan_text(text)
        else:
            reason = ((diff_content(path, text, current) if source == 'diff' else source_content(path, text))
                      or (path.casefold().endswith('.json') and 'unclassified_content'))
    if reason:
        raise Refused(reason, path)


def tree_files(root):
    """Map each relative path to its file. Only directories and regular files are accepted."""
    def fail(error):
        # By default os.walk reads a missing or unlistable directory as empty.
        raise error

    files = {}
    for directory, subdirectories, names in os.walk(root, onerror=fail):
        for name in subdirectories + names:
            entry = Path(directory, name)
            mode = entry.lstat().st_mode
            relative = entry.relative_to(root).as_posix()
            if name.casefold() == '.git' or not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                # A clean export has no Git directory, links or special files.
                raise Refused('unsupported_tree', relative)
            if stat.S_ISREG(mode):
                files[relative] = entry
    return files


BINARY = object()


def read_text(file):
    """Text of a file, None if it is absent, or BINARY if it is not UTF-8 text."""
    if file is None:
        return None
    try:
        text = file.read_bytes().decode('utf-8')
    except UnicodeDecodeError:
        return BINARY
    return BINARY if '\0' in text else text


def file_mode(file):
    """The mode Git would record for a file, or None if it is absent."""
    if file is None:
        return None
    return '100755' if file.lstat().st_mode & stat.S_IXUSR else '100644'


def numbered_diff(path, old, new, old_mode=None, new_mode=None):
    """Unified diff of one file. Each line carries its line number in the new file."""
    before, after = (LINE.findall(text or '') for text in (old, new))

    def rows(sign, lines, first=None):
        for offset, line in enumerate(lines):
            number = '' if first is None else first + offset + 1
            end = '' if line.endswith('\n') else '\n\\ No newline at end of file\n'
            yield f'{number:>5} {sign}{line}{end}'

    def span(start, stop):
        return f'{start + 1 if stop > start else start},{stop - start}'

    out = []
    if old_mode is None and new_mode == '100755':
        out.append('new file mode 100755\n')
    elif old_mode and new_mode and old_mode != new_mode:
        out += [f'old mode {old_mode}\n', f'new mode {new_mode}\n']
    out += [f'--- {"/dev/null" if old is None else "a/" + path}\n',
            f'+++ {"/dev/null" if new is None else "b/" + path}\n']
    counts = Counter(before)
    # Very repetitive files fall back to difflib's popular-line heuristic. The
    # diff stays complete but may be longer than the shortest one.
    repetitive = sum(counts[line] for line in after) > EXACT_MATCH_PAIRS
    matcher = difflib.SequenceMatcher(None, before, after, autojunk=repetitive)
    for group in matcher.get_grouped_opcodes(3):
        (_, old_start, _, new_start, _), (_, _, old_stop, _, new_stop) = group[0], group[-1]
        out.append(f'@@ -{span(old_start, old_stop)} +{span(new_start, new_stop)} @@\n')
        for tag, i1, i2, j1, j2 in group:
            if tag == 'equal':
                out.extend(rows(' ', after[j1:j2], j1))
            else:
                out.extend(rows('-', before[i1:i2]))
                out.extend(rows('+', after[j1:j2], j1))
    return ''.join(out)


def canonical(packet):
    return json.dumps(packet, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode() + b'\n'


def render(packet):
    """The text appended to the prompt. Its size is what the packet limit bounds."""
    digest = hashlib.sha256(canonical(packet)).hexdigest()
    # The marker depends on every byte of the packet, so no file can contain it
    # and close its own block early.
    marker = digest[:16]
    parts = [
        f'Packet {digest}. Each file sits between a BEGIN line and an END line that carry the marker {marker}.\n',
        'Requirements to cover: ' + ' '.join(packet['requirements']) + '\n',
        'In "diff" files each line starts with its line number in the new file; removed lines have none.\n',
    ]
    for file in packet['files']:
        text = file['text']
        parts.append(f'----- BEGIN {file["source"]} {file["path"]} [{marker}] -----\n')
        parts.append(text if text.endswith('\n') or not text else text + '\n')
        parts.append(f'----- END {file["source"]} {file["path"]} [{marker}] -----\n')
    return ''.join(parts)


def rendered_bytes(packet):
    return len(render(packet).encode())


def packet_text(packet, source, path):
    """Text of the packet file an evidence entry names, or None."""
    wanted = {'code', 'test'} if source in ('code', 'test') else {source}
    for file in packet['files']:
        if file['source'] in wanted and file['path'] == path:
            return file['text']
    return None


def _fail(detail):
    raise Refused('invalid_plan', detail)


def _strings(value, label):
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        _fail(f'{label} must be a list of nonblank strings')
    return value


def plan_beads(plan, spec, requirements):
    """Take from an approved schema 2 plan only what a packet uses."""
    if not isinstance(plan, dict) or type(plan.get('schema')) is not int or plan['schema'] != 2:
        _fail('schema must be 2')
    if plan.get('status') != 'ready':
        _fail('only a ready plan can be reviewed')
    if plan.get('spec_sha256') != hashlib.sha256(spec).hexdigest():
        _fail('spec_sha256 does not match the spec')
    beads = plan.get('beads')
    if not isinstance(beads, list) or not beads:
        _fail('beads must be a nonempty list')
    result, seen = [], set()
    for bead in beads:
        if not isinstance(bead, dict) or not isinstance(bead.get('id'), str) \
                or not preflight.BEAD_ID.fullmatch(bead['id']) or bead['id'] in seen:
            _fail('each bead needs a unique valid id')
        label = bead['id']
        seen.add(label)
        if not isinstance(bead.get('title'), str):
            _fail(f'{label}: title must be a string')
        criteria = bead.get('criteria')
        if not isinstance(criteria, list) or not criteria:
            _fail(f'{label}: criteria must be a nonempty list')
        covered = []
        for criterion in criteria:
            if not isinstance(criterion, dict):
                _fail(f'{label}: each criterion must be an object')
            try:
                covered += preflight.requirement_ids(criterion.get('requirements'), f'{label}: criterion',
                                                     requirements)
            except ValueError as exc:
                _fail(str(exc))
        files = bead.get('files')
        if not isinstance(files, list) or not all(
                isinstance(item, dict) and isinstance(item.get('path'), str) for item in files):
            _fail(f'{label}: files must be a list of objects with a path')
        reads = bead.get('reads', [])
        if not isinstance(reads, list) or not all(
                isinstance(item, dict) and isinstance(item.get('path'), str) for item in reads):
            _fail(f'{label}: reads must be a list of objects with a path')
        result.append({
            'id': label, 'title': bead['title'], 'criteria': criteria, 'files': files,
            'test_files': _strings(bead.get('test_files'), f'{label}: test_files'),
            'reads': [item['path'] for item in reads],
            'requirements': [id_ for id_ in requirements if id_ in covered],
        })
    return result


def _assemble(spec_text, requirements, beads, changed, before, after, modes, bead_id):
    """One packet for these beads and changed paths, from texts that build() has checked."""
    plan_view = {'beads': [{key: bead[key] for key in ('id', 'title', 'criteria', 'files', 'test_files')}
                           for bead in beads]}
    files = [{'source': 'spec', 'path': SPEC_PATH, 'text': spec_text},
             {'source': 'plan', 'path': PLAN_PATH, 'text': json.dumps(plan_view, indent=2, sort_keys=True) + '\n'}]
    for path in changed:
        old, new = before.get(path), after.get(path)
        # Either bound alone already makes the packet too large. Checking first
        # keeps a huge file out of the quadratic line matcher.
        if len(old or '') > 2 * PACKET_LIMIT_BYTES or len(new or '') > PACKET_LIMIT_BYTES:
            raise CannotReview('packet_too_large', path)
        files.append({'source': 'diff', 'path': path, 'text': numbered_diff(path, old, new, *modes[path])})
    # Full text at the candidate: changed files, accepted tests, then the plan's reads.
    current = list(changed)
    for key in ('test_files', 'reads'):
        current.extend(path for bead in beads for path in bead[key])
    for path in dict.fromkeys(current):
        if after.get(path) is not None:
            files.append({'source': 'test' if path.endswith('_test.go') else 'code', 'path': path,
                          'text': after[path]})
    listed = requirements if bead_id is None else beads[0]['requirements']
    return {'schema': 1, 'bead': bead_id, 'requirements': list(listed), 'files': files}


def build(spec_path, plan_path, base_root, candidate_root):
    """Return the packets for one candidate: one for the plan, or one per bead if that is too large."""
    for path in (spec_path, plan_path):
        if reason := forbidden_name(Path(path).name):
            raise Refused(reason, Path(path).name)
    spec = Path(spec_path).read_bytes()
    try:
        spec_text = spec.decode('utf-8')
    except UnicodeDecodeError:
        raise Refused('invalid_spec', 'not UTF-8') from None
    check_allowed(SPEC_PATH, spec_text)
    try:
        requirements = list(preflight.spec_requirements(spec))
    except ValueError as exc:
        raise Refused('invalid_spec', str(exc)) from None
    try:
        plan, _ = preflight.read_plan(Path(plan_path))
    except (ValueError, RecursionError) as exc:
        raise Refused('invalid_plan', str(exc)) from None
    beads = plan_beads(plan, spec, requirements)
    for bead in beads:
        for path in [item['path'] for item in bead['files']] + bead['test_files'] + bead['reads']:
            try:
                preflight.file_parts(Path(candidate_root), bead['id'], path)
            except ValueError as exc:
                raise Refused('invalid_plan', str(exc)) from None
    base, candidate = tree_files(Path(base_root)), tree_files(Path(candidate_root))
    changed = sorted(path for path in base.keys() | candidate.keys()
                     if path not in base or path not in candidate
                     or file_mode(base[path]) != file_mode(candidate[path])
                     or base[path].read_bytes() != candidate[path].read_bytes())
    if not changed:
        raise Refused('no_change')
    # Judge every file that would enter a packet before any size decision, so a
    # forbidden input is always refused as such, whatever else is wrong.
    tests = [path for bead in beads for path in bead['test_files']]
    reads = [path for bead in beads for path in bead['reads']]
    entering = list(dict.fromkeys(changed + tests + reads))
    for path in entering:
        if reason := forbidden_name(path):
            raise Refused(reason, path)
    for path in tests:
        if path not in candidate:
            raise Refused('missing_test_file', path)
    for path in reads:
        # A file the candidate deleted is still shown, as its diff.
        if path not in candidate and path not in base:
            raise Refused('missing_read_file', path)
    before = {path: read_text(base.get(path)) for path in changed}
    after = {path: read_text(candidate.get(path)) for path in entering}
    binary = None
    for path in entering:
        for text in (before.get(path), after[path]):
            if text is BINARY:
                binary = binary or path
            elif text is not None:
                check_allowed(path, text)
    if binary:
        raise CannotReview('binary_file', binary)
    modes = {path: (file_mode(base.get(path)), file_mode(candidate.get(path))) for path in changed}
    packets = _packets(spec_text, requirements, beads, changed, before, after, modes)
    for packet in packets:
        check_packet(packet)  # Never report as built what review.py would refuse.
    return packets


def _packets(spec_text, requirements, beads, changed, before, after, modes):
    """One packet for the plan, or one per bead if that is too large."""
    try:
        whole = _assemble(spec_text, requirements, beads, changed, before, after, modes, None)
        if rendered_bytes(whole) <= PACKET_LIMIT_BYTES:
            return [whole]
    except CannotReview:
        if len(beads) == 1:
            raise
    if len(beads) == 1:
        raise CannotReview('packet_too_large', beads[0]['id'])
    # Split by bead. A change no bead owns would be left out of every packet.
    owned = {bead['id']: {item['path'] for item in bead['files']} | set(bead['test_files']) for bead in beads}
    for path in changed:
        if not any(path in paths for paths in owned.values()):
            raise CannotReview('unowned_change', path)
    packets = []
    for bead in beads:
        own = [path for path in changed if path in owned[bead['id']]]
        if not own:
            raise CannotReview('bead_without_change', bead['id'])
        try:
            packet = _assemble(spec_text, requirements, [bead], own, before, after, modes, bead['id'])
        except CannotReview as exc:
            raise CannotReview(exc.reason, f'{bead["id"]}: {exc.detail}') from None
        if rendered_bytes(packet) > PACKET_LIMIT_BYTES:
            raise CannotReview('packet_too_large', bead['id'])
        packets.append(packet)
    return packets


def check_packet(packet):
    """Validate a parsed packet. Raises Refused, or CannotReview when it is only too large."""
    def bad(detail):
        raise Refused('invalid_packet', detail)

    if not isinstance(packet, dict) or set(packet) != {'schema', 'bead', 'requirements', 'files'}:
        bad('wrong fields')
    if type(packet['schema']) is not int or packet['schema'] != 1:
        bad('schema must be 1')
    if packet['bead'] is not None and not (isinstance(packet['bead'], str) and preflight.BEAD_ID.fullmatch(packet['bead'])):
        bad('invalid bead')
    requirements = packet['requirements']
    if (not isinstance(requirements, list) or not requirements
            or not all(isinstance(id_, str) and re.fullmatch(r'R[1-9][0-9]*', id_) for id_ in requirements)
            or len(set(requirements)) != len(requirements)):
        bad('requirements must be unique requirement IDs')
    files = packet['files']
    if not isinstance(files, list):
        bad('files must be a list')
    seen = set()
    for file in files:
        if not isinstance(file, dict) or set(file) != {'source', 'path', 'text'}:
            bad('wrong file fields')
        if file['source'] not in SOURCES or not isinstance(file['path'], str) or not isinstance(file['text'], str):
            bad('invalid file')
        if re.search(r'[\x00-\x1f\x7f]', file['path']) or not file['path']:
            bad('invalid file path')
        key = ('code' if file['source'] == 'test' else file['source'], file['path'])
        if key in seen:
            bad(f'duplicate file {file["path"]}')
        seen.add(key)
    current = {file['path']: file['text'] for file in files if file['source'] in ('code', 'test')}
    for file in files:
        check_allowed(file['path'], file['text'], file['source'], current.get(file['path'], ''))
    if ('spec', SPEC_PATH) not in seen or ('plan', PLAN_PATH) not in seen or not any(s == 'diff' for s, _ in seen):
        bad('a packet needs the spec, the plan and a diff')
    if rendered_bytes(packet) > PACKET_LIMIT_BYTES:
        raise CannotReview('packet_too_large', packet['bead'] or '')


def load(path):
    """Read and validate a packet file. Returns the packet and its SHA-256."""
    try:
        with open(path, 'rb') as handle:
            data = handle.read(PACKET_FILE_LIMIT_BYTES + 1)
    except OSError:
        raise Refused('invalid_packet', 'unreadable') from None
    if len(data) > PACKET_FILE_LIMIT_BYTES:
        raise CannotReview('packet_too_large')
    try:
        packet = json.loads(data.decode('utf-8'), object_pairs_hook=preflight.unique_json_object)
    except (ValueError, RecursionError):
        raise Refused('invalid_packet', 'not JSON') from None
    try:
        check_packet(packet)
        if canonical(packet) != data:
            raise Refused('invalid_packet', 'not in canonical form')
    except UnicodeEncodeError:
        raise Refused('invalid_packet', 'not Unicode text') from None
    return packet, hashlib.sha256(data).hexdigest()


def inside_checkout(directory):
    """Whether an existing directory lies in this repository, however it is spelled."""
    # Compare directory identity, not spelling (e.g. case-folded APFS).
    return any(parent.samefile(CHECKOUT) for parent in (directory, *directory.parents))


def write_packets(output, packets):
    """Publish the packets as a new private directory, or nothing."""
    if inside_checkout(output.parent.resolve(strict=True)):
        # Packets repeat the spec and the candidate, which may be held-out material.
        raise Refused('invalid_output', 'the output directory belongs outside the repository')
    summary = []
    with TemporaryDirectory(prefix='.review-packets-', dir=output.parent) as temp:
        staged = Path(temp) / 'packets'
        staged.mkdir(mode=0o700)
        for packet in packets:
            name = 'packet.json' if packet['bead'] is None else f'packet-{packet["bead"]}.json'
            data = canonical(packet)
            with open(staged / name, 'xb', opener=lambda path, flags: os.open(path, flags, 0o600)) as handle:
                handle.write(data)
            summary.append({'bead': packet['bead'], 'path': name, 'sha256': hashlib.sha256(data).hexdigest(),
                            'rendered_bytes': rendered_bytes(packet)})
        # Reserve a new destination; replacement may only replace our empty directory.
        output.mkdir(mode=0o700)
        try:
            staged.replace(output)
        except OSError:
            output.rmdir()
            raise
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--spec', type=Path, required=True, help='the approved spec.md')
    parser.add_argument('--plan', type=Path, required=True, help='the approved schema 2 plan.json')
    parser.add_argument('--base', type=Path, required=True, help='clean export of the base commit')
    parser.add_argument('--candidate', type=Path, required=True, help='clean export of the candidate commit')
    parser.add_argument('--output', type=Path, required=True, help='new directory for the packets')
    args = parser.parse_args()
    result = {'schema': 1}
    try:
        packets = build(args.spec, args.plan, args.base, args.candidate)
        result.update(status='built', packets=write_packets(args.output, packets))
        status = 0
    except CannotReview as exc:
        result.update(status='cannot_review', reason=exc.reason, detail=exc.detail)
        status = 2
    except Refused as exc:
        result.update(status='refused', reason=exc.reason, detail=exc.detail)
        status = 3
    except OSError as exc:
        result.update(status='refused', reason='unreadable_input', detail=exc.strerror or '')
        status = 3
    print(json.dumps(result, sort_keys=True))
    return status


if __name__ == '__main__':
    raise SystemExit(main())
