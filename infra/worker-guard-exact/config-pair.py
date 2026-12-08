#!/usr/bin/env python3
"""Pair the existing city config with the exact image while the controller is stopped.

Backup is private (it includes config bytes). Install/rollback take that backup
on stdin and reject drift. Invoke only after verifying suspension and target.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import tomllib

CITY = Path('/factory/city')
CONFIG = CITY / 'city.toml'
GUARD = '/opt/factory/pilot-workflow/cursor-guard'
HEADER = b'[providers.cursor]\n'
INSERT = f'command = "{GUARD}"\n'.encode()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_config():
    require((CITY / '.gc/factory-bootstrap-complete').is_file(), 'incomplete bootstrap')
    require(not any(p.exists() for p in (CITY.parent / '.city-bootstrap-pending',
                                         CITY.parent / '.pilot-bootstrap-pending')), 'pending bootstrap')
    suspend = CITY / '.gc/runtime/suspension-state.json'
    require(json.loads(suspend.read_bytes())['city']['suspended'] is True, 'city is not suspended')
    with os.fdopen(os.open(CONFIG, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as stream:
        st = os.fstat(stream.fileno())
        meta = dict(uid=st.st_uid, gid=st.st_gid, mode=stat.S_IMODE(st.st_mode), mtime_ns=st.st_mtime_ns)
        require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1, 'config must be a plain unlinked-to file')
        require((meta['uid'], meta['gid'], meta['mode']) == (10001, 10001, 0o600), 'unexpected config metadata')
        return stream.read(), meta


def guarded_bytes(plain):
    require(plain.splitlines(keepends=True).count(HEADER) == 1, 'expected one literal Cursor header')
    before = tomllib.loads(plain.decode())
    route = before['providers']['cursor']
    require('command' not in route, 'expected the implicit Cursor command')
    route['command'] = GUARD
    guarded = plain.replace(HEADER, HEADER + INSERT, 1)
    require(tomllib.loads(guarded.decode()) == before, 'guard edit changed more than the Cursor command')
    return guarded


def install_bytes(content, meta):
    # Same directory: one atomic rename, with the original uid/gid, mode and mtime.
    # Run as factory; never attempt to chown after a mismatch.
    require((os.geteuid(), os.getegid()) == (meta['uid'], meta['gid']), 'wrong config writer')
    fd, temp = tempfile.mkstemp(prefix='.city.toml.worker-guard-', dir=CITY)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(content)
            stream.flush()
            os.fchmod(stream.fileno(), meta['mode'])
            os.utime(stream.fileno(), ns=(meta['mtime_ns'], meta['mtime_ns']))
            os.fsync(stream.fileno())
        os.replace(temp, CONFIG)
        dirfd = os.open(CITY, os.O_DIRECTORY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
    finally:
        Path(temp).unlink(missing_ok=True)


def sha(content):
    return hashlib.sha256(content).hexdigest()


def main(action):
    current, meta = read_config()
    if action == 'backup':
        guarded_bytes(current)
        print(json.dumps(dict(version=1, sha256=sha(current), config=base64.b64encode(current).decode(), meta=meta)))
        return
    backup = json.load(sys.stdin)
    plain = base64.b64decode(backup['config'], validate=True)
    require(backup['version'] == 1 and backup['sha256'] == sha(plain), 'invalid backup')
    require(meta == backup['meta'], 'config metadata differs from backup')
    guarded = guarded_bytes(plain)
    expected, target = {
        'install': (plain, guarded), 'rollback': (guarded, plain),
        'verify-guarded': (guarded, guarded), 'verify-stock': (plain, plain),
    }[action]
    require(current == expected, 'config bytes differ from expected preimage; refusing to write')
    if target != current:
        install_bytes(target, meta)
    require(read_config() == (target, meta), 'postcondition failed; do not start controller')
    print(json.dumps(dict(action=action, sha256=sha(target), meta=meta)))


if __name__ == '__main__':
    if len(sys.argv) != 2 or sys.argv[1] not in ('backup', 'install', 'rollback', 'verify-guarded', 'verify-stock'):
        sys.exit('usage: config-pair.py backup|install|rollback|verify-guarded|verify-stock')
    try:
        main(sys.argv[1])
    except (KeyError, ValueError, OSError):
        # Never print TOML/JSON parser exception text (it can contain config bytes).
        error = sys.exc_info()[1]
        message = str(error) if type(error) is ValueError else type(error).__name__
        sys.exit(f'Config pairing refused: {message}')
