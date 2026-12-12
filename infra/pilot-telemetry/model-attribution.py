#!/usr/bin/env python3
"""Report Cursor CLI edit telemetry from an offline pilot bundle; never verify a run."""

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3
import sys


STAGES = (('tests', 'red', 'write-test'), ('implementation', 'green', 'implement'))
TOKEN = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}')


def valid_token(value):
    return isinstance(value, str) and TOKEN.fullmatch(value) is not None


def record(path):
    with path.open(encoding='utf-8') as f:
        data = json.load(f)
        mtime_ms = path.stat().st_mtime_ns // 1_000_000
    if not isinstance(data, dict):
        raise ValueError(f'{path.name} must contain a JSON object')
    return data, mtime_ms


def run_identity(run_dir):
    run_id = run_dir.name
    if not re.fullmatch(r'run-[A-Za-z0-9]+', run_id):
        raise ValueError('expected a run-<ID> directory')
    manifest, _ = record(run_dir / 'manifest.json')
    if manifest.get('run') != run_id or manifest.get('provider') != 'cursor':
        raise ValueError('manifest run or Cursor provider does not match')
    requested_model = manifest.get('requested_model')
    if not valid_token(requested_model):
        raise ValueError('manifest has no valid requested_model')
    try:
        prepared = datetime.fromisoformat(manifest.get('prepared_at', '').replace('Z', '+00:00'))
        if prepared.utcoffset() != timedelta(0):
            raise ValueError
        prepared_ms = (prepared - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(milliseconds=1)
    except (AttributeError, ValueError):
        raise ValueError('manifest has no valid UTC prepared_at') from None

    dispatch, _ = record(run_dir / 'dispatch.json')
    workflow_id = dispatch.get('workflow_id')
    if not valid_token(workflow_id):
        raise ValueError('dispatch has no confirmed workflow_id')
    if 'pre_launch' in dispatch:
        snapshot = dispatch['pre_launch']
        if not isinstance(snapshot, dict) or snapshot.get('run') != run_id:
            raise ValueError('dispatch snapshot does not match the run directory')

    gate_ids = native_gate_ids(dispatch, manifest.get('formula'), workflow_id)
    return run_id, workflow_id, requested_model, prepared_ms, gate_ids


def native_gate_ids(dispatch, formula, workflow_id):
    if 'id_mapping' not in dispatch and dispatch.get('mode') != 'cook' and 'pre_launch' not in dispatch:
        return {}
    mapping = dispatch.get('id_mapping')
    if (not valid_token(formula) or dispatch.get('formula') != formula or
            dispatch.get('root_id') != workflow_id or not isinstance(mapping, dict) or
            mapping.get(formula) != workflow_id):
        raise ValueError('invalid native dispatch mapping')
    gate_ids = {stage: mapping.get(f'{formula}.{step}.iteration.1') for _, stage, step in STAGES}
    if (not all(valid_token(bead) for bead in gate_ids.values()) or
            len({workflow_id, *gate_ids.values()}) != len(gate_ids) + 1):
        raise ValueError('invalid native dispatch mapping for gate beads')
    return gate_ids


def snapshot_identity(path):
    for suffix in ('-wal', '-shm', '-journal'):
        sidecar = path.with_name(path.name + suffix)
        if sidecar.exists() or sidecar.is_symlink():
            raise ValueError('expected a standalone SQLite snapshot; found a journal sidecar')
    if not path.is_file():
        raise ValueError('expected a standalone SQLite snapshot file')
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def in_worktree(path, prefix):
    return (isinstance(path, str) and path.startswith(prefix) and
            not any(part in ('', '.', '..') for part in path[len(prefix):].split('/')))


def correlate(db, prefix, start_ms, end_ms):
    conversations, models = set(), set()
    edit_records = 0
    incomplete = False
    for path, conversation, model, timestamp in db.execute('''
        SELECT fileName, conversationId, model, timestamp FROM ai_code_hashes
        WHERE source = 'cli' AND instr(fileName, ?) = 1
    ''', (prefix,)):
        if type(timestamp) is not int:
            incomplete = True
            continue
        if not start_ms <= timestamp <= end_ms:
            continue
        if not in_worktree(path, prefix):
            incomplete = True
            continue
        edit_records += 1
        if not valid_token(conversation) or not valid_token(model):
            incomplete = True
            continue
        conversations.add(conversation)
        models.add(model)

    attribution = 'no_evidence'
    if len(conversations) > 1 or len(models) > 1:
        attribution = 'ambiguous'
    elif incomplete:
        attribution = 'incomplete'
    elif conversations:
        conversation = next(iter(conversations))
        paths = db.execute("SELECT fileName FROM ai_code_hashes WHERE source = 'cli' AND conversationId = ?",
                           (conversation,))
        attribution = ('ambiguous' if any(not in_worktree(path, prefix) for path, in paths)
                       else 'cli_tracked')
    return {
        'attribution': attribution,
        'edit_records': edit_records,
        'conversation_id': next(iter(conversations)) if attribution == 'cli_tracked' else None,
        'cli_model': next(iter(models)) if attribution == 'cli_tracked' else None,
        'token_usage': 'unavailable_interactive',
    }


def model_attribution(run_dir, tracking_db):
    run_id, workflow_id, requested_model, start_ms, gate_ids = run_identity(run_dir)
    tracking_db = tracking_db.resolve(strict=True)
    before = snapshot_identity(tracking_db)
    worktrees = {}
    try:
        with closing(sqlite3.connect(tracking_db.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
            db.execute('PRAGMA query_only = ON')
            for worktree, stage, _ in STAGES:
                gate, end_ms = record(run_dir / 'artifacts' / f'{stage}.json')
                if (gate.get('stage') != stage or gate.get('result') != 'pass' or
                        not valid_token(gate.get('bead'))):
                    raise ValueError(f'expected a passing {stage} gate artifact with a bead ID')
                if gate_ids and gate['bead'] != gate_ids[stage]:
                    raise ValueError(f'{stage} gate bead disagrees with dispatch iteration ID')
                if start_ms >= end_ms:
                    raise ValueError('gate timestamps are out of order; preserve original mtimes')
                worktrees[worktree] = correlate(db, f'/factory/pilot-runs/{run_id}/{worktree}/', start_ms, end_ms)
                worktrees[worktree].update(gate_bead=gate['bead'], window_ms=[start_ms, end_ms])
                start_ms = end_ms
    except sqlite3.Error:
        raise ValueError('unreadable or incompatible tracking database') from None
    if before != snapshot_identity(tracking_db):
        raise ValueError('tracking database changed during inspection')
    return {
        'schema_version': 1,
        'run_id': run_id,
        'workflow_id': workflow_id,
        'requested_model': requested_model,
        'server_served_model': None,
        'evidence_scope': 'worktree_window_only',
        'gate_binding': 'native_iteration_ids' if gate_ids else 'legacy_unverified',
        'worktrees': worktrees,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-dir', type=Path, required=True, help='copied run-<ID> directory')
    parser.add_argument('--tracking-db', type=Path, required=True, help='standalone SQLite snapshot')
    args = parser.parse_args()
    try:
        report = model_attribution(args.run_dir, args.tracking_db)
    except (OSError, ValueError) as exc:
        parser.exit(2, f'model-attribution: {exc}\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
