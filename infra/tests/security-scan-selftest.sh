#!/usr/bin/env bash
# Proves infra/tests/security-scan.sh fails closed. In a throwaway clone of
# HEAD it commits planted problems, runs `all`, and requires every scanner to
# fail and to name the planted file. A scanner that fails for another reason
# (network, parse error) does not satisfy the test. Nothing planted leaves the
# temp directory.
set -euo pipefail

root=$(git rev-parse --show-toplevel)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/security-selftest.XXXXXXXX")
trap 'rm -rf "$tmp" || true' EXIT
repo=$tmp/repo
git clone -q --no-local "$root" "$repo"
cd "$repo"
git config user.name selftest; git config user.email selftest@invalid; git config commit.gpgsign false
git config gc.auto 0; git config maintenance.auto false
# CI checks out a detached HEAD; work on a branch so the merge below has one.
git switch -q -c zz-selftest

# rand <length> [alphabet]
rand() { LC_ALL=C tr -dc "${2:-A-Za-z0-9}" </dev/urandom | head -c "$1" || true; }

# Gitleaks: a token added only while resolving a merge conflict.
git switch -q -c zz-side
echo side > infra/zz-merge.txt; git add infra/zz-merge.txt; git commit -qm side
git switch -q zz-selftest
echo main > infra/zz-merge.txt; git add infra/zz-merge.txt; git commit -qm main
git merge -q zz-side >/dev/null 2>&1 || true
printf 'GITHUB_TOKEN=ghp_%s\n' "$(rand 36)" > infra/zz-merge.txt
git add infra/zz-merge.txt; git commit -q --no-edit

# ShellCheck problem: unquoted variable in rm -rf (SC2115).
printf '#!/usr/bin/env bash\nx=$1\nrm -rf $x/*\n' > infra/tests/zz-selftest.sh
# The same problem in each hash-pinned file, which its exclusions don't cover.
pinned=(infra/pilot-workflow/pilot-run infra/option-c/verification.sh
  infra/tests/cursor-agent-pilot-fixture)
for f in "${pinned[@]}"; do
  # shellcheck disable=SC2016 # planted code, not expanded here
  printf 'zz_selftest() { local d=$1; rm -rf $d/*; }\n' >> "$f"
done
# Gitleaks: a GitHub token, and a non-UUID session_key the allowlist must not hide.
# Gitleaks' generic rule skips a value that contains a common short word, which
# about 1% of random alphanumeric keys do. This alphabet spells almost none.
printf 'GITHUB_TOKEN=ghp_%s\n' "$(rand 36)" > infra/zz-selftest.env
printf '{"session_key": "%s"}\n' "$(rand 40 BCFGHJKQVWXZ0-9)" > infra/tests/zz-selftest.json
# Trivy: Dockerfile running as root (DS-0002, HIGH).
printf 'FROM alpine:3.20\nUSER root\n' > infra/zz-selftest.Dockerfile
# Semgrep: exec() under infra/tests, which default ignores would skip.
printf 'import sys\nexec(sys.argv[1])\n' > infra/tests/zz_selftest.py
# zizmor: pull_request_target with template injection.
printf '%s\n' 'on: pull_request_target' 'permissions: {}' 'jobs:' '  x:' '    runs-on: ubuntu-latest' \
  '    steps:' '      - run: echo "${{ github.event.pull_request.title }}"' > .github/workflows/zz-selftest.yml
# Compose: each overlay applies over compose.yaml and must be caught after rendering.
mkdir -p infra/zz-selftest
printf 'services:\n  city:\n    privileged: true\n    network_mode: host\n' > infra/zz-selftest/compose.priv.yaml
printf 'services:\n  city:\n    cap_drop: !reset []\n    security_opt: !reset []\n' > infra/zz-selftest/compose.reset.yaml
printf 'services:\n  city:\n    network_mode: ${ZZ_NET:-none}\n' > infra/zz-selftest/compose.interp.yaml
printf 'services:\n  city:\n    privileged: ${ZZ_PRIV:-false}\n' > infra/zz-selftest/compose.privinterp.yaml
printf 'services:\n  dbg:\n    image: x\n    profiles: [debug]\n    privileged: true\n' > infra/zz-selftest/compose.profile.yaml
# Only the login overlay may set an environment, and it may not hold or default the value. Neither value may be printed.
printf 'services:\n  city:\n    environment: {CLAUDE_CODE_OAUTH_TOKEN: zz-login-value}\n' > infra/zz-selftest/compose.env.yaml
sed 's/CLAUDE_CODE_OAUTH_TOKEN:?[^}]*/CLAUDE_CODE_OAUTH_TOKEN:-zz-login-value/' infra/compose-claude-login.yaml > "$tmp/login"
cp "$tmp/login" infra/compose-claude-login.yaml
# Changes to existing stacks that only the rendered-config snapshot can see.
printf '      network: host\n' >> infra/compose-bootstrap.yaml
grep -v 'network_mode: none' infra/operator/compose-staging.yaml > "$tmp/staging" && cp "$tmp/staging" infra/operator/compose-staging.yaml
# Changes only the live render (no -p, no variables) can see: the project
# name, the default image, and a dropped ${VAR:?} requirement.
zeros=$(printf '0%.0s' {1..64})
sed -e 's/^name: .*/name: zz-selftest-renamed/' \
  -e "s/GASCITY_FACTORY_IMAGE:-sha256:[0-9a-f]*/GASCITY_FACTORY_IMAGE:-sha256:$zeros/" compose.yaml > "$tmp/compose"
cp "$tmp/compose" compose.yaml
# The qualified overlay still requires its image. Only a render with the
# input supplied and no -p can see this project rename.
printf '\nname: changed-project\n' >> infra/compose-qualified.yaml
sed 's/OPTION_C_IMAGE:?[^}]*/OPTION_C_IMAGE:-zz-unpinned/' infra/option-c/rehearsal-compose.yaml > "$tmp/option-c"
cp "$tmp/option-c" infra/option-c/rehearsal-compose.yaml
printf 'volumes:\n  city-data:\n    driver_opts: {type: none, o: bind, device: /}\n' > infra/zz-selftest/compose.bindvol.yaml
printf '%s\n' 'services:' '  city:' '    volumes_from: ["container:donor"]' '    security_opt: ["seccomp=/x.json"]' \
  '    ports: ["8372:8372"]' '    secrets: [s]' 'secrets:' '  s: {file: ./x}' > infra/zz-selftest/compose.extra.yaml

git add -A
git commit -qm 'planted problems'

rc=0
bash infra/tests/security-scan.sh all > "$tmp/log" 2>&1 || rc=$?
fail() { echo "selftest: $*" >&2; sed 's/^/  | /' "$tmp/log" >&2; exit 1; }
# expect <scanner> <regex>: the regex must appear in that scanner's section.
expect() {
  grep -Eq -- "$2" < <(awk -v s="== $1" '$0 == s {f=1; next} /^== / {f=0} f' "$tmp/log") ||
    fail "$1 did not report: $2"
}

((rc != 0)) || fail "scan passed on planted problems"
scanners=$(sed -n 's/^SCANNERS=(\(.*\))$/\1/p' infra/tests/security-scan.sh)
[[ -n $scanners ]] || fail "cannot read SCANNERS from security-scan.sh"
grep -Fxq "failed: $scanners" "$tmp/log" || fail "not every scanner failed ($scanners)"

expect shellcheck 'infra/tests/zz-selftest\.sh:3:[0-9]+: warning: .*\[SC2115\]'
expect shellcheck '^shellcheck: [0-9]+ files \+ 3 hash-pinned$'
for f in "${pinned[@]}"; do
  expect shellcheck "^${f//./\\.}:[0-9]+:[0-9]+: warning: .*\\[SC2115\\]"
done
expect gitleaks 'File: +infra/zz-selftest\.env'
expect gitleaks 'File: +infra/tests/zz-selftest\.json'
expect gitleaks 'File: +infra/zz-merge\.txt'
expect trivy 'HIGH infra/zz-selftest\.Dockerfile DS-0002'
expect semgrep 'infra/tests/zz_selftest\.py:2 .*exec-detected'
expect zizmor 'template-injection'
expect zizmor 'dangerous-triggers'
expect compose 'compose\.priv\.yaml service city: unreviewed key privileged'
expect compose 'compose\.priv\.yaml service city: network_mode: host'
expect compose 'compose\.reset\.yaml service city: missing cap_drop'
expect compose 'compose\.reset\.yaml service city: missing security_opt no-new-privileges'
expect compose 'compose\.interp\.yaml service city: network_mode: policy-sentinel'
expect compose 'failed to render compose\.yaml \+ infra/zz-selftest/compose\.privinterp\.yaml'
expect compose 'compose\.profile\.yaml service dbg: unreviewed key privileged'
expect compose 'compose\.env\.yaml service city: unreviewed key environment'
expect compose 'live: .*compose-claude-login\.yaml service city: environment must be CLAUDE_CODE_OAUTH_TOKEN alone'
expect compose '^\+ +"CLAUDE_CODE_OAUTH_TOKEN": "<redacted>"'
if grep -Fq zz-login-value "$tmp/log"; then sed -i.bak 's/zz-login-value/[planted login]/' "$tmp/log"; fail 'the scan printed a login'; fi
expect compose 'rendered config differs'
expect compose '^-.*"network_mode": "none"'
expect compose '^\+.*"network": "host"'
expect compose 'compose\.bindvol\.yaml volume city-data: unreviewed key driver_opts'
expect compose 'compose\.extra\.yaml service city: unreviewed key volumes_from'
expect compose 'compose\.extra\.yaml service city: security_opt seccomp:/x\.json not allowed'
expect compose 'compose\.extra\.yaml service city: unreviewed key ports'
expect compose 'compose\.extra\.yaml service city: unreviewed key secrets'
expect compose 'compose\.extra\.yaml: unreviewed key secrets'
expect compose '^\+ +"name": "zz-selftest-renamed"'
expect compose "^\\+ +\"image\": \"sha256:$zeros\""
expect compose '^\+ +"name": "changed-project"'
expect compose '^\+ +"name": "changed-project_city-data"'
expect compose '^\+ +"name": "changed-project_city-home"'
expect compose '^- +"__render_error__": ".*required variable OPTION_C_IMAGE is missing'
echo "selftest: every scanner failed on its planted problem"

# Another input in place of the login: what the caller gives as the image would reach the workers as their login.
git clone -q --no-local "$root" "$tmp/other-input"
(
  cd "$tmp/other-input"
  sed 's/\(\${CLAUDE_CODE_OAUTH_TOKEN:?[^}]*}\)/${GASCITY_FACTORY_IMAGE:-\1}/' infra/compose-claude-login.yaml > "$tmp/login"
  cp "$tmp/login" infra/compose-claude-login.yaml
)
rc=0
(cd "$tmp/other-input" && bash infra/tests/security-scan.sh compose) > "$tmp/log" 2>&1 || rc=$?
((rc != 0)) || fail 'compose accepted another input as the login'
for stack in 'compose-policy: compose' 'compose-policy: live with inputs: compose'; do
  grep -Eq "^$stack.*compose-claude-login\.yaml service city: environment must be CLAUDE_CODE_OAUTH_TOKEN alone" "$tmp/log" ||
    fail "not refused as the login: $stack"
done
echo "selftest: another input cannot pass for the login"

# Coverage floors: a scan that covers too little must fail even when it finds
# nothing. Each check below feeds one floor an undersized input.
# floor <name> <regex> <command...>: the command must exit nonzero and print the regex.
floor() {
  local name=$1 re=$2 rc=0; shift 2
  "$@" > "$tmp/log" 2>&1 || rc=$?
  ((rc != 0)) || fail "$name floor passed an undersized scan"
  grep -Eq -- "$re" "$tmp/log" || fail "$name floor did not report: $re"
}
report() { python3 -I infra/tests/scan-report.py "$1" <<<"$2"; }
semgrep_json() {
  python3 -I -c 'import json,sys; n,d=int(sys.argv[1]),sys.argv[2]
print(json.dumps({"paths":{"scanned":[f"/r/{d}/f{i}.py" for i in range(n)]},"results":[],"errors":[]}))' "$@"
}
floor trivy 'expected at least [0-9]+ targets' report trivy '{"Results":[{"Target":"go.mod"}]}'
floor semgrep 'expected at least [0-9]+ files' report semgrep "$(semgrep_json 3 infra/tests)"
floor semgrep 'infra/tests was not scanned' report semgrep "$(semgrep_json 200 infra)"

# ShellCheck: delete every shell file but the scanner itself from the work tree.
git reset -q --hard
while IFS= read -r -d '' f; do
  [[ $f == infra/tests/security-scan.sh ]] && continue
  if [[ $f == *.sh ]] || grep -Eq '^#!.*[/ ](ba)?sh([[:space:]]|$)' < <(head -n1 -- "$f"); then rm -f -- "$f"; fi
done < <(git ls-files -z)
floor shellcheck '^shellcheck: only [0-9]+ files found' bash infra/tests/security-scan.sh shellcheck
git checkout -q -- .

# Gitleaks: a repository with no commits, and a shallow clone.
empty=$tmp/empty
git init -q "$empty"
mkdir -p "$empty/infra/tests"
cp infra/tests/security-scan.sh infra/tests/scanners.Dockerfile "$empty/infra/tests/"
cp .gitleaks.toml "$empty/"
floor gitleaks '^gitleaks: scanned no commits$' bash -c 'cd "$1" && bash infra/tests/security-scan.sh gitleaks' _ "$empty"
git clone -q --depth 1 "file://$repo" "$tmp/shallow"
floor gitleaks '^gitleaks: shallow clone' bash -c 'cd "$1" && bash infra/tests/security-scan.sh gitleaks' _ "$tmp/shallow"
echo "selftest: every coverage floor failed on an undersized scan"
