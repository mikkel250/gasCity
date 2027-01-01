#!/usr/bin/env python3
"""Check a reviewed Stockroom candidate and optionally open one cross-fork PR."""
import hashlib
import http.client
import json
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
from types import SimpleNamespace

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lineage import catalog as lineage  # noqa: E402
from planner.preflight import STOCKROOM, STOCKROOM_GO_MOD  # noqa: E402
from publisher import catalog as pub  # noqa: E402
from publisher.catalog import Refused, git  # noqa: E402

# The pinned repository pair, approved by the owner on January 1, 2027. Without all three, --publish refuses.
REPOSITORY = PREVIEW = 'gascity-stockroom-pilot'
UPSTREAM_ID = 1521062631
FORK_ID = 1521062715
RUN_OPTIONS = ('run_id', 'bundle', 'plan', 'chain', 'lineage')
DIGESTS = {'plan_sha256', 'spec_sha256', 'bundle_sha256'}


def packets_complete(packets, expected, *, clean):
    if not isinstance(packets, list) or type(expected) is not int or len(packets) != expected or not packets:
        return False
    names = set()
    for packet in packets:
        if (packet.keys() != {'name', 'packet_sha256', 'findings_sha256', 'status', 'verdict'}
                or not isinstance(packet['name'], str) or not packet['name'].strip() or packet['name'] in names
                or not pub.DIGEST.fullmatch(packet['packet_sha256'])
                or not pub.DIGEST.fullmatch(packet['findings_sha256'])
                or packet['status'] != 'reviewed'
                or packet['verdict'] not in ('no_changes_requested', 'request_changes')
                or clean and packet['verdict'] != 'no_changes_requested'):
            return False
        names.add(packet['name'])
    return True


def read_review(args):
    """The host's outcome supplies the expected digests. Never take them from the bundle."""
    try:
        review = pub.read_json(args.review, pub.RECORD_LIMIT)
        counts, fix = review['counts'], review['fix']
        clean = review['outcome'] == 'clean'
        if (review.keys() != DIGESTS | {'schema', 'outcome', 'run', 'base', 'candidate', 'packets', 'packets_expected',
                                       'fix', 'counts'}
                or type(review['schema']) is not int or review['schema'] != 1
                or review['outcome'] not in ('clean', 'fixed')
                or counts.keys() != {'fixed', 'advisory', 'declined'}
                or not all(type(n) is int and n >= 0 for n in counts.values()) or (counts['fixed'] == 0) != clean
                or not packets_complete(review['packets'], review['packets_expected'], clean=clean)
                or (fix is None) != clean or (args.fix_run_id is None) != clean):
            raise ValueError
        if not clean and (fix.keys() != DIGESTS | {'run', 'seed', 'candidate', 'recheck', 'recheck_expected'}
                          or not packets_complete(fix['recheck'], fix['recheck_expected'], clean=True)):
            raise ValueError
        for record, run in [(review, args.run_id)] + ([] if clean else [(fix, args.fix_run_id)]):
            if (not pub.RUN_ID.fullmatch(run) or record['run'] != run or not pub.SHA.fullmatch(record['candidate'])
                    or not all(pub.DIGEST.fullmatch(record[key]) for key in DIGESTS)):
                raise ValueError
        return review
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise Refused('review_not_passed') from None


def tree(repo, commit):
    return git(repo, 'rev-parse', commit + '^{tree}').decode().strip()


def verified_run(args, record, root, *, fix=False):
    prefix = 'fix_' if fix else ''
    files = SimpleNamespace(**{key: getattr(args, prefix + key) for key in RUN_OPTIONS},
                            plan_sha256=record['plan_sha256'], bundle_sha256=record['bundle_sha256'],
                            candidate=record['candidate'])
    _, seed, spec, beads = lineage.read_plan(files.plan, files.plan_sha256, {})
    if seed != record['seed' if fix else 'base'] or spec != record['spec_sha256']:
        raise Refused('review_not_passed')
    target = SimpleNamespace(base=seed)
    plan = SimpleNamespace(beads=[bead.id for bead in beads])
    chain = pub.approved_chain(files, target, plan)
    if chain['commits'][-1]['commit'] != files.candidate:
        raise Refused('review_not_passed')
    repo = root / (prefix + 'repo')
    data = pub.stage_bundle(files, root / (prefix + 'input.bundle'))
    lineage.import_bundle(data, repo)
    commits = lineage.linear_history(repo, seed, files.candidate)
    if git(repo, 'rev-list', '--parents', '-1', seed).strip() != seed.encode():
        raise Refused('wrong_base')
    if commits != [item['commit'] for item in chain['commits']]:
        raise Refused('unapproved_history')
    # Repeat lineage's path, mode and test-freeze checks, not its execution of candidate code.
    steps = lineage.bead_commits(repo, seed, beads, commits, {})
    verdict = pub.lineage_verdict(files, target, chain['commits'], tree(repo, files.candidate))
    if (type(verdict.get('beads')) is not int or verdict['beads'] != len(beads)
            or type(verdict.get('judged')) is not int or verdict['judged'] != len(steps)):
        raise Refused('lineage_mismatch')
    name, calls = lineage.COMMAND_SETS[STOCKROOM]
    for step, judged in zip(steps, verdict['commits']):
        if any(judged.get(k) != v for k, v in step.items()) or judged.get('check') != step['stage'] + ':pass':
            raise Refused('lineage_mismatch')
        if step['stage'] == 'green':
            commands = judged.get('commands')
            if (commands != dict(set=name, compared=calls, complete=True)
                    or type(commands['compared']) is not int or commands['complete'] is not True):
                raise Refused('lineage_mismatch')
    return repo, seed, steps, chain


def real_base(source, base, repo):
    """Bring in only the real parent. Both remotes must already have its history."""
    if not pub.SHA.fullmatch(base) or not source.is_dir():
        raise Refused('wrong_base')
    raw = git(source.resolve(), '--no-lazy-fetch', 'cat-file', 'commit', base, reason='wrong_base')
    if git(repo, 'hash-object', '-w', '-t', 'commit', '--stdin', data=raw).strip() != base.encode():
        raise Refused('wrong_base')
    (repo / 'shallow').write_text(base + '\n')
    module = git(repo, 'cat-file', 'blob', base + ':go.mod', reason='wrong_base')
    if hashlib.sha256(module).hexdigest() != STOCKROOM_GO_MOD:
        raise Refused('wrong_base')


def tree_inputs(repo, commit, blobs, inputs):
    # bead_commits bounded this tree before the recursive listing. Scan full paths,
    # not diff text, and retain every version, including ones replaced at the tip.
    for entry in git(repo, 'ls-tree', '-rz', commit).split(b'\0')[:-1]:
        header, path = entry.split(b'\t', 1)
        mode, kind, oid = header.split()
        if (mode, kind) != (b'100644', b'blob'):
            raise Refused('unsupported_tree')
        inputs.append(path)
        if oid not in blobs:
            blobs.add(oid)
            inputs.append(git(repo, 'cat-file', 'blob', oid))


def graft(repo, seed, parent, steps, inputs, allowed):
    """The two starting trees must be identical. Rewrite exactly the one parent header."""
    if tree(repo, parent) != tree(repo, seed):
        raise Refused('wrong_base')
    allowed.update((seed.encode(), parent.encode(), tree(repo, seed).encode()))
    inputs.append(git(repo, 'cat-file', 'commit', seed))
    grafted, blobs = [], set()
    for step in steps:
        sha = step['commit']
        raw = git(repo, 'cat-file', 'commit', sha)
        first, old_parent, rest = raw.split(b'\n', 2)
        if first != b'tree ' + tree(repo, sha).encode() or old_parent != b'parent ' + step['parent'].encode():
            raise Refused('unapproved_history')
        replay = b'\n'.join((first, b'parent ' + parent.encode(), rest))
        parent = git(repo, 'hash-object', '-w', '-t', 'commit', '--stdin', data=replay).decode().strip()
        allowed.update((sha.encode(), parent.encode(), first[5:]))
        inputs.extend((raw, replay))
        tree_inputs(repo, sha, blobs, inputs)
        grafted.append(parent)
    return grafted


def check(args, target, root, result):
    review = read_review(args)
    counts = review['counts']
    lines = [f'Base: `{args.base}`', f'Review: {review["outcome"]}',
             f'Findings: fixed: {counts["fixed"]}, advisory: {counts["advisory"]}, declined: {counts["declined"]}',
             'Stockroom: no held-out oracle was run.']
    inputs, allowed = [], set()
    parent = args.base
    for fix, record in enumerate([review, review['fix']]):
        if record is None:
            break
        source, seed, steps, chain = verified_run(args, record, root, fix=fix)
        if not fix:
            repo = source
            real_base(args.repo, args.base, repo)
        else:
            # Both repositories are private, rebuilt and fsck'd. Transfer only verified Git objects.
            pack = git(source, 'pack-objects', '--stdout', '--revs', data=record['candidate'].encode() + b'\n')
            git(repo, 'index-pack', '--stdin', data=pack)
        grafted = graft(repo, seed, parent, steps, inputs, allowed)
        parent = grafted[-1]
        inputs.extend(name.encode() for name in (record['run'], chain['profile']))
        lines += ['', f'### {"Fix" if fix else "Original"} run: `{record["run"]}`',
                  f'- Seed: `{seed}`; candidate: `{record["candidate"]}`',
                  f'- Profile: `{chain["profile"]}`; config SHA-256: `{chain["config_sha256"]}`',
                  *[f'- {name}: `{record[name]}`' for name in sorted(DIGESTS)], '',
                  '| Bead | Tests commit | Implementation commit |', '| --- | --- | --- |']
        for step, red, green in zip(steps[::2], grafted[::2], grafted[1::2]):
            inputs.append(step['bead'].encode())
            lines.append(f'| `{step["bead"]}` | `{red}` | `{green}` |')
    # UTF-8 is normal in the seed's README, but do not pass binary data to a text scanner.
    try:
        for data in inputs:
            if b'\0' in data:
                raise Refused('unsupported_text')
            data.decode('utf-8')
    except UnicodeDecodeError:
        raise Refused('unsupported_text') from None
    scanned = pub.scan(inputs, allowed)
    result.update(base=args.base, candidate=parent, tree=tree(repo, parent), scanned=scanned, scanner=pub.SCANNER,
                  upstream=target.upstream, branch=target.branch_prefix + parent,
                  title=f'Stockroom batch {args.run_id}', body='\n'.join(lines))
    return repo


def run(argv):
    parser = pub.VerdictParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check-only', action='store_true')
    mode.add_argument('--publish', action='store_true')
    parser.add_argument('--repo', required=True, type=Path)
    parser.add_argument('--base', required=True)
    parser.add_argument('--target', required=True)
    parser.add_argument('--review', required=True, type=Path)
    for prefix in ('', 'fix-'):
        for key in RUN_OPTIONS:
            parser.add_argument('--' + prefix + key.replace('_', '-'), required=not prefix,
                                type=str if key == 'run_id' else Path)
    result = dict(schema=1, state='not_published')
    failure = 'infra_error'
    try:
        args = parser.parse_args(argv)
        if args.publish and not (REPOSITORY and UPSTREAM_ID and FORK_ID):
            raise Refused('target_not_configured')
        target = pub.Target(args.base, REPOSITORY or PREVIEW, UPSTREAM_ID, FORK_ID, frozenset(), True, 'stockroom-')
        if args.target != target.upstream:
            raise Refused('wrong_target')
        if len({getattr(args, 'fix_' + key) is None for key in RUN_OPTIONS}) != 1:
            raise Refused('invalid_arguments')
        with tempfile.TemporaryDirectory(prefix='gascity-stockroom-') as scratch:
            repo = check(args, target, Path(scratch).resolve(), result)
            if args.publish:
                failure = 'transport_error'
                pub.publish(target, repo, result, pr_text=(result['title'], result['body']))
            else:
                result['state'] = 'checked'
        result['reason'] = 'pass'
    except pub.CleanupFailed as exc:
        result.update(reason=exc.reason, helper=exc.helper)
    except Refused as exc:
        result['reason'] = exc.reason
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError,
            subprocess.SubprocessError, http.client.HTTPException):
        result['reason'] = failure
    return result


if __name__ == '__main__':
    for sig in pub.STOP_SIGNALS:
        signal.signal(sig, pub.interrupted)
    receipt = run(sys.argv[1:])
    print(json.dumps(receipt, sort_keys=True))
    raise SystemExit(0 if receipt['reason'] == 'pass' else 3)
