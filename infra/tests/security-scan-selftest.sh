#!/usr/bin/env bash
# Proves infra/tests/security-scan.sh fails closed. In a throwaway clone of
# HEAD it commits one planted problem per scanner, then expects `all` to fail
# and name every scanner. Nothing planted leaves the temp directory.
set -euo pipefail

root=$(git rev-parse --show-toplevel)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/security-selftest.XXXXXXXX")
trap 'rm -rf "$tmp"' EXIT
repo=$tmp/repo
git clone -q --no-local "$root" "$repo"
cd "$repo"

rand() { LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c "$1" || true; }

# ShellCheck problem: unquoted variable in rm -rf (SC2115)
printf '#!/usr/bin/env bash\nx=$1\nrm -rf $x/*\n' > infra/tests/zz-selftest.sh
# gitleaks: a GitHub token, and a non-UUID session_key the allowlist must not hide
printf 'GITHUB_TOKEN=ghp_%s\n' "$(rand 36)" > infra/zz-selftest.env
printf '{"session_key": "%s"}\n' "$(rand 40)" > infra/tests/zz-selftest.json
# trivy: Dockerfile running as root (DS-0002, HIGH)
printf 'FROM alpine:3.20\nUSER root\n' > infra/zz-selftest.Dockerfile
# semgrep: exec() under infra/tests, which default ignores would skip
printf 'import sys\nexec(sys.argv[1])\n' > infra/tests/zz_selftest.py
# zizmor: pull_request_target with template injection
mkdir -p .github/workflows
printf '%s\n' 'on: pull_request_target' 'permissions: {}' 'jobs:' '  x:' '    runs-on: ubuntu-latest' \
  '    steps:' '      - run: echo "${{ github.event.pull_request.title }}"' > .github/workflows/zz-selftest.yml
# compose: privileged service with the host network
mkdir -p infra/zz-selftest
printf 'services:\n  x:\n    image: alpine\n    privileged: true\n    network_mode: host\n' > infra/zz-selftest/compose.yaml

git add -A
git -c user.name=selftest -c user.email=selftest@invalid -c commit.gpgsign=false commit -qm 'planted problems'

rc=0
bash infra/tests/security-scan.sh all > "$tmp/log" 2>&1 || rc=$?
fail() { echo "selftest: $*" >&2; sed 's/^/  | /' "$tmp/log" >&2; exit 1; }
((rc != 0)) || fail "scan passed on planted problems"
grep -Fxq 'failed: shellcheck gitleaks trivy semgrep zizmor compose' "$tmp/log" ||
  fail "not every scanner failed"
leaks=$(sed -n 's/.*leaks found: \([0-9][0-9]*\).*/\1/p' "$tmp/log")
((${leaks:-0} >= 2)) || fail "gitleaks found ${leaks:-0} planted secrets, expected 2"
grep -q 'privileged: true' "$tmp/log" && grep -q 'network_mode: host' "$tmp/log" ||
  fail "compose policy missed a planted violation"
echo "selftest: every scanner failed on its planted problem"
