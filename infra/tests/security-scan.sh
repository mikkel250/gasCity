#!/usr/bin/env bash
# Deterministic security scans for this repo, run locally and in CI
# (.github/workflows/security.yml). Each scanner runs from a pinned image.
#
#   infra/tests/security-scan.sh [shellcheck|gitleaks|trivy|semgrep|zizmor|all]
#
# Exits nonzero if any selected scanner fails or finds something. A scanner
# that scanned nothing counts as a failure, not a pass.
set -euo pipefail

SHELLCHECK=koalaman/shellcheck:v0.12.0@sha256:c9a9cafadb136460fb5a362f6d111427486be1762adb3493d80a56a53c1cc00f
GITLEAKS=zricethezav/gitleaks:v8.30.1@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f
TRIVY=aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36
SEMGREP=semgrep/semgrep:1.189.0@sha256:2408c330d17e5454690bb878ecbe48161ca20dca131c763128f0dc4b01e27d40
ZIZMOR=ghcr.io/zizmorcore/zizmor:1.33.1@sha256:ecd3ffe6158de1322e05a044ed43749bee12b1dccb7e1a7859bc6ac4b2a1c516

root=$(git rev-parse --show-toplevel)
cd "$root"
# Mount the repo and the Git common dir at their own paths, so Git works in
# linked worktrees too.
common=$(cd "$(git rev-parse --git-common-dir)" && pwd)
run() { docker run --rm -v "$root:$root:ro" -v "$common:$common:ro" -w "$root" "$@"; }

# Shell scripts: *.sh plus extensionless files with a sh/bash shebang.
# docs/ holds captured evidence, not code.
shell_files() {
  git ls-files -z | while IFS= read -r -d '' f; do
    [[ $f == docs/* || ! -f $f ]] && continue
    if [[ $f == *.sh ]] || head -n1 -- "$f" | grep -Eq '^#!.*[/ ](ba)?sh([[:space:]]|$)'; then
      printf '%s\n' "$f"
    fi
  done
}

scan_shellcheck() {
  local files=() f
  while IFS= read -r f; do [[ $f == infra/experimental/cursor-guard ]] || files+=("$f"); done < <(shell_files)
  ((${#files[@]} > 20)) || { echo "shellcheck: only ${#files[@]} files found" >&2; return 1; }
  echo "shellcheck: ${#files[@]} files + cursor-guard"
  run "$SHELLCHECK" -S warning -x -f gcc "${files[@]}"
  # cursor-guard expands each signal name into its trap on purpose (SC2064).
  # It is a gate-contract file, so it is excluded here rather than edited.
  run "$SHELLCHECK" -S warning -e SC2064 -f gcc infra/experimental/cursor-guard
}

scan_gitleaks() {
  local log n
  log=$(run "$GITLEAKS" \
    git "$root" --log-opts=--all --redact --no-banner --no-color --config "$root/.gitleaks.toml" 2>&1) || {
    printf '%s\n' "$log" >&2; return 1; }
  printf '%s\n' "$log"
  n=$(sed -n 's/.* \([0-9][0-9]*\) commits scanned.*/\1/p' <<<"$log")
  [[ ${n:-0} -gt 0 ]] || { echo "gitleaks: scanned no commits" >&2; return 1; }
}

scan_trivy() {
  run "$TRIVY" fs --quiet --scanners vuln,misconfig,secret --severity HIGH,CRITICAL \
    --ignorefile .trivyignore.yaml --exit-code 1 "$root"
}

scan_semgrep() {
  # --config auto picks rules for the languages present; it requires metrics.
  run -e SEMGREP_SEND_METRICS=on "$SEMGREP" semgrep scan --config auto --error --metrics on --quiet "$root"
}

scan_zizmor() {
  [[ -d .github/workflows ]] || { echo "zizmor: no workflows" >&2; return 1; }
  run "$ZIZMOR" --offline .github
}

target=${1:-all}
case $target in
  shellcheck|gitleaks|trivy|semgrep|zizmor) "scan_$target" ;;
  all)
    failed=()
    for s in shellcheck gitleaks trivy semgrep zizmor; do
      echo "== $s"; "scan_$s" || failed+=("$s")
    done
    ((${#failed[@]} == 0)) || { echo "failed: ${failed[*]}" >&2; exit 1; }
    echo "all security scans passed" ;;
  *) echo "usage: $0 [shellcheck|gitleaks|trivy|semgrep|zizmor|all]" >&2; exit 2 ;;
esac
