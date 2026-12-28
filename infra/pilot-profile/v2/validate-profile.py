"""Read the image's one active profile and compare it with the active pilot inputs.

Invoked in the city directory; stdout is only the verified manifest projection.
Do not print resolved config or provider environment values on failures.
"""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tomllib


# The guard reads its wall-time limit and provider from this same file.
PROFILE = Path('/opt/factory/profiles/active.json')
TOOLS = Path('/opt/factory/pilot-workflow')
PACK = Path('/opt/factory/pilot-gates')
FORMULAS = PACK / 'formulas'
REVISION = TOOLS / 'superpowers-revision'
RUN = '/factory/pilot-runs/{{run}}/'
ROLES = {'red': 'pilot-test-author', 'green': 'pilot-implementer'}
# These are launcher, guard and gate contracts, not configurable profile knobs.
SINGLE_BEAD = {'max_attempts_per_step': 1, 'gate_timeout': '2m'}
SINGLE_BEAD_FORMULAS = ('catalog-cli', 'catalog-whitespace')
SINGLE_BEAD_STEPS = {
    'write-test': ('tests', 'red', []),
    'implement': ('implementation', 'green', ['write-test']),
}
BATCH_COUNTS = range(5, 9)
# One bead's green step alone (pilot-run prepare --from-test-commit). The profile's table does not
# list it: it has no limits of its own, only the batch's, so a profile need not change to allow it.
REPLAY_FORMULA = 'catalog-replay'
POLICY = {
    'schema_version': 2,
    'max_worker_seats': 1,
    'max_open_pilot_workflows': 1,
    'max_attempts_per_step': 2,
    'worker_wall_time': '30m',
    'gate_timeout': '168h',
    # runner.py launches the planner on the host: one call, this model, this limit.
    'planner': {'mode': 'one-shot', 'provider': 'cursor', 'model': 'composer-2.5', 'timeout': '10m'},
    'review_stages': [],
    'escalation': None,
    'optional_verification': [],
    'pr_grouping_policy': 'one-per-plan',
    'objective': 'accepted-beads-per-unit-of-included-quota',
}


GC_TIMEOUT_SECS = 15


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate profile key')
        result[key] = value
    return result


def require_equal(label, declared, actual):
    # JSON comparison distinguishes e.g. true, 1 and 1.0, unlike Python ==.
    if json.dumps(declared, sort_keys=True) != json.dumps(actual, sort_keys=True):
        raise ValueError(f'profile/config mismatch: {label}')


def gc_output(*args):
    try:
        return subprocess.check_output(
            ['gc', *args], text=True, stderr=subprocess.DEVNULL, timeout=GC_TIMEOUT_SECS,
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError('profile/config mismatch: gc timed out') from error


def gate(name, limits):
    return {'max_attempts': limits['max_attempts_per_step'],
            'check': {'mode': 'exec', 'path': str(PACK / 'assets/pilot' / name), 'timeout': limits['gate_timeout']}}


def routing(step):
    metadata = step['metadata']
    return [metadata['gc.run_target'], metadata['gc.work_dir'], metadata['gc.on_fail'], metadata['gc.scope_ref'],
            metadata['gc.scope_role'], step.get('needs', [])]


def check_single_bead(formula, document, limits):
    steps = document['steps']
    require_equal(formula + ' step IDs', ['pilot', *SINGLE_BEAD_STEPS], [step['id'] for step in steps])
    require_equal(formula + ' scope members', list(SINGLE_BEAD_STEPS), steps[0]['needs'])
    for step in steps[1:]:
        worktree, stage, needs = SINGLE_BEAD_STEPS[step['id']]
        require_equal(f'{formula}/{step["id"]} routing',
                      [ROLES[stage], RUN + worktree, 'abort_scope', 'pilot', 'member', needs], routing(step))
        require_equal(f'{formula}/{step["id"]} gate', gate('check-' + stage, limits), step['check'])


def check_batch(formula, count, document, limits):
    """One bead at a time, red then green: each step waits for the one before it."""
    variables = ['run', 'plan_sha256', *(f'bead_{index}' for index in range(1, count + 1))]
    require_equal(formula + ' variables', {name: {'required': True} for name in variables}, document['vars'])
    expected = [(f'b{index}-{stage}', '{{bead_%d}}' % index, stage)
                for index in range(1, count + 1) for stage in ROLES]
    steps = document['steps']
    require_equal(formula + ' step IDs', ['batch', *(name for name, _, _ in expected)], [step['id'] for step in steps])
    require_equal(formula + ' scope', [[name for name, _, _ in expected], 'scope', 'body', '{{plan_sha256}}'],
                  [steps[0]['needs'], steps[0]['metadata']['gc.kind'], steps[0]['metadata']['gc.scope_role'],
                   steps[0]['metadata']['factory.plan_sha256']])
    previous = []
    for step, (name, bead, stage) in zip(steps[1:], expected):
        require_equal(f'{formula}/{name} routing',
                      [ROLES[stage], f'{RUN}{bead}/{stage}', 'abort_scope', 'batch', 'member', previous],
                      routing(step))
        require_equal(f'{formula}/{name} gate', gate('check-batch', limits), step['check'])
        previous = [name]


def check_replay(formula, document, limits):
    """The green step of a batch formula and nothing else: same role, tree, gate and limits."""
    require_equal(formula + ' variables', {name: {'required': True} for name in ('run', 'plan_sha256', 'bead')},
                  document['vars'])
    steps = document['steps']
    require_equal(formula + ' step IDs', ['replay', 'green'], [step['id'] for step in steps])
    require_equal(formula + ' scope', [['green'], 'scope', 'body', '{{plan_sha256}}'],
                  [steps[0]['needs'], steps[0]['metadata']['gc.kind'], steps[0]['metadata']['gc.scope_role'],
                   steps[0]['metadata']['factory.plan_sha256']])
    require_equal(formula + '/green routing',
                  [ROLES['green'], RUN + '{{bead}}/green', 'abort_scope', 'replay', 'member', []], routing(steps[1]))
    require_equal(formula + '/green gate', gate('check-batch', limits), steps[1]['check'])


def validate():
    if PROFILE.is_symlink():
        raise ValueError('profile must not be a symlink')
    raw = PROFILE.read_bytes()
    profile = json.loads(raw, object_pairs_hook=unique_object)
    if not isinstance(profile, dict) or profile.keys() != POLICY.keys() | {
        'name', 'provider', 'roles', 'max_active_sessions', 'skipped_orders', 'formulas', 'superpowers_revision',
    }:
        raise ValueError('invalid profile fields')
    if not isinstance(profile['name'], str) or not re.fullmatch(r'[a-z0-9]+(-[a-z0-9]+)*-v[1-9][0-9]*', profile['name']):
        raise ValueError('invalid profile name')
    for key, value in POLICY.items():
        require_equal(key, profile[key], value)
    batch = {key: profile[key] for key in SINGLE_BEAD}
    require_equal('formulas', profile['formulas'], {
        **{f'catalog-batch-{count}': batch for count in BATCH_COUNTS},
        **dict.fromkeys(SINGLE_BEAD_FORMULAS, SINGLE_BEAD),
    })

    config = tomllib.loads(gc_output('config', 'show'))
    require_equal('workspace session cap', profile['max_active_sessions'], config['workspace']['max_active_sessions'])
    require_equal('skipped orders', profile['skipped_orders'], config['orders']['skip'])
    # A closed attempt's worktree is waiting for its gate. Gas City must never remove it.
    if config.get('daemon', {}).get('auto_reap_closed_bead_worktrees', False) is not False:
        raise ValueError('profile/config mismatch: auto_reap_closed_bead_worktrees must stay off')
    declared = profile['provider']
    if not isinstance(declared, dict) or not isinstance(declared.get('name'), str):
        raise ValueError('invalid profile fields')
    provider = json.loads(gc_output('config', 'explain', '--provider', declared['name'], '--json'))
    resolved = provider['resolved']
    require_equal('provider ancestry and executable',
                  [provider['ok'], provider['builtin_ancestor'], resolved['command']],
                  [True, declared['name'], str(TOOLS / (declared['name'] + '-guard'))])
    if resolved['env'] or resolved['resume_command'] or resolved['permission_modes']:
        raise ValueError('profile/config mismatch: provider launch overrides')
    require_equal('provider', declared, {
        'name': provider['name'], 'builtin_ancestor': provider['builtin_ancestor'],
        **{key: resolved[key] for key in ('command', 'args', 'option_defaults')},
    })
    model = declared['option_defaults']['model']
    # Premium speed modes must never launch, however the name is written.
    if not isinstance(model, str) or not model.strip() or model.strip().casefold().endswith('-fast'):
        raise ValueError('unsupported model slug')

    def agent(name):
        matches = [a for a in config['agent'] if a['name'] == name]
        if len(matches) != 1:
            raise ValueError(f'profile/config mismatch: missing or duplicate agent {name}')
        return matches[0]

    require_equal('manual probe session cap', 0, agent('cursor-smoke')['max_active_sessions'])
    roles = {}
    for name in ROLES.values():
        role = agent(name)
        if role.keys() - {
            'name', 'description', 'work_dir', 'prompt_template', 'provider', 'sleep_after_idle',
            'wake_mode', 'option_defaults',
        }:
            raise ValueError(f'profile/config mismatch: {name} has unsupported agent overrides')
        require_equal(name + ' options', {'model': model}, role['option_defaults'])
        require_equal(name + ' routing', [role['provider'], role['wake_mode'], role['prompt_template']],
                      [declared['name'], 'fresh', str(Path.cwd() / 'agents' / name / 'prompt.md')])
        roles[name] = {
            'provider': role['provider'], 'model': role['option_defaults']['model'],
            'wake_mode': role['wake_mode'], 'work_dir': role['work_dir'],
        }
    require_equal('profile roles', profile['roles'], roles)
    if len({role['work_dir'] for role in roles.values()}) != len(roles):
        raise ValueError('profile/config mismatch: worker seats are not distinct')

    # The installed formulas are the profile's and the replay formula, which takes the batch limits.
    installed = {**profile['formulas'], REPLAY_FORMULA: batch}
    require_equal('installed formulas', sorted(formula + '.formula.toml' for formula in installed),
                  sorted(path.name for path in FORMULAS.iterdir()))
    for formula, limits in installed.items():
        document = tomllib.loads((FORMULAS / (formula + '.formula.toml')).read_text())
        require_equal(formula + ' name', formula, document['formula'])
        if formula in SINGLE_BEAD_FORMULAS:
            check_single_bead(formula, document, limits)
        elif formula == REPLAY_FORMULA:
            check_replay(formula, document, limits)
        else:
            check_batch(formula, int(formula.rsplit('-', 1)[1]), document, limits)

    skills = REVISION.read_text().strip()
    require_equal('Superpowers revision', profile['superpowers_revision'], skills)
    return {
        'profile': profile['name'], 'profile_schema_version': profile['schema_version'],
        'profile_sha256': hashlib.sha256(raw).hexdigest(), 'provider': declared['name'],
        'requested_model': model, 'superpowers_revision': skills,
    }


if __name__ == '__main__':
    try:
        print(json.dumps(validate(), separators=(',', ':')))
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        # JSON/TOML and GC errors can embed config; print only our own labels.
        message = str(error) if type(error) is ValueError and str(error).startswith((
            'profile/config mismatch:', 'invalid profile', 'duplicate profile', 'profile must', 'unsupported model',
        )) else 'missing, malformed or unreadable profile/config input'
        sys.exit(f'pilot profile: {message}')
