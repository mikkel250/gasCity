#!/usr/bin/env bash
# Offline argument and environment contract; the Docker stub never sees real credentials.
set -euo pipefail
cd "$(dirname "$0")/../.."
fixture=$(mktemp -d)
trap 'rm -rf "$fixture"' EXIT
cat > "$fixture/docker" <<'SH'
#!/bin/sh
set -eu
: > "$FIXTURE/docker-contacted"
if [ "$*" = 'context show' ]; then
    echo local-fixture
    exit
fi
if [ "$*" = 'context inspect --format {{.Endpoints.docker.Host}} local-fixture' ]; then
    printf '%s\n' "${ENDPOINT:-unix:///fixture.sock}"
    exit
fi
: > "$FIXTURE/docker-called"
printf '%s\n' "$@" > "$FIXTURE/args"
case ${EXPECT_TOKEN:?} in
    absent) [ -z "${CLAUDE_CODE_OAUTH_TOKEN+x}" ] ;;
    present) [ "${CLAUDE_CODE_OAUTH_TOKEN-}" = "$MARKER" ] ;;
esac
SH
chmod +x "$fixture/docker"
# Not a credential, and never written to a log or to the captured Docker argv.
marker=h2-oauth-test-marker
image=sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
launch() {
    env -i PATH="$fixture:$PATH" FIXTURE="$fixture" MARKER="$marker" "$@" \
        bash infra/operator/claude-offline "$image" /opt/claude/claude --version > "$fixture/out" 2>&1
}
launch EXPECT_TOKEN=absent
launch EXPECT_TOKEN=present CLAUDE_CODE_OAUTH_TOKEN="$marker"
# The whole command: a dropped isolation flag or an added mount must fail here.
printf '%s\n' --context local-fixture run --rm --pull never --network none --log-driver none \
    --init --cap-drop ALL --security-opt no-new-privileges:true \
    --env CLAUDE_CODE_OAUTH_TOKEN "$image" /opt/claude/claude --version > "$fixture/expected"
diff "$fixture/expected" "$fixture/args"
if grep -Fq "$marker" "$fixture/out" "$fixture/args"; then
    echo 'OAuth marker escaped into output or Docker arguments' >&2
    exit 1
fi

rm "$fixture/docker-called" "$fixture/docker-contacted"
for name in ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN ANTHROPIC_BASE_URL \
    ANTHROPIC_{AWS,BEDROCK,BEDROCK_MANTLE,FOUNDRY,GOOGLE_CLOUD,VERTEX}_BASE_URL \
    CLAUDE_CODE_USE_{ANTHROPIC_AWS,BEDROCK,FOUNDRY,GOOGLE_CLOUD,MANTLE,VERTEX}; do
    for value in '' "$marker"; do
        if launch "$name=$value" EXPECT_TOKEN=absent; then
            printf 'Launch accepted %s\n' "$name" >&2
            exit 1
        fi
        test ! -e "$fixture/docker-contacted"
        grep -qx "claude-offline: unset $name before launch" "$fixture/out"
    done
done
for bad in gascity:latest --privileged sha256:0123 "$image-x"; do
    if image=$bad launch EXPECT_TOKEN=absent; then
        printf 'Launch accepted %s as an image ID\n' "$bad" >&2
        exit 1
    fi
    test ! -e "$fixture/docker-contacted"
    grep -q '^claude-offline: usage: ' "$fixture/out"
done
if launch EXPECT_TOKEN=absent ENDPOINT=tcp://example.invalid:2376; then
    echo 'Launch accepted a non-local Docker endpoint' >&2
    exit 1
fi
test ! -e "$fixture/docker-called"
grep -qx 'claude-offline: a local Docker Unix socket is required' "$fixture/out"
printf 'Claude Code offline launch passed: absent and name-only token, forbidden routes, local Docker only\n'
