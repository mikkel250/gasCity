"""Plan one stockroom fix from an accepted candidate and its first review."""
import errno
import json
from pathlib import Path
import subprocess
import tempfile

from benchmark import admit
from infra.planner import preflight, runner
from infra.reviewer import calls, findings, fix_round, packet, review

PROMPT = Path(__file__).with_name('fix-planner-prompt-v1.txt')


def _seed(repo, candidate, work):
    """Transfer only R's tree and blobs to a clean repository. Never re-add checkout files."""
    tree = runner.git(repo, 'rev-parse', f'{candidate}^{{tree}}').strip().decode('ascii')
    objects = runner.git(repo, 'pack-objects', '--stdout', '--revs', stdin=f'{tree}\n'.encode())
    repository = work / 'seed.git'

    def git(*args, data=b''):
        return subprocess.run(['git', f'--git-dir={repository}', *args], input=data, capture_output=True,
                              env=admit.COMMIT_ENV, check=True, timeout=admit.GIT_SECONDS).stdout

    git('init', '--bare', '--quiet', '--object-format=sha1')
    git('index-pack', '--stdin', data=objects)
    seed = git('commit-tree', '-m', 'seed', tree).strip().decode('ascii')
    git('update-ref', 'refs/heads/seed', seed)
    git('bundle', 'create', '--quiet', '--version=2', str(work / 'seed.bundle'), 'refs/heads/seed')
    return seed


def _prompt(first, spec, seed, paths, declarations, *, inline=False):
    rules = PROMPT.read_text(encoding='utf-8').format(MAX_BEADS=preflight.bead_limits(False)[1],
            MAX_CRITERIA=preflight.MAX_CRITERIA, MAX_TEXT=preflight.MAX_TEXT,
            SCHEMA=runner.PLAN_SCHEMA.read_text(encoding='utf-8').rstrip())
    data = [{key: item[key] for key in findings.FINDING_FIELDS} for item in first.findings if item['fixable']]
    where = ([f'The code at commit {seed} follows below. All inputs are in this prompt. You have no tools.'] if inline else
             [f'Read-only checkout: {runner.CHECKOUT} at {seed}.', f'Specification: {runner.SPEC}. Plan schema: {runner.SCHEMA}.'])
    return '\n'.join([rules, *where,
                      '----- BEGIN SPECIFICATION -----', spec.decode(), '----- END SPECIFICATION -----',
                      'Files:', *paths, 'Top-level Go declarations by file:', *declarations,
                      'FINDINGS (JSON data)', json.dumps(data, sort_keys=True), ''])


def _ask(staging, sealed, prompt, number, output, previous, record, login_volume):
    model = record['model']
    claude, codex = model == runner.HAIKU_MODEL, model == runner.CODEX_MODEL

    def is_plan(text):
        return '"triage"' in text and '"plan"' in text

    def diagnostic(path, limit):
        try:
            with path.open('rb') as stream:
                return stream.read(limit)
        except OSError:
            return b''  # Docker may have failed before either stream was created.

    def launch(name, stdout, stderr):
        if codex:
            prompt_file = output / f'prompt-{number}.txt'
            prompt_file.write_text(prompt, encoding='utf-8')
            prompt_file.chmod(0o444)
            command = runner.container_command(name, record['image'], record['network'], runner.cli_arguments(model),
                                               login_volume=login_volume, entrypoint=runner.CODEX, prompt_file=prompt_file)
        else:
            command = runner.container_command(name, record['image'], record['network'],
                                               [*runner.cli_arguments(model, read=True), prompt], staging, login_volume,
                                               entrypoint=runner.CLAUDE if claude else runner.CLI)
        try:
            status = runner.run_container(command, name, stdout, stderr, record['timeout'])
        except runner.Refused as exc:
            if claude:
                raise calls.Failed(exc.reason, stop=True, detail=exc.detail) from None
            if codex:
                if exc.reason != 'timeout':
                    raise calls.Failed(exc.reason, stop=True, detail=exc.detail) from None
                stdout.touch()  # Partial output is discarded. Record a finished timeout, as for Cursor.
                stderr.touch()
                return None
            if exc.reason in ('output_limit', 'docker_failed'):
                review.check_provider(diagnostic(stdout, runner.STREAM_LIMIT), diagnostic(stderr, runner.STDERR_LIMIT),
                                      None, is_plan, {}, runner.token_counts)
            if exc.reason != 'timeout':
                raise
            status = None
        if runner.tree_digest(staging) != sealed:
            raise calls.Failed('checkout_modified', stop=True)
        return status

    def judge(data, errors, status, entry):
        if claude:
            return review.claude_answer(data, errors, status, is_plan, entry, tools=runner.READ_TOOLS)
        if codex:
            return review.codex_answer(data, status, entry)
        stream = runner.read_stream(data)
        models = stream['models']
        entry['reported_model'] = models[0] if models else None
        review.check_provider(data, errors, status, is_plan, entry, runner.token_counts)
        try:
            answer = runner.judge_call(stream, status, model)
        except runner.Refused as exc:
            if status is not None or (models and exc.reason in ('model_mismatch', 'api_key_route')):
                raise calls.Failed(exc.reason, detail=exc.detail, stop=exc.reason in ('model_mismatch', 'api_key_route'))
        if status is None:
            raise calls.Failed('timeout')
        return answer

    inputs = {key: record[key] for key in ('candidate', 'profile', 'model', 'image', 'network', 'timeout', 'cli_version')}
    inputs.update(role='planner', prompt_sha256=runner.sha256(prompt.encode()), staging_sha256=sealed)
    return calls.obtain(output, previous, number, inputs, record['attempts'], launch, judge)


def _check(text, first, spec, seed, checkout, work):
    result = fix_round.check_answer(text, first, spec, seed)
    if result.spec is not None:
        data = (json.dumps(result.plan, indent=2) + '\n').encode()
        plan_path, spec_path = work / 'plan.json', work / 'spec.md'
        plan_path.write_bytes(data)
        spec_path.write_bytes(result.spec)
        for run_mode in (False, True):
            preflight.preflight_schema2(result.plan, checkout, result.spec, plan_sha256=runner.sha256(data),
                                        input_paths=[plan_path] if run_mode else [plan_path, spec_path], run_mode=run_mode)
        if fault := runner.entry_point_error(result.plan):
            raise ValueError(fault)
    return result


def plan(first, spec, repo, candidate, output, record, *, image, login_volume, network='bridge', timeout=600,
         previous=(), expected_model=None):
    """Return a checked FixPlan or raise calls.Failed. The caller checks lineage and owns the try directory."""
    try:
        output = Path(output).resolve(strict=True)
        inside = packet.inside_checkout(output)
    except (OSError, RuntimeError):
        raise calls.Failed('invalid_arguments') from None
    if (not runner.COMMIT.fullmatch(candidate) or not runner.IMAGE_ID.fullmatch(image)
            or (login_volume is not None and not runner.VOLUME.fullmatch(login_volume)) or network not in ('bridge', 'none')
            or type(timeout) is not int or not 1 <= timeout <= 3600 or inside):
        raise calls.Failed('invalid_arguments')
    if first.name != 'first' or not first.usable or not any(f['fixable'] for f in first.findings):
        raise calls.Failed('invalid_review')
    previous = tuple(previous)
    record.update(image=image, network=network, timeout=timeout, candidate=candidate, spec_sha256=runner.sha256(spec),
                  attempts=[])
    try:
        with tempfile.TemporaryDirectory(prefix='gascity-fix-') as temp:
            work = Path(temp).resolve()
            staging = work / 'inputs'
            staging.mkdir()
            checkout = staging / 'checkout'
            paths = runner.export_commit(repo, candidate, checkout)
            for path in paths:
                packet.check_allowed(path, (checkout / path).read_text(encoding='utf-8'))
            packet.check_allowed('spec.md', spec.decode())
            if preflight.run_target(spec, candidate, checkout) != preflight.STOCKROOM:
                raise calls.Failed('invalid_base')
            preflight.check_spec(spec, candidate, checkout)
            seed = record['seed'] = _seed(repo, candidate, work)
            for name, data in [('spec.md', spec), ('plan-schema.json', runner.PLAN_SCHEMA.read_bytes())]:
                (staging / name).write_bytes(data)
                (staging / name).chmod(0o644)
            declarations = runner.go_declarations(checkout, paths)
            sealed = runner.tree_digest(staging)
            record['profile'], record['model'] = runner.planner_profile(image, output)
            inline = runner.provider(record['model']) == 'codex'
            prompt = _prompt(first, spec, seed, paths, declarations, inline=inline)
            if inline:
                prompt = runner.with_code(prompt, checkout, paths)
            limit = runner.prompt_limit(record['model'])
            if len(prompt.encode()) > limit:
                raise calls.Failed('prompt_too_large')
            runner.check_login(record['model'], login_volume)
            if expected_model is not None and record['model'] != expected_model:
                raise calls.Failed('model_mismatch', stop=True)
            record['cli_version'] = runner.cli_version(image, output, record['model'])
            for number in (1, 2):
                text = _ask(staging, sealed, prompt, number, output, previous, record, login_volume)
                entry = record['attempts'][-1]
                try:
                    result = _check(text, first, spec, seed, checkout, work)
                except (ValueError, RecursionError, OSError) as exc:
                    if isinstance(exc, preflight.CheckUnavailable) or (
                            isinstance(exc, OSError) and exc.errno != errno.ENAMETOOLONG):
                        entry['outcome'] = 'setup_failed'
                        raise
                    # Name the stable mount, not a random host temp path: a
                    # repeat must reconstruct the same correction prompt.
                    error = str(exc).replace(str(checkout), runner.CHECKOUT)
                    entry.update(outcome='invalid_plan', error=error)
                    if number == 2:
                        raise calls.Failed('invalid_plan', detail=error) from None
                    # The error can include an untrusted finding ID or model text.
                    prompt += f'\n{runner.RETRY_NOTICE}\n{json.dumps(error)}\n{runner.RETRY_REQUEST}\n'
                    if len(prompt.encode()) > limit:
                        raise calls.Failed('prompt_too_large')
                    continue
                entry['outcome'] = 'ok'
                calls.publish(output / 'triage.json', result.triage)
                if result.spec is not None:
                    for name in ('seed.bundle', 'spec.md', 'plan.json'):
                        with (output / name).open('xb') as handle:
                            handle.write((work / name).read_bytes())
                return result
    except (runner.Refused, packet.Refused) as exc:
        # _ask handles model timeouts. A timeout probing the image gives no result.
        reason = 'setup_failed' if exc.reason == 'timeout' else exc.reason
        raise calls.Failed(reason, detail=exc.detail, stop=reason in ('cleanup_failed', 'interrupted')) from None
    except (ValueError, RecursionError, OSError, subprocess.SubprocessError) as exc:
        raise calls.Failed('setup_failed', detail=str(exc)) from None
