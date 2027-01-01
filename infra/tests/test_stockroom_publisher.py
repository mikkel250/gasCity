"""Stockroom publication with real Git and the Catalog publisher's offline fakes."""
from contextlib import nullcontext
import dataclasses
import hashlib
import json
from pathlib import Path
import sys
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
with mock.patch.object(sys, 'path', [str(ROOT), str(ROOT / 'infra'), *sys.path]):
    from infra.tests import test_catalog_publisher as catalog
    from publisher import catalog as pub, stockroom


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def packet(name='whole', verdict='no_changes_requested'):
    return dict(name=name, packet_sha256='1' * 64, findings_sha256='2' * 64, status='reviewed', verdict=verdict)


class StockroomTests(catalog.Fixture):
    TARGET = dataclasses.replace(pub.CATALOG, repo='gascity-stockroom-pilot', branch_prefix='stockroom-')

    def seed(self):
        self.commit('earlier main')  # The real base need not be parentless.
        (self.repo / 'README.md').write_text('Stockroom — pilot\n')
        (self.repo / 'go.mod').write_bytes((catalog.ROOT / 'benchmark/stockroom/go.mod').read_bytes())
        (self.repo / 'main.go').write_text(catalog.MAIN)
        (self.repo / 'main_test.go').write_text(catalog.TEST)
        (self.repo / 'internal/cli').mkdir(parents=True)
        (self.repo / 'internal/cli/code.go').write_text('package cli\n')

    def setUp(self):
        super().setUp()
        self.git('reset', '--hard', self.base)
        self.args = ['--repo', str(self.repo), '--base', self.base, '--target', self.target.upstream,
                     '--review', str(self.root / 'review.json')]
        self.exports = {}
        self.enterContext(mock.patch.object(pub, 'sandbox', side_effect=self.sandbox))
        self.enterContext(mock.patch.object(pub, 'oracle_verdict', side_effect=AssertionError))
        self.config = dict(REPOSITORY=self.target.repo, UPSTREAM_ID=self.upstream_id, FORK_ID=self.fork_id)
        self.review = dict(schema=1, outcome='clean', packets=[packet()], packets_expected=1, fix=None,
                           counts=dict(fixed=0, advisory=1, declined=0))

    def sandbox(self, files, image, script, gate):
        if gate == 'bundle':
            return self.exports[files['input.bundle']]
        return catalog.BoundaryTests.gitleaks_pass(self, files, image, script, gate)

    def candidate(self, *, fix=False, secret='', extra=False, changed=False, wrong_seed=False, count=1):
        prefix = 'fix-' if fix else ''
        if wrong_seed:
            (self.repo / 'README.md').write_text('another seed')
            self.commit('changed seed')
        seed = self.git('commit-tree', 'HEAD^{tree}', '-m', 'seed')
        self.git('reset', '--hard', seed)
        plan = dict(schema=2, base_commit=seed, status='ready', spec_sha256='f' * 64, beads=[])
        chain = dict(schema=1, profile='auto-pilot-v1', config_sha256='a' * 64, base=seed, commits=[])
        judged = []
        parent = seed
        token = catalog.synthetic('secret')
        for n in range(count):
            bead = f'B{n + 1}'
            test = f'internal/cli/{prefix}{bead}_test.go'
            code = 'internal/cli/' + (token if secret == 'path' else 'code') + '.go'
            plan['beads'].append(dict(id=bead, needs=[], test_files=[test], files=[dict(path=code)],
                                      red=dict(tests=['TestOne'])))
            for stage in ('red', 'green'):
                if stage == 'red':
                    (self.repo / test).write_text('package cli\n')
                else:
                    comment = token if secret == 'blob' and n == 0 else prefix + bead
                    (self.repo / code).write_text('package cli\n// ' + comment)
                    if extra:
                        (self.repo / 'leak.go').write_text('package main\n')
                    if changed:
                        (self.repo / 'README.md').write_text('changed')
                commit = self.commit(token if secret == 'message' and stage == 'red' else f'{bead} {stage}')
                item = dict(bead=bead, stage=stage, commit=commit)
                chain['commits'].append(item)
                judged.append(dict(item, parent=parent, check=stage + ':pass', seed=1))
                if stage == 'green':
                    judged[-1]['commands'] = dict(set='stockroom-v1', complete=True, compared=44)
                parent = commit
        self.bundle = self.root / (prefix + 'candidate.bundle')
        self.git('bundle', 'create', '--version=2', self.bundle, 'HEAD')
        data = self.bundle.read_bytes()
        self.exports[data] = self.bundle_sandbox({'input.bundle': data}, pub.IMAGE, pub.EXPORT_OBJECTS, 'bundle')
        plan_path = self.root / (prefix + 'plan.json')
        plan_path.write_text(json.dumps(plan))
        chain['plan_sha256'] = digest(plan_path)
        verdict = dict(schema=1, reason='pass', base=seed, candidate=parent, tree=self.git('rev-parse', 'HEAD^{tree}'),
                       judged=len(judged), beads=count, commits=judged, plan_sha256=digest(plan_path),
                       bundle_sha256=digest(self.bundle))
        self.chain = self.root / (prefix + 'chain.json')
        self.chain.write_text(json.dumps(chain))
        self.lineage = self.root / (prefix + 'lineage.json')
        self.lineage.write_text(json.dumps(verdict))
        run = 'run-' + ('fix' if fix else 'original')
        for name, value in [('plan', plan_path), ('chain', self.chain), ('lineage', self.lineage),
                            ('bundle', self.bundle), ('run-id', run)]:
            self.args.extend(['--' + prefix + name, str(value)])
        record = dict(run=run, candidate=parent, plan_sha256=digest(plan_path), bundle_sha256=digest(self.bundle),
                      spec_sha256=plan['spec_sha256'])
        if fix:
            self.review.update(outcome='fixed', packets=[packet(verdict='request_changes')],
                               fix=dict(record, seed=seed, recheck=[packet()], recheck_expected=1))
            self.review['counts'].update(fixed=1, declined=2)
        else:
            self.review.update(record, base=seed)
        return [entry['commit'] for entry in judged]

    def publish(self, *, preview=False, configured=True):
        (self.root / 'review.json').write_text(json.dumps(self.review))
        with mock.patch.multiple(stockroom, **self.config) if configured else nullcontext():
            result = stockroom.run([*self.args, '--check-only' if preview else '--publish'])
        for marker in ('test-token', catalog.synthetic('secret'), str(self.root)):
            self.assertNotIn(marker, json.dumps(result))
        return result

    def refused(self, reason, **kwargs):
        result = self.publish(**kwargs)
        self.assertEqual((result['reason'], result['state']), (reason, 'not_published'), result)
        self.token.assert_not_called()
        self.api.assert_not_called()

    def test_preview_and_clean_publish_once(self):
        self.candidate()
        with mock.patch.object(pub, 'sandbox', side_effect=AssertionError):
            self.refused('target_not_configured', configured=False)
        preview = self.publish(preview=True, configured=False)
        self.assertEqual(preview['state'], 'checked', preview)
        self.token.assert_not_called()
        self.api.assert_not_called()
        first = self.publish()
        self.assertEqual(first['state'], 'open_pr', first)
        self.assertEqual(first['branch'], 'stockroom-' + preview['candidate'])
        self.assertEqual(self.posts[0]['body'], preview['body'])
        self.assertIn('no held-out oracle was run', preview['body'])
        self.assertIn('clean', preview['body'])
        self.assertEqual(self.ruleset_checks, [False, True])
        with mock.patch.object(pub, 'run_push') as push:
            self.assertEqual(self.publish(), first | dict(existing=True))
            self.pr_readback['body'] = preview['body'].replace('clean', 'fixed')
            self.assertEqual(self.publish()['reason'], 'provenance_mismatch')
            push.assert_not_called()
        self.assertEqual(len(self.posts), 1)

    def test_fixed_replays_only_the_parents_of_both_chains(self):
        originals = self.candidate(count=8) + self.candidate(fix=True, count=4)
        result = self.publish()
        self.assertEqual(result['state'], 'open_pr', result)
        body = self.posts[0]['body']
        for text in ('run-original', 'run-fix', 'fixed', 'advisory: 1', 'declined: 2'):
            self.assertIn(text, body)
        grafts = self.git('--git-dir', self.fork, 'rev-list', '--reverse', self.base + '..' + result['candidate'])
        parent = self.base
        for original, graft in zip(originals, grafts.splitlines(), strict=True):
            raw = self.git('cat-file', 'commit', original)
            actual = self.git('--git-dir', self.fork, 'cat-file', 'commit', graft)
            self.assertEqual(actual, raw.replace(raw.splitlines()[1], 'parent ' + parent, 1))
            self.assertIn(graft, body)
            parent = graft

    def test_review_must_be_complete_clean_and_bound_to_both_runs(self):
        self.candidate()
        for change in (dict(outcome='needs_person'), dict(extra=1), dict(packets_expected=2),
                       dict(packets=[packet(), packet()], packets_expected=2), dict(packets=[], packets_expected=0),
                       dict(packets=[packet(verdict='request_changes')]),
                       dict(packets=[packet() | dict(status='cannot_review')]),
                       dict(run='another'), dict(candidate='0' * 40), dict(spec_sha256='0' * 64), dict(base=self.base)):
            with self.subTest(change=change), mock.patch.dict(self.review, change):
                self.refused('review_not_passed')
        self.candidate(fix=True)
        for change in (dict(recheck=[]), dict(recheck=[packet(verdict='request_changes')]), dict(candidate='0' * 40)):
            with self.subTest(change=change), mock.patch.dict(self.review['fix'], change):
                self.refused('review_not_passed')
        with mock.patch.dict(self.review, outcome='returned_to_planner'):
            self.refused('review_not_passed')
        with mock.patch.dict(self.review['counts'], fixed=0):
            self.refused('review_not_passed')
        with mock.patch.dict(self.review, outcome='clean', fix=None):
            self.refused('review_not_passed')

    def test_exact_lineage_chain_plan_and_bundle_required(self):
        self.candidate()
        self.candidate(fix=True)
        verdict = json.loads(self.lineage.read_text())
        for change in (dict(reason='green_failed'), dict(tree='0' * 40), dict(judged=0), dict(plan_sha256='0' * 64),
                       dict(bundle_sha256='0' * 64), dict(commits=verdict['commits'][:-1]),
                       dict(commits=[verdict['commits'][0], verdict['commits'][1] | dict(commands={})])):
            with self.subTest(change=change):
                self.lineage.write_text(json.dumps(verdict | change))
                self.refused('lineage_failed' if 'reason' in change else 'lineage_mismatch')
        self.lineage.write_text(json.dumps(verdict))
        self.lineage.unlink()
        self.refused('lineage_failed')
        self.lineage.write_text(json.dumps(verdict))
        chain = json.loads(self.chain.read_text())
        chain['commits'][0]['commit'] = '0' * 40
        self.chain.write_text(json.dumps(chain))
        self.refused('unapproved_history')
        self.bundle.write_bytes(self.bundle.read_bytes() + b'!')
        self.refused('bundle_hash_mismatch')
        plan = self.root / 'plan.json'
        plan.write_bytes(plan.read_bytes() + b' ')
        self.refused('plan_mismatch')

    def test_original_seed_can_already_be_main(self):
        commits = self.candidate()
        seed = self.review['base']
        self.args[self.args.index('--base') + 1] = seed
        self.upstream = self.base = seed
        self.git('push', '-q', self.fork, seed + ':refs/heads/initial')
        self.git('--git-dir', self.fork, 'update-ref', 'refs/heads/main', seed)
        result = self.publish()
        self.assertEqual(result['state'], 'open_pr', result)
        self.assertEqual(result['candidate'], commits[-1])

    def test_wrong_original_seed(self):
        self.candidate(wrong_seed=True)
        self.refused('wrong_base')

    def test_wrong_fix_seed(self):
        self.candidate()
        self.candidate(fix=True, wrong_seed=True)
        self.refused('wrong_base')

    def test_extra_file(self):
        self.candidate(extra=True)
        self.refused('implementation_scope')

    def test_changed_unowned_file(self):
        self.candidate(changed=True)
        self.refused('implementation_scope')

    def test_secret_in_an_earlier_blob(self):
        self.candidate(secret='blob', count=2)
        self.refused('secret_found')

    def test_secret_in_a_path(self):
        self.candidate(secret='path')
        self.refused('secret_found')

    def test_secret_in_a_fix_message(self):
        self.candidate()
        self.candidate(fix=True, secret='message')
        self.refused('secret_found')

    def test_wrong_target_drift_and_missing_rules(self):
        self.candidate()
        self.args[self.args.index('--target') + 1] = 'mikkel250/another'
        self.refused('wrong_target')
        self.args[self.args.index('--target') + 1] = self.target.upstream
        self.upstream = '0' * 40
        self.assertEqual(self.publish()['reason'], 'base_drift')
        self.upstream = self.base
        self.rules = []
        self.assertEqual(self.publish()['reason'], 'ruleset_unverified')
        self.assertEqual(self.fork_refs(), f'{self.base} refs/heads/main')
        self.assertFalse(self.posts)
