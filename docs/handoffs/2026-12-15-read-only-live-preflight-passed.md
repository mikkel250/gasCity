---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-15T08:28:47Z"
title: "Read-only live preflight passed; Tier C window pending"
summary: "The healthcheck split passed disposable, retained-clone and read-only live checks; live remains stopped and the first apply needs a named approval window."
keywords: ["gascity", "live-preflight", "healthcheck", "tier-c", "rule-1", "rollback"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Verify the stopped target and review the exact Tier C scope with the owner before any live maintenance write."
repository: "gasCity"
repo_root_sha: "fa01f28bd755a86020cd1d41b15c49acd936defa688bdb835fe6ca6a1455f0cd"
branch: "chore/phase-specific-rollout-healthchecks"
head: "dc3f2bbf28a29ac1f08f8acf6cb9a2c35efd2d9b68168c489f9f2960e0d8e04a"
---

## Where things stand

- PRs #11 and #12 are merged. The owner approved the phase-specific healthcheck split and the read-only retry. That did **not** authorize a live write, controller start, writable store query, model call or dispatch release. No Tier C window has been approved.
- Keep the existing guarded controller and guarded rollback on the original HTTP-only `CMD` check. Only the migration candidate adds the guard-aware `CMD-SHELL` override. The provider digest and guard route are checked independently in every phase. Both disposable rehearsals and the retained-clone rollback passed; the clone was restored to guarded and left stopped. The focused review caught a dropped prerequisite: the full uninterrupted disposable replay is still required in addition to `--operator-checks`. The runbook restores it, and both runs passed.
- The [read-only live preflight](../evidence/suspended-profile-rollout/stopped-operator-checks.md#read-only-live-preflight) passed on `desktop-linux` against the original approved `gascity-factory` stop. Compose parity, exact controller/image/volume identities, protected layer and files, suspension, guard route and digest, three filesystem runs, and the journal through `12013` all passed. Both probes were removed. The controller remained exited with the original timestamps and neither live volume had active users. No `city-home` mount, writable data mount, archive, pairing backup or authoritative store query took place. The older [healthcheck mismatch handoff](2026-12-15-live-preflight-healthcheck-mismatch.md) is historical, not a current blocker.
- Machine-local evidence: `~/.local/state/gascity/operator/suspended-live-readonly.PSaqVutC/` contains `result.json`, the parity and journal receipts and the before/after manifests; `files-receipt-source` points to the independently validated file probe receipt. Staging evidence is in `~/.local/state/gascity/operator/phase-health-staging.jKiEeQ4n/`; see the [rehearsal record](../evidence/suspended-profile-rollout/stopped-operator-checks.md#phase-specific-healthcheck-rehearsal) for the exact receipts and the staging pre-start correction. Keep raw artifacts private. The private scripts are evidence, not approved live commands.

## Recommended next steps

1. **Prepare a Tier C approval request, not a cutover.** Read the [live operations plan](../plans/2026-12-13-suspended-profile-live-operations-plan.md#target-and-approvals) for the exact guarded/candidate IDs, stop and rollback limits, and required time budget. Reconfirm the original stopped target and current preconditions without starting it or adopting observed drift as a new baseline. Ask the owner to approve a start and end time with timezone, the exact image/config pair, the bounded writable `city-data` store probes, the guarded baseline start/stop, suspended pairing and candidate acceptance, and conditional guarded rollback only. Allow for archives, probe deadlines, reconcile intervals and the 45-second stop grace. A missed window or changed pair needs a new decision.
2. **Within the approved window only, follow the [stopped-to-suspended gates](../plans/2026-12-13-suspended-profile-live-operations-plan.md#proposed-stopped-to-suspended-sequence-blocked) and [runbook](../../PILOT_RUNBOOK.md#suspended-option-c-and-composer-profile-migration).** Recheck helpers, archive space and exact home socket omissions. Take fresh Rule 1 archives A before any writable store probe or start, and B after the guarded baseline stop before pairing. Capture and compare the full authoritative stopped store, not just its counts, before starting the guarded controller. Verify a separate fresh five-file pairing backup. Use the historical runner only for the initial stopped phase after snapshot A; use the phase-specific recipe for later stopped probes. Accept the candidate while suspended only after all inspection, health, file, store and event checks pass.
3. **Reverse only from a verified state.** If a started candidate must be reversed, first stop the exact ID and take snapshot C before a writable probe or rollback. Recreate guarded with the two base Compose files and verify the original HTTP-only healthcheck plus the independent guard checks. Uncertain state, incomplete evidence or interrupted pairing means leave stopped and escalate; this procedure does not authorize interrupted-layout recovery or volume restore. Dispatch release is a separate approval even after successful acceptance.

## Checkout and verification

Resume from the rollout procedure in [PR #14](https://github.com/mikkel250/gasCity/pull/14). The `head` above identifies the published PR snapshot used for review, not a merge commit. Check the PR for follow-up fixes before using its runbook or live operations plan.

Historical verification for this handoff: 45 stopped-preflight Python tests, 47 suspended-event cases, rollout helper unit checks, `bash -n`, and `git diff --check` passed. The operational receipts above describe past checks, not a fresh verification of the resumed checkout or target.
