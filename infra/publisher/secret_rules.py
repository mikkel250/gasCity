"""Publisher-owned secret rules for what the pinned Gitleaks rules miss (gate audit F12).

These only add refusals. They run on the host over the same bytes Gitleaks scanned.
"""
from collections import Counter
import math
import re

# scheme://user:password@host. Only the scheme's last character is matched: a
# pattern that spans the whole scheme rescans a long run of letters from every
# position, and this one refuses every URL that one would.
URL_CREDENTIALS = re.compile(rb'[A-Za-z0-9+.-]://[^\s/?#@:]*:[^\s/?#@]+@')
# Cursor documents its API keys as `crsr_` and 64 characters (API overview, read
# December 25, 2026: https://cursor.com/docs/api). `key_` and 64 hex digits is
# the older form named in the gate audit. Neither was read from a credential.
CURSOR_KEY = re.compile(rb'crsr_[A-Za-z0-9_-]{32,}|key_[0-9a-f]{64}')
WINDOW = 32  # The shortest run the opaque-string rule judges, and the stretch it judges within a longer one.
# Hex, base32, base62 and both base64 alphabets, without padding.
RUN = re.compile(rb'[A-Za-z0-9+/_-]{%d,}' % WINDOW)
WORD = re.compile(rb'[a-z]{3,}|[A-Z]{3,}')
MIN_ENTROPY = 3.0  # Bits per character. Excludes repeated characters and short cycles.


def opaque(run):
    """Say whether a run of 32 or more token characters looks random rather than written.

    Entropy alone cannot tell a random token from a long identifier: ordinary
    camel-case test names measure 4.2 to 4.4 bits per character, the same as
    32 random base62 characters. So a run also needs many digits or few words.
    """
    size = len(run)
    entropy = -sum(count / size * math.log2(count / size) for count in Counter(run).values())
    digits = sum(48 <= byte <= 57 for byte in run)
    in_words = sum(len(word) for word in WORD.findall(run))
    return entropy >= MIN_ENTROPY and (digits * 8 >= size or in_words * 2 < size)


def finding(data, allowed=frozenset()):
    """Return the name of the first rule `data` breaks, or None.

    `allowed` holds Git object IDs the publisher has already verified. A run that
    is exactly one of them is not a finding.
    """
    if URL_CREDENTIALS.search(data):
        return 'url-credentials'
    if CURSOR_KEY.search(data):
        return 'cursor-key'
    for run in RUN.findall(data):
        if run in allowed:
            continue
        # `/`, `_` and `-` join a token to a URL path or an identifier, whose words
        # would dilute it. So judge every stretch of a longer run as well as the whole.
        if opaque(run) or any(opaque(run[start:start + WINDOW]) for start in range(1, len(run) - WINDOW + 1)):
            return 'opaque-string'
    return None
