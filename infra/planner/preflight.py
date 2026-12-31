#!/usr/bin/env python3
"""Validate a drafted bead plan without dispatching."""

import argparse
from collections import defaultdict
from graphlib import CycleError, TopologicalSorter
import hashlib
import heapq
import html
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
    from .scope import (
        PROTECTED_PATH_FLAGS, normalized_parts, protected_path_reason, protected_test_path_reason, risk,
    )
else:
    from context_packs import context_pack_files
    from scope import (
        PROTECTED_PATH_FLAGS, normalized_parts, protected_path_reason, protected_test_path_reason, risk,
    )


# Per-bead limits and the length limit of every string. The planner prompt states them from here.
MAX_FILES, MAX_CRITERIA, MAX_TRAPS, MAX_TEXT = 3, 8, 3, 600
# The programs a run may change, as refusals name them. The approved Catalog spec makes a plan a Catalog plan everywhere.
CATALOG, STOCKROOM = 'Catalog', 'stockroom'
CATALOG_SPEC = Path(__file__).with_name('specs') / 'catalog-batch-v1.md'
CATALOG_BASE = '2aff2b21b6a5fb9d9b192013db169ab83738b9b6'
# SHA-256 of every file in the CATALOG_BASE commit.
CATALOG_SEED_FILES = {
    'go.mod': 'cd08f5d41839ec4e996d29e04e6337fd32754829a07e1851b79344dd1687795a',
    'main.go': '212d60c5c1d74902fe78565d6cc2df87cd97a9a56c1aea7662358c9c1c22be4c',
    'main_test.go': 'be6c0483d94b7c66bff5840331dbacea6b3d1ccefa591b753422d0d99ac824a3',
}
# SHA-256 of the go.mod in benchmark/stockroom, which every task there shares.
STOCKROOM_GO_MOD = '85ccad435bd4025e9e89a78498ba1b8c22721180d2725617a0a82d62ba433ff5'
# More than any spec needs, and as much as the publisher allows one file.
SPEC_LIMIT = 64 * 1024
# Nested HTML blocks are rescanned once per level, so bound the total characters parsed.
HEADING_SCAN_BUDGET = 2_000_000
# Matches the start of NFKC-normalized, case-folded heading text.
CATALOG_TITLE = re.compile(r'\s*catalog\s+cli\s+batch(?:v?\d|(?![^\W_]))')
HTML_HEADING = re.compile(r'</?h[1-6](?![^\s/>])', re.I)
HTML_BREAK = re.compile(r'<br(?![^\s/>])', re.I)
# Tags and comment openers at the start of a line. Quoted attribute values may contain >.
# The lookahead and backreference stop backtracking; Python 3.9 has no possessive quantifiers.
LEADING_HTML = re.compile(
    r'''^(?:[^\S\n]*<(?:!--|!\[CDATA\[|\?|(?=(?P<tag>(?:=\s*"[^"]*"|=\s*'[^']*'|[^>])*))(?P=tag)>))+[^\S\n]*''', re.M,
)
# A line whose first text is a requirement ID, after any list markers, checkboxes, tags or punctuation.
# Try tags that end at the first >, then tags whose quoted attribute values may contain < or >.
# As in LEADING_HTML, the lookahead and backreference stop backtracking.
REQUIREMENT_MARKER = r'[^\w\r\n<]|_|\d+[.)]|\[[xX]\]|<!--(?:(?!-->)[^\r\n])*-->'
QUOTED_TAG = r'''(?=(?P<tag>[A-Za-z/!?](?:=[ \t]*"[^"\r\n]*"|=[ \t]*'[^'\r\n]*'|[^<>\r\n])*))(?P=tag)>'''
REQUIREMENT_LIKE = re.compile(
    rf'^(?:(?:{REQUIREMENT_MARKER}|<(?:(?![^<>\r\n]*>)|[^<>\r\n]*>))*'
    rf'|(?:{REQUIREMENT_MARKER}|<(?:(?![A-Za-z/!?])|{QUOTED_TAG}))*)[Rr][0-9]', re.M,
)
BARE_CR = re.compile(r'\r(?!\n)')
REQUIREMENT_BOUNDARY = re.compile(r'(?:[-*+]|\d+[.)]|#{1,6})(?:[ \t]|$)')
NEXT_SPEC_LINE = re.compile(r'\r?\n([^\r\n]*)')
REQUIREMENT = re.compile(
    r'^- \*\*(R[1-9][0-9]*)\.\*\* ([ \t]*[^ \t\r\n][^\r\n]*'
    r'(?:\r?\n(?: {2}|\t)[ \t]*[^ \t\r\n][^\r\n]*)*)(?=\r?$)', re.M,
)
SEPARATE_PARAGRAPH = re.compile(r'(?:\r?\n[ \t]*)+\r?\n[ \t]+[^ \t\r\n]')
CATALOG_CLI_REQUIREMENTS = {'--batch': 'R6', '--help': 'R7'}
VAGUE = re.compile(r'\b(?:properly|correctly|handles?)\b', re.I)
# An argument list as written in text, such as ["--batch"] or []string{"--batch", "X"}.
QUOTED_ARGUMENT = r'(?:"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'|`[^`]*`|“[^”]*”|‘[^’]*’)'
QUOTED_LIST = re.compile(rf'[\[{{]\s*{QUOTED_ARGUMENT}(?:\s*,\s*{QUOTED_ARGUMENT})*\s*(?:,\s*)?[\]}}]')
# Room for the start of a refusal after its instruction. The planner sees only the runner's RETRY_ERROR_LIMIT characters.
LATER_OPTION_DETAIL = 1500
# The runner's RETRY_ERROR_LIMIT, which can't be imported here because the runner imports this module.
READS_ERROR_LIMIT = 4096
BEAD_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]*')
# What the bead judge takes as a path, as the publisher does: printable ASCII without spaces.
PRINTABLE = re.compile(r'[!-~]+')
# Leave room for the role and extension in each schema 2 pack filename.
MAX_PACK_BEAD_ID_LENGTH = 128
# Go 1.27 internal/syslist includes historical targets that still affect filenames.
GO_PLATFORM_SUFFIXES = frozenset('''
    aix android darwin dragonfly freebsd hurd illumos ios js linux nacl netbsd openbsd plan9 solaris wasip1 windows zos
    386 amd64 amd64p32 arm armbe arm64 arm64be loong64 mips mipsle mips64 mips64le mips64p32 mips64p32le
    ppc ppc64 ppc64le riscv riscv64 s390 s390x sparc sparc64 wasm
'''.split())
# Workers build for Linux without cgo, on either processor. go_tool() sets the rest.
WORKER_BUILDS = [{'GOOS': 'linux', 'GOARCH': processor, 'CGO_ENABLED': '0'} for processor in ('amd64', 'arm64')]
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
    if not name.startswith('Test'):
        return False
    if name == 'Test':
        return True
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
    if len(value) > MAX_TEXT:
        raise ValueError(f'{label} must be at most {MAX_TEXT} characters')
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


def heading_text(tokens):
    """Return the plain text an inline Markdown token list renders to."""
    parts = []
    for token in tokens:
        if token.type in ('text', 'text_special', 'code_inline'):
            parts.append(token.content)
        elif token.type == 'image':
            parts.append(heading_text(token.children or ()))  # None when alt is empty.
        elif token.type in ('softbreak', 'hardbreak') or (
                token.type == 'html_inline' and HTML_BREAK.match(token.content)):
            parts.append(' ')
    return ''.join(parts)


class CheckUnavailable(ValueError):
    """A tool the check needs is missing or failed. No change to the spec or plan fixes that."""


def has_catalog_heading(spec):
    try:
        from markdown_it import MarkdownIt
    except ImportError as exc:
        raise CheckUnavailable('cannot check spec headings: install infra/planner/requirements.txt') from exc
    # The parser silently skips content nested deeper than maxNesting.
    markdown = MarkdownIt('commonmark', {'maxNesting': sys.maxsize}).enable('strikethrough')
    source = spec.decode('utf-8', errors='replace').removeprefix('\ufeff')
    # Fenced and HTML content is scanned too, because spec_requirements reads requirements there.
    pending = [source.replace('\r\n', '\n').replace('\r', '\n')]
    seen = set()
    budget = HEADING_SCAN_BUDGET
    while pending:
        text = pending.pop()
        if text in seen:
            continue
        seen.add(text)
        budget -= len(text)
        if budget < 0:
            raise ValueError('spec Markdown takes too much work to check; shorten it or nest less HTML')
        try:
            tokens = markdown.parse(text)
        except RecursionError as exc:
            raise ValueError('spec Markdown is nested too deeply to check') from exc
        for index, token in enumerate(tokens):
            if token.type == 'fence':
                pending.append(token.content)
            elif token.type == 'html_block':
                # Scan text that shares a line with a tag, and the lines below the opening one.
                # The added > keeps unclosed tags from each rescanning the rest of the block.
                pending += LEADING_HTML.sub('', token.content + '\n>'), token.content.partition('\n')[2]
            for html in (token, *(token.children or ())):
                if html.type in ('html_block', 'html_inline') and HTML_HEADING.search(html.content):
                    raise ValueError('spec must not contain raw HTML headings; use Markdown headings')
            if token.type == 'heading_open':
                title = unicodedata.normalize('NFKC', heading_text(tokens[index + 1].children)).casefold()
                # Drop invisible format characters, such as zero-width spaces.
                title = ''.join(character for character in title if unicodedata.category(character) != 'Cf')
                if CATALOG_TITLE.match(title):
                    return True
    return False


def is_catalog_seed(checkout):
    # The plan supplies base_commit, so identify the seed by its files too.
    return all((checkout / name).is_file() and hashlib.sha256((checkout / name).read_bytes()).hexdigest() == digest
               for name, digest in CATALOG_SEED_FILES.items())


def spec_requirements(spec):
    source = spec.decode('utf-8-sig')
    if bare_cr := BARE_CR.search(source):
        line = source.count('\n', 0, bare_cr.start()) + 1
        raise ValueError(f'spec line {line}: bare CR line ending; use LF or CRLF')
    requirements = {}
    for item in REQUIREMENT_LIKE.finditer(source):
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
        if next_line := NEXT_SPEC_LINE.match(source, match.end()):
            following = next_line[1].strip(' \t')
            if following and not (REQUIREMENT_BOUNDARY.match(following) or REQUIREMENT_LIKE.match(following)):
                line = source.count('\n', 0, next_line.start(1)) + 1
                raise ValueError(f'spec line {line}: {key} has an unindented continuation; use contiguous continuation lines')
        requirements[key] = text
    if not requirements:
        raise ValueError('spec has no requirement IDs')
    return requirements


def check_spec(spec, base_commit, checkout):
    """Return whether this is the approved Catalog spec, and its requirements. No plan can change the result."""
    catalog = spec == CATALOG_SPEC.read_bytes()
    if not catalog and (base_commit == CATALOG_BASE or is_catalog_seed(checkout) or has_catalog_heading(spec)):
        raise ValueError('Catalog spec does not match the approved version')
    return catalog, spec_requirements(spec)


def mentions_catalog(spec):
    """Return whether the spec says "catalog", ignoring case, markup and every character but letters and digits.

    This needs no Markdown parser, which the image that judges commits lacks. It also refuses the word split by
    spaces, or across two words. Between two letters it skips any text from a "<" to any later ">", because a quoted
    attribute or a comment may hold a ">". It misses a word that a link target, an image or a letter of another
    alphabet splits.
    """
    source = unicodedata.normalize('NFKD', unicodedata.normalize('NFKD', html.unescape(spec.decode('utf-8'))).casefold())
    word = 'catalog'
    # How many letters of the word may precede this character, and how many may precede a tag that is still open.
    found, before_tag = {0}, set()
    for char in source:
        if char == '<':
            before_tag |= found
        elif char == '>':
            found |= before_tag
        elif char.isalnum():
            found = {0} | {count + 1 for count in found if word[count] == char}
            if len(word) in found:
                return True
    return False


def run_target(spec, base_commit, checkout):
    """Return the program that a run with this spec and base may change, CATALOG or STOCKROOM, or refuse the run.

    No plan can change the result. The checks guard against an operator's mistake, not against a program that copies
    stockroom's go.mod: the approval that counts is kept on the host.
    """
    if spec == CATALOG_SPEC.read_bytes():
        return CATALOG
    if base_commit == CATALOG_BASE or is_catalog_seed(checkout):
        raise ValueError('Catalog spec does not match the approved version')
    module = checkout / 'go.mod'
    if (module.is_symlink() or not module.is_file()
            or hashlib.sha256(module.read_bytes()).hexdigest() != STOCKROOM_GO_MOD):
        raise ValueError("a run may change only Catalog or stockroom, and the base's go.mod is not stockroom's")
    if mentions_catalog(spec):
        raise ValueError('a stockroom spec must not say "catalog", in any spelling or markup')
    return STOCKROOM


def read_spec(path):
    """Return the bytes of a spec that a worker may have replaced: one read of a regular file, never through a link."""
    # Without O_NONBLOCK, opening a FIFO waits for a writer.
    with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC), 'rb') as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise ValueError('the spec is not a regular file')
        data = file.read(SPEC_LIMIT + 1)
    if len(data) > SPEC_LIMIT:
        raise ValueError(f'the spec is over {SPEC_LIMIT} bytes')
    return data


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
    return values


def names_arguments(text, args, bare):
    """Return whether text quotes exactly this argument list or, if bare, names its only option outside a longer list."""
    def quoted(arg):
        written = '|'.join(re.escape(value) for value in {arg, json.dumps(arg, ensure_ascii=False)[1:-1]})
        return '(?:' + '|'.join(f'{left}(?:{written}){right}' for left, right in ('""', "''", '``', '“”', '‘’')) + ')'

    # Searched for directly, so that a list inside another quoted text counts too.
    if args and re.search(r'[\[{]\s*' + r'\s*,\s*'.join(map(quoted, args)) + r'\s*(?:,\s*)?[\]}]', text):
        return True
    if not bare or len(args) != 1 or not args[0].startswith('-') or not args[0].strip('-'):
        return False

    def without_option(found):
        # Only a longer list may name the option, and only as a whole argument of that list.
        if len(re.findall(QUOTED_ARGUMENT, found[0])) == 1:
            return found[0]
        return re.sub(QUOTED_ARGUMENT, lambda item: ' ' if re.fullmatch(quoted(args[0]), item[0]) else item[0], found[0])

    # A complete token: not part of --batch-size, --batch=x or --batch.txt.
    return re.search(rf'(?<![\w-]){re.escape(args[0])}(?![\w=-]|\.\w)', QUOTED_LIST.sub(without_option, text)) is not None


def check_later_options(ordered):
    """Refuse a bead that mentions an argument list which only a later bead changes.

    Accepted tests can't be edited, so what they say about that list must survive the later bead. The check doesn't
    try to understand the sentence: a harmless mention is refused too, and the planner can always leave it out.
    ordered holds the beads in dispatch order. The planner prompt states this rule; keep the two the same.
    """
    def short(text):
        return text if len(text) <= 60 else f'{text[:60]}...'

    mentions = {}
    for index, bead in enumerate(ordered):
        changed_later = {}
        for later in ordered[index + 1:]:
            for args in later['cli_changes']:
                if args not in bead['cli_changes']:
                    changed_later.setdefault(tuple(args), later['id'])
        for args, later_id in changed_later.items():
            # Expected output may quote help text, which names options, so only the exact list counts there.
            entries = [f'{short(bead["id"])} criterion {short(criterion["id"])}' for criterion in bead['criteria']
                       if names_arguments(criterion['given'], args, True) or names_arguments(criterion['expect'], args, False)]
            entries += [f'{short(bead["id"])} keep entry {number}' for number, text in enumerate(bead['keep'], 1)
                        if names_arguments(text, args, True)]
            if entries:
                mentions.setdefault((args, later_id), []).extend(entries)
    if mentions:
        detail = '; '.join(f'{short(json.dumps(args, ensure_ascii=False))}, which later bead {short(later_id)} changes, is in '
                           f'{", ".join(entries)}' for (args, later_id), entries in mentions.items())
        if len(detail) > LATER_OPTION_DETAIL:
            detail = f'{detail[:LATER_OPTION_DETAIL]}... and more'
        raise ValueError(
            'remove every mention of an argument list that a later bead changes from the beads before it, even a harmless one. '
            'An earlier bead may not quote that exact list in given, expect or keep, or name its option in given or keep '
            f'outside a longer quoted list such as ["--flag", "X"]. {detail}')


def judge_refusal(bead, target, in_base, sourceless, missing_in, produced, new_symbols, test_names, built):
    """Return why the bead judge could not judge this bead fairly, or None.

    Every plan shape the judge refuses is listed here and nowhere else. The judge reads the list
    through preflight_schema2, so it refuses no shape that preflight accepts. It judges only Catalog and
    stockroom plans, and every rule after the first two is for those. target is CATALOG, STOCKROOM or None.
    in_base holds (symbol, path) for each produced symbol the base declares, and sourceless the
    packages of this bead's missing symbols that have no Go file before the bead. missing_in holds
    (symbol, package) for each of its missing symbols. produced holds the parser's finding for each item
    of produces, and new_symbols the produced names the base lacks. test_names holds the planned test
    names of every bead, and built the base directories whose Go code every build includes.
    """
    if len(bead['cli_changes']) > 1:
        # At red every declared list is still unimplemented, so a test of one list hides a
        # missing test of another.
        return 'cli_changes allows one changed argument list per bead'
    if bead['cli_changes'] and bead['red']['missing_symbols']:
        # At red the judge stubs the missing symbol, so the planned test fails whatever the command
        # answers, and a test that runs the command and ignores its answer would pass.
        return 'a bead with cli_changes cannot have red.missing_symbols; put the command change in its own bead'
    if target is None:
        return None
    if target == STOCKROOM and bead['cli_changes']:
        # The judge compares a fixed set of commands, which no plan may shorten, so it could not check the change.
        return 'cli_changes must be empty in a stockroom plan; state the changed commands in the criteria'
    if sourceless:
        # The test must import a package that does not exist yet. Go reports the import and never
        # the missing name, so no test could pass red.
        return (f'red.missing_symbols names a symbol of package {min(sourceless)!r}, which has no Go file before '
                'this bead; create the package in an earlier bead')
    if target == STOCKROOM and (elsewhere := sorted(
            item for item in missing_in if Path(item[1]) != Path(bead['test_files'][0]).parent)):
        # From another package a test can't name an unexported symbol or import main, and a good test of its own
        # package need not name an exported one. Red refuses the test either way, whoever's fault it is.
        symbol, package = elsewhere[0]
        return (f'red.missing_symbols names {symbol!r} of package {package!r}, but the test file is '
                f'{bead["test_files"][0]!r}; put the test in the package of its missing symbols')
    if in_base:
        # The accepted tests call it as declared and no worker may change them, so a new shape
        # can never build. Red has nothing to stub either way.
        symbol, path = min(in_base)
        return (f'produced symbol {symbol!r} is already declared in {path!r}; a {target} bead cannot declare '
                'it again, so name it under reads')
    if (count := len(bead['red']['tests'])) != 1:
        # Red passes only when every planned test fails, so a second test that covers only behavior the code
        # already has refuses every commit. As a subtest it cannot: one new behavior missing fails the whole test.
        return (f'red.tests must name exactly one test function in a {target} bead, not {count}. Name one test, and make '
                'every criterion a subtest of it, unchanged behavior included, so that it fails while any new behavior '
                'is missing')
    paths = [entry['path'] for entry in bead['files']] + bead['test_files']
    names = [name for found in produced for name in found['symbols']]
    for value in paths + bead['red']['tests'] + names:
        if not PRINTABLE.fullmatch(value):
            # The judge refuses such a path, and any file that holds such a name, whoever commits it.
            return f'{value!r} is not printable ASCII without spaces, as a {target} path, test name or produced name must be'
    go_paths = [path for path in paths if path.endswith('.go')]
    if target == CATALOG and (outside := [path for path in go_paths if '/' in path]):
        # The judge checks planned declarations in the package it tests. Elsewhere Go may skip the directory,
        # exclude its files or refuse its name as a package, and a test must import what is not there yet.
        # A bead that produces in a package has a Go file there, so this refuses every other package too.
        return f'Catalog code stays in the root package, so the plan cannot have {outside[0]!r}'
    if target == STOCKROOM and (outside := [path for path in go_paths if Path(path).parent not in built]):
        # For the same reasons. In these directories the base shows that Go builds what is there.
        return (f'stockroom code stays in the packages it has, so the plan cannot have {outside[0]!r}: the base has no '
                'Go file in that directory that every build includes')
    if ignored := [path for path in go_paths if Path(path).name.startswith(('_', '.'))]:
        # Go builds no such file, and the judge may write its stubs in a Go file that the bead creates.
        return f'Go ignores a file whose name begins with "_" or ".", so the plan cannot have {ignored[0]!r}'
    for name in names:
        if is_repeatable_go_name(name):
            # Go lets a package declare these any number of times and never use one, so no check can find it.
            return f'produces cannot declare {name!r}, which the bead judge has no way to check'
        if name in test_names:
            # The judge reserves a planned test name for its test file and a produced name for its bead, in one
            # package. Whichever commit came first, the other bead could not pass.
            return f'produces cannot declare {name!r}, which is the name of a planned test'
    for item, found in zip(bead['produces'], produced, strict=True):
        if found.get('typed_constant'):
            # The judge compares types through a variable, where an untyped constant takes its default type. So
            # it accepts const Width = 4 for const Width int = 4, and code written to the plan may not compile.
            return (f'the bead judge cannot tell the typed constant in {item["declaration"]!r} from an untyped one; '
                    'plan the constant without a type')
        if found.get('unstubbable'):
            # At red the judge compiles the tests against zero values of what the bead produces.
            return (f'the bead judge can write no zero value of {item["declaration"]!r}; state the type of a variable, '
                    'and give a constant a literal value')
    missing = bead['red']['missing_symbols']
    if missing and (unlisted := sorted(new_symbols - set(missing))):
        # A test of a listed symbol often has to name the others, and red lets a build fail only on listed names.
        return f'red.missing_symbols must list every new produced symbol or none, and it omits {unlisted[0]!r}'
    return None


def go_ignores_path(path):
    # Go package patterns skip testdata, names beginning with a dot or underscore, and packages below a vendor
    # directory, though not a package in that directory itself.
    parts = path.split('/')
    return ('testdata' in parts[:-1] or 'vendor' in parts[:-2]
            or any(part.startswith(('.', '_')) for part in parts))


def go_filename_is_portable(name):
    # Go ignores leading dots and underscores and tests platform tags before the first dot.
    stem = name.split('.', 1)[0].removesuffix('_test')
    prefix, _, suffix = stem.rpartition('_')
    return not name.startswith(('.', '_')) and not (prefix and suffix in GO_PLATFORM_SUFFIXES)


def path_flags(value, label):
    flags = set(texts(value, label))
    if flags - PROTECTED_PATH_FLAGS:
        raise ValueError(f'{label}: unknown protected_path_flags: {", ".join(sorted(flags - PROTECTED_PATH_FLAGS))}')
    return flags


def check_bead_fields(bead, bead_id, requirements, warnings):
    shape(bead, bead_id, ('id', 'title', 'needs', 'files', 'test_files', 'criteria', 'red',
                         'consumes', 'produces', 'reads', 'keep', 'traps'), ('cli_changes', 'protected_path_flags'))
    if len(bead_id) > MAX_PACK_BEAD_ID_LENGTH:
        raise ValueError(f'bead ID must be at most {MAX_PACK_BEAD_ID_LENGTH} characters: {bead_id!r}')
    field_text(bead['title'], f'{bead_id}: title')
    texts(bead['needs'], f'{bead_id}: needs')
    texts(bead['keep'], f'{bead_id}: keep')
    texts(bead['traps'], f'{bead_id}: traps', maximum=MAX_TRAPS)
    criteria_ids, bead_requirements = set(), set()
    for criterion in array(bead['criteria'], f'{bead_id}: criteria', minimum=1, maximum=MAX_CRITERIA):
        shape(criterion, f'{bead_id}: criterion', ('id', 'requirements', 'given', 'expect'))
        id_ = field_text(criterion['id'], f'{bead_id}: criterion id')
        if id_ in criteria_ids:
            raise ValueError(f'{bead_id}: duplicate criterion {id_}')
        criteria_ids.add(id_)
        bead_requirements.update(requirement_ids(criterion['requirements'], id_, requirements))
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
    return bead_requirements


def go_tool():
    """Return the absolute path of the host's go command and the environment to run it with.

    Neither depends on the directory it runs in, which may hold a commit's files, nor on the host's Go settings.
    """
    # Try one directory at a time, by its real path: a link such as /proc/self/cwd would name another
    # directory once the command runs elsewhere, and a joined PATH would split at a colon in a name.
    tools = (os.path.realpath(os.path.join(entry, 'go')) for entry in os.environ.get('PATH', os.defpath).split(os.pathsep)
             if os.path.isabs(entry))
    go = next((tool for tool in tools if os.path.isfile(tool) and os.access(tool, os.X_OK)), None)
    if not go:
        raise CheckUnavailable('Go syntax checker unavailable: no go command in an absolute PATH directory')
    # Go needs only the places of its cache and temporary files.
    places = {name: os.environ[name] for name in ('HOME', 'XDG_CACHE_HOME', 'GOCACHE', 'TMPDIR')
              if os.path.isabs(os.environ.get(name, ''))}
    # An empty value is Go's default.
    return go, {**places, 'PATH': '/usr/bin:/bin', 'GO111MODULE': 'off', 'GOWORK': 'off', 'GOENV': 'off', 'GOFLAGS': '',
                'GOTOOLCHAIN': 'local', 'GOPROXY': 'off', 'GOEXPERIMENT': '', 'GOFIPS140': 'off'}


def parse_go(requests, run=None):
    """Return the Go parser's findings for each request.

    run(command, stdin) returns the parser's stdout. The bead judge passes its own, so the parser
    shares the judgement's deadline, output limit and process cleanup.
    """
    if not requests:
        return {}
    helper = Path(__file__).resolve().with_name('go_symbols.go')
    arguments, stdin = ['run', str(helper)], json.dumps(list(requests.values()))
    if run:
        return dict(zip(requests, json.loads(run(['go', *arguments], stdin)), strict=True))
    # Run only the trusted standard-library parser, never `go` on the target checkout.
    go, env = go_tool()
    try:
        result = subprocess.run([go, *arguments], input=stdin, cwd=helper.parent, capture_output=True, text=True, check=True,
                                timeout=60, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        detail = (exc.stderr or '').strip() if isinstance(exc, subprocess.CalledProcessError) else ''
        raise CheckUnavailable(f'Go syntax checker unavailable: {exc}' + (f': {detail}' if detail else '')) from exc
    return dict(zip(requests, json.loads(result.stdout), strict=True))


# The lists in which `go list` puts a file that it could read. It puts one that it couldn't only in InvalidGoFiles.
INSPECTED_GO_FILES = ('GoFiles', 'CgoFiles', 'IgnoredGoFiles', 'TestGoFiles', 'XTestGoFiles')


def worker_files(directory, names, run=None):
    """Return the names of the directory's non-test Go files that Go includes in all of WORKER_BUILDS.

    names are the Go files that must be there. If Go did not inspect each of them, its answer says nothing about what
    the directory declares: CheckUnavailable. run(command, cwd=DIRECTORY, settings=ENVIRONMENT) returns the command's
    stdout, as for parse_go.
    """
    # -find only reads the files in the directory, and no go.mod. It compiles nothing and looks up no import. With -e
    # the command exits 0 whatever it finds, and Error says what was wrong.
    arguments = ['list', '-find', '-e', f'-json={",".join(INSPECTED_GO_FILES)},InvalidGoFiles,Error', '.']
    included = []
    for build in WORKER_BUILDS:
        if run:
            listed = run(['go', *arguments], cwd=directory, settings=build)
        else:
            go, env = go_tool()
            try:
                listed = subprocess.run([go, *arguments], cwd=directory, env={**env, **build}, capture_output=True, check=True,
                                        timeout=60).stdout
            except (OSError, subprocess.SubprocessError) as exc:
                detail = exc.stderr.decode('utf-8', 'replace').strip() if isinstance(exc, subprocess.CalledProcessError) else ''
                raise CheckUnavailable(f'go list unavailable: {exc}' + (f': {detail}' if detail else '')) from exc
        found = json.loads(listed)
        unread = set(names).difference(*(found.get(kind, ()) for kind in INSPECTED_GO_FILES))
        # Go also sets Error when it inspected everything: no file is in this build, or one of those it lists as invalid
        # too has bad syntax or another package, which the caller finds for itself.
        unexplained = found.get('Error') and found.get('GoFiles') and not found.get('InvalidGoFiles')
        if unread or unexplained:
            reason = (found.get('Error') or {}).get('Err', 'it gave no reason')
            raise CheckUnavailable(f'go list did not inspect {", ".join(sorted(unread)) or "the package"} for '
                                   f'{build["GOARCH"]}: {reason}')
        included.append(set(found.get('GoFiles', ())))
    return set.intersection(*included)


class GoPackages:
    """What the Go files of one exported commit declare, in the packages that workers build.

    commit_packs.py shows a worker the declarations it consumes, and stops the run if one is not there. The bead judge
    accepts a commit only if they are, by the same rule, so an accepted commit can't stop a later launch that way.
    """

    def __init__(self, export, paths, run=None):
        """paths are the commit's own. run replaces subprocess.run, as for parse_go and worker_files."""
        self.export, self.paths, self.run = export, paths, run
        self.parsed, self.packages = {}, {}

    def exists(self, path):
        # The host's file system may ignore case, but the commit doesn't.
        return path in self.paths

    def in_worker_package(self, path):
        """Return whether `go test ./...` at the root looks for packages in the file's directory."""
        nested_module = any(self.exists((parent / 'go.mod').as_posix()) for parent in Path(path).parents
                            if parent != Path('.'))
        return not nested_module and not go_ignores_path(path)

    def package_files(self, directory):
        """Return the paths of the non-test files that workers build of the directory's Go package."""
        if directory not in self.packages:
            # Start from the commit's own paths. A host that ignores case may find the directory under another
            # spelling, or show the files of two directories as one.
            committed = {path for path in self.paths
                         if Path(path).parent.as_posix() == directory and self.in_worker_package(path)}
            expected = [Path(path).name for path in committed if path.endswith('.go')]
            names = worker_files(self.export / directory, expected, self.run) if expected else ()
            paths = sorted(committed.intersection((Path(directory) / name).as_posix() for name in names))
            self.parse(paths)
            packages = {self.parsed[path]['package'] for path in paths}
            if len(packages) > 1:
                raise ValueError(f'directory {directory!r} has files of several packages: {", ".join(sorted(packages))}')
            self.packages[directory] = paths
        return self.packages[directory]

    def parse(self, paths):
        requests = {path: {'Path': str(self.export / path), 'Sources': True}
                    for path in paths if path not in self.parsed}
        self.parsed.update(parse_go(requests, self.run))
        for path in paths:
            if error := self.parsed[path].get('error'):
                raise ValueError(f'cannot parse {path!r}: {error}')

    def declarations(self, path):
        return [(path, source) for source in self.parsed[path].get('sources', ())]

    def declares(self, package, planned):
        """Return where the package declares any name of a planned declaration, and the names that it doesn't declare.

        planned is what parse_go found in the plan's text. A name counts only if it has the same keyword there and here:
        a variable that holds a function is not that function, nor is a promoted method one of the outer type's own.
        """
        names = {name for name in planned['symbols'] if not is_repeatable_go_name(name)}
        found = [(path, place) for built in self.package_files(package) for path, place in self.declarations(built)
                 if place['kind'] == planned['kind'] and not names.isdisjoint(place['symbols'])]
        return found, names.difference(*(place['symbols'] for _, place in found))


def base_test_files(checkout, directories):
    for directory in sorted(directories):
        root = checkout / directory
        if not root.is_dir():
            continue  # The plan may create the directory.
        for entry in sorted(root.iterdir()):
            if entry.name.endswith('_test.go'):
                path = entry.relative_to(checkout).as_posix()
                file_parts(checkout, 'base tests', path)
                path_in_base(checkout, 'base tests', path)
                if not go_ignores_path(entry.name):
                    yield path


def is_external_test(path, package):
    # Go compiles package p_test in *_test.go files separately from package p.
    return path.endswith('_test.go') and package.endswith('_test')


def base_package_files(checkout, packages):
    for package in sorted(packages):
        root = checkout / package
        if not root.is_dir():
            continue  # The plan may create the package.
        for entry in sorted(root.iterdir()):
            if entry.name.endswith('.go') and not entry.name.endswith('_test.go') and not go_ignores_path(entry.name):
                path = entry.relative_to(checkout).as_posix()
                file_parts(checkout, 'base package', path)
                yield path


def is_repeatable_go_name(symbol):
    # A package may declare init functions and blank names any number of times.
    return symbol == 'init' or symbol.rpartition('.')[2] == '_'


def directory_parts(path):
    return normalized_parts(Path(path).parent.as_posix())


def stand_in_files(checkout, directory, sources, parsed):
    """Return which of a base directory's Go files every build of its package includes.

    One of them may hold a `reads` symbol that the named file lacks.

    commit_packs.py asks `go list` which files workers build. The bead judge gives this check only a Go parser, so
    it takes a narrower form, which must stay within what that script accepts: files with no build constraint, cgo or
    platform name, in a directory where every non-test file parses and has the same package.
    """
    nested_module = any((checkout / parent / 'go.mod').exists() for parent in (directory, *directory.parents)
                        if parent != Path('.'))
    # A file that doesn't parse has no package.
    if nested_module or any(map(go_ignores_path, sources)) or len({parsed[path].get('package') for path in sources}) > 1:
        return []
    return [path for path in sources if parsed[path].get('always_built') and go_filename_is_portable(Path(path).name)]


def base_declarations_everywhere(checkout, parse=None):
    """Return (symbol, path, 'the base declares') for each declaration in the base's Go files."""
    paths = sorted(entry.relative_to(checkout).as_posix() for entry in checkout.rglob('*.go')
                   if entry.is_file() and not entry.is_symlink())
    requests = {path: {'Path': str(checkout / path)} for path in paths if not go_ignores_path(path)}
    return [(symbol, path, 'the base declares') for path, found in (parse or parse_go)(requests).items()
            for symbol in found.get('symbols') or ()]


def symbol_hint(symbol, directory, declared):
    """Say what to name instead of an unknown `reads` symbol. declared has (symbol, path, who declares it)."""
    prefix, _, name = symbol.rpartition('.')
    lead, found = '', [place for place in declared if place[0] == symbol]
    if not found and (found := [place for place in declared if place[0] == prefix]):
        # Before other names with the same last part: a field often shares its name with a type.
        lead = 'for a struct field, name the struct: '
    found = found or [place for place in declared if place[0].rpartition('.')[2] == name]
    if not found:
        return 'no base file or needed bead declares it; for a struct field, name the struct that has it'
    found = [place for place in found if Path(place[1]).parent == directory] or found
    return lead + ', '.join(f'{who} {found_name!r} in {path!r}' for found_name, path, who in found[:3])


def unknown_reads_error(unknown, declared):
    """Return one message with every unknown symbol, and as many hints as the planner's only retry has room for.

    unknown has the symbols for each (bead ID, path), and declared what each bead's symbol_hint chooses from.
    """
    message = '; '.join(f'{bead_id}: unknown reads symbol{"s" * (len(symbols) > 1)} {", ".join(map(repr, symbols))} in {path!r}'
                        for (bead_id, path), symbols in unknown.items())
    if len(message) > READS_ERROR_LIMIT:
        count = sum(map(len, unknown.values()))
        return f'{count} unknown reads symbols, too many to list in full: check every one. {message}'[:READS_ERROR_LIMIT]
    seen, separator = set(), '. Hints: '
    for (bead_id, path), symbols in unknown.items():
        for symbol in symbols:
            hint = f'{symbol!r}: {symbol_hint(symbol, Path(path).parent, declared[bead_id])}'
            if hint in seen:
                continue
            if len(message) + len(separator) + len(hint) > READS_ERROR_LIMIT:
                return message
            seen.add(hint)
            message += separator + hint
            separator = '; '
    return message


def check_interfaces(beads, ancestors, checkout, created, parse=None, target=None):
    produced_packages = {Path(item['package']) for bead in beads.values() for item in bead['produces']}
    test_directories = {Path(path).parent for bead in beads.values() for path in bead['test_files']}
    base_tests = list(base_test_files(checkout, test_directories | produced_packages))
    base_sources = list(base_package_files(checkout, produced_packages))
    read_packages = set()
    requests = {path: {'Path': str(checkout / path)} for path in base_tests + base_sources}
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
                    read_packages.add(Path(path).parent)
                    requests[path] = {'Path': str(checkout / path)}
            elif created.get(path) not in ancestors[bead_id]:
                raise ValueError(f'{bead_id}: reads path does not exist in base or an ancestor: {path!r}')
    read_sources = {directory: list(base_package_files(checkout, [directory])) for directory in sorted(read_packages)}
    requests.update({path: {'Path': str(checkout / path)} for paths in read_sources.values() for path in paths})
    code_directories = {Path(path).parent for bead in beads.values() if target == STOCKROOM
                        for path in [entry['path'] for entry in bead['files']] + bead['test_files'] if path.endswith('.go')}
    code_sources = {directory: list(base_package_files(checkout, [directory])) for directory in sorted(code_directories)}
    requests.update({path: {'Path': str(checkout / path)} for paths in code_sources.values() for path in paths})
    parsed = (parse or parse_go)(requests)
    built = {directory for directory, paths in code_sources.items() if stand_in_files(checkout, directory, paths, parsed)}
    stand_ins = {directory: stand_in_files(checkout, directory, paths, parsed) for directory, paths in read_sources.items()}
    unknown_reads = defaultdict(dict)
    existing_tests = defaultdict(set)
    for path in base_tests:
        if parsed[path].get('error'):
            raise ValueError(f'cannot parse base test file {path!r}: {parsed[path]["error"]}')
        existing_tests[directory_parts(path)].update(parsed[path]['symbols'])
    base_declarations = defaultdict(list)
    for path in base_sources + base_tests:
        if parsed[path].get('error'):
            raise ValueError(f'cannot parse base file {path!r}: {parsed[path]["error"]}')
        if is_external_test(path, parsed[path]['package']):
            continue
        for symbol in parsed[path]['symbols']:
            base_declarations[directory_parts(path), symbol].append(path)
    planned_tests = defaultdict(set)
    test_names = {name for bead in beads.values() for name in bead['red']['tests']}
    symbol_producers = {}
    producers = set()
    for bead in beads.values():
        bead_id = bead['id']
        for item in bead['produces'] + bead['consumes']:
            declaration = item['declaration']
            if error := parsed['declaration', declaration].get('error'):
                raise ValueError(f'{bead_id}: invalid Go declaration {declaration!r}: {error}')
        writable = {entry['path'] for entry in bead['files']}
        go_directories = {Path(path).parent.as_posix() for path in writable
                          if path.endswith('.go') and go_filename_is_portable(Path(path).name)}
        produced_symbols, new_symbols, in_base, sourceless, missing_in = set(), set(), [], set(), set()
        for item in bead['produces']:
            package = item['package']
            sourced = any(  # A Go file that every platform builds, in the base or from an ancestor.
                Path(path).parent.as_posix() == package and path.endswith('.go') and go_filename_is_portable(Path(path).name)
                for path in base_sources + [path for path, owner in created.items() if owner in ancestors[bead_id]])
            if package not in go_directories:
                raise ValueError(f'{bead_id}: produces package {package!r} has no writable .go file that builds on every platform')
            for symbol in parsed['declaration', item['declaration']]['symbols']:
                if is_repeatable_go_name(symbol):
                    continue
                key = (normalized_parts(package), symbol)
                if key in symbol_producers:
                    raise ValueError(f'{bead_id}: duplicate produced symbol {symbol!r} in {package!r}; '
                                     f'already declared by {symbol_producers[key]}')
                # Changing a base declaration requires owning every file that declares it.
                for path in base_declarations.get(key, ()):
                    if path not in writable:
                        raise ValueError(f'{bead_id}: produced symbol {symbol!r} is already declared in {path!r}, '
                                         'which this bead does not own')
                    in_base.append((symbol, path))
                if key not in base_declarations:
                    new_symbols.add(symbol)
                    if symbol in bead['red']['missing_symbols']:
                        missing_in.add((symbol, package))
                        if not sourced:
                            sourceless.add(package)
                symbol_producers[key] = bead_id
                produced_symbols.add(symbol)
        for symbol in bead['red']['missing_symbols']:
            if symbol not in produced_symbols:
                raise ValueError(f'{bead_id}: red.missing_symbols names {symbol!r}, which is not produced by this bead')
            if symbol not in new_symbols:
                raise ValueError(f'{bead_id}: red.missing_symbols names {symbol!r}, which already exists in base')
        produced = [parsed['declaration', item['declaration']] for item in bead['produces']]
        if reason := judge_refusal(bead, target, in_base, sourceless, missing_in, produced, new_symbols, test_names, built):
            raise ValueError(f'{bead_id}: {reason}')
        for consumed in bead['consumes']:
            parent = consumed['from']
            if parent not in ancestors[bead_id]:
                raise ValueError(f'{bead_id}: {parent} is not an ancestor')
            if not any(item['package'] == consumed['package'] and item['declaration'] == consumed['declaration']
                       for item in beads[parent]['produces']):
                raise ValueError(f'{bead_id}: consumes from {parent} does not match produces: {consumed["declaration"]!r}')
            if all(map(is_repeatable_go_name, parsed['declaration', consumed['declaration']]['symbols'])):
                raise ValueError(f'{bead_id}: consumes a declaration that no other code can name: {consumed["declaration"]!r}')
            producers.add(parent)
        for read in bead['reads']:
            path = read['path']
            if path in parsed and parsed[path].get('error'):
                raise ValueError(f'{bead_id}: cannot parse reads path {path!r}: {parsed[path]["error"]}')
            directory = Path(path).parent
            named = parsed[path]['symbols'] if path in parsed else []
            # Not for a test file or one that Go ignores: such a file is not in read_sources.
            others = stand_ins[directory] if path in read_sources.get(directory, ()) else []
            produced_by = {ancestor: {symbol for item in beads[ancestor]['produces'] if Path(item['package']) == directory
                                      for symbol in parsed['declaration', item['declaration']].get('symbols') or ()}
                           for ancestor in ancestors[bead_id]}
            for symbol in read['symbols']:
                places = {path}
                if symbol not in named:
                    places.update(other for other in others if symbol in parsed[other]['symbols'])
                # A declaration is package-level; only an owner could put it in one of these files. An ancestor may
                # also produce a new version of a base symbol.
                owners = {ancestor for ancestor, produced in produced_by.items() if symbol in produced
                          and any(entry['path'] in places for entry in beads[ancestor]['files'])}
                if symbol not in named and len(places) == 1 and not owners:
                    unknown_reads[bead_id, path][symbol] = True
                producers.update(owners)
        for directory in sorted({directory_parts(path) for path in bead['test_files']}):
            planned = planned_tests[directory]
            for name in bead['red']['tests']:
                if name in planned:
                    raise ValueError(f'{bead_id}: red test name is shared in {"/".join(directory)!r}: {name}')
                if name in existing_tests[directory]:
                    raise ValueError(f'{bead_id}: red test name already exists in base: {name}')
                planned.add(name)
    if unknown_reads:  # All of them, because the planner gets only one retry.
        in_base = base_declarations_everywhere(checkout, parse)
        declared = {bead_id: [(symbol, entry['path'], f'{ancestor} produces') for ancestor in sorted(ancestors[bead_id])
                              for item in beads[ancestor]['produces']
                              for symbol in parsed['declaration', item['declaration']]['symbols']
                              for entry in beads[ancestor]['files'] if entry['path'].endswith('.go')
                              and Path(entry['path']).parent == Path(item['package'])
                              and go_filename_is_portable(Path(entry['path']).name)] + in_base
                    for bead_id, _ in unknown_reads}
        raise ValueError(unknown_reads_error(unknown_reads, declared))
    return producers


def is_operator_input(path, input_paths, input_contents=()):
    # Compare bytes too, because the checkout may be an export with its own copy.
    return path.exists() and (path.read_bytes() in input_contents or any(
        path.samefile(input_path) or path.read_bytes() == input_path.read_bytes() for input_path in input_paths))


def bead_limits(catalog, min_beads=None, max_beads=None):
    """Return the bead count bounds for a ready plan, defaulting by spec."""
    if min_beads is None:
        min_beads = 5 if catalog else 1
    if max_beads is None:
        max_beads = 8 if catalog else 6
    if not 1 <= min_beads <= max_beads or (catalog and not 5 <= min_beads <= max_beads <= 8):
        raise ValueError('invalid bead limits (Catalog limits must stay within 5 to 8)')
    return min_beads, max_beads


def preflight_schema2(draft, checkout, spec, *, plan_sha256, min_beads=None, max_beads=None, approvals=None,
                      input_paths=(), parse=None, run_mode=False):
    """Return the checked plan, serialized context packs and warnings. parse, if given, stands in for parse_go.

    run_mode accepts only what a run may build: a Catalog or stockroom plan that the bead judge can judge. It needs no
    Markdown parser. In it the caller must not name the spec in input_paths, so that the spec is read only once.
    """
    shape(draft, 'plan', ('schema', 'status', 'spec_sha256', 'base_commit', 'questions', 'decisions', 'beads'))
    if type(draft['schema']) is not int or draft['schema'] != 2:
        raise ValueError('schema must be 2')
    if draft['status'] not in ('ready', 'blocked'):
        raise ValueError('status must be ready or blocked')
    if draft['spec_sha256'] != hashlib.sha256(spec).hexdigest():
        raise ValueError('spec_sha256 does not match the spec')
    if not isinstance(draft['base_commit'], str) or not re.fullmatch(r'[0-9a-f]{40}', draft['base_commit']):
        raise ValueError('base_commit must be a full Git commit ID')
    if run_mode:
        target, requirements = run_target(spec, draft['base_commit'], checkout), spec_requirements(spec)
    else:
        catalog, requirements = check_spec(spec, draft['base_commit'], checkout)
        target = CATALOG if catalog else None
    catalog = target == CATALOG
    min_beads, max_beads = bead_limits(catalog, min_beads, max_beads)
    if target == STOCKROOM and max_beads > (most := bead_limits(False)[1]):
        # The bead judge applies the default limits, so it would refuse every commit of a longer plan.
        raise ValueError(f'invalid bead limits (stockroom limits must stay within 1 to {most})')
    grants_body = parse_approvals(approvals, plan_sha256)
    if target and grants_body:
        raise ValueError(f'{target} does not allow protected path approvals')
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
    tests, spellings, bead_ids_folded = {}, {}, set()
    catalog_changes = set()
    for bead in items:
        bead_id = add_bead(beads, bead)
        if bead_id == 'plan_sha256':
            raise ValueError(f'bead ID {bead_id!r} is reserved for the approvals digest')
        if bead_id.casefold() in bead_ids_folded:
            raise ValueError(f'duplicate bead ID (case alias): {bead_id}')
        bead_ids_folded.add(bead_id.casefold())
        bead_requirements = check_bead_fields(bead, bead_id, requirements, warnings)
        used_requirements.update(bead_requirements)
        changes = cli_changes(bead.get('cli_changes', []), bead_id)
        if catalog:
            for args in changes:
                if len(args) != 1 or args[0] not in CATALOG_CLI_REQUIREMENTS:
                    raise ValueError(f'{bead_id}: Catalog cli_changes allows only standalone --batch or --help')
                flag = args[0]
                requirement = CATALOG_CLI_REQUIREMENTS[flag]
                if requirement not in bead_requirements:
                    raise ValueError(f'{bead_id}: Catalog cli_changes for {flag} must cover {requirement}')
                catalog_changes.add(flag)
        requested = path_flags(bead.get('protected_path_flags', []), f'{bead_id}: protected_path_flags')
        approved = requested.intersection(grants.get(bead_id, ()))
        for entry in array(bead['files'], f'{bead_id}: files', minimum=1, maximum=MAX_FILES):
            shape(entry, f'{bead_id}: files', ('path', 'action'))
            path = field_text(entry['path'], f'{bead_id}: files.path')
            parts = file_parts(checkout, bead_id, path)
            path_policy(bead_id, path, approved)
            if is_operator_input(checkout / path, input_paths, (spec,) if run_mode else ()):
                raise ValueError(f'{bead_id}: file is an input to this check (spec, plan or approvals): {path!r}')
            if entry['action'] not in ('create', 'modify'):
                raise ValueError(f'{bead_id}: action must be create or modify for {path!r}')
            add_owner(owners, parts, bead_id, path)
            if spellings.setdefault(parts, path) != path:
                raise ValueError(f'{bead_id}: file path spelling differs from another bead: {path!r}')
        if requested - approved:
            raise ValueError(f'{bead_id}: unapproved protected_path_flags: {", ".join(sorted(requested - approved))}')
        test_files = texts(bead['test_files'], f'{bead_id}: test_files', minimum=0 if target else 1)
        if catalog and (len(test_files) != 1 or '/' in test_files[0]):
            raise ValueError(f'{bead_id}: Catalog requires exactly one new root-level test file')
        if target and len(test_files) != 1:
            raise ValueError(f'{bead_id}: {target} requires exactly one new test file')
        for path in test_files:
            if not path.endswith('_test.go'):
                raise ValueError(f'{bead_id}: test_files must end in _test.go: {path!r}')
            parts = file_parts(checkout, bead_id, path)
            if not catalog and go_ignores_path(path):
                raise ValueError(f'{bead_id}: Go ignores test path {path!r}')
            if not go_filename_is_portable(Path(path).name):
                raise ValueError(f'{bead_id}: {f"{target} " if target else ""}test filename must be portable: {path!r}')
            if target:
                if path_in_base(checkout, bead_id, path):
                    raise ValueError(f'{bead_id}: test file exists in base: {path!r}')
                if parts in tests:
                    raise ValueError(f'{bead_id}: test file is shared with {tests[parts]}: {path!r}')
                tests[parts] = bead_id
            if reason := protected_test_path_reason(path):
                raise ValueError(f'{bead_id}: {reason}: {path!r}')
            path_in_base(checkout, bead_id, path)  # Refuse aliases of base entries.
            add_owner(owners, parts, bead_id, path)
            if spellings.setdefault(parts, path) != path:
                raise ValueError(f'{bead_id}: file path spelling differs from another bead: {path!r}')
        beads[bead_id] = {**bead, 'cli_changes': changes, 'protected_path_flags': sorted(approved)}

    if grants.keys() - beads.keys():
        raise ValueError(f'approvals name unknown beads: {", ".join(sorted(grants.keys() - beads.keys()))}')
    ancestors = ordered_ancestors(beads)
    shared = shared_ownership(owners, ancestors)
    if missing := requirements.keys() - used_requirements:
        raise ValueError(f'uncovered requirements: {", ".join(sorted(missing))}')
    if catalog and (missing_flags := CATALOG_CLI_REQUIREMENTS.keys() - catalog_changes):
        raise ValueError(f'Catalog cli_changes must declare {", ".join(sorted(missing_flags))}')
    check_later_options([beads[id_] for id_ in ancestors])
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
    producers = check_interfaces(beads, ancestors, checkout, created, parse, target)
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


def plan_arguments(parser, checkout=True):
    if checkout:
        parser.add_argument('--checkout', type=Path, required=True, help='root of the target checkout')
    parser.add_argument('--spec', type=Path, help='approved spec Markdown (required for schema 2)')
    parser.add_argument('--approvals', type=Path,
                        help='trusted JSON with plan_sha256 and bead IDs mapped to granted flags')
    parser.add_argument('--min-beads', type=int, help='minimum beads in a ready schema 2 plan')
    parser.add_argument('--max-beads', type=int, help='maximum beads in a ready schema 2 plan')
    parser.add_argument('--run-mode', action='store_true',
                        help='accept only what a run may build: a Catalog or stockroom plan the bead judge can judge')
    parser.add_argument('plan', type=Path, help='JSON bead draft')


def target_checkout(args):
    checkout = args.checkout.resolve(strict=True)
    if not checkout.is_dir():
        raise ValueError('checkout must be a directory')
    return checkout


def validate_schema2(args, draft, checkout, plan_sha256):
    if args.spec is None:
        raise ValueError('schema 2 requires --spec')
    spec = read_spec(args.spec) if args.run_mode else args.spec.read_bytes()
    return preflight_schema2(
        draft, checkout, spec, plan_sha256=plan_sha256, run_mode=args.run_mode,
        min_beads=args.min_beads, max_beads=args.max_beads,
        approvals=read_json(args.approvals) if args.approvals is not None else None,
        input_paths=[path for path in (None if args.run_mode else args.spec, args.plan, args.approvals)
                     if path is not None],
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
            if args.run_mode or any(value is not None for value in (args.spec, args.approvals, args.min_beads, args.max_beads)):
                raise ValueError('run mode, spec, approvals and bead limits apply only to schema 2')
            result = preflight(draft, checkout)
    except (OSError, ValueError, RecursionError) as exc:
        parser.exit(2, f'preflight: {exc}\n')
    for warning in warnings:
        print(f'preflight: warning: {warning}', file=sys.stderr)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
