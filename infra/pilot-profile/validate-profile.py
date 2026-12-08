"""Read the protected v1 profile and compare it with the active pilot inputs.

Invoked in the city directory; stdout is only the verified manifest projection.
Do not print resolved config or provider environment values on failures.
"""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tomllib


PROFILE = Path('/opt/factory/profiles/composer-pilot-v1.json')
PACK = Path('/opt/factory/pilot-gates')
# These are launcher/guard contracts, not configurable profile knobs.
FORMULAS = ['catalog-cli', 'catalog-whitespace']
STEPS = {
    'write-test': ('pilot-test-author', 'tests', 'red', []),
    'implement': ('pilot-implementer', 'implementation', 'green', ['write-test']),
}
POLICY = {
    'name': PROFILE.stem,
    'schema_version': 1,
    'max_worker_seats': 1,
    'max_open_pilot_workflows': 1,
    'formulas': FORMULAS,
    'review_stages': [],
    'escalation': None,
    'worker_wall_time': None,
    'optional_verification': [],
    'pr_grouping_policy': 'one-per-plan',
    'objective': 'accepted-beads-per-unit-of-included-quota',
}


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


GC_TIMEOUT_SECS = 15


def gc_output(*args):
    try:
        return subprocess.check_output(
            ['gc', *args], text=True, stderr=subprocess.DEVNULL, timeout=GC_TIMEOUT_SECS,
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError('profile/config mismatch: gc timed out') from error


def validate():
    if PROFILE.is_symlink():
        raise ValueError('profile must not be a symlink')
    raw = PROFILE.read_bytes()
    profile = json.loads(raw, object_pairs_hook=unique_object)
    if not isinstance(profile, dict) or profile.keys() != POLICY.keys() | {
        'provider', 'roles', 'max_active_sessions', 'skipped_orders',
        'max_attempts_per_step', 'gate_timeout', 'superpowers_revision',
    }:
        raise ValueError('invalid profile fields')
    for key, value in POLICY.items():
        require_equal(key, profile[key], value)

    config = tomllib.loads(gc_output('config', 'show'))
    require_equal('workspace session cap', profile['max_active_sessions'], config['workspace']['max_active_sessions'])
    require_equal('skipped orders', profile['skipped_orders'], config['orders']['skip'])
    provider = json.loads(gc_output('config', 'explain', '--provider', 'cursor', '--json'))
    resolved = provider['resolved']
    require_equal('Cursor ancestry and executable',
                  [provider['ok'], provider['builtin_ancestor'], resolved['command']],
                  [True, 'cursor', '/opt/factory/pilot-workflow/cursor-guard'])
    if resolved['env'] or resolved['resume_command'] or resolved['permission_modes']:
        raise ValueError('profile/config mismatch: Cursor launch overrides')
    require_equal('Cursor provider', profile['provider'], {
        'name': provider['name'], 'builtin_ancestor': provider['builtin_ancestor'],
        **{key: resolved[key] for key in ('command', 'args', 'option_defaults')},
    })
    model = profile['provider']['option_defaults']['model']
    if not isinstance(model, str):
        raise ValueError('unsupported model slug')
    stripped = model.strip()
    if not stripped or stripped.casefold().endswith('-fast'):
        raise ValueError('unsupported model slug')

    def agent(name):
        matches = [a for a in config['agent'] if a['name'] == name]
        if len(matches) != 1:
            raise ValueError(f'profile/config mismatch: missing or duplicate agent {name}')
        return matches[0]

    require_equal('manual probe session cap', 0, agent('cursor-smoke')['max_active_sessions'])
    roles = {}
    for name, *_ in STEPS.values():
        role = agent(name)
        if role.keys() - {
            'name', 'description', 'work_dir', 'prompt_template', 'provider', 'sleep_after_idle',
            'wake_mode', 'option_defaults',
        }:
            raise ValueError(f'profile/config mismatch: {name} has unsupported agent overrides')
        require_equal(name + ' options', {'model': model}, role['option_defaults'])
        require_equal(name + ' routing', [role['provider'], role['wake_mode'], role['prompt_template']],
                      ['cursor', 'fresh', str(Path.cwd() / 'agents' / name / 'prompt.md')])
        roles[name] = {
            'provider': role['provider'], 'model': role['option_defaults']['model'],
            'wake_mode': role['wake_mode'], 'work_dir': role['work_dir'],
        }
        require_equal(name, profile['roles'][name], roles[name])
    require_equal('profile roles', profile['roles'], roles)
    if len({role['work_dir'] for role in roles.values()}) != len(roles):
        raise ValueError('profile/config mismatch: worker seats are not distinct')

    for formula in FORMULAS:
        path = PACK / 'formulas' / (formula + '.formula.toml')
        document = tomllib.loads(path.read_text())
        steps = document['steps']
        require_equal(formula + ' step IDs', ['pilot', *STEPS], [step['id'] for step in steps])
        require_equal(formula + ' scope members', list(STEPS), steps[0]['needs'])
        for step in steps[1:]:
            name, worktree, gate, needs = STEPS[step['id']]
            metadata = step['metadata']
            require_equal(formula + '/' + step['id'] + ' routing',
                          [name, '/factory/pilot-runs/{{run}}/' + worktree, 'abort_scope', 'pilot', 'member', needs],
                          [metadata['gc.run_target'], metadata['gc.work_dir'], metadata['gc.on_fail'],
                           metadata['gc.scope_ref'], metadata['gc.scope_role'], step.get('needs', [])])
            require_equal(formula + '/' + step['id'] + ' gate', step['check'], {
                'max_attempts': profile['max_attempts_per_step'],
                'check': {'mode': 'exec', 'path': '../assets/pilot/check-' + gate, 'timeout': profile['gate_timeout']},
            })

    skills = Path(__file__).with_name('superpowers-revision').read_text().strip()
    require_equal('Superpowers revision', profile['superpowers_revision'], skills)
    return {
        'profile': profile['name'], 'profile_schema_version': profile['schema_version'],
        'profile_sha256': hashlib.sha256(raw).hexdigest(), 'provider': profile['provider']['name'],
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
