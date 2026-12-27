#!/usr/bin/env bash
# Offline: a corrupt payload must never reach install on either architecture.
set -euo pipefail
cd "$(dirname "$0")/../.."
fixture=$(mktemp -d)
trap 'rm -rf "$fixture"' EXIT
cat > "$fixture/curl" <<'SH'
#!/bin/sh
set -eu
while [ "$#" -gt 0 ]; do
    case "$1" in
        https://*) printf '%s\n' "$1" > "$FIXTURE/url" ;;
        -o) shift; printf 'corrupt fixture\n' > "$1" ;;
    esac
    shift
done
SH
cat > "$fixture/install" <<'SH'
#!/bin/sh
: > "$FIXTURE/install-called"
exit 91
SH
# The Linux image uses GNU sha256sum; macOS shasum accepts the same check file.
if [[ $(uname -s) == Darwin ]]; then
    cat > "$fixture/sha256sum" <<'SH'
#!/bin/sh
[ "$#" = 1 ] && [ "$1" = --check ] || exit 2
exec shasum -a 256 -c
SH
    chmod +x "$fixture/sha256sum"
fi
chmod +x "$fixture/curl" "$fixture/install"
for pair in amd64:x64 arm64:arm64; do
    if FIXTURE=$fixture PATH="$fixture:$PATH" \
        sh infra/install-tools.sh "${pair%:*}" claude > "$fixture/out" 2>&1; then
        echo "Corrupt Claude Code download was accepted for ${pair%:*}" >&2
        exit 1
    fi
    grep -q 'claude: FAILED' "$fixture/out"
    test ! -e "$fixture/install-called"
    test "$(cat "$fixture/url")" = "https://downloads.claude.ai/claude-code-releases/2.1.351/linux-${pair#*:}/claude"
done
printf 'Claude Code checksum refusal passed for amd64 and arm64\n'
