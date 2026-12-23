#!/usr/bin/env python3
"""Validate a drafted bead plan without dispatching."""

import argparse
from collections import defaultdict
from graphlib import CycleError, TopologicalSorter
import hashlib
import heapq
import itertools
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import unicodedata

if __package__:
    from .context_packs import context_pack_files
    from .scope import PROTECTED_PATH_FLAGS, normalized_parts, protected_path_reason, risk
else:
    from context_packs import context_pack_files
    from scope import PROTECTED_PATH_FLAGS, normalized_parts, protected_path_reason, risk


CATALOG_SPEC = Path(__file__).with_name('specs') / 'catalog-batch-v1.md'
CATALOG_HEADING = re.compile(rb'\s*#[ \t]+Catalog CLI batch\b', re.I)
REQUIREMENT_ITEM = re.compile(r'^[ \t]*(?:[-*+]|\d+[.)])[ \t]+[*_]*R[0-9]', re.M)
REQUIREMENT = re.compile(
    r'^- \*\*(R[1-9][0-9]*)\.\*\* ([ \t]*[^ \t\r\n][^\r\n]*'
    r'(?:\r?\n(?: {2}|\t)[ \t]*[^ \t\r\n][^\r\n]*)*)(?=\r?$)', re.M,
)
SEPARATE_PARAGRAPH = re.compile(r'(?:\r?\n[ \t]*)+\r?\n[ \t]+[^ \t\r\n]')
VAGUE = re.compile(r'\b(?:properly|correctly|handles?)\b', re.I)
BEAD_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]*')
# Go 1.27 internal/syslist includes historical targets that still affect filenames.
GO_PLATFORM_SUFFIXES = frozenset('''
    aix android darwin dragonfly freebsd hurd illumos ios js linux nacl netbsd openbsd plan9 solaris wasip1 windows zos
    386 amd64 amd64p32 arm armbe arm64 arm64be loong64 mips mipsle mips64 mips64le mips64p32 mips64p32le
    ppc ppc64 ppc64le riscv riscv64 s390 s390x sparc sparc64 wasm
'''.split())
PLAN_SHA256 = re.compile(r'[0-9a-f]{64}')


def _go_letter(character):
    return (character == '_' or 'A' <= character <= 'Z' or 'a' <= character <= 'z'
            or unicodedata.category(character).startswith('L'))


def _go_digit(character):
    return '0' <= character <= '9' or unicodedata.category(character) == 'Nd'


def go_identifier(name):
    if not name:
        return False
    for index, character in enumerate(name):
        if index == 0:
            if not _go_letter(character):
                return False
        elif not (_go_letter(character) or _go_digit(character)):
            return False
    return True


def go_test_func_name(name):
    """Match Go's test-name and identifier rules, not Python's isidentifier/islower."""
    if not name.startswith('Test') or len(name) <= 4:
        return False
    first = name[4]
    if 'a' <= first <= 'z' or unicodedata.category(first) == 'Ll':
        return False
    return go_identifier(name)


def parse_approvals(raw, plan_sha256):
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError('approvals must be an object')
    if 'plan_sha256' not in raw:
        raise ValueError('approvals must include plan_sha256')
    approved = raw['plan_sha256']
    if not isinstance(approved, str) or not PLAN_SHA256.fullmatch(approved):
        raise ValueError('approvals plan_sha256 must be a 64-character lowercase hex digest')
    if approved != plan_sha256:
        raise ValueError('approvals plan_sha256 does not match the plan')
    return {key: value for key, value in raw.items() if key != 'plan_sha256'}


def file_parts(checkout, bead_id, path):
    parts = path.split('/')
    if (any(part in {'', '.', '..'} or part.casefold() == '.git' for part in parts)
            or re.search(r'[\\:\x00-\x1f\x7f]', path) or path != path.strip()):
        raise ValueError(f'{bead_id}: invalid file path {path!r}')
    current = checkout
    for index, part in enumerate(parts):
        current /= part
        try:
            mode = current.lstat().st_mode
        except FileNotFoundError:
            break  # A draft may name files and directories that don't exist yet.
        if stat.S_ISLNK(mode):
            raise ValueError(f'{bead_id}: symlink in file path {path!r}')
        if index == len(parts) - 1 and not stat.S_ISREG(mode):
            raise ValueError(f'{bead_id}: not a file: {path!r}')
        if index < len(parts) - 1 and not stat.S_ISDIR(mode):
            raise ValueError(f'{bead_id}: file used as directory in {path!r}')
    return normalized_parts(path)


def path_in_base(checkout, bead_id, path):
    # Match exact checkout spelling, and don't let a create shadow a base alias
    # on filesystems where lstat(path) does not see the alternate spelling.
    current = checkout
    for part in path.split('/'):
        aliases = {entry.name for entry in current.iterdir()
                   if normalized_parts(entry.name) == normalized_parts(part)}
        if aliases - {part}:
            raise ValueError(f'{bead_id}: file path aliases base entry: {path!r}')
        if part not in aliases:
            return False
        current /= part
    return True


def path_policy(bead_id, path, approved=()):
    reason = protected_path_reason(path, approved)
    if reason:
        raise ValueError(f'{bead_id}: {reason}: {path!r}')


def string_list(bead, key):
    values = bead.get(key)
    if not isinstance(values, list) or not all(isinstance(v, str) and v.strip() for v in values):
        raise ValueError(f'{bead["id"]}: {key} must be a list of nonblank strings')
    if len(set(values)) != len(values):
        raise ValueError(f'{bead["id"]}: duplicate entries in {key}')
    return sorted(values)


def add_bead(beads, bead):
    if not isinstance(bead, dict):
        raise ValueError('each bead must be an object')
    bead_id = bead.get('id')
    if not isinstance(bead_id, str) or not BEAD_ID.fullmatch(bead_id):
        raise ValueError(f'invalid bead id: {bead_id!r}')
    if bead_id in beads:
        raise ValueError(f'duplicate bead: {bead_id}')
    return bead_id


def add_owner(owners, parts, bead_id, path):
    if bead_id in owners[parts]:
        raise ValueError(f'{bead_id}: duplicate file path (case or Unicode alias): {path!r}')
    owners[parts].add(bead_id)


def ordered_ancestors(beads):
    for bead in beads.values():
        for dependency in bead['needs']:
            if dependency not in beads:
                raise ValueError(f'{bead["id"]}: unknown dependency {dependency!r}')
    graph = TopologicalSorter({bead_id: bead['needs'] for bead_id, bead in beads.items()})
    try:
        graph.prepare()
    except CycleError as exc:
        raise ValueError(f'dependency cycle: {" -> ".join(exc.args[1])}') from exc

    ready = list(graph.get_ready())
    heapq.heapify(ready)
    ancestors = {}
    while ready:
        bead_id = heapq.heappop(ready)
        needs = beads[bead_id]['needs']
        ancestors[bead_id] = set(needs).union(*(ancestors[parent] for parent in needs))
        graph.done(bead_id)
        for next_id in graph.get_ready():
            heapq.heappush(ready, next_id)
    return ancestors


def shared_ownership(owners, ancestors):
    shared = set()
    for parts, ids in sorted(owners.items()):
        if any(parts[:i] in owners for i in range(1, len(parts))):
            raise ValueError(f'{"/".join(parts)!r}: scope uses a path as both file and directory')
        for a, b in itertools.combinations(sorted(ids), 2):
            if a not in ancestors[b] and b not in ancestors[a]:
                raise ValueError(f'unordered overlap: {a} and {b} both list {"/".join(parts)!r}')
        if len(ids) > 1:
            shared.update(ids)
    return shared


def preflight(draft, checkout):
    """Validate the schema 1 rehearsal array and return its legacy packs."""
    if not isinstance(draft, list) or not draft:
        raise ValueError('plan must be a nonempty array of beads')
    beads = {}
    owners = defaultdict(set)
    for bead in draft:
        bead_id = add_bead(beads, bead)
        for key in ('acceptance', 'context'):
            if not isinstance(bead.get(key), str) or not bead[key].strip():
                raise ValueError(f'{bead_id}: {key} must be nonblank text')
        files = string_list(bead, 'files')
        if not files:
            raise ValueError(f'{bead_id}: files must not be empty')
        for path in files:
            parts = file_parts(checkout, bead_id, path)
            path_policy(bead_id, path)
            add_owner(owners, parts, bead_id, path)
        beads[bead_id] = dict(id=bead_id, needs=string_list(bead, 'needs'), files=files,
                              acceptance=bead['acceptance'], context=bead['context'])
    ancestors = ordered_ancestors(beads)
    shared = shared_ownership(owners, ancestors)
    return [{**beads[id_], 'risk': risk(beads[id_]['files'], id_ in shared)} for id_ in ancestors]


def shape(obj, label, required, optional=()):
    if not isinstance(obj, dict):
        raise ValueError(f'{label} must be an object')
    missing = set(required) - obj.keys()
    unknown = obj.keys() - set(required) - set(optional)
    if missing:
        raise ValueError(f'{label}: missing {", ".join(sorted(missing))}')
    if unknown:
        raise ValueError(f'{label}: unknown fields: {", ".join(sorted(unknown))}')


def array(value, label, *, minimum=0, maximum=None):
    if not isinstance(value, list):
        raise ValueError(f'{label} must be a list')
    if len(value) < minimum:
        raise ValueError(f'{label} must not be empty')
    if maximum is not None and len(value) > maximum:
        raise ValueError(f'{label}: at most {maximum} {label.rsplit(" ", 1)[-1]}')
    return value


def field_text(value, label, *, blank=False):
    if not isinstance(value, str) or (not blank and not value.strip()):
        raise ValueError(f'{label} must be nonblank text' if not blank else f'{label} must be text')
    if len(value) > 600:
        raise ValueError(f'{label} must be at most 600 characters')
    if '\0' in value:
        raise ValueError(f'{label} must not contain NUL')
    if re.search(r'[\ud800-\udfff]', value):
        raise ValueError(f'{label} must be Unicode text')
    return value


def texts(value, label, **limits):
    result = [field_text(v, label) for v in array(value, label, **limits)]
    if len(set(result)) != len(result):
        raise ValueError(f'{label}: duplicate entries')
    return result


def spec_requirements(spec):
    source = spec.decode('utf-8')
    requirements = {}
    for item in REQUIREMENT_ITEM.finditer(source):
        match = REQUIREMENT.match(source, item.start())
        if not match:
            line = source.count('\n', 0, item.start()) + 1
            raise ValueError(f'spec line {line}: malformed requirement; use - **R1.** Requirement text')
        key, text = match.groups()
        if key in requirements:
            raise ValueError(f'duplicate spec requirement {key}')
        if paragraph := SEPARATE_PARAGRAPH.match(source, match.end()):
            line = source.count('\n', 0, paragraph.end()) + 1
            raise ValueError(f'spec line {line}: {key} has a separate paragraph; use contiguous continuation lines')
        requirements[key] = text
    if not requirements:
        raise ValueError('spec has no requirement IDs')
    return requirements


def requirement_ids(value, label, requirements):
    ids = texts(value, f'{label} requirements', minimum=1)
    for id_ in ids:
        if id_ not in requirements:
            raise ValueError(f'{label}: unknown requirement {id_}')
    return ids


def cli_changes(value, bead_id):
    label = f'{bead_id}: cli_changes'
    values = array(value, label)
    if not all(isinstance(args, list) and all(isinstance(arg, str) for arg in args) for args in values):
        raise ValueError(f'{label} must be a list of exact argument lists')
    for args in values:
        for arg in args:
            field_text(arg, label, blank=True)
    if len({tuple(args) for args in values}) != len(values):
        raise ValueError(f'{bead_id}: duplicate cli_changes')
    return values


def catalog_test_filename_is_portable(name):
    # Go ignores leading dots and underscores and tests platform tags before the first dot.
    stem = name.split('.', 1)[0].removesuffix('_test')
    prefix, _, suffix = stem.rpartition('_')
    return not name.startswith(('.', '_')) and not (prefix and suffix in GO_PLATFORM_SUFFIXES)


def path_flags(value, label):
    flags = set(texts(value, label))
    if flags - PROTECTED_PATH_FLAGS:
        raise ValueError(f'{label}: unknown protected_path_flags: {", ".join(sorted(flags - PROTECTED_PATH_FLAGS))}')
    return flags


def check_bead_fields(bead, bead_id, requirements, used_requirements, warnings):
    shape(bead, bead_id, ('id', 'title', 'needs', 'files', 'test_files', 'criteria', 'red',
                         'consumes', 'produces', 'reads', 'keep', 'traps'), ('cli_changes', 'protected_path_flags'))
    field_text(bead['id'], f'{bead_id}: id')
    field_text(bead['title'], f'{bead_id}: title')
    texts(bead['needs'], f'{bead_id}: needs')
    texts(bead['keep'], f'{bead_id}: keep')
    texts(bead['traps'], f'{bead_id}: traps', maximum=3)
    criteria_ids = set()
    for criterion in array(bead['criteria'], f'{bead_id}: criteria', minimum=1, maximum=8):
        shape(criterion, f'{bead_id}: criterion', ('id', 'requirements', 'given', 'expect'))
        id_ = field_text(criterion['id'], f'{bead_id}: criterion id')
        if id_ in criteria_ids:
            raise ValueError(f'{bead_id}: duplicate criterion {id_}')
        criteria_ids.add(id_)
        used_requirements.update(requirement_ids(criterion['requirements'], id_, requirements))
        given = field_text(criterion['given'], f'{id_}: given')
        expect = field_text(criterion['expect'], f'{id_}: expect')
        vague = sorted({word.lower() for word in VAGUE.findall(f'{given} {expect}')})
        if vague:
            warnings.append(f'{id_}: vague criterion ({", ".join(vague)})')
    shape(bead['red'], f'{bead_id}: red', ('tests', 'missing_symbols'))
    tests = texts(bead['red']['tests'], f'{bead_id}: red.tests', minimum=1)
    if 'TestMain' in tests:
        raise ValueError(f'{bead_id}: red.tests must not name TestMain')
    if any(not go_test_func_name(name) for name in tests):
        raise ValueError(f'{bead_id}: red.tests must name Go test functions')
    texts(bead['red']['missing_symbols'], f'{bead_id}: red.missing_symbols')
    for field in ('produces', 'consumes'):
        keys = ('package', 'declaration', 'from') if field == 'consumes' else ('package', 'declaration')
        label = f'{bead_id}: {field}'
        for item in array(bead[field], label):
            shape(item, label, keys)
            for key in keys:
                field_text(item[key], f'{label}.{key}')
            package = item['package']
            if package != '.' and any(part in ('', '.', '..') for part in package.split('/')):
                raise ValueError(f'{label}.package must be a checkout-relative directory or "."')
    for read in array(bead['reads'], f'{bead_id}: reads'):
        shape(read, f'{bead_id}: reads', ('path', 'symbols'))
        field_text(read['path'], f'{bead_id}: reads.path')
        texts(read['symbols'], f'{bead_id}: reads.symbols')


def parse_go(requests):
    if not requests:
        return {}
    helper = Path(__file__).resolve().with_name('go_symbols.go')
    # Run only the trusted standard-library parser, never `go` on the target checkout.
    env = {**os.environ, 'GO111MODULE': 'off', 'GOWORK': 'off', 'GOENV': 'off', 'GOFLAGS': '',
           'GOTOOLCHAIN': 'local', 'GOPROXY': 'off', 'GOTELEMETRY': 'off'}
    try:
        result = subprocess.run(['go', 'run', str(helper)], input=json.dumps(list(requests.values())),
                                cwd=helper.parent, capture_output=True, text=True, check=True, timeout=60, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f'Go syntax checker unavailable: {exc}') from exc
    return dict(zip(requests, json.loads(result.stdout), strict=True))


def check_interfaces(beads, ancestors, checkout, created, base_tests):
    requests = {path: {'Path': str(checkout / path)} for path in base_tests}
    for bead in beads.values():
        bead_id = bead['id']
        for item in bead['produces'] + bead['consumes']:
            declaration = item['declaration']
            requests[('declaration', declaration)] = {'Declaration': declaration}
        for read in bead['reads']:
            path = read['path']
            file_parts(checkout, bead_id, path)
            if read['symbols'] and not path.endswith('.go'):
                raise ValueError(f'{bead_id}: reads symbols require a .go path: {path!r}')
            if path_in_base(checkout, bead_id, path):
                if read['symbols']:
                    requests[path] = {'Path': str(checkout / path)}
            elif created.get(path) not in ancestors[bead_id]:
                raise ValueError(f'{bead_id}: reads path does not exist in base or an ancestor: {path!r}')
    parsed = parse_go(requests)
    existing_tests = set()
    for path in base_tests:
        if parsed[path].get('error'):
            raise ValueError(f'cannot parse base test file {path!r}: {parsed[path]["error"]}')
        existing_tests.update(parsed[path]['symbols'])
    producers = set()
    for bead in beads.values():
        bead_id = bead['id']
        for item in bead['produces'] + bead['consumes']:
            declaration = item['declaration']
            if error := parsed['declaration', declaration].get('error'):
                raise ValueError(f'{bead_id}: invalid Go declaration {declaration!r}: {error}')
        for consumed in bead['consumes']:
            parent = consumed['from']
            if parent not in ancestors[bead_id]:
                raise ValueError(f'{bead_id}: {parent} is not an ancestor')
            if not any(item['package'] == consumed['package'] and item['declaration'] == consumed['declaration']
                       for item in beads[parent]['produces']):
                raise ValueError(f'{bead_id}: consumes from {parent} does not match produces: {consumed["declaration"]!r}')
            producers.add(parent)
        for read in bead['reads']:
            path = read['path']
            if path in parsed and parsed[path].get('error'):
                raise ValueError(f'{bead_id}: cannot parse reads path {path!r}: {parsed[path]["error"]}')
            base_symbols = set(parsed[path]['symbols']) if path in parsed else set()
            directory = str(Path(path).parent)
            ancestor_symbols = defaultdict(set)
            for ancestor in ancestors[bead_id]:
                # A declaration is package-level; only an owner could put it in this file.
                if not any(entry['path'] == path for entry in beads[ancestor]['files']):
                    continue
                for item in beads[ancestor]['produces']:
                    if item['package'] == directory:
                        for symbol in parsed['declaration', item['declaration']].get('symbols') or []:
                            ancestor_symbols[symbol].add(ancestor)
            for symbol in read['symbols']:
                if symbol in base_symbols:
                    continue
                if symbol not in ancestor_symbols:
                    raise ValueError(f'{bead_id}: unknown reads symbol {symbol!r} in {path!r}')
                producers.update(ancestor_symbols[symbol])
        for name in bead['red']['tests']:
            if name in existing_tests:
                raise ValueError(f'{bead_id}: red test name already exists in base: {name}')
    return producers


def preflight_schema2(draft, checkout, spec, *, plan_sha256, min_beads=None, max_beads=None, approvals=None):
    """Return the checked plan, serialized context packs and warnings."""
    shape(draft, 'plan', ('schema', 'status', 'spec_sha256', 'base_commit', 'questions', 'decisions', 'beads'))
    if type(draft['schema']) is not int or draft['schema'] != 2:
        raise ValueError('schema must be 2')
    if draft['status'] not in ('ready', 'blocked'):
        raise ValueError('status must be ready or blocked')
    if draft['spec_sha256'] != hashlib.sha256(spec).hexdigest():
        raise ValueError('spec_sha256 does not match the spec')
    if not isinstance(draft['base_commit'], str) or not re.fullmatch(r'[0-9a-f]{40}', draft['base_commit']):
        raise ValueError('base_commit must be a full Git commit ID')
    catalog = spec == CATALOG_SPEC.read_bytes()
    if not catalog and CATALOG_HEADING.match(spec.removeprefix(b'\xef\xbb\xbf')):
        raise ValueError('Catalog spec does not match the approved version')
    requirements = spec_requirements(spec)
    if min_beads is None:
        min_beads = 5 if catalog else 1
    if max_beads is None:
        max_beads = 8 if catalog else 6
    if not 1 <= min_beads <= max_beads or (catalog and not 5 <= min_beads <= max_beads <= 8):
        raise ValueError('invalid bead limits (Catalog limits must stay within 5 to 8)')
    grants_body = parse_approvals(approvals, plan_sha256)
    if catalog and grants_body:
        raise ValueError('Catalog does not allow protected path approvals')
    grants = {key: path_flags(value, f'{key}: approvals') for key, value in grants_body.items()}
    questions = array(draft['questions'], 'questions')
    items = array(draft['beads'], 'beads')
    texts(draft['decisions'], 'decisions')
    if draft['status'] == 'blocked':
        if not questions or items or grants:
            raise ValueError('blocked plan must have at least one question, no beads and no approvals')
        for question in questions:
            shape(question, 'question', ('requirements', 'question', 'choices'))
            requirement_ids(question['requirements'], 'question', requirements)
            field_text(question['question'], 'question')
            texts(question['choices'], 'question choices', minimum=1)
        return draft, {}, []
    if questions:
        raise ValueError('ready plan must have no questions')
    if not min_beads <= len(items) <= max_beads:
        raise ValueError(f'ready plan requires {min_beads} to {max_beads} beads')

    beads = {}
    owners = defaultdict(set)
    used_requirements, warnings = set(), []
    tests, test_names, spellings, bead_ids_folded = {}, set(), {}, set()
    for bead in items:
        bead_id = add_bead(beads, bead)
        if bead_id.casefold() in bead_ids_folded:
            raise ValueError(f'duplicate bead ID (case alias): {bead_id}')
        bead_ids_folded.add(bead_id.casefold())
        check_bead_fields(bead, bead_id, requirements, used_requirements, warnings)
        changes = cli_changes(bead.get('cli_changes', []), bead_id)
        if catalog and any(args not in (['--batch'], ['--help']) for args in changes):
            raise ValueError(f'{bead_id}: Catalog cli_changes allows only standalone --batch or --help')
        requested = path_flags(bead.get('protected_path_flags', []), f'{bead_id}: protected_path_flags')
        approved = requested.intersection(grants.get(bead_id, ()))
        for entry in array(bead['files'], f'{bead_id}: files', minimum=1, maximum=3):
            shape(entry, f'{bead_id}: files', ('path', 'action'))
            path = field_text(entry['path'], f'{bead_id}: files.path')
            parts = file_parts(checkout, bead_id, path)
            path_policy(bead_id, path, approved)
            if entry['action'] not in ('create', 'modify'):
                raise ValueError(f'{bead_id}: action must be create or modify for {path!r}')
            add_owner(owners, parts, bead_id, path)
            if spellings.setdefault(parts, path) != path:
                raise ValueError(f'{bead_id}: file path spelling differs from another bead: {path!r}')
        if requested - approved:
            raise ValueError(f'{bead_id}: unapproved protected_path_flags: {", ".join(sorted(requested - approved))}')
        test_files = texts(bead['test_files'], f'{bead_id}: test_files', minimum=0 if catalog else 1)
        if catalog and (len(test_files) != 1 or '/' in test_files[0]):
            raise ValueError(f'{bead_id}: Catalog requires exactly one new root-level test file')
        for path in test_files:
            if not path.endswith('_test.go'):
                raise ValueError(f'{bead_id}: test_files must end in _test.go: {path!r}')
            parts = file_parts(checkout, bead_id, path)
            if catalog:
                if not catalog_test_filename_is_portable(path):
                    raise ValueError(f'{bead_id}: Catalog test filename must be portable: {path!r}')
                if path_in_base(checkout, bead_id, path):
                    raise ValueError(f'{bead_id}: test file exists in base: {path!r}')
                if parts in tests:
                    raise ValueError(f'{bead_id}: test file is shared with {tests[parts]}: {path!r}')
                tests[parts] = bead_id
            add_owner(owners, parts, bead_id, path)
        if catalog:
            for name in bead['red']['tests']:
                if name in test_names:
                    raise ValueError(f'{bead_id}: red test name is shared: {name}')
                test_names.add(name)
        beads[bead_id] = {**bead, 'cli_changes': changes, 'protected_path_flags': sorted(approved)}

    if grants.keys() - beads.keys():
        raise ValueError(f'approvals name unknown beads: {", ".join(sorted(grants.keys() - beads.keys()))}')
    ancestors = ordered_ancestors(beads)
    shared = shared_ownership(owners, ancestors)
    if missing := requirements.keys() - used_requirements:
        raise ValueError(f'uncovered requirements: {", ".join(sorted(missing))}')
    created = {}
    for bead_id in ancestors:
        for entry in beads[bead_id]['files']:
            path = entry['path']
            in_base = path_in_base(checkout, bead_id, path)
            if entry['action'] == 'create':
                if in_base:
                    raise ValueError(f'{bead_id}: create path exists in base: {path!r}')
                if path in created:
                    raise ValueError(f'{bead_id}: create path already created by {created[path]}: {path!r}')
                created[path] = bead_id
            elif not in_base and created.get(path) not in ancestors[bead_id]:
                raise ValueError(f'{bead_id}: modify path does not exist in base or an ancestor: {path!r}')
    base_tests = sorted(path.name for path in checkout.iterdir() if path.name.endswith('_test.go')) if catalog else []
    for path in base_tests:
        file_parts(checkout, 'Catalog base tests', path)
    producers = check_interfaces(beads, ancestors, checkout, created, base_tests)
    ordered = [beads[id_] for id_ in ancestors]
    risks = {id_: risk([item['path'] for item in beads[id_]['files']], id_ in shared, id_ in producers)
             for id_ in ancestors}
    plan = {**draft, 'beads': ordered}
    return plan, context_pack_files(plan, requirements, risks, plan_sha256), warnings


def unique_json_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f'duplicate JSON key: {key!r}')
        obj[key] = value
    return obj


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=unique_json_object)


def read_plan(path):
    data = path.read_bytes()
    return json.loads(data.decode('utf-8'), object_pairs_hook=unique_json_object), hashlib.sha256(data).hexdigest()


def plan_arguments(parser):
    parser.add_argument('--checkout', type=Path, required=True, help='root of the target checkout')
    parser.add_argument('--spec', type=Path, help='approved spec Markdown (required for schema 2)')
    parser.add_argument('--approvals', type=Path,
                        help='trusted JSON with plan_sha256 and bead IDs mapped to granted flags')
    parser.add_argument('--min-beads', type=int, help='minimum beads in a ready schema 2 plan')
    parser.add_argument('--max-beads', type=int, help='maximum beads in a ready schema 2 plan')
    parser.add_argument('plan', type=Path, help='JSON bead draft')


def target_checkout(args):
    checkout = args.checkout.resolve(strict=True)
    if not checkout.is_dir():
        raise ValueError('checkout must be a directory')
    return checkout


def validate_schema2(args, draft, checkout, plan_sha256):
    if args.spec is None:
        raise ValueError('schema 2 requires --spec')
    return preflight_schema2(
        draft, checkout, args.spec.read_bytes(), plan_sha256=plan_sha256,
        min_beads=args.min_beads, max_beads=args.max_beads,
        approvals=read_json(args.approvals) if args.approvals is not None else None,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    plan_arguments(parser)
    args = parser.parse_args()
    try:
        checkout = target_checkout(args)
        draft, plan_sha256 = read_plan(args.plan)
        warnings = []
        if isinstance(draft, dict):
            result, _, warnings = validate_schema2(args, draft, checkout, plan_sha256)
        else:
            if any(value is not None for value in (args.spec, args.approvals, args.min_beads, args.max_beads)):
                raise ValueError('spec, approvals and bead limits apply only to schema 2')
            result = preflight(draft, checkout)
    except (OSError, ValueError, RecursionError) as exc:
        parser.exit(2, f'preflight: {exc}\n')
    for warning in warnings:
        print(f'preflight: warning: {warning}', file=sys.stderr)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
