#!/usr/bin/env python3
"""Pair an existing stopped city with the Option C layout.

Install retires local catalog formulas and imports pilot-gates. A durable
intent binds changes to a private backup until the endpoint is verified.
The caller must enforce exclusive volume access and confirm target identity.
"""
import base64
import fcntl
import hashlib
import json
import os
import re
import secrets
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
import stat
import sys
import tempfile
import tomllib
import zlib

BACKUP_VERSION = 1
INTENT_VERSION = 3
PILOT_GATES_IMPORT = '[imports.pilot-gates]\nsource = "/opt/factory/pilot-gates"\n'
PACK_PATH = 'pack.toml'
FORMULA_PATHS = (
    'formulas/catalog-whitespace.formula.toml',
    'formulas/catalog-cli.formula.toml',
)
PROMPT_PATHS = (
    'agents/pilot-test-author/prompt.md',
    'agents/pilot-implementer/prompt.md',
)
MANAGED = (
    PACK_PATH,
    *PROMPT_PATHS,
    *FORMULA_PATHS,
)
INSTALL_STEPS = MANAGED
UNCHANGED_GUARD = (
    'city.toml',
    'agents/pilot-test-author/agent.toml',
    'agents/pilot-implementer/agent.toml',
)

# Installed data-volume preimage (Dec 8 live read); not the repo seed template.
_GUARDED_PACK_COMPRESSED = (
    'eNqlkMFOwzAQRO/+iip3ujRJQ1qJL6lyWDub2iL2WrtboH8P4QDi3NuTRpp5mkvF8Da5gpl2r7tmSaL2tGAwlnvj3kk0cdm'
    'SxmmIlPGbW+cuKVcW0+mX9n6enPJNwk9RNKt6Brgmize/D5zhimr8USKu68Yh2R1MiCBjKkCfmOtKCn7+t6sRzy0NfTeHlv'
    'xxWcZ+Po3HjgLicBoOOL7gSP1z3yE1fzaBhR7yScVICq7gmU1NsMJ2lcLW/IDhF9AufFg=')
GUARDED_PACK = zlib.decompress(base64.b64decode(_GUARDED_PACK_COMPRESSED))

GUARDED_PROMPTS = {
    'agents/pilot-test-author/prompt.md': b"""You are the test author for the catalog whitespace pilot. Call
`gc hook --claim --drain-ack --json` once to find your assigned bead. If there
is no work, stop. Read the bead in full with `gc bd show <id>` before editing.

Use the test-driven-development skill for the red phase only. Read it from
`/opt/factory/pilot-workflow/skills/test-driven-development/SKILL.md` if it is
not listed in your available skills. Only work in the `tests` worktree named
in the bead. Edit and commit exactly the file the bead permits. Do not edit
production code, touch other worktrees, push, merge, or spawn another agent.

After committing, use `gc bd update <id> --set-metadata gc.outcome=pass`
and `gc bd close <id> --reason "Test commit <sha>"` on the **claimed** bead.
This submits it to the independent red check; you do not close any gate or
workflow bead. If blocked, set `gc.outcome=fail` and `gc.failure_class=hard`
on your bead and close it with the reason instead. After closing, run
`gc hook --claim --drain-ack --json` to acknowledge that you have no more work.
Do not reassign or retry automatically.
""",
    'agents/pilot-implementer/prompt.md': b"""You are the implementer for the catalog whitespace pilot. Call
`gc hook --claim --drain-ack --json` once to find your assigned bead. If there
is no work, stop. Read the bead in full with `gc bd show <id>` before editing.

Use the test-driven-development skill for the green phase only, and the
verification-before-completion skill. If they are not listed, read their
SKILL.md files under `/opt/factory/pilot-workflow/skills/`. Only work in the
`implementation` worktree named in the bead. The red check already accepted
the test. Edit and commit only the permitted production file. Do not edit
tests, touch other worktrees, push, merge, or spawn another agent.

After testing and committing, use `gc bd update <id> --set-metadata gc.outcome=pass`
and `gc bd close <id> --reason "Implementation commit <sha>"` on the **claimed**
bead. This submits it to the independent green check; you do not close any
gate or workflow bead. If blocked, set `gc.outcome=fail` and
`gc.failure_class=hard` on your bead and close it with the reason instead.
After closing, run `gc hook --claim --drain-ack --json` to acknowledge that
you have no more work. Do not reassign or retry automatically.
""",
}

CANDIDATE_PROMPTS = {
    'agents/pilot-test-author/prompt.md': b"""You are the test author for the catalog whitespace pilot. Call
`gc hook --claim --drain-ack --json` once to find your assigned bead. If there
is no work, stop. Read the bead in full with `gc bd show <id>` before editing.

Use the pinned test-driven-development skill for the red phase only. Read
`/opt/factory/skills/test-driven-development/SKILL.md` before editing. Only
work in the `tests` worktree named in the bead. Edit and commit exactly the
file the bead permits. Do not edit
production code, touch other worktrees, push, merge, or spawn another agent.

After committing, use `gc bd update <id> --set-metadata gc.outcome=pass`
and `gc bd close <id> --reason "Test commit <sha>"` on the **claimed** bead.
This submits it to the independent red check; you do not close any gate or
workflow bead. If blocked, set `gc.outcome=fail` and `gc.failure_class=hard`
on your bead and close it with the reason instead. After closing, run
`gc hook --claim --drain-ack --json` to acknowledge that you have no more work.
Do not reassign or retry automatically.
""",
    'agents/pilot-implementer/prompt.md': b"""You are the implementer for the catalog whitespace pilot. Call
`gc hook --claim --drain-ack --json` once to find your assigned bead. If there
is no work, stop. Read the bead in full with `gc bd show <id>` before editing.

Use the pinned test-driven-development skill for the green phase only, and
verification-before-completion. Read both `SKILL.md` files under
`/opt/factory/skills/` before editing. Only work in the
`implementation` worktree named in the bead. The red check already accepted
the test. Edit and commit only the permitted production file. Do not edit
tests, touch other worktrees, push, merge, or spawn another agent.

After testing and committing, use `gc bd update <id> --set-metadata gc.outcome=pass`
and `gc bd close <id> --reason "Implementation commit <sha>"` on the **claimed**
bead. This submits it to the independent green check; you do not close any
gate or workflow bead. If blocked, set `gc.outcome=fail` and
`gc.failure_class=hard` on your bead and close it with the reason instead.
After closing, run `gc hook --claim --drain-ack --json` to acknowledge that
you have no more work. Do not reassign or retry automatically.
""",
}

_GUARDED_FORMULA_COMPRESSED = {
    'formulas/catalog-whitespace.formula.toml': zlib.decompress(base64.b64decode(
        'eNrVVU1v4zYQvfNXDHiO6SS9tUiBdDdFg26TYDdAgGYNgSZHMhGJVEkqjhvkv3eGcvyxzrZdoJeeLImP8/HmvXEdYje0Gs5AGp11G5rJcuEypl4blMJiMtH12QXPkFtMeVK7mDL0rg0Z6hAhDTGGwVvnG9jeBedBewh5gXHpEsKjbp2FdRIwwaKSQtxH/GNwEdNM1GMplQkdBcfICX88O1XH6piBjzomFQc/+7Koj4MHSyFMDnEFXncIum0DZUIL89VY6YRuSrFOZulajgNS1PuUsU+zmXD8URasFNnlFvn93brcnb7WEI9oE0Hu5TLS2YSOszwC6bq+xQ59ljPRYdaWIhDsGWRj1IPzVnLcZEKPDKeP5bniuuVXxrCLi6EdcfNgVxJeDnvYqWfbyB1/BBoG1Nq1PCpz2Np45wt6pRS3dC34dlV4XRJ9aF0Gl6DTzld8SzWBBz6tdZnCdMN5mj4/08/Ly5RhSYlza4Fl9GmrmrtNBd9TVW0LdAGWLi8oKc0yNgPzCRLg/KfJyel3QI/aW9ApYcwiZZ2HBMdHkLINAwFH2OfPnphjIHZ9XvEpxqjg2kPnUqezWcBAwszqZ6aiLikFU9Tp+ED6u7n8cH1b3f1yeXvx6eb83UV1Ra9X1x9/O/9w+fvF+xKa4WFOdTwSLSTxAZOCXxF75krgk0uZyS7Nw+DNQvsGrQIWLd/1uCyHJRgpvyNiC9V71AZf6jLEGTMxj5oiKXgfwJMJyzQYT1CKjH2IGVZhiK8B3ZhrjtoqwQM9ECYxXmViGrPc2KBIaKKHvAhxLcFliA8Vea2A/nHY+7rFehv6bUV32M3xNVXwFSu1HOg5dVSNnimKL4JXZoHmgVymnyqdMw+ZDXmyf75B0cLhWPiERopek7roTakpqyinsYlpAU9oQ7B1OmQ1Eeq0k4c22xp967IrWmG05v7Ev1mKuxswfWWPzL7VhP/Cf5t6NQclIxqDfYaWRMFFFjHH9W7YqZjy6zd2d8H30ZEaSVrCvzZux80ON7TS2RTjyuHTfAQdpqQbTGtXPlH9o3kxlX8S50si4Xw/jI5w3oTIq327BgzRSosEmI+ejrCU39C2h4VOxE6kjlbwiNHVDq1YN+ZTTe5Hu7cDmewfwI42IoW4egUuj+4kRosxJyXh2QmoqVJKvOXT0aLwlkX/Ozdu5off7Mb90f9vbdlERH9gzL8AxWkEUQ==')),
    'formulas/catalog-cli.formula.toml': zlib.decompress(base64.b64decode(
        'eNrVlE1v2zAMhu/6FYTOjdL1OKADhuxSYKdhQA9BYCg27QjRhyfRbbPA/32inTrN3KLobrsklviKFPk+dh2i66yGW5ClJm1DsyitkaLCVEbTkgmeY3e+whbzjyc46WD1/Q626Mud03EPpNP+ChLpSMY3UMfggHbID7/Rw1YntMajkkKsI/7qTMS0EfVYviiDa43FyLW+3N6oa3XNwgcdk4qd34jTkSoLKHZ4CnHRt2LbaLB+K6hTwsjNzQVivU6EbdpshOFNmS8WSAoyZJHXq3P/n+F45Dv0vRQesUo5vpaP0RAuCBPJK5DGtRZdHpzcCIekq3w8y44gm1Ltja8kJ01laJHleXN4Lrx2KP/25aUgBjsKtqE6SOjnN39xkfP173lztEYby16xALITL5r5y34pxX3IJhsPy1qXFOJhOYxlkc1Jy+Mx//X9khMlBT9zEp7M4EDfi68tozOWDNaGx6koBXDa+IIXqglX0GYqMD6wAJ9Momdl4nyTaX2vxGqH5X5qo4sIOtfIHDlDELw9XGRW8APbEAkOoYtn1bjcoq6U4CZn/uS+iox0gyQnFIaBLnRHuxBPhjzm4RSViYPo3Qlduoj1OfXr/jp0W3wuFXzBDQ8Bvc0tFSM62f/RfVXyZDJr+qnQROhaYiw/XYQnUagGKPAJSylaTTteKbXkWVMaW1gO4kV+Rxgjh6EjVt04OUfuTPuZuLvnvffels0/cjcV1XxwDuBqp33zOiCZDeaAQguhHnCiqH2qMfInYYB0PJIJ6jwLRN1ZC6njt4gzxhlYCr4F8IEAq1xqyMm2Q37DpptCyPtx+Gqmj7A3JcAPs3c5pf8UwiYi+hmGfwBUR1Ub')),
}

GUARDED_FORMULAS = dict(_GUARDED_FORMULA_COMPRESSED)

# Reviewed digests from exact-pair / live city evidence (offline helper material).
REVIEWED_GUARDED_SHA256 = {
    PACK_PATH: '4474a298b67cc2c41585e9d86df5128f1c787edb315dc1a7a89284113ccf58ae',
    'agents/pilot-test-author/prompt.md': (
        '0174d0fa52a9812af54c3fa8e4e5efb304f9e3d21643710ba4990b7c58a43905'),
    'agents/pilot-implementer/prompt.md': (
        '9b2d01b462dad676a36a8c7ebe51f91362114754872413165e7941e43edb6cf8'),
    'formulas/catalog-whitespace.formula.toml': (
        '28d83f986cb2eec2d6e6a31948994ac1dd5f98a35deeb6b6789feaca12a6338b'),
    'formulas/catalog-cli.formula.toml': (
        'acfa23fb2368c80bc57c471add44b4bdc463b34a88e154c4b83562e00cdcfbf6'),
}

REVIEWED_CANDIDATE_SHA256 = {
    'agents/pilot-test-author/prompt.md': (
        '1437c9a2890f3f5c246559854e8d19168a4d4c04272660339ee1b1b3fcfe2a0b'),
    'agents/pilot-implementer/prompt.md': (
        '2d89e9e9320bf6efef58c7be48f34ca69095896f481f551f1668756907be2a07'),
}

GUARDED_MATERIAL = {
    PACK_PATH: GUARDED_PACK,
    **GUARDED_PROMPTS,
    **GUARDED_FORMULAS,
}

CANDIDATE_MATERIAL = dict(CANDIDATE_PROMPTS)


class PairInterrupted(Exception):
    def __init__(self, step: str, phase: str):
        super().__init__(step)
        self.step = step
        self.phase = phase


def city_root() -> Path:
    return Path(os.environ.get('GC_CONFIG_PAIR_CITY', '/factory/city'))


def lock_path(root: Path) -> Path:
    return root / '.gc/runtime/option-c-pair.lock'


def interruption_path(root: Path) -> Path:
    return root / '.gc/runtime/option-c-pair.interruption.json'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify_reviewed_material():
    for rel, digest in REVIEWED_GUARDED_SHA256.items():
        material = GUARDED_MATERIAL[rel]
        require(bool(material), f'missing reviewed guarded material: {rel}')
        require(sha(material) == digest, f'reviewed guarded digest mismatch: {rel}')
    for rel, digest in REVIEWED_CANDIDATE_SHA256.items():
        require(sha(CANDIDATE_MATERIAL[rel]) == digest, f'reviewed candidate digest mismatch: {rel}')


def sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def lstat_optional(path: Path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def check_parent(root: Path, path: Path):
    # The verified volume must have real directories for all city subpaths.
    for parent in reversed(path.relative_to(root).parents):
        require(stat.S_ISDIR((root / parent).lstat().st_mode),
                f'not a plain city directory: {parent}')


def require_plain_file(st, rel):
    require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1, f'not a plain city file: {rel}')


@contextmanager
def pair_lock(root: Path, *, readonly: bool):
    path = lock_path(root)
    check_parent(root, path)
    st = lstat_optional(path)
    if st is not None:
        require_plain_file(st, path.name)
    elif readonly:
        # The caller has exclusive volume access. Verification must also work
        # on a read-only mount where a lock has never been created.
        yield
        return
    flags = os.O_RDONLY if readonly else os.O_RDWR | os.O_CREAT
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        require_plain_file(os.fstat(fd), path.name)
        fcntl.flock(fd, fcntl.LOCK_SH if readonly else fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def read_suspension(root: Path):
    entry = read_entry(root, '.gc/runtime/suspension-state.json')
    require(entry['present'], 'missing suspension state')
    require(json.loads(entry['content'])['city']['suspended'] is True, 'city is not suspended')


def read_bootstrap(root: Path):
    require(read_entry(root, '.gc/factory-bootstrap-complete')['present'], 'incomplete bootstrap')
    for name in ('.city-bootstrap-pending', '.pilot-bootstrap-pending'):
        require(lstat_optional(root.parent / name) is None, 'pending bootstrap')


def metadata(st) -> dict:
    return dict(uid=st.st_uid, gid=st.st_gid, mode=stat.S_IMODE(st.st_mode), mtime_ns=st.st_mtime_ns)


def read_entry(root: Path, rel: str):
    path = root / rel
    check_parent(root, path)
    st = lstat_optional(path)
    if st is None:
        return {'present': False}
    require_plain_file(st, rel)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        st = os.fstat(stream.fileno())
        require_plain_file(st, rel)
        content = stream.read()
    return {'present': True, 'content': content, 'meta': metadata(st), 'sha256': sha(content)}


def snapshot(root: Path, paths) -> dict:
    return {rel: read_entry(root, rel) for rel in paths}


def unchanged_hashes(root: Path) -> dict:
    result = {}
    for rel in UNCHANGED_GUARD:
        entry = read_entry(root, rel)
        require(entry['present'], f'unchanged path missing: {rel}')
        result[rel] = entry['sha256']
    return result


def encode_entry(entry: dict) -> dict:
    return dict(entry, content=base64.b64encode(entry['content']).decode())


def exact_keys(obj, keys) -> bool:
    return isinstance(obj, dict) and obj.keys() == set(keys)


def sha256_string(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) is not None


def canonical_json(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(',', ':')).encode()


def validate_backup(backup: dict) -> dict:
    require(exact_keys(backup, ('version', 'kind', 'files', 'post', 'unchanged'))
            and type(backup['version']) is int and backup['version'] == BACKUP_VERSION
            and backup['kind'] == 'option-c', 'invalid backup')
    require(exact_keys(backup['unchanged'], UNCHANGED_GUARD)
            and all(map(sha256_string, backup['unchanged'].values())), 'invalid unchanged guards in backup')
    require(exact_keys(backup['files'], MANAGED), 'invalid managed paths in backup')
    files = {}
    for rel, spec in backup['files'].items():
        require(exact_keys(spec, ('present', 'content', 'sha256', 'meta'))
                and spec['present'] is True and isinstance(spec['content'], str),
                f'invalid backup entry: {rel}')
        meta = spec['meta']
        require(exact_keys(meta, ('uid', 'gid', 'mode', 'mtime_ns'))
                and all(type(value) is int for value in meta.values())
                and 0 <= meta['uid'] < 2**32 - 1 and 0 <= meta['gid'] < 2**32 - 1
                and 0 <= meta['mode'] <= 0o7777 and -(2**63) <= meta['mtime_ns'] < 2**63,
                f'invalid backup metadata: {rel}')
        content = base64.b64decode(spec['content'], validate=True)
        require(spec['sha256'] == sha(content), f'invalid backup digest: {rel}')
        files[rel] = dict(spec, content=content)
    verify_guarded_preimage(files)
    require(canonical_json(backup['post']) == canonical_json(post_profile(files)),
            'invalid migrated layout in backup')
    return files


def pack_import_source(content: bytes):
    data = tomllib.loads(content.decode())
    imports = data.get('imports') or {}
    entry = imports.get('pilot-gates')
    if entry is None:
        return None
    source = entry.get('source') if isinstance(entry, dict) else None
    return source


def migrate_pack(content: bytes) -> bytes:
    source = pack_import_source(content)
    require(source is None, 'pack already imports pilot-gates')
    text = content.decode()
    if not text.endswith('\n'):
        text += '\n'
    text += '\n' + PILOT_GATES_IMPORT
    migrated = text.encode()
    require(pack_import_source(migrated) == '/opt/factory/pilot-gates', 'pack import mismatch')
    return migrated


def post_content(rel: str, pre_entry: dict) -> bytes | None:
    if not pre_entry['present']:
        raise ValueError(f'expected managed file present before migrate: {rel}')
    if rel == PACK_PATH:
        return migrate_pack(pre_entry['content'])
    if rel in PROMPT_PATHS:
        return CANDIDATE_MATERIAL[rel]
    if rel in FORMULA_PATHS:
        return None
    raise ValueError(f'unmanaged path in migration plan: {rel}')


def post_profile(files: dict) -> dict:
    post = {}
    for rel in MANAGED:
        pre = files[rel]
        if rel in FORMULA_PATHS:
            post[rel] = {'present': False, 'sha256': sha(b'')}
            continue
        content = post_content(rel, pre)
        post[rel] = {'present': True, 'sha256': sha(content), 'meta': pre['meta']}
    return post


def verify_guarded_preimage(files: dict):
    pack = files[PACK_PATH]
    require(pack['present'], 'missing pack.toml')
    require(pack_import_source(pack['content']) is None, 'conflicting pilot-gates import')
    for rel in MANAGED:
        entry = files[rel]
        if rel in FORMULA_PATHS:
            require(entry['present'], f'missing formula before migrate: {rel}')
        else:
            require(entry['present'], f'missing managed file before migrate: {rel}')
        require(entry['sha256'] == REVIEWED_GUARDED_SHA256[rel],
                f'managed file is not the guarded preimage: {rel}')


def migrated_prefix(root: Path, files: dict, post: dict) -> int:
    # Both forward and reverse changes preserve this order: zero or more
    # migrated files followed by zero or more original files.
    prefix = 0
    for index, rel in enumerate(INSTALL_STEPS):
        live = read_entry(root, rel)
        if live == files[rel]:
            continue
        expected = post[rel]
        if live['present'] != expected['present'] or (live['present'] and live['sha256'] != expected['sha256']):
            raise ValueError(f'unrecognized managed-file drift: {rel}')
        if live['present']:
            require(live['meta'] == expected['meta'], f'managed metadata drifted: {rel}')
        require(prefix == index, 'partial migration is not an ordered prefix')
        prefix += 1
    return prefix


def verify_guards(root: Path, backup: dict):
    read_bootstrap(root)
    read_suspension(root)
    require(unchanged_hashes(root) == backup['unchanged'], 'unchanged config drifted')
    verify_managed_storage(root)


def verify_managed_storage(root: Path):
    """Reject xattrs and inheritable default ACLs the helper cannot preserve."""
    seen_dirs: set[Path] = set()
    for rel in MANAGED:
        path = root / rel
        check_parent(root, path)
        entry = read_entry(root, rel)
        if not entry['present']:
            continue
        listxattr = getattr(os, 'listxattr', None)
        if listxattr is not None:
            try:
                xattrs = listxattr(path, follow_symlinks=False)
            except OSError:
                xattrs = ()
            require(not xattrs, f'extended attributes on managed file: {rel}')
        directory = path.parent
        if directory in seen_dirs:
            continue
        seen_dirs.add(directory)
        try:
            proc = subprocess.run(
                ('getfacl', '-d', '--absolute-names', '-p', str(directory)),
                capture_output=True, text=True, check=False)
        except FileNotFoundError:
            continue
        if proc.returncode != 0:
            continue
        for line in proc.stdout.splitlines():
            require(not line.startswith('default:'),
                    f'default ACL on managed-file directory: {directory.relative_to(root)}')


def require_restorable(root: Path, files: dict):
    for rel, entry in files.items():
        meta = entry['meta']
        require((meta['uid'], meta['gid']) == (os.geteuid(), os.getegid()),
                f'wrong managed-file writer: {rel}')
        directory = (root / rel).parent.stat()
        require(not directory.st_mode & stat.S_ISGID or directory.st_gid == meta['gid'],
                f'cannot restore original group in city directory: {rel}')


def sync_dir(path: Path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path: Path, content: bytes, meta: dict | None = None, *,
                 staging_token: str, hold: bool = False):
    require(re.fullmatch(r'[0-9a-f]{32}', staging_token) is not None, 'invalid staging token')
    fd, temp = tempfile.mkstemp(prefix=f'.{path.name}.option-c-{staging_token}-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(content)
            stream.flush()
            if meta is not None:
                os.fchmod(stream.fileno(), meta['mode'])
                os.utime(stream.fileno(), ns=(meta['mtime_ns'], meta['mtime_ns']))
                require(metadata(os.fstat(stream.fileno())) == meta, 'cannot restore managed-file metadata')
            os.fsync(stream.fileno())
        if hold and os.environ.get('GC_CONFIG_PAIR_HOLD_BEFORE_RENAME') == '1':
            time.sleep(60)
        os.replace(temp, path)
        sync_dir(path.parent)
    finally:
        Path(temp).unlink(missing_ok=True)


def remove_file(path: Path):
    path.unlink()
    sync_dir(path.parent)


def load_intent(root: Path, backup_id: str) -> dict | None:
    entry = read_entry(root, interruption_path(root).relative_to(root))
    if not entry['present']:
        return None
    intent = json.loads(entry['content'])
    require(exact_keys(intent, ('version', 'operation', 'backup_sha256', 'staging_token'))
            and type(intent['version']) is int and intent['version'] == INTENT_VERSION
            and intent['operation'] in ('install', 'rollback')
            and re.fullmatch(r'[0-9a-f]{32}', intent['staging_token']) is not None,
            'invalid migration intent')
    require(intent['backup_sha256'] == backup_id, 'migration intent belongs to a different backup')
    return intent


def staging_directories(root: Path) -> dict[Path, set[str]]:
    grouped: dict[Path, set[str]] = {}
    rels = (*INSTALL_STEPS, interruption_path(root).relative_to(root).as_posix())
    for rel in rels:
        path = root / rel
        grouped.setdefault(path.parent, set()).add(path.name)
    return grouped


def unpublished_intent_token(root: Path) -> str | None:
    intent_rel = interruption_path(root).relative_to(root).as_posix()
    if read_entry(root, intent_rel)['present']:
        return None
    directory = interruption_path(root).parent
    if lstat_optional(directory) is None:
        return None
    check_parent(root, directory / '.probe')
    prefix = f'.{interruption_path(root).name}.option-c-'
    tokens: set[str] = set()
    with os.scandir(directory) as scan:
        for entry in scan:
            if not entry.name.startswith(prefix):
                continue
            rest = entry.name[len(prefix):]
            match = re.fullmatch(r'([0-9a-f]{32})-[a-z0-9_]{8}', rest)
            if match is not None:
                tokens.add(match.group(1))
    require(len(tokens) <= 1, 'conflicting unpublished migration intent staging')
    return next(iter(tokens)) if tokens else None


def reclaim_staging(root: Path, token: str | None):
    """Remove staging files named for this intent, or refuse if one cannot be attributed."""
    doomed = []
    for directory, names in staging_directories(root).items():
        if lstat_optional(directory) is None:
            continue
        check_parent(root, directory / '.probe')
        with os.scandir(directory) as scan:
            entries = list(scan)
        for entry in entries:
            rest = None
            base = None
            for name in names:
                prefix = f'.{name}.option-c-'
                if entry.name.startswith(prefix):
                    base = name
                    rest = entry.name[len(prefix):]
                    break
            if rest is None:
                continue
            attributed = (token is not None
                          and re.fullmatch(rf'{token}-[a-z0-9_]{{8}}', rest) is not None)
            if not attributed:
                raise ValueError(f'unattributed staging file: {base}')
            st = entry.stat(follow_symlinks=False)
            require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == os.geteuid(),
                    f'unattributed staging file: {base}')
            doomed.append(directory / entry.name)
    for path in doomed:
        remove_file(path)


def apply_sequence(root: Path, action: str, files: dict, prefix: int, staging_token: str):
    fail_after = os.environ.get('GC_CONFIG_PAIR_FAIL_AFTER')
    steps = INSTALL_STEPS if action == 'install' else reversed(INSTALL_STEPS[:prefix])
    for rel in steps:
        read_suspension(root)
        path = root / rel
        if action == 'install' and rel in FORMULA_PATHS:
            remove_file(path)
        else:
            before = files[rel]
            content = post_content(rel, before) if action == 'install' else before['content']
            atomic_write(path, content, before['meta'], staging_token=staging_token, hold=True)
        if fail_after == rel:
            raise PairInterrupted(rel, action)


def finish(root: Path, backup: dict, files: dict, endpoint: int):
    verify_guards(root, backup)
    require(migrated_prefix(root, files, backup['post']) == endpoint,
            'postcondition failed; do not start controller')
    # A previous invocation may have stopped after rename/unlink but before
    # syncing its directory. Flush every managed directory before intent removal.
    for directory in dict.fromkeys((root / rel).parent for rel in INSTALL_STEPS):
        sync_dir(directory)
    remove_file(interruption_path(root))


def main(action: str):
    root = city_root()
    readonly = action in ('verify-guarded', 'verify-migrated')
    with pair_lock(root, readonly=readonly or action == 'backup'):
        if action == 'backup':
            read_bootstrap(root)
            read_suspension(root)
            require(not read_entry(root, interruption_path(root).relative_to(root))['present'],
                    'pending migration intent; retain the original backup')
            live = snapshot(root, MANAGED)
            verify_guarded_preimage(live)
            verify_managed_storage(root)
            print(json.dumps(dict(version=BACKUP_VERSION, kind='option-c',
                                  files={rel: encode_entry(live[rel]) for rel in MANAGED},
                                  post=post_profile(live), unchanged=unchanged_hashes(root))))
            return

        backup = json.load(sys.stdin)
        files = validate_backup(backup)
        verify_guards(root, backup)
        prefix = migrated_prefix(root, files, backup['post'])
        backup_id = sha(canonical_json(backup))
        active = load_intent(root, backup_id)
        migrated = len(INSTALL_STEPS)
        endpoint = migrated if action in ('verify-migrated', 'install') else 0
        state = 'migrated' if endpoint else 'guarded'
        result = dict(action=action, state=state)

        if action != 'recover':
            require(not active, 'pending migration intent; use recover before proceeding')
        if action == 'recover':
            reclaim_staging(root, active['staging_token'] if active else unpublished_intent_token(root))
        if readonly:
            require(prefix == endpoint, f'layout is not {state}')
        else:
            require(active or prefix in (0, migrated), 'partial migration without matching intent')
            needs_sequence = bool(active) if action == 'recover' else bool(active or prefix != endpoint)
            if needs_sequence:
                require_restorable(root, files)
                if not active:
                    # Publish and sync once, before the first managed write.
                    token = secrets.token_hex(16)
                    intent = dict(version=INTENT_VERSION, backup_sha256=backup_id,
                                  operation='install' if action == 'install' else 'rollback',
                                  staging_token=token)
                    atomic_write(interruption_path(root), canonical_json(intent),
                                 staging_token=token)
                else:
                    token = active['staging_token']
                    sync_dir(interruption_path(root).parent)
                apply_sequence(root, action, files, prefix, token)
                finish(root, backup, files, endpoint)
            else:
                # A previous completion may have unlinked the intent without
                # syncing its directory. Flush that directory before success.
                sync_dir(interruption_path(root).parent)
            if action != 'recover':
                result['changed'] = prefix != endpoint
        print(json.dumps(result))


verify_reviewed_material()


if __name__ == '__main__':
    actions = ('backup', 'install', 'rollback', 'verify-guarded', 'verify-migrated', 'recover')
    if len(sys.argv) != 2 or sys.argv[1] not in actions:
        sys.exit(f'usage: config-pair.py {"|".join(actions)}')
    try:
        main(sys.argv[1])
    except PairInterrupted as error:
        sys.exit(f'Config pairing refused: {error.phase} interrupted after {error.step}')
    except (KeyError, TypeError, ValueError, OSError) as error:
        message = str(error) if type(error) is ValueError else type(error).__name__
        sys.exit(f'Config pairing refused: {message}')