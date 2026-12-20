#!/bin/sh
# Runs inside the security-audit container (see infra/security-audit/README.md).
# Deterministic driver for the upstream unit-review audit: no agent drives it.
#
#   pipeline.sh full|incremental <model>
#
# Reads /audit/repo (read-only) and /audit/out/baseline-in.json (incremental).
# Writes everything under /audit/out. Stops at the first step whose agents did
# not all reply (provider, quota or rate-limit error included) and never retries
# with another model: it writes /audit/out/STOPPED and still runs the final report.
set -eu

mode=${1:?full or incremental}
model=${2:?model}
SKILL_DIR=${SECURITY_AUDIT_SKILL_DIR:-/opt/security-audit}
REPO=${SECURITY_AUDIT_REPO:-/audit/repo}
OUT=${SECURITY_AUDIT_OUT:-/audit/out}
BASELINE=$OUT/baseline-in.json
EFFORT=${SECURITY_AUDIT_EFFORT:-high}
log=$OUT/pipeline.log

say() { printf '%s %s\n' "$(date -u +%FT%TZ)" "$*" | tee -a "$log"; }

# Exit 3 means the report names gaps (expected: this pipeline skips some passes).
final_report() {
    set +e
    node "$SKILL_DIR/unit-review/final-report.cjs" --out "$OUT" --repo "$REPO" >>"$log" 2>&1
    report_rc=$?
    set -e
    say "final report exit $report_rc"
    [ "$report_rc" -eq 0 ] || [ "$report_rc" -eq 3 ]
}

stop() {
    printf '%s\n' "$*" > "$OUT/STOPPED"
    # Look only at harness errors: run-agents logs, stderr, and error events of the agent streams.
    if grep -rh --include=run-agents.log --include='*.err' --include='*.jsonl' '' "$OUT" 2>/dev/null |
        grep -E '"is_error":true|^[^{]' |
        grep -Eiq 'rate.?limit|quota|usage limit|overloaded|429|529|credit|billing|unauthori[sz]ed|not logged in|401|403'; then
        printf 'A provider, quota or auth error appears in the agent logs. No retry or fallback was attempted.\n' >> "$OUT/STOPPED"
    fi
    say "STOPPED: $*"
    if [ -f "$OUT/report/findings.json" ]; then final_report || true; fi
    exit 75
}

# agents <prompt-dir> <reply-dir> <marker>: one read-only Claude Code agent per prompt,
# in batches of 4. run-agents.cjs drains its whole queue before it reports a
# failure, so each batch is a separate call and the first failed batch stops the run.
agents() {
    [ -d "$1" ] && ls "$1"/*.md >/dev/null 2>&1 || { say "no prompts in $1"; return 0; }
    mkdir -p "$2"
    say "agents: $1 -> $2"
    batch=""
    n=0
    for prompt in "$1"/*.md; do
        name=$(basename "$prompt" .md)
        batch="$batch --only $name"
        n=$((n + 1))
        if [ "$n" -eq 4 ]; then run_batch "$1" "$2" "$3" "$batch"; batch="" n=0; fi
    done
    [ -z "$batch" ] || run_batch "$1" "$2" "$3" "$batch"
}

run_batch() {
    set +e
    # shellcheck disable=SC2086 # $4 is a list of --only options; prompt names come from upstream scripts
    node "$SKILL_DIR/delegate/run-agents.cjs" --harness claude --packets "$1" --replies "$2" \
        --repo "$REPO" --marker "$3" --model "$model" --effort "$EFFORT" \
        --parallel 4 --retries 0 --yes $4 >>"$log" 2>&1
    rc=$?
    set -e
    [ "$rc" -eq 0 ] || stop "run-agents exit $rc for $1 ($4)"
}

# units_complete unit|all: completeness from the merge outputs themselves, before the
# final report deduplicates: no unit failed, every second-check prompt and verdict
# arrived, and (all) every cross-unit prompt and required item got an answer.
# The final report's gaps are informational (this pipeline skips some passes on
# purpose). Writes the reasons to INCOMPLETE only when something is missing.
units_complete() {
    node -e '
const fs = require("fs");
const read = (f) => (fs.existsSync(f) ? JSON.parse(fs.readFileSync(f, "utf8")) : null);
const bad = [];
const check = (c, step) => {
  if (!c) return;
  if (c.checked === undefined) {
    if (c.to_check || c.findings) bad.push(`${step}: the second check did not run`);
    return;
  }
  if (c.missing) bad.push(`${step}: ${c.missing} findings without a verdict`);
  if ((c.outputs_missing || []).length) bad.push(`${step}: ${c.outputs_missing.length} check prompts without a usable reply`);
};
const unit = read(process.argv[1] + "/report/findings.json");
if (!unit) bad.push("no report/findings.json");
else {
  if (unit.summary.units.failed) bad.push(`${unit.summary.units.failed} units not reviewed`);
  check(unit.summary.second_check, "unit review");
}
const cross = process.argv[2] === "all" ? read(process.argv[1] + "/report/cross-unit.json") : null;
if (cross) {
  if (cross.summary.missing) bad.push(`cross-unit: ${cross.summary.missing} prompts without a reply`);
  if (cross.summary.unanswered) bad.push(`cross-unit: ${cross.summary.unanswered} items not answered`);
  check(cross.second_check, "cross-unit");
}
if (bad.length) { console.log(bad.join("\n")); process.exit(1); }
' "$OUT" "$1" > "$OUT/.incomplete" 2>&1 && return 0
    mv -f "$OUT/.incomplete" "$OUT/INCOMPLETE"
    return 1
}

incomplete() {
    say "INCOMPLETE: $(head -c 300 "$OUT/INCOMPLETE")"
    exit 76
}

: > "$log"
say "mode=$mode model=$model effort=$EFFORT commit=$(git -C "$REPO" rev-parse HEAD)"

# 1. Self-test: the agents must have only read tools.
set +e
node "$SKILL_DIR/delegate/run-agents.cjs" --harness claude --self-test --yes \
    --replies "$OUT/self-test" --repo "$REPO" --model "$model" >>"$log" 2>&1
rc=$?
set -e
[ "$rc" -eq 0 ] || stop "self-test exit $rc"

# 2. Plan.
plan_args="--repo $REPO --out $OUT/plan"
merge_base="--plan $OUT/plan/plan.json --results $OUT/results --out $OUT/report --repo $REPO --sarif $OUT/report/audit.sarif"
if [ "$mode" = incremental ]; then
    plan_args="$plan_args --baseline $BASELINE --stale-only"
    merge_base="$merge_base --baseline $BASELINE"
fi
set +e
# shellcheck disable=SC2086 # paths are fixed and contain no spaces
node "$SKILL_DIR/unit-review/plan-units.cjs" $plan_args >>"$log" 2>&1
rc=$?
set -e
mkdir -p "$OUT/results"
case $rc in
    0) agents "$OUT/plan/packets" "$OUT/results" "=== REVIEW DATA ===" ;;
    10) say "every unit is current; merging the baseline only" ;;
    *) stop "plan-units exit $rc" ;;
esac

# 3. Merge, second check of every finding, merge with verdicts.
set +e
# shellcheck disable=SC2086
node "$SKILL_DIR/unit-review/merge-units.cjs" $merge_base --check-packets "$OUT/check" --check-severity low >>"$log" 2>&1
rc=$?
set -e
[ "$rc" -eq 0 ] || stop "merge exit $rc"
if [ -d "$OUT/check" ]; then
    agents "$OUT/check" "$OUT/check-results" "=== FINDINGS TO CHECK ==="
    set +e
    # shellcheck disable=SC2086
    node "$SKILL_DIR/unit-review/merge-units.cjs" $merge_base --verdicts "$OUT/check-results" --check-severity low >>"$log" 2>&1
    rc=$?
    set -e
    [ "$rc" -eq 0 ] || stop "merge with verdicts exit $rc"
fi

# No cross-unit agents for a run that already cannot keep its baseline.
if ! units_complete unit; then final_report || true; incomplete; fi

# 4. Cross-unit pass, round 1.
set +e
node "$SKILL_DIR/unit-review/cross-unit.cjs" --report "$OUT/report/findings.json" --plan "$OUT/plan/plan.json" \
    --out "$OUT/cross-unit" --repo "$REPO" >>"$log" 2>&1
rc=$?
set -e
[ "$rc" -eq 0 ] || stop "cross-unit prompts exit $rc"
if ls "$OUT/cross-unit"/*.md >/dev/null 2>&1; then
    agents "$OUT/cross-unit" "$OUT/cross-unit-replies" "=== CROSS-UNIT DATA ==="
    set +e
    node "$SKILL_DIR/unit-review/cross-unit.cjs" --report "$OUT/report/findings.json" --packets "$OUT/cross-unit" \
        --replies "$OUT/cross-unit-replies" --out "$OUT/report" --repo "$REPO" \
        --check-packets "$OUT/x-check" --check-severity low >>"$log" 2>&1
    rc=$?
    set -e
    [ "$rc" -eq 0 ] || stop "cross-unit merge exit $rc"
    # Second check of the new cross-unit findings.
    if [ -d "$OUT/x-check" ]; then
        agents "$OUT/x-check" "$OUT/x-check-results" "=== FINDINGS TO CHECK ==="
        set +e
        node "$SKILL_DIR/unit-review/cross-unit.cjs" --report "$OUT/report/findings.json" --packets "$OUT/cross-unit" \
            --replies "$OUT/cross-unit-replies" --out "$OUT/report" --repo "$REPO" \
            --verdicts "$OUT/x-check-results" --check-severity low >>"$log" 2>&1
        rc=$?
        set -e
        [ "$rc" -eq 0 ] || stop "cross-unit merge with verdicts exit $rc"
    fi
fi

final_report || { say "final report failed"; exit 1; }

if ! units_complete all; then incomplete; fi
rm -f "$OUT/.incomplete"
say "done"
