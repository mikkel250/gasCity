"""Shared planner and runtime path policy for implementation files."""

import re
import unicodedata


PROTECTED_PATH_FLAGS = frozenset({'dependencies', 'secrets-env', 'ci-infra'})
# Names an agent CLI loads as its own configuration or instructions, compared as normalized_parts.
AGENT_CONFIGURATION = frozenset({
    '.cursor', '.cursorrules', '.cursorignore', '.agents', '.claude', '.codex', '.grok', '.pi',
    'agents.md', 'claude.md', 'claude.local.md',
})
ALWAYS_PROTECTED = AGENT_CONFIGURATION | {
    '.git', '.gitattributes', '.gitmodules', '.gitignore', 'testdata', 'vendor',
    '.beads', '.gc', 'city', 'profiles',
}
CONTAINER_FILE = re.compile(
    r'(?:[^/]*[._-])?compose(?:[._-][^/]*)?\.ya?ml'
    r'|(?:[^/]*[._-])?(?:dockerfile|containerfile)(?:[._-][^/]*)?',
)
SCANNER_CONFIG = frozenset({
    '.semgrepignore', '.trivyignore', '.trivyignore.yaml', '.gitleaks.toml', '.gitleaksignore', '.coderabbit.yaml',
    '.shellcheckrc', 'trivy.yaml', 'trivy-secret.yaml',
})
RISK_WORDS = {
    'auth': {'auth', 'authentication', 'authorization', 'login', 'session', 'sessions', 'oauth', 'oauth2'},
    'billing': {'billing', 'payment', 'payments'},
    'security': {'security', 'credential', 'credentials', 'secret', 'secrets', 'token', 'tokens',
                 'password', 'passwords', 'csrf', 'cors', 'csp'},
    'secrets-env': {'credential', 'credentials', 'secret', 'secrets', 'token', 'tokens',
                    'password', 'passwords', 'env', 'dotenv'},
    'rate-limiting': {'ratelimit', 'ratelimits', 'ratelimiter', 'ratelimiting', 'throttle', 'throttling'},
    'migrations': {'migration', 'migrations', 'schema'},
    'dependencies': {'dependencies', 'dependency', 'dependabot'},
    'ci-infra': {'ci', 'infra', 'docker', 'dockerfile', 'deploy', 'deployment', 'github', 'makefile'},
    'factory-controls': {'factory', 'verification', 'gate', 'gates', 'oracle', 'permissions', 'publisher',
                         'merge', 'cursorguard'},
}
DIFFICULT_FLAGS = {'auth', 'billing', 'security'}


def normalized_parts(path):
    return tuple(unicodedata.normalize('NFC', unicodedata.normalize('NFD', part).casefold())
                 for part in path.split('/'))


def conditional_path_flags(parts):
    flags = set()
    if {'go.mod', 'go.sum'} & set(parts):
        flags.add('dependencies')
    if any(part.startswith('.env') for part in parts):
        flags.add('secrets-env')
    if '.github' in parts or SCANNER_CONFIG.intersection(parts) or any(
            CONTAINER_FILE.fullmatch(part) or part.endswith('.dockerignore') for part in parts):
        flags.add('ci-infra')
    return flags


def always_protected(parts):
    return bool(ALWAYS_PROTECTED.intersection(parts)) or any(part.startswith('go.work') for part in parts)


def protected_path_reason(path, approved_flags=()):
    """Return a refusal for an implementation path, using only trusted grants."""
    parts = normalized_parts(path)
    if always_protected(parts) or parts[-1].endswith('_test.go'):
        return 'protected path'
    missing = conditional_path_flags(parts).difference(approved_flags)
    if missing:
        return f'protected path (requires approved {", ".join(sorted(missing))})'
    return None


def protected_test_path_reason(path):
    """Return a refusal for a *_test.go path under a protected directory; no grant applies."""
    return 'protected path' if always_protected(normalized_parts(path)[:-1]) else None


def risk(files, shared, public_interface=False):
    flags = set()
    for path in files:
        parts = normalized_parts(path)
        split = re.sub(r'([A-Z])([A-Z][a-z])', r'\1 \2', path)
        split = re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', split)
        words = re.findall(r'[a-z0-9]+', split.casefold())
        tokens = set(words) | {a + b for a, b in zip(words, words[1:])}
        inferred = {flag for flag, keys in RISK_WORDS.items() if tokens & keys}
        inferred.update(conditional_path_flags(parts))
        if not inferred and parts[0].startswith('.'):
            inferred.add('top-level-dotfile')
        flags.update(inferred)
    if len(files) > 1:
        flags.add('multiple-files')
    if shared:
        flags.add('shared-files')
    if public_interface:
        flags.add('public-interface')
    tier = 'difficult' if flags & DIFFICULT_FLAGS else 'complex' if flags else 'routine'
    return {'tier': tier, 'flags': sorted(flags)}
