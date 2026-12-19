#!/usr/bin/env bash
# Deterministic security scans for this repo, run locally and in CI
# (.github/workflows/security.yml). Each scanner runs from an image pinned in
# infra/tests/scanners.Dockerfile.
#
#   infra/tests/security-scan.sh [shellcheck|gitleaks|trivy|semgrep|zizmor|compose|all]
#
# Exits nonzero if any selected scanner fails or finds something. A scanner
# that scanned nothing counts as a failure, not a pass. With GH_TOKEN set,
# zizmor also runs its online audits. infra/tests/security-scan-selftest.sh
# proves each scanner fails on a planted problem.
set -euo pipefail

SCANNERS=(shellcheck gitleaks trivy semgrep zizmor compose)

root=$(git rev-parse --show-toplevel)
cd "$root"
# Mount the repo and the Git common dir at their own paths, so Git works in
# linked worktrees too.
common=$(cd "$(git rev-parse --git-common-dir)" && pwd)

image() {
  local ref
  ref=$(sed -n "s/^FROM \([^ ]*@sha256:[0-9a-f]\{64\}\) AS $1\$/\1/p" infra/tests/scanners.Dockerfile)
  [[ -n $ref ]] || { echo "no pinned image for $1 in infra/tests/scanners.Dockerfile" >&2; return 1; }
  printf '%s\n' "$ref"
}

limit=()
command -v timeout >/dev/null && limit=(timeout -k 10 900)
run() {
  local img
  img=$(image "$1"); shift
  ${limit[@]+"${limit[@]}"} docker run --rm -v "$root:$root:ro" -v "$common:$common:ro" -w "$root" \
    ${DOCKER_ARGS[@]+"${DOCKER_ARGS[@]}"} "$img" "$@"
}
DOCKER_ARGS=()

# Shell scripts: *.sh plus extensionless files with a sh/bash shebang.
# docs/ holds captured evidence, not code.
shell_files() {
  git ls-files -z | while IFS= read -r -d '' f; do
    [[ $f == docs/* || ! -f $f ]] && continue
    if [[ $f == *.sh ]] || grep -Eq '^#!.*[/ ](ba)?sh([[:space:]]|$)' < <(head -n1 -- "$f"); then
      printf '%s\n' "$f"
    fi
  done
}

scan_shellcheck() {
  local files=() f rc=0
  while IFS= read -r f; do [[ $f == infra/experimental/cursor-guard ]] || files+=("$f"); done < <(shell_files)
  ((${#files[@]} > 20)) || { echo "shellcheck: only ${#files[@]} files found" >&2; return 1; }
  echo "shellcheck: ${#files[@]} files + cursor-guard"
  # `all` calls this under ||, which disables set -e, so track each status.
  run shellcheck -S warning -x -f gcc "${files[@]}" || rc=1
  # cursor-guard expands each signal name into its trap on purpose (SC2064).
  # It is a gate-contract file, so it is excluded here rather than edited.
  run shellcheck -S warning -e SC2064 -f gcc infra/experimental/cursor-guard || rc=1
  return "$rc"
}

scan_gitleaks() {
  local log n want
  [[ $(git rev-parse --is-shallow-repository) == false ]] || {
    echo "gitleaks: shallow clone; fetch full history first" >&2; return 1; }
  log=$(run gitleaks git "$root" --log-opts=--all --redact --no-banner --no-color \
    --config "$root/.gitleaks.toml" 2>&1) || { printf '%s\n' "$log" >&2; return 1; }
  printf '%s\n' "$log"
  n=$(sed -n 's/.* \([0-9][0-9]*\) commits scanned.*/\1/p' <<<"$log")
  want=$(git rev-list --all --no-merges --count -- .)  # empty commits have nothing to scan
  ((${n:-0} == want)) || { echo "gitleaks: scanned ${n:-0} of $want non-empty commits" >&2; return 1; }
}

scan_trivy() {
  local out rc=0
  out=$(run trivy fs --quiet --scanners vuln,misconfig,secret --severity HIGH,CRITICAL \
    --ignorefile .trivyignore.yaml --exit-code 1 --format json "$root") || rc=$?
  python3 -I -c '
import json, sys
d = json.loads(sys.stdin.read())
targets = d.get("Results") or []
bad = [(r["Target"], x.get("VulnerabilityID") or x.get("ID") or x.get("RuleID"), x.get("Severity"), x.get("Title", ""))
       for r in targets for k in ("Vulnerabilities", "Misconfigurations", "Secrets") for x in r.get(k) or []
       if x.get("Status", "FAIL") == "FAIL"]
print(f"trivy: {len(targets)} targets, {len(bad)} HIGH/CRITICAL findings")
for b in bad: print("  %s %s %s %s" % b)
sys.exit(1 if len(targets) < 5 or bad else 0)' <<<"$out" || return 1
  return "$rc"
}

scan_semgrep() {
  # --config auto picks registry rules for the languages present and requires
  # metrics. .semgrepignore replaces Semgrep's default ignores, which skip
  # test directories.
  local out rc=0 DOCKER_ARGS=(-e SEMGREP_SEND_METRICS=on)
  out=$(run semgrep semgrep scan --config auto --metrics on \
    --json --quiet "$root") || rc=$?
  python3 -I -c '
import json, sys
d = json.loads(sys.stdin.read())
scanned, res, errs = d["paths"]["scanned"], d["results"], d.get("errors", [])
print(f"semgrep: {len(scanned)} files, {len(res)} findings, {len(errs)} errors")
for r in res: print("  %s %s:%s %s" % (r["extra"]["severity"], r["path"], r["start"]["line"], r["check_id"]))
for e in errs: print("  error:", str(e.get("message", e))[:200])
tests = sum(1 for p in scanned if "/infra/tests/" in p)
if tests == 0: print("semgrep: infra/tests was not scanned")
sys.exit(1 if res or errs or len(scanned) < 50 or tests == 0 else 0)' <<<"$out" || return 1
  return "$rc"
}

scan_zizmor() {
  [[ -d .github/workflows ]] || { echo "zizmor: no workflows" >&2; return 1; }
  if [[ -n ${GH_TOKEN:-} ]]; then
    local DOCKER_ARGS=(-e GH_TOKEN)
    run zizmor .github
  else
    echo "zizmor: GH_TOKEN unset, online audits skipped"
    run zizmor --offline .github
  fi
}

scan_compose() {
  local tmp files=() f rc=0
  while IFS= read -r f; do files+=("$f"); done < <(git ls-files | grep -E '(^|/)[^/]*compose[^/]*\.ya?ml$')
  ((${#files[@]} > 0)) || { echo "compose: no Compose files found" >&2; return 1; }
  tmp=$(mktemp -d)
  for f in "${files[@]}"; do
    run yq -o=json ".__file__ = \"$f\"" "$f" > "$tmp/$(tr / _ <<<"$f").json" || rc=1
  done
  ((rc == 0)) && python3 -I infra/tests/compose-policy.py "$tmp"/*.json || rc=1
  rm -rf "$tmp"
  return "$rc"
}

target=${1:-all}
case $target in
  all)
    failed=()
    for s in "${SCANNERS[@]}"; do
      echo "== $s"; "scan_$s" || failed+=("$s")
    done
    ((${#failed[@]} == 0)) || { echo "failed: ${failed[*]}" >&2; exit 1; }
    echo "all security scans passed" ;;
  *)
    [[ " ${SCANNERS[*]} " == *" $target "* ]] || {
      echo "usage: $0 [${SCANNERS[*]// /|}|all]" >&2; exit 2; }
    "scan_$target" ;;
esac
