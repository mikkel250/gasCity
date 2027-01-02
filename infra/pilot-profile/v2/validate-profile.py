"""Read the image's one active profile and compare it with the active pilot inputs.

Invoked in the city directory; stdout is only the verified manifest projection.
Do not print resolved config or provider environment values on failures.
"""
import hashlib
import json
import os
from pathlib import Path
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
# The bead counts a profile declares a formula for, and the counts installed. The formulas for 1 to 4 beads
# have no limits of their own, only the batch's, like the replay formula, so no profile changes to allow them.
DECLARED_BATCH_COUNTS = range(5, 9)
INSTALLED_BATCH_COUNTS = range(1, 9)
# One bead's green step alone (pilot-run prepare --from-test-commit). The profile's table does not
# list it: it has no limits of its own, only the batch's, so a profile need not change to allow it.
REPLAY_FORMULA = 'catalog-replay'
# The keys a generated formula, its scope step and a worker step have. Anything else is refused: Gas City takes
# a step's description_file over its description, and other keys can add or rewrite steps.
FORMULA_KEYS = {'formula', 'description', 'requires', 'vars', 'steps'}
SCOPE_KEYS = {'id', 'title', 'needs', 'metadata'}
WORKER_KEYS = {'id', 'title', 'needs', 'description', 'metadata', 'check'}
# The five approved worker routes: a profile, its provider, and the arguments and options that provider resolves to.
# Nothing else is accepted, whatever the city resolves. Gas City's built-in Claude provider
# defaults to effort = max, so the Claude route states its effort. Each of the four denied tools
# can start a subagent on another model. The "=" keeps the flag from reading the prompt as a tool name.
CODEX_ARGS = [
    '--no-daemon',
    '-c', 'projects./factory/pilot-seats/test-author.trust_level=trusted',
    '-c', 'projects./factory/pilot-seats/implementer.trust_level=trusted',
    '--strict-config',
    '-c', 'service_tier=default',
    '-c', 'model_catalog_json=/opt/codex/model.json',
    '-c', 'features.fast_mode=false',
    '-c', 'features.ultrafast_mode=false',
    '-c', 'features.multi_agent=false',
    '-c', 'features.multi_agent_v2=false',
    '-c', 'agents.enabled=false',
    '-c', 'web_search=disabled',
    '-c', 'features.apps=false',
    '-c', 'features.plugins=false',
    '-c', 'features.image_generation=false',
    '-c', 'tools.experimental_request_user_input.enabled=false',
    '-c', 'features.goals=false',
    '-c', 'features.browser_use=false',
    '-c', 'features.computer_use=false',
    '-c', 'check_for_update_on_startup=false',
    '-c', 'forced_login_method=chatgpt',
    '-c', 'cli_auth_credentials_store=file',
]
CODEX_RESUME = (str(TOOLS / 'codex-guard') + ' resume --dangerously-bypass-approvals-and-sandbox '
                '--model gpt-6-luna -c model_reasoning_effort=medium {{.SessionKey}}')
ROUTES = {
    'codex-pilot-v1': ('codex', CODEX_ARGS,
                       {'model': 'gpt-6-luna', 'permission_mode': 'unrestricted', 'effort': 'medium'}),
    'composer-pilot-v2': ('cursor', ['-f', '--trust'], {'model': 'composer-2.5', 'mcp_approval': 'prompt'}),
    'auto-pilot-v1': ('cursor', ['-f', '--trust'], {'model': 'auto', 'mcp_approval': 'prompt'}),
    'luna-pilot-v1': ('cursor', ['-f', '--trust'], {'model': 'gpt-6-luna-medium', 'mcp_approval': 'prompt'}),
    'haiku-pilot-v1': ('claude', ['--disallowedTools=Agent,Task,Workflow,Skill'],
                       {'model': 'claude-haiku-5-5', 'permission_mode': 'unrestricted', 'effort': 'low'}),
}
# The host planner uses the same provider and model as the workers.
PLANNER_MODELS = {name: options['model'] for name, (_, _, options) in ROUTES.items()}
# The flags a provider may turn a permission mode into: none for Cursor, the built-in's for Claude.
PERMISSION_MODES = {
    'cursor': None,
    'codex': {'auto-edit': '--sandbox workspace-write --ask-for-approval never',
              'suggest': '--ask-for-approval untrusted --sandbox read-only',
              'unrestricted': '--dangerously-bypass-approvals-and-sandbox'},
    'claude': {'auto-edit': '--permission-mode acceptEdits', 'full-auto': '--permission-mode dontAsk',
               'plan': '--permission-mode plan', 'unrestricted': '--dangerously-skip-permissions'},
}
# Claude Code ranks this variable above --effort and its settings files, so it must say the same.
# Workers inherit the container's environment, which is also this process's.
EFFORT_VARIABLE = 'CLAUDE_CODE_EFFORT_LEVEL'
ENVIRONMENT = os.environ
# The SHA-256 of the start_command Gas City 1.5.1 gives its own control-dispatcher, the same in every city.
DISPATCHER_COMMAND = 'b3a4db081ca59a34aaa395fabaae00b2af5c1c14a59b5fc3aa994053f1c8e4c3'
POLICY = {
    'schema_version': 2,
    'max_worker_seats': 1,
    'max_open_pilot_workflows': 1,
    'max_attempts_per_step': 2,
    'worker_wall_time': '30m',
    'gate_timeout': '168h',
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


def check_worker_text(formula, document, workers):
    """Each worker step must name its own bead, stage, context pack and worktree, and no formula may carry other keys.

    workers lists (bead, stage) in step order. The text is render-batch-formulas.py's, which the image does not have.
    """
    steps = document['steps']
    require_equal(formula + ' keys', [sorted(FORMULA_KEYS), sorted(SCOPE_KEYS), *[sorted(WORKER_KEYS)] * len(workers)],
                  [sorted(document), *map(sorted, steps)])
    for step, (bead, stage) in zip(steps[1:], workers):
        pack = f'{RUN}packs/{bead}.{ROLES[stage].removeprefix("pilot-")}.json'
        require_equal(f'{formula}/{step["id"]} text', [
            f'{bead} {stage}',
            f'Bead {bead}, {stage} stage, of batch {{{{run}}}}.\nYour task is the context pack {pack}.\n'
            f'Work only in {RUN}{bead}/{stage}.\n',
        ], [step['title'], step['description']])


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
    check_worker_text(formula, document, [(bead, stage) for _, bead, stage in expected])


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
    check_worker_text(formula, document, [('{{bead}}', 'green')])


def validate():
    if PROFILE.is_symlink():
        raise ValueError('profile must not be a symlink')
    raw = PROFILE.read_bytes()
    profile = json.loads(raw, object_pairs_hook=unique_object)
    if not isinstance(profile, dict) or profile.keys() != POLICY.keys() | {
        'name', 'planner', 'provider', 'roles', 'max_active_sessions', 'skipped_orders', 'formulas', 'superpowers_revision',
    }:
        raise ValueError('invalid profile fields')
    if not isinstance(profile['name'], str) or profile['name'] not in ROUTES:
        raise ValueError('invalid profile name')
    for key, value in POLICY.items():
        require_equal(key, profile[key], value)
    # runner.py launches the planner on the host: one call, this model, this limit.
    require_equal('planner', profile['planner'], {
        'mode': 'one-shot', 'provider': ROUTES[profile['name']][0],
        'model': PLANNER_MODELS[profile['name']], 'timeout': '10m'})
    batch = {key: profile[key] for key in SINGLE_BEAD}
    require_equal('formulas', profile['formulas'], {
        **{f'catalog-batch-{count}': batch for count in DECLARED_BATCH_COUNTS},
        **dict.fromkeys(SINGLE_BEAD_FORMULAS, SINGLE_BEAD),
    })

    config = tomllib.loads(gc_output('config', 'show'))
    require_equal('workspace session cap', profile['max_active_sessions'], config['workspace']['max_active_sessions'])
    require_equal('skipped orders', profile['skipped_orders'], config['orders']['skip'])
    # A closed attempt's worktree is waiting for its gate. Gas City must never remove it.
    if config.get('daemon', {}).get('auto_reap_closed_bead_worktrees', False) is not False:
        raise ValueError('profile/config mismatch: auto_reap_closed_bead_worktrees must stay off')
    declared = profile['provider']
    if not isinstance(declared, dict):
        raise ValueError('invalid profile fields')
    # Premium speed modes must never launch, however the name is written.
    model = declared['option_defaults']['model']
    if not isinstance(model, str) or not model.strip() or model.strip().casefold().endswith('-fast'):
        raise ValueError('unsupported model slug')
    route, args, options = ROUTES[profile['name']]
    require_equal('provider and model pair', [declared.get('name'), declared.get('args'), declared.get('option_defaults')],
                  [route, args, options])
    if route == 'claude':
        require_equal(EFFORT_VARIABLE + ' in the environment', ENVIRONMENT.get(EFFORT_VARIABLE), options['effort'])
    provider = json.loads(gc_output('config', 'explain', '--provider', route, '--json'))
    resolved = provider['resolved']
    require_equal('provider ancestry and executable',
                  [provider['ok'], provider['builtin_ancestor'], resolved['command']],
                  [True, route, str(TOOLS / (route + '-guard'))])
    resume = CODEX_RESUME if route == 'codex' else ''
    if (resolved['env'] or (resolved['resume_command'] or '') != resume or
            (resolved['permission_modes'] or None) != PERMISSION_MODES[route]):
        raise ValueError('profile/config mismatch: provider launch overrides')
    require_equal('provider', declared, {
        'name': provider['name'], 'builtin_ancestor': provider['builtin_ancestor'],
        **{key: resolved[key] for key in ('command', 'args', 'option_defaults')},
    })
    # An agent on the other approved provider (the manual cursor-smoke probe in a Claude city) must
    # launch through that provider's guard, which refuses a provider the profile does not name.
    for other in sorted({agent['provider'] for agent in config['agent'] if 'provider' in agent} - {route}):
        if other not in ('cursor', 'claude'):
            raise ValueError('profile/config mismatch: an agent names an unapproved provider')
        explained = json.loads(gc_output('config', 'explain', '--provider', other, '--json'))
        require_equal(other + ' provider executable', [explained['ok'], explained['resolved']['command']],
                      [True, str(TOOLS / (other + '-guard'))])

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
                      [route, 'fresh', str(Path.cwd() / 'agents' / name / 'prompt.md')])
        roles[name] = {
            'provider': role['provider'], 'model': role['option_defaults']['model'],
            'wake_mode': role['wake_mode'], 'work_dir': role['work_dir'],
        }
    require_equal('profile roles', profile['roles'], roles)
    if len({role['work_dir'] for role in roles.values()}) != len(roles):
        raise ValueError('profile/config mismatch: worker seats are not distinct')
    # Gas City adds an agent named after each provider. It has no options, so it takes the provider's, checked above.
    # An agent's own arguments or environment could name another model as well.
    for worker in config['agent']:
        if worker.get('provider') == route:
            require_equal('options of an agent on the worker provider', [{'model': model}, None, None],
                          [worker.get('option_defaults', {'model': model}), worker.get('args'), worker.get('env')])
    # A start_command bypasses the guard. Only Gas City's own dispatchers, which run no model, have one: the city's
    # and, once the start script has added the rig, the pilot's.
    dispatchers = [a for a in config['agent'] if 'start_command' in a or a['name'] == 'control-dispatcher']
    if [a.get('dir') for a in dispatchers] not in ([], [None], [None, 'pilot']) or any(
            [a['name'], a.get('process_names'), hashlib.sha256(str(a.get('start_command')).encode()).hexdigest()]
            != ['control-dispatcher', ['gc'], DISPATCHER_COMMAND]
            or a.keys() - {'name', 'description', 'dir', 'start_command', 'prompt_mode', 'process_names',
                           'max_active_sessions'} for a in dispatchers):
        raise ValueError('profile/config mismatch: an agent has its own start_command')

    # The installed formulas are the profile's, the other bead counts and the replay formula. Those the profile
    # does not declare take the batch limits.
    installed = {**profile['formulas'], **{f'catalog-batch-{count}': batch for count in INSTALLED_BATCH_COUNTS},
                 REPLAY_FORMULA: batch}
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
        'profile_sha256': hashlib.sha256(raw).hexdigest(), 'provider': route,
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
