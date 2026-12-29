#!/usr/bin/env bash
# The contract of infra/operator/claude-factory-up, with stand-ins for Docker and the Keychain. No real credential:
# the token must reach the one `docker compose up` and nothing else, and every refusal must come before it is read.
# lane-b-batch installed-login runs the same script against real Compose and Gas City.
set -euo pipefail
cd "$(dirname "$0")/../.."
root=$(pwd -P)
fixture=$(cd "$(mktemp -d)" && pwd -P)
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
    *' --mount '*) sh "$FIXTURE/witness" probe; printf '%s\n' "$@" > "$FIXTURE/probe-args"
        [ -z "${PROBE_FAILS-}" ] || exit 1
        # The probe itself, on a directory in place of the volume.
        while [ "$1" != -I ]; do shift; done
        exec python3 -I -c "$3" "$FIXTURE/volume" ;;
    *' run '*) sh "$FIXTURE/witness" run; [ -n "${PROFILE-haiku-pilot-v1}" ] || exit 1
        printf '{"name": "%s"}\n' "${PROFILE-haiku-pilot-v1}" ;;
    *' ps '*) sh "$FIXTURE/witness" ps; printf '%s\n' "$@" > "$FIXTURE/ps-args"
        [ -z "${PS_FAILS-}" ] || exit 1
        echo "${EXISTING-}" ;;
    *' volume ls '*) sh "$FIXTURE/witness" volumes; [ -z "${VOLUMES_FAIL-}" ] || exit 1
        printf 'other-project_city-data\ntest-project_city-data-old\nx-test-project_city-home\n'
        for name in ${VOLUMES-}; do echo "$name"; done ;;
    *' container inspect '*) sh "$FIXTURE/witness" inspect; echo "$EXISTING_IMAGE"
        [ -z "${INSPECT_FAILS-}" ] || exit 1 ;;
    *' compose '*) sh "$FIXTURE/witness" compose
        [ "$CLAUDE_CODE_OAUTH_TOKEN" = "$MARKER" ] || exit 3
        printf '%s\n' "$@" > "$FIXTURE/compose-args"
        echo "$GASCITY_FACTORY_IMAGE ${DOCKER_HOST-no-host} ${DOCKER_CLI_HINTS-hints}" > "$FIXTURE/compose-environment"
        exit "${COMPOSE_EXIT-0}" ;;
    *) exit 9 ;;
esac
SH
chmod +x "$fixture"/{docker,security,jq}

# up [NAME=VALUE...]: run the script on $arguments, traced, as someone hunting a fault might.
arguments=(test-project "$image")
up() {
    rm -f "$fixture"/{received,security-args,docker-args,ps-args,probe-args,compose-args,compose-environment}
    env -i PATH="$fixture:$PATH" HOME="$fixture" TMPDIR="$fixture" USER=tester FIXTURE="$fixture" MARKER="$marker" "$@" \
        bash -x infra/operator/claude-factory-up ${arguments[@]+"${arguments[@]}"} > "$fixture/out" 2>&1
}
quiet() {
    ! grep -RlF "$marker" "$fixture" >/dev/null 2>&1 || fail "$1: the token was printed, saved or put on a command line"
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
[[ $(<"$fixture/compose-environment") == "$image no-host false" ]] || fail 'wrong image, or DOCKER_HOST or hints were kept'
printf '%s\n' --context desktop-linux ps -aq --filter label=com.docker.compose.project=test-project \
    --filter label=com.docker.compose.service=city > "$fixture/expected"
diff "$fixture/expected" "$fixture/ps-args"
[[ ! -e $fixture/probe-args ]] || fail 'it read a volume that does not exist'
[[ $(<"$fixture/security-args") == 'find-generic-password -a tester -s gascity-factory-claude -w' ]] || fail 'wrong Keychain item'
grep -Fq 'recreates the container' "$fixture/out" || fail 'it does not say what happens to the login'
grep -Fxq '    docker --context desktop-linux compose -p test-project down' "$fixture/out" ||
    fail 'it does not say how to recover from a plain docker compose up'
quiet 'good launch'
both='test-project_city-data test-project_city-home'

# Existing volumes, with a container or without one, as `down` leaves them. The probe has no network, no capability
# and no write access.
volume=$fixture/volume
mkdir -p "$volume/city"
cp infra/pilot-profile/v2/haiku/city.toml "$volume/city/"
up VOLUMES="$both" || fail "a Haiku factory's own volumes were refused after down"
printf '%s\n' --context desktop-linux run --rm --pull never --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges:true \
    --mount type=volume,source=test-project_city-data,target=/factory,volume-nocopy,readonly \
    --entrypoint python3 "$image" -I -c > "$fixture/expected"
diff "$fixture/expected" <(head -n "$(wc -l < "$fixture/expected")" "$fixture/probe-args")
[[ $(tail -n 1 "$fixture/probe-args") == /factory && $(<"$fixture/received") == compose ]] || fail 'wrong probe'
up EXISTING=c1 EXISTING_IMAGE="$image" VOLUMES="$both" || fail 'a project on the same image was refused'
[[ -e $fixture/probe-args ]] || fail 'a container on this image was taken as proof of whose the volumes are'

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
refused_early 'cannot inspect container c1' EXISTING=c1 EXISTING_IMAGE="$image" VOLUMES="$both" INSPECT_FAILS=1
refused_early 'cannot list the containers of this project' PS_FAILS=1
refused_early 'cannot list the Docker volumes' VOLUMES_FAIL=1
for one in $both; do
    refused_early "project test-project has only one of its two volumes, $one" VOLUMES="$one"
    refused_early "project test-project has only one of its two volumes, $one" VOLUMES="$one" EXISTING=c1 EXISTING_IMAGE="$image"
done
refused_early 'cannot read the volume test-project_city-data' VOLUMES="$both" PROBE_FAILS=1
foreign() {  # Also beside a container on this image that was created and never started.
    refused_early 'the volumes of project test-project are not from a Haiku factory' VOLUMES="$both"
    refused_early 'the volumes of project test-project are not from a Haiku factory' VOLUMES="$both" \
        EXISTING=c1 EXISTING_IMAGE="$image"
}
for other in infra/pilot-profile/v2/auto/city.toml city/city.toml; do
    { cat "$other"; echo '# not /opt/factory/pilot-workflow/claude-guard'; } > "$volume/city/city.toml"
    foreign
done
echo 'not TOML' > "$volume/city/city.toml"
refused_early 'cannot read the volume test-project_city-data' VOLUMES="$both"
# A link leads out of the volume, to the image's own city.
ln -sf "$root/infra/pilot-profile/v2/haiku/city.toml" "$volume/city/city.toml"
foreign
rm "$volume/city/city.toml"
foreign  # Something is there, but nothing says whose.
rmdir "$volume/city"
foreign  # Empty data says nothing about the home volume beside it.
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
