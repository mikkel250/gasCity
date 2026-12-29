#!/usr/bin/env bash
# The contract of infra/operator/claude-factory-up, with stand-ins for Docker and the Keychain. No real credential:
# the token must reach the one `docker compose up` and nothing else, and every refusal must come before it is read.
# lane-b-batch installed-login runs the same script against real Compose and Gas City.
set -euo pipefail
cd "$(dirname "$0")/../.."
root=$(pwd -P)
fixture=$(mktemp -d)
trap 'rm -rf "$fixture"' EXIT
marker="fake-login-marker_$RANDOM$RANDOM"
image=sha256:$(printf '0123456789abcdef%.0s' 1 2 3 4)
fail() { echo "claude-factory-up test: $*" >&2; exit 1; }

# Every stand-in notes whether it was given the token. The test's own MARKER does not count.
cat > "$fixture/witness" <<'SH'
if env | grep -v '^MARKER=' | grep -Fq "$MARKER"; then echo "$1" >> "$FIXTURE/received"; fi
SH
cat > "$fixture/security" <<'SH'
#!/bin/sh
sh "$FIXTURE/witness" security
printf '%s\n' "$*" > "$FIXTURE/security-args"
[ -z "${NO_ITEM-}" ] || { echo "security: not found" >&2; exit 44; }
printf '%s\n' "${ITEM-$MARKER}"
SH
cat > "$fixture/jq" <<SH
#!/bin/sh
sh "\$FIXTURE/witness" jq
exec "$(command -v jq)" "\$@"
SH
cat > "$fixture/docker" <<'SH'
#!/bin/sh
printf '%s\n' "$@" >> "$FIXTURE/docker-args"
case " $* " in
    *' context inspect '*) sh "$FIXTURE/witness" context; echo "${ENDPOINT-unix:///fixture.sock}" ;;
    *' run '*) sh "$FIXTURE/witness" run; [ -n "${PROFILE-haiku-pilot-v1}" ] || exit 1
        printf '{"name": "%s"}\n' "${PROFILE-haiku-pilot-v1}" ;;
    *' ps '*) sh "$FIXTURE/witness" ps; echo "${EXISTING-}" ;;
    *' container inspect '*) sh "$FIXTURE/witness" inspect; echo "$EXISTING_IMAGE" ;;
    *' compose '*) sh "$FIXTURE/witness" compose
        [ "$CLAUDE_CODE_OAUTH_TOKEN" = "$MARKER" ] || exit 3
        printf '%s\n' "$@" > "$FIXTURE/compose-args"
        echo "$GASCITY_FACTORY_IMAGE ${DOCKER_HOST-no-host}" > "$FIXTURE/compose-environment"
        exit "${COMPOSE_EXIT-0}" ;;
    *) exit 9 ;;
esac
SH
chmod +x "$fixture"/{docker,security,jq}

# up [NAME=VALUE...]: run the script on $arguments, traced, as someone hunting a fault might.
arguments=(test-project "$image")
up() {
    rm -f "$fixture"/{received,security-args,docker-args,compose-args,compose-environment}
    env -i PATH="$fixture:$PATH" HOME="$fixture" USER=tester FIXTURE="$fixture" MARKER="$marker" "$@" \
        bash -x infra/operator/claude-factory-up ${arguments[@]+"${arguments[@]}"} > "$fixture/out" 2>&1
}
quiet() {
    ! grep -RlF "$marker" "$fixture/out" "$fixture"/*-args >/dev/null 2>&1 || fail "$1: the token was printed or put on a command line"
}
refused() {
    local reason=$1 status=0
    shift
    up "$@" || status=$?
    [[ $status == 2 ]] && grep -Fq "claude-factory-up: $reason" "$fixture/out" || fail "not refused ($status): $reason"
    [[ ! -e $fixture/compose-args ]] || fail "started in spite of: $reason"
    quiet "$reason"
}
# The same, and the Keychain must not have been asked.
refused_early() {
    refused "$@"
    [[ ! -e $fixture/security-args ]] || fail "the token was read before: $1"
}

# The passing control: the whole Compose command, and the token there and nowhere else.
up DOCKER_HOST=tcp://example.invalid:2376 || fail "the good launch failed: $(cat "$fixture/out")"
printf '%s\n' --context desktop-linux compose --env-file /dev/null --project-directory "$root" -p test-project \
    -f "$root/compose.yaml" -f "$root/infra/compose-qualified.yaml" -f "$root/infra/compose-claude-login.yaml" \
    up --no-build --pull never -d --wait --wait-timeout 180 city > "$fixture/expected"
diff "$fixture/expected" "$fixture/compose-args"
[[ $(<"$fixture/received") == compose ]] || fail "the token also reached: $(<"$fixture/received")"
[[ $(<"$fixture/compose-environment") == "$image no-host" ]] || fail 'wrong image, or DOCKER_HOST was kept'
[[ $(<"$fixture/security-args") == 'find-generic-password -a tester -s gascity-factory-claude -w' ]] || fail 'wrong Keychain item'
grep -Fq 'recreates the container' "$fixture/out" || fail 'it does not say what happens to the login'
quiet 'good launch'
up EXISTING=c1 EXISTING_IMAGE="$image" || fail 'a project on the same image was refused'

for arguments in '' test-project "test-project gascity:latest" "test-project ${image}0" "Bad/Project $image" \
    "-p $image" "test-project $image extra"; do
    read -r -a arguments <<<"$arguments"
    refused_early 'usage: '
    [[ ! -e $fixture/docker-args ]] || fail 'Docker was called before the arguments were checked'
done
arguments=(test-project "$image")
for name in ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDE_CODE_OAUTH_TOKEN; do
    for value in '' "$marker"; do refused_early "unset $name before launch" "$name=$value"; done
done
refused_early 'Docker context desktop-linux is not a local Unix socket' ENDPOINT=tcp://example.invalid:2376
refused_early 'the image runs auto-pilot-v1, not haiku-pilot-v1' PROFILE=auto-pilot-v1
refused_early "$image is not a local batch factory image" PROFILE=
refused_early 'project test-project already has a container on another image' EXISTING=c1 EXISTING_IMAGE=sha256:other
refused 'cannot read the Keychain item gascity-factory-claude (account tester)' NO_ITEM=1
refused 'the Keychain item gascity-factory-claude is empty' ITEM=
for item in "sk-ant-""api03-$marker" "$marker $marker" "\$$marker"; do
    refused 'the Keychain item gascity-factory-claude does not hold a token' ITEM="$item"
done
status=0
up COMPOSE_EXIT=17 || status=$?
[[ $status == 2 ]] && grep -Fq 'docker compose up failed (exit 17)' "$fixture/out" || fail 'a failed start was not reported'
quiet 'failed start'
echo 'claude-factory-up passed: one recipient, no trace, and every refusal before the token is used'
