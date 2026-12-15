---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-15T05:20:06Z"
title: "PR #11 review fixes before the healthcheck rollout"
summary: "The follow-up patch passes focused offline checks in a separate worktree but is not on PR #11; the live preflight remains blocked on the Compose healthcheck mismatch."
keywords: ["gascity", "rule-1", "stopped-rollout", "pr-11", "compose", "healthcheck", "rollback"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Verify and finish the local PR #11 review fixes before resuming the proposed healthcheck split and staging rehearsal."
repository: "gasCity"
repo_root_sha: "fa01f28bd755a86020cd1d41b15c49acd936defa688bdb835fe6ca6a1455f0cd"
branch: "chore/host-workflow-and-ops-docs"
head: "c7816241976657f8b74c1f033ace561c85afe9898472b593ee2ac3262d50e7a0"
---

> **Historical:** PRs #11–#14 are merged; resume from [Tier C stopped at host routing](2026-12-15-tier-c-stopped-at-host-routing.md), not this pre-merge review slice.

## Where work stands

- [PR #11](https://github.com/mikkel250/gasCity/pull/11) is open against `main` at `e121851`, after `cacc59f` (Rule 1 snapshot and clone tooling) and `7e74b88` (stopped-rollout checks). GitHub reports it can merge cleanly; the listed CodeRabbit check was skipped. That does not clear the local review findings or verify the follow-up patch.
- The follow-up patch is **uncommitted** in the machine-local worktree `/Users/mikkel250/coding/gasCity-pr11-fixes`, branch `fix/rule1-volume-snapshot` at `e121851`. Ten files are modified and none are staged. A fresh checkout of the branch or PR does not have this patch. Preserve that worktree and inspect its diff before redoing any fixes.
- [PR #12](https://github.com/mikkel250/gasCity/pull/12) is open at `c781624`, based on `fix/rule1-volume-snapshot`, not `main`. It contains the host routing and operations docs, including the live plan and historical handoffs. The primary checkout was clean before this handoff was added. Keep the docs PR separate from the PR #11 code fixes; verify its base after #11 lands.

## PR #11 verification and open work

The [host review log](../evidence/host-review-log.md#new-attempts) records the review of the published `e121851`: a local-driver bind volume could hide shared backing, Docker health could go stale during readiness, the probe recipe lacked a host timeout, and the archive job could accept `exited 0` output from a failed inspect call. The pending diff addresses those findings and adds archive cancellation and probe subprocess cleanup. Inspect `infra/operator/volume-snapshot.sh`, `infra/operator/suspended-rollout-checks.sh`, `infra/operator/live-stopped-preflight-probe.py` and their tests in the **PR #11 worktree**, not the copies on the docs branch.

This session ran these checks on that pending diff, without Docker:

- `python3 -B -m unittest discover -s infra/tests -p 'test_live_stopped_preflight_*.py'`: 45 passed.
- `bash infra/tests/suspended-rollout-checks-unit.sh`: passed, including the expected refusal when health drops during readiness.
- `bash infra/tests/suspended-event-unit.sh`: 47 passed. Changed shell scripts passed `bash -n`; `git diff --check` passed.

The earlier [disposable and retained-clone evidence](../evidence/suspended-profile-rollout/stopped-operator-checks.md) predates the follow-up patch. The recommended next step is to check for newer receipts, then run any still-missing isolated `rehearse-volume-snapshot.sh` and `rehearse-suspended-profile-rollout.sh --operator-checks` rehearsals from the PR #11 worktree. Verify target isolation first. Review the resulting diff and evidence before asking the owner to land #11. No fresh Docker rehearsal, staging or live operation, commit, push, or merge was performed in this handoff session.

## Return to the live rollout after the tooling lands

The [healthcheck mismatch handoff](2026-12-15-live-preflight-healthcheck-mismatch.md) explains why the last read-only live preflight stopped at `installed-compose-parity`. Its checkout notes are superseded by this handoff. The installed controller had an HTTP-only check, while the existing runbook rendered the stronger guard-aware check for both candidate and rollback. The preflight did not reach the live filesystem, suspension, provider, or journal probes, and did not query the authoritative store. No later live outcome was verified here.

The proposal remains to retain the installed HTTP-only check on the existing guarded controller and guarded rollback, and use the guard-aware check only on the migration candidate. Keep independent provider-digest and guard-route checks. After #11 lands, use the [live plan](../plans/2026-12-13-suspended-profile-live-operations-plan.md) and [runbook](../../PILOT_RUNBOOK.md#suspended-option-c-and-composer-profile-migration) to revise and review the exact phase settings. Rehearse that rollback on the isolated retained clone before rerunning the read-only live preflight against the original approved baseline. Do not use the full historical runner for that preflight: its store probe mounts data writable. A live maintenance window and dispatch release remain separate approvals.
