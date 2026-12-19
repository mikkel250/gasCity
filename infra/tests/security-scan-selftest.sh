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

rand() { LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c "$1" || true; }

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
# Gitleaks: a GitHub token, and a non-UUID session_key the allowlist must not hide.
printf 'GITHUB_TOKEN=ghp_%s\n' "$(rand 36)" > infra/zz-selftest.env
printf '{"session_key": "%s"}\n' "$(rand 40)" > infra/tests/zz-selftest.json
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
printf 'services:\n  city:\n    network_mode: ${ZZ_NET:-host}\n' > infra/zz-selftest/compose.interp.yaml
printf 'volumes:\n  city-data:\n    driver_opts: {type: none, o: bind, device: /}\n' > infra/zz-selftest/compose.bindvol.yaml

git add -A
git commit -qm 'planted problems'

rc=0
bash infra/tests/security-scan.sh all > "$tmp/log" 2>&1 || rc=$?
fail() { echo "selftest: $*" >&2; sed 's/^/  | /' "$tmp/log" >&2; exit 1; }
expect() { grep -Eq -- "$2" "$tmp/log" || fail "$1 did not report: $2"; }

((rc != 0)) || fail "scan passed on planted problems"
scanners=$(sed -n 's/^SCANNERS=(\(.*\))$/\1/p' infra/tests/security-scan.sh)
[[ -n $scanners ]] || fail "cannot read SCANNERS from security-scan.sh"
grep -Fxq "failed: $scanners" "$tmp/log" || fail "not every scanner failed ($scanners)"

expect shellcheck 'infra/tests/zz-selftest\.sh:3:[0-9]+: warning: .*\[SC2115\]'
expect gitleaks 'File: +infra/zz-selftest\.env'
expect gitleaks 'File: +infra/tests/zz-selftest\.json'
expect gitleaks 'File: +infra/zz-merge\.txt'
expect trivy 'HIGH infra/zz-selftest\.Dockerfile DS-0002'
expect semgrep 'infra/tests/zz_selftest\.py:2 .*exec-detected'
expect zizmor 'zz-selftest\.yml'
expect compose 'compose\.priv\.yaml service city: privileged: True'
expect compose 'compose\.priv\.yaml service city: network_mode: host'
expect compose 'compose\.reset\.yaml service city: missing cap_drop'
expect compose 'compose\.reset\.yaml service city: missing security_opt no-new-privileges'
expect compose 'compose\.interp\.yaml service city: network_mode: host'
expect compose 'compose\.bindvol\.yaml volume city-data: volume driver_opts'
echo "selftest: every scanner failed on its planted problem"
