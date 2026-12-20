#!/usr/bin/env bash
# Offline tests for infra/security-audit: fake node, docker, Keychain and launchctl. No model runs.
set -euo pipefail
cd "$(dirname "$0")/../.."
work=$(mktemp -d "${TMPDIR:-/tmp}/gc-security-audit.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

# --- pipeline.sh ------------------------------------------------------------
mkdir -p "$work/bin"
real_node=$(command -v node)
cat > "$work/bin/node" <<EOF
#!/usr/bin/env bash
[[ \$1 == -e ]] && exec "$real_node" "\$@"
EOF
cat >> "$work/bin/node" <<'EOF'
# Fake upstream scripts. Behaviour comes from FAKE_* variables.
script=$(basename "$1"); shift
echo "$script $*" >> "$SECURITY_AUDIT_OUT/calls"
arg() { local want=$1; shift; while (($#)); do [[ $1 == "$want" ]] && { echo "$2"; return; }; shift; done; }
case $script in
  run-agents.cjs)
    if [[ " $* " == *" --self-test "* ]]; then exit "${FAKE_SELFTEST_RC:-0}"; fi
    replies=$(arg --replies "$@"); mkdir -p "$replies"
    [[ -z ${FAKE_AGENT_LOG:-} ]] || echo "$FAKE_AGENT_LOG" > "$replies/run-agents.log"
    exit "${FAKE_AGENTS_RC:-0}" ;;
  plan-units.cjs)
    out=$(arg --out "$@")
    if [[ ${FAKE_PLAN_RC:-0} == 0 ]]; then
        mkdir -p "$out/packets"
        for i in $(seq 1 "${FAKE_PACKETS:-1}"); do echo x > "$out/packets/u00$i.md"; done
    fi
    exit "${FAKE_PLAN_RC:-0}" ;;
  merge-units.cjs)
    out=$(arg --out "$@"); mkdir -p "$out"
    if [[ -n $(arg --verdicts "$@") ]]; then sc=${FAKE_UNIT_CHECK:-'{"checked":1,"missing":0,"outputs_missing":[]}'}
    else sc='{"to_check":1,"packets":1}'; fi
    printf '{"summary":{"units":{"failed":%s},"second_check":%s}}\n' "${FAKE_UNITS_FAILED:-0}" "$sc" > "$out/findings.json"
    check=$(arg --check-packets "$@")
    if [[ -n $check ]]; then mkdir -p "$check"; echo x > "$check/check-001.md"; fi
    exit "${FAKE_MERGE_RC:-0}" ;;
  cross-unit.cjs)
    out=$(arg --out "$@"); check=$(arg --check-packets "$@")
    if [[ -n $(arg --verdicts "$@") ]]; then
        xc='{"checked":1,"missing":0,"outputs_missing":[]}'
        printf '{"summary":{"missing":0,"unanswered":%s},"second_check":%s}\n' "${FAKE_X_UNANSWERED:-0}" "${FAKE_X_CHECK:-$xc}" > "$out/cross-unit.json"
    fi
    if [[ -z $(arg --packets "$@") ]]; then mkdir -p "$out"; echo x > "$out/x001.md"; fi
    if [[ -n $check ]]; then mkdir -p "$check"; echo x > "$check/check-001.md"; fi
    exit 0 ;;
  final-report.cjs)
    printf '{"gaps":%s}\n' "${FAKE_GAPS:-[]}" > "$SECURITY_AUDIT_OUT/final.json"
    exit "${FAKE_FINAL_RC:-0}" ;;
  *) exit 99 ;;
esac
EOF
chmod +x "$work/bin/node"

pipeline() {  # pipeline <case> <mode> [VAR=value ...]
    local case=$1 mode=$2; shift 2
    out="$work/p-$case"; mkdir -p "$out" "$work/repo-$case"
    git -C "$work/repo-$case" init -q && git -C "$work/repo-$case" commit -q --allow-empty -m init
    set +e
    env "$@" PATH="$work/bin:$PATH" SECURITY_AUDIT_OUT="$out" SECURITY_AUDIT_REPO="$work/repo-$case" \
        SECURITY_AUDIT_SKILL_DIR=/skill sh infra/security-audit/pipeline.sh "$mode" test-model > /dev/null 2>&1
    rc=$?
    set -e
}

pipeline ok full
[[ $rc == 0 && ! -e $out/STOPPED ]] || fail "full run rc=$rc"
grep -q 'run-agents.cjs .*--packets .*/plan/packets' "$out/calls" || fail "unit agents not started"
grep -q 'run-agents.cjs .*--packets .*/check ' "$out/calls" || fail "second check not started"
grep -q 'run-agents.cjs .*--retries 0' "$out/calls" || fail "agents may retry"
grep -q 'cross-unit.cjs .*--check-packets' "$out/calls" || fail "cross-unit check not requested"
grep -q 'cross-unit.cjs .*--verdicts .*/x-check-results' "$out/calls" || fail "cross-unit verdicts not merged"

pipeline gaps full FAKE_FINAL_RC=3 FAKE_GAPS='["The variant search did not run: 2 findings need it."]'
[[ $rc == 0 && ! -e $out/INCOMPLETE ]] || fail "report gaps alone should not fail the run, rc=$rc"
pipeline unchecked full FAKE_UNIT_CHECK='{"checked":9,"missing":1,"outputs_missing":[]}'
[[ $rc == 76 ]] && grep -q 'unit review: 1 findings without a verdict' "$out/INCOMPLETE" || fail "missing verdict should fail, rc=$rc"
grep -q 'cross-unit.cjs' "$out/calls" && fail "cross-unit dispatched after missing unit verdicts"
pipeline xunanswered full FAKE_X_UNANSWERED=2
[[ $rc == 76 ]] && grep -q 'cross-unit: 2 items not answered' "$out/INCOMPLETE" || fail "unanswered cross-unit items should fail, rc=$rc"
pipeline mergefail full FAKE_MERGE_RC=3
[[ $rc == 75 ]] && grep -q 'merge exit 3' "$out/STOPPED" || fail "merge failure not stopped, rc=$rc"
[[ $(grep -c 'merge-units.cjs' "$out/calls") == 1 ]] || fail "merged again after a failed merge"
grep -q 'run-agents.cjs .*/check ' "$out/calls" && fail "second check dispatched after a failed merge"
grep -q 'cross-unit.cjs' "$out/calls" && fail "cross-unit dispatched after a failed merge"
pipeline xunchecked full FAKE_X_CHECK='{"checked":0,"missing":0,"outputs_missing":[{"name":"check-001"}]}'
[[ $rc == 76 ]] && grep -q 'cross-unit: 1 check prompts' "$out/INCOMPLETE" || fail "cross-unit check without reply should fail, rc=$rc"
pipeline failedunit full FAKE_UNITS_FAILED=2
[[ $rc == 76 ]] && grep -q '2 units not reviewed' "$out/INCOMPLETE" || fail "failed units should fail, rc=$rc"
pipeline badreport full FAKE_FINAL_RC=2
[[ $rc == 1 ]] || fail "final report failure should fail the run, rc=$rc"
[[ ! -e $out/INCOMPLETE ]] || fail "INCOMPLETE written when every check passed"

pipeline batches full FAKE_PACKETS=6
[[ $(grep -c 'run-agents.cjs .*plan/packets' "$out/calls") == 2 ]] || fail "6 packets should run in 2 batches"
grep -q 'plan/packets .*--only u001 --only u002 --only u003 --only u004$' "$out/calls" || fail "first batch is not 4 prompts"
pipeline stopbatch full FAKE_PACKETS=6 FAKE_AGENTS_RC=3
[[ $rc == 75 && $(grep -c 'run-agents.cjs .*plan/packets' "$out/calls") == 1 ]] || fail "dispatch continued after a failed batch"

pipeline selftest full FAKE_SELFTEST_RC=5
[[ $rc == 75 ]] && grep -q 'self-test exit 5' "$out/STOPPED" || fail "self-test failure not stopped"
grep -q plan-units "$out/calls" && fail "planned after a failed self-test"

pipeline quota full FAKE_AGENTS_RC=3 FAKE_AGENT_LOG='run-agents: u001: API Error: rate limit reached'
[[ $rc == 75 ]] || fail "agent failure rc=$rc"
grep -q 'run-agents exit 3' "$out/STOPPED" || fail "STOPPED lacks the step"
grep -q 'No retry or fallback' "$out/STOPPED" || fail "provider error note missing"
[[ $(grep -c 'run-agents.cjs' "$out/calls") == 2 ]] || fail "continued after a failed step"

pipeline current incremental FAKE_PLAN_RC=10
[[ $rc == 0 ]] || fail "incremental with no stale units rc=$rc"
grep -q 'plan-units.cjs .*--stale-only' "$out/calls" || fail "incremental plan lacks --stale-only"
grep -q 'merge-units.cjs .*--baseline' "$out/calls" || fail "incremental merge lacks --baseline"
grep -q 'run-agents.cjs .*plan/packets' "$out/calls" && fail "reviewed units when every unit is current"

# --- run-audit ----------------------------------------------------------------
git init -q --bare "$work/origin.git"
git clone -q "$work/origin.git" "$work/checkout" 2> /dev/null
git -C "$work/checkout" commit -q --allow-empty -m init
git -C "$work/checkout" push -q origin HEAD:main 2> /dev/null
git -C "$work/checkout" switch -q -c side
git -C "$work/checkout" commit -q --allow-empty -m side
git -C "$work/checkout" tag local-tag
side=$(git -C "$work/checkout" rev-parse side)
mkdir -p "$work/skill/containers" "$work/fakes"
cat > "$work/skill/containers/run.sh" <<'EOF'
#!/bin/sh
# Records which credentials arrive (never the value) and fakes the pipeline result.
out=$2
{ [ -n "${ANTHROPIC_API_KEY:-}" ] && echo api-key; [ -n "${OPENAI_API_KEY:-}" ] && echo openai-key
  [ -n "${CLAUDE_CODE_OAUTH_TOKEN:-}" ] && echo oauth
  echo "engine=$CONTAINER_ENGINE image=$SECURITY_AUDIT_IMAGE"
  echo "env=$SECURITY_AUDIT_ENV"; echo "effort=${SECURITY_AUDIT_EFFORT-unset}"; } > "$out/../env-seen"
git -C "$1" rev-list --all > "$out/../commits-seen"; git -C "$1" for-each-ref > "$out/../refs-seen"
mkdir -p "$out/report"; echo '{"commit":"x"}' > "$out/report/baseline.json"
[ -z "${FAKE_STOPPED:-}" ] || echo stopped > "$out/STOPPED"
exit "${FAKE_RUN_RC:-0}"
EOF
chmod +x "$work/skill/containers/run.sh"
cat > "$work/fakes/docker" <<'EOF'
#!/bin/bash
if [[ "$1 $2" == "context inspect" ]]; then
    [[ $3 == desktop-linux ]] && echo "unix://$HOME/.docker/run/docker.sock" || echo tcp://10.0.0.5:2376
    exit 0
fi
[[ $DOCKER_CONTEXT == desktop-linux ]] || exit 98
echo "$*" >> "$(dirname "$0")/docker.calls"
if [[ $1 == build ]]; then
    while (($#)); do [[ $1 == --iidfile ]] && echo sha256:feedface > "$2"; shift; done; exit 0
fi
[[ "$1 $2 $3" == "image inspect sha256:feedface" ]] && exit 0
if [[ $1 == ps ]]; then [[ $* == *label=gascity.security-audit* ]] && echo "${FAKE_RUNNING:-}"; exit 0; fi
exit 1
EOF
printf '#!/bin/sh\necho read >> "$(dirname "$0")/security.calls"\n[ -n "${FAKE_TOKEN:-}" ] || exit 44\necho "$FAKE_TOKEN"\n' > "$work/fakes/security"
chmod +x "$work/fakes/docker" "$work/fakes/security"

audit() {  # audit <state> [args] -- env vars come from the caller
    set +e
    SECURITY_AUDIT_TEST_PATH="${TEST_PATH:-$work/fakes}" SECURITY_AUDIT_TEST_SKILL_DIR="${TEST_SKILL-$work/skill}" \
        GASCITY_CHECKOUT="$work/checkout" SECURITY_AUDIT_STATE="$1" ANTHROPIC_API_KEY=metered OPENAI_API_KEY=metered \
        CONTAINER_ENGINE=podman DOCKER_CONTEXT=remote \
        bash ${TRACE:+-x} infra/security-audit/run-audit "${@:2}" > "$work/audit.out" 2>&1
    rc=$?
    set -e
}

audit "$work/s1" --full
[[ $rc == 2 ]] && grep -q "no Keychain item" "$work/audit.out" || fail "Keychain miss not refused (rc=$rc)"
[[ ! -e $work/s1/baseline.json ]] || fail "baseline written without a run"

rm -f "$work/fakes/docker.calls"
FAKE_TOKEN=sentinel-7f3a TRACE=1 audit "$work/s2" --full
[[ $rc == 0 ]] || fail "full run rc=$rc: $(cat "$work/audit.out")"
grep -q sentinel-7f3a "$work/audit.out" && fail "token printed under xtrace"
env_seen=$(cat "$work"/s2/runs/*/env-seen)
[[ $env_seen == *oauth* && $env_seen != *api-key* && $env_seen != *openai-key* ]] || fail "credential handling: $env_seen"
[[ $env_seen == *"engine=docker image=sha256:feedface"* ]] || fail "engine or image not pinned: $env_seen"
[[ $env_seen == *"env=CLAUDE_CODE_OAUTH_TOKEN SECURITY_AUDIT_EFFORT"* ]] || fail "container env list: $env_seen"
[[ $env_seen == *effort=unset* ]] || fail "unset effort reached the container: $env_seen"
grep -q "$side" "$work"/s2/runs/*/commits-seen && fail "a local-only branch reached the container"
[[ ! -s $(echo "$work"/s2/runs/*/refs-seen) ]] || fail "refs reached the container: $(cat "$work"/s2/runs/*/refs-seen)"
[[ -f $work/s2/baseline.json && -f $work/s2/last-full-month ]] || fail "baseline not kept after a full run"
[[ ! -e $(echo "$work"/s2/runs/*/repo) ]] || fail "clone not removed"
[[ $(grep -c '^build' "$work/fakes/docker.calls") == 1 ]] || fail "image not built once"
FAKE_TOKEN=tok SECURITY_AUDIT_EFFORT=medium audit "$work/s2" --scheduled
grep -q effort=medium "$(ls -d "$work"/s2/runs/*-incremental-* | tail -1)/env-seen" || fail "effort override not forwarded"
[[ $(grep -c '^build' "$work/fakes/docker.calls") == 1 ]] || fail "recorded image not reused"
grep -q -- '-incremental-' <<< "$(ls "$work/s2/runs")" || fail "scheduled run after a full run this month is not incremental"
rm -f "$work/fakes/security.calls"
SECURITY_AUDIT_DOCKER_CONTEXT=remote FAKE_TOKEN=tok audit "$work/s4" --full
[[ $rc == 2 ]] && grep -q "not the local Docker Desktop engine" "$work/audit.out" || fail "remote context accepted (rc=$rc)"
[[ -z $(ls "$work"/s4/runs/*/env-seen 2>/dev/null) ]] || fail "audit ran on a remote context"
[[ ! -e $work/fakes/security.calls ]] || fail "Keychain read for a remote context"
FAKE_RUNNING=c0ffee FAKE_TOKEN=tok audit "$work/s4" --full
[[ $rc == 2 ]] && grep -q "still running (c0ffee)" "$work/audit.out" || fail "started beside a running audit container (rc=$rc)"
[[ ! -e $work/fakes/security.calls ]] || fail "Keychain read while an audit container runs"

# Two runs in the same second get separate directories (the clock is frozen).
mkdir -p "$work/datefake"
printf '#!/bin/sh\n[ "$1" = +%%Y%%m%%d-%%H%%M%%S ] && { echo 20261219-120000; exit 0; }\nexec /bin/date "$@"\n' > "$work/datefake/date"
chmod +x "$work/datefake/date"
TEST_PATH="$work/datefake:$work/fakes" audit "$work/s7" --full --dry-run; [[ $rc == 0 ]] || fail "dry run rc=$rc"
TEST_PATH="$work/datefake:$work/fakes" audit "$work/s7" --full --dry-run; [[ $rc == 0 ]] || fail "second dry run rc=$rc"
[[ $(find "$work/s7/runs" -maxdepth 1 -name '20261219-120000-*' | wc -l) -eq 2 ]] || fail "clock not frozen"
[[ $(find "$work/s7/runs" -mindepth 1 -maxdepth 1 -type d | wc -l) -eq 2 ]] || fail "run directories collide"

# The pinned skill copy: a failed status check is not a clean copy. A stalled fetch times out.
sha=$(sed -n 's/^SKILL_SHA=//p' infra/security-audit/run-audit)
mkdir -p "$work/s8/skill-$sha/containers" "$work/gitfake"
cp "$work/skill/containers/run.sh" "$work/s8/skill-$sha/containers/"
cat > "$work/gitfake/git" <<EOF
#!/bin/bash
if [[ \$2 == "$work/s8/skill-$sha" ]]; then
    [[ \$3 == rev-parse ]] && { echo $sha; exit 0; }
    [[ \$3 == status ]] && exit 128
fi
if [[ -n \${FAKE_STALL:-} && " \$* " == *" fetch "* ]]; then trap '' TERM; sleep 60; fi
exec "$(command -v git)" "\$@"
EOF
chmod +x "$work/gitfake/git"
TEST_PATH="$work/gitfake:$work/fakes" TEST_SKILL='' FAKE_TOKEN=tok audit "$work/s8" --full
[[ $rc == 2 ]] && grep -q "cannot read the skill copy status" "$work/audit.out" || fail "failed skill status accepted (rc=$rc)"
[[ ! -e $work/fakes/security.calls ]] || fail "Keychain read with an unchecked skill copy"
SECONDS=0
SECURITY_AUDIT_TEST_GIT_TIMEOUT=2 SECURITY_AUDIT_TEST_GIT_KILL=2 TEST_PATH="$work/gitfake:$work/fakes" FAKE_STALL=1 FAKE_TOKEN=tok audit "$work/s9" --full
((SECONDS < 20)) || fail "a fetch that ignores TERM was not killed (${SECONDS}s)"
[[ $rc == 2 ]] && grep -q "failed or timed out" "$work/audit.out" || fail "stalled fetch not bounded (rc=$rc)"

mkdir -p "$work/s3"; echo old > "$work/s3/baseline.json"
FAKE_TOKEN=tok FAKE_STOPPED=1 FAKE_RUN_RC=75 audit "$work/s3" --incremental
[[ $rc == 75 && $(cat "$work/s3/baseline.json") == old ]] || fail "stopped run changed the baseline (rc=$rc)"

mkdir -p "$work/s5"
lockf -k -t 0 "$work/s5/.lock" sleep 5 &
sleep 0.5
FAKE_TOKEN=tok audit "$work/s5" --full
[[ $rc == 75 ]] && grep -q 'already locked' "$work/audit.out" || fail "concurrent run not refused (rc=$rc)"
wait
FAKE_TOKEN=tok audit "$work/s5" --full
[[ $rc == 0 ]] || fail "lock not free after the holder exited (rc=$rc)"
mkdir -p "$work/s6/baseline.json"
FAKE_TOKEN=tok audit "$work/s6" --full
[[ $rc == 1 && ! -e $work/s6/last-full-month ]] || fail "directory at the baseline path accepted (rc=$rc)"

# --- install-schedule -----------------------------------------------------------
home="$work/test home"
mkdir -p "$home" "$work/lbin" "$work/src"
cat > "$work/lbin/launchctl" <<'EOF'
#!/bin/sh
echo "$@" >> "$HOME/launchctl.calls"
case $1 in
    print) test -f "$HOME/loaded" ;;
    bootstrap) test -z "${FAIL_BOOTSTRAP:-}" && touch "$HOME/loaded" ;;
    bootout) rm -f "$HOME/loaded" ;;
    *) exit 1 ;;
esac
EOF
chmod +x "$work/lbin/launchctl"
cp infra/security-audit/install-schedule "$work/src/"
schedule() {
    HOME="$home" PATH="$work/lbin:$PATH" GASCITY_CHECKOUT="$work/a&b" SECURITY_AUDIT_MODEL=m1 \
        "$work/src/install-schedule" "$@" > /dev/null
}
# A launcher reads its sibling pipeline late, just as run-audit does after fetching Git.
printf '#!/bin/bash\necho "v1 $1 $(cat "$(dirname "$0")/pipeline.sh")"\n' > "$work/src/run-audit"
echo v1 > "$work/src/pipeline.sh"
schedule
plist="$home/Library/LaunchAgents/com.gascity.security-audit.plist"
launcher="$home/.local/state/security-audit/bin/run-audit"
grep -Fq "$launcher" "$plist" || fail "plist does not point at the installed copy"
[[ -f $home/loaded && $("$launcher" --scheduled) == 'v1 --scheduled v1' ]] || fail "job not installed"
grep -q "<key>GASCITY_CHECKOUT</key><string>$work/a&amp;b</string>" "$plist" || fail "checkout path not persisted"
grep -q "<key>SECURITY_AUDIT_STATE</key>" "$plist" || fail "state path not persisted"
grep -q "<key>SECURITY_AUDIT_MODEL</key><string>m1</string>" "$plist" || fail "model override not persisted"
grep -q "SECURITY_AUDIT_DOCKER_CONTEXT" "$plist" && fail "unset override persisted"
cp "$launcher" "$work/previous"
cp "$plist" "$work/previous.plist"
: > "$home/launchctl.calls"
printf '#!/bin/bash\necho "v2 $1 $(cat "$(dirname "$0")/pipeline.sh")"\n' > "$work/src/run-audit"
rm "$work/src/pipeline.sh"
if schedule 2>/dev/null; then fail "incomplete release installed"; fi
[[ $("$launcher" --scheduled) == 'v1 --scheduled v1' ]] || fail "failed refresh exposed mixed scripts"
echo v2 > "$work/src/pipeline.sh"
FAIL_BOOTSTRAP=1 schedule || fail "refresh tried to bootstrap a loaded job"
[[ $("$launcher" --scheduled) == 'v2 --scheduled v2' ]] || fail "refresh did not publish both scripts"
[[ $("$work/previous" --scheduled) == 'v1 --scheduled v1' ]] || fail "refresh changed a previous release"
if SECURITY_AUDIT_EFFORT=medium schedule 2>/dev/null; then fail "silently changed a loaded job"; fi
cmp -s "$plist" "$work/previous.plist" || fail "refresh changed the loaded plist"
grep -Eq '^(bootout|bootstrap) ' "$home/launchctl.calls" && fail "refresh interrupted registration"
[[ -f $home/loaded ]] || fail "refresh left the job unloaded"
lockf -k -t 0 "$home/Library/LaunchAgents/.com.gascity.security-audit.lock" \
    env HOME="$home" PATH="$work/lbin:$PATH" "$work/src/install-schedule" --uninstall 2>/dev/null \
    && fail "uninstall raced an installer"
[[ -f $home/loaded ]] || fail "concurrent uninstall removed the job"
rm "$home/loaded"
if FAIL_BOOTSTRAP=1 schedule 2>/dev/null; then fail "failed registration reported success"; fi
schedule
[[ -f $home/loaded ]] || fail "unloaded job not restored"
schedule --uninstall
[[ ! -e $plist && ! -e $home/loaded ]] || fail "uninstall left the job installed"

echo "security-audit-unit: ok"
