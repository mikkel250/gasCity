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

image() {
  local ref
  ref=$(sed -n "s/^FROM \([^ ]*@sha256:[0-9a-f]\{64\}\) AS $1\$/\1/p" infra/tests/scanners.Dockerfile)
  [[ -n $ref ]] || { echo "no pinned image for $1 in infra/tests/scanners.Dockerfile" >&2; return 1; }
  printf '%s\n' "$ref"
}

limit=()
command -v timeout >/dev/null && limit=(timeout -k 10 900)
run() {
  local img source=$scan_tree mounts=() common
  img=$(image "$1") || return 1
  if [[ $1 == gitleaks ]]; then
    # Git in a linked worktree needs the common dir at its original path.
    source=$root
    common=$(cd "$(git rev-parse --git-common-dir)" && pwd) || return 1
    mounts=(-v "$common:$common:ro")
  fi
  shift
  ${limit[@]+"${limit[@]}"} docker run --rm -v "$source:$root:ro" ${mounts[@]+"${mounts[@]}"} -w "$root" \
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

# Files other builds or evidence pin by hash, so lint fixes would break them.
# Each gets file-specific exclusions instead of edits; new findings still fail.
pinned_shellcheck_opts() {
  case $1 in
    # Pinned by infra/worker-guard.sha256.
    infra/pilot-workflow/pilot-run) echo '-e SC2100,SC1007' ;;
    # Sourced, no shebang; pinned by infra/pilot-profile/Dockerfile.append.
    infra/option-c/verification.sh) echo '-s bash -e SC2154' ;;
    # Pinned by December evidence manifests.
    infra/tests/cursor-agent-pilot-fixture) echo '-e SC2034' ;;
    *) return 1 ;;
  esac
}

scan_shellcheck() {
  # `all` calls this under ||, which disables set -e, so track each status.
  local files=() pinned=() f opts rc=0
  while IFS= read -r f; do
    if pinned_shellcheck_opts "$f" >/dev/null; then pinned+=("$f"); else files+=("$f"); fi
  done < <(shell_files)
  ((${#files[@]} > 20)) || { echo "shellcheck: only ${#files[@]} files found" >&2; return 1; }
  echo "shellcheck: ${#files[@]} files + ${#pinned[@]} hash-pinned"
  run shellcheck -S warning -x -f gcc "${files[@]}" || rc=1
  for f in ${pinned[@]+"${pinned[@]}"}; do
    read -r -a opts <<<"$(pinned_shellcheck_opts "$f")"
    run shellcheck -S warning "${opts[@]}" -f gcc "$f" || rc=1
  done
  return "$rc"
}

scan_gitleaks() {
  # --diff-merges=first-parent also scans what each merge changed, so a secret
  # added while resolving a conflict is caught. --verbose lists each
  # (redacted) finding with its file and commit.
  local log n
  [[ $(git rev-parse --is-shallow-repository) == false ]] || {
    echo "gitleaks: shallow clone; fetch full history first" >&2; return 1; }
  log=$(run gitleaks git "$root" --log-opts="--all --diff-merges=first-parent" --redact --verbose \
    --no-banner --no-color --config "$root/.gitleaks.toml" 2>&1) || { printf '%s\n' "$log" >&2; return 1; }
  printf '%s\n' "$log"
  n=$(sed -n 's/.* \([0-9][0-9]*\) commits scanned.*/\1/p' <<<"$log")
  ((${n:-0} > 0)) || { echo "gitleaks: scanned no commits" >&2; return 1; }
}

scan_trivy() {
  local out rc=0
  out=$(run trivy fs --quiet --scanners vuln,misconfig,secret --severity HIGH,CRITICAL \
    --ignorefile .trivyignore.yaml --exit-code 1 --format json "$root") || rc=$?
  python3 -I infra/tests/scan-report.py trivy <<<"$out" || return 1
  return "$rc"
}

scan_semgrep() {
  # --config auto picks registry rules for the languages present and requires
  # metrics. .semgrepignore replaces Semgrep's default ignores, which skip
  # test directories.
  local out rc=0 DOCKER_ARGS=(-e SEMGREP_SEND_METRICS=on)
  out=$(run semgrep semgrep scan --config auto --metrics on --json --quiet "$root") || rc=$?
  python3 -I infra/tests/scan-report.py semgrep <<<"$out" || return 1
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

# Stacks the scripts run beyond compose.yaml plus one overlay, as full file
# lists. "-" stands for an overlay generated at run time; the scan supplies a
# stub that only declares the volumes as external. Overlays generated at run
# time are out of scope: they are written by scripts that run Docker directly
# and are reviewed as code. The Option C one comes from rehearse-option-c.sh,
# which is hash-pinned by docs/evidence/2026-12-08-option-c/sources.sha256 and
# asserts its exact mount set with docker inspect before the container starts;
# the isolation overlays in rehearse-worker-guard-exact.sh and
# rehearse-suspended-profile-rollout.sh belong to disposable rehearsals.
COMPOSE_STACKS=(
  "compose.yaml infra/compose-qualified.yaml infra/compose-claude-login.yaml"
  "compose.yaml infra/worker-guard-exact/compose.yaml infra/worker-guard-exact/compose-guarded-health.yaml"
  "infra/option-c/rehearsal-compose.yaml -"
)
COMPOSE_STUB='volumes: {city-data: {external: true}, city-home: {external: true}}'
COMPOSE_SNAPSHOT=infra/tests/compose-rendered.json

# The value a variable has in every render. The Claude login has its own, so that no other input can pass for it.
sentinel() {
  if [[ $1 == CLAUDE_CODE_OAUTH_TOKEN ]]; then echo policy-login-sentinel; else echo policy-sentinel; fi
}

scan_compose() {
  # Render each supported stack with the pinned Docker CLI, offline and with
  # no ambient environment. Every other Compose file is also rendered as an
  # overlay on compose.yaml. Each stack is rendered in these modes:
  #   - policy: project "policy" and every variable the files reference set to
  #     a sentinel, so a default such as ${NET:-none} can't hide what a
  #     caller's environment could set; a sentinel in a typed field fails to
  #     render.
  #   - live: no -p and no variables, as a plain `docker compose` on the host
  #     would run it, so the project name, default image and volume names are
  #     pinned too. A stack that needs a ${VAR:?} variable records that error
  #     instead, so dropping the requirement also shows up.
  #   - live with inputs: for stacks that recorded the error, supply sentinel
  #     values only for required inputs. Keep defaults and project names visible.
  # compose-policy.py then checks the allowlist and compares the renders with
  # the committed snapshot, so any change to the effective config fails until
  # the snapshot is regenerated (COMPOSE_SNAPSHOT_UPDATE=1) and reviewed.
  local tmp files=() stacks=() env=() penv=() f stack args pass label missing i=0 rc=0 update=()
  while IFS= read -r f; do files+=("$f"); done < <(git ls-files | grep -E '(^|/)[^/]*compose[^/]*\.ya?ml$')
  [[ " ${files[*]} " == *" compose.yaml "* ]] || { echo "compose: compose.yaml not found" >&2; return 1; }
  for f in $(grep -hoE '\$\{?[A-Za-z_][A-Za-z0-9_]*' "${files[@]}" | sed 's/[${]//g' | sort -u); do
    env+=(-e "$f=$(sentinel "$f")")
  done
  stacks=("compose.yaml")
  for f in "${files[@]}"; do [[ $f == compose.yaml ]] || stacks+=("compose.yaml $f"); done
  stacks+=("${COMPOSE_STACKS[@]}")
  tmp=$(mktemp -d)
  for pass in policy live; do
    for stack in "${stacks[@]}"; do
      args=() penv=() label=${stack// / + }
      if [[ $pass == policy ]]; then
        args=(-p policy) penv=(${env[@]+"${env[@]}"})
      else
        label="live: $label"
      fi
      for f in $stack; do args+=(-f "$f"); done
      while :; do
        i=$((i + 1))
        if printf '%s\n' "$COMPOSE_STUB" | compose_render ${penv[@]+"${penv[@]}"} -- "${args[@]}" \
          > "$tmp/$i.raw" 2> "$tmp/$i.err"; then
          python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1])); d["__stack__"]=sys.argv[2]; print(json.dumps(d))' \
            "$tmp/$i.raw" "$label" > "$tmp/$i.json" || rc=1
          break
        fi
        missing=$(sed -nE 's/^[Ee]rror while interpolating [^ ]+: required variable ([A-Za-z_][A-Za-z0-9_]*) is missing a value.*$/\1/p' "$tmp/$i.err")
        # Only retry for known inputs, and never supply the same one twice.
        if [[ $pass != live || ! $missing =~ ^[A-Za-z_][A-Za-z0-9_]*$ ||
          " ${env[*]-} " != *" $missing=$(sentinel "$missing") "* || " ${penv[*]-} " == *" $missing="* ]]; then
          cat "$tmp/$i.err" >&2
          echo "compose: failed to render $label" >&2; rc=1
          break
        fi
        if [[ $label == 'live: '* ]]; then
          python3 -I -c 'import json,sys; print(json.dumps({"__stack__": sys.argv[2], "__render_error__": open(sys.argv[1]).read().strip()}))' \
            "$tmp/$i.err" "$label" > "$tmp/$i.json" || rc=1
          label="live with inputs: ${label#live: }"
        fi
        penv+=(-e "$missing=$(sentinel "$missing")")
      done
    done
  done
  # Check whatever rendered even if a stack failed, but never update the
  # snapshot from a partial set.
  [[ ${COMPOSE_SNAPSHOT_UPDATE:-} == 1 && $rc == 0 ]] && update=(--update)
  if compgen -G "$tmp/*.json" >/dev/null; then
    python3 -I infra/tests/compose-policy.py --root "$root" --snapshot "$COMPOSE_SNAPSHOT" \
      ${update[@]+"${update[@]}"} "$tmp"/*.json || rc=1
  else
    rc=1
  fi
  rm -rf "$tmp"
  return "$rc"
}

# compose_render [-e VAR=value ...] -- <compose args>; reads a stub on stdin.
compose_render() {
  local DOCKER_ARGS=(-i --network none)
  while [[ $1 != -- ]]; do DOCKER_ARGS+=("$1"); shift; done
  shift
  # --profile '*' renders services behind a profile too, which config omits by default.
  run docker docker compose --env-file /dev/null --profile '*' "$@" config --format json
}

target=${1:-all}
[[ $target == all || " ${SCANNERS[*]} " == *" $target "* ]] || {
  echo "usage: $0 [${SCANNERS[*]// /|}|all]" >&2; exit 2; }

scan_tree=
if [[ $target != gitleaks ]]; then
  # Mount a file-only copy at the original path. Mounting the checkout itself
  # would expose .git even without a separate Git common-directory mount.
  scan_tree=$(mktemp -d)
  trap 'rm -rf -- "$scan_tree"' EXIT
  tar -C "$root" --exclude=.git -cf - . | tar -C "$scan_tree" -xf -
fi

case $target in
  all)
    failed=()
    for s in "${SCANNERS[@]}"; do
      echo "== $s"; "scan_$s" || failed+=("$s")
    done
    ((${#failed[@]} == 0)) || { echo "failed: ${failed[*]}" >&2; exit 1; }
    echo "all security scans passed" ;;
  *) "scan_$target" ;;
esac
