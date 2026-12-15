---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-15T02:18:35Z"
title: "Live preflight stopped on a Compose healthcheck mismatch"
summary: "The installed controller uses an HTTP-only healthcheck. The recommendation is to keep the guard-aware check on the candidate and restore the original check on rollback, then rehearse that exact sequence on staging."
keywords: ["gascity", "stopped-preflight", "compose", "healthcheck", "rollback", "staging"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Confirm the proposed healthcheck split, update and review the plan and runbook, rehearse the exact rollback on isolated staging, then rerun the read-only live preflight before requesting a Tier C window."
repository: "gasCity"
repo_root_sha: "fa01f28bd755a86020cd1d41b15c49acd936defa688bdb835fe6ca6a1455f0cd"
branch: "fix/rule1-volume-snapshot"
head: "bb5be25fb727fedde5d963c03f7ab9664b77277df8cf8499467617175734ba6b"
---

> **Historical (resolved on `main`, [PR #14](https://github.com/mikkel250/gasCity/pull/14)):** The proposed healthcheck split passed review, staging rehearsal, [read-only live preflight](2026-12-15-read-only-live-preflight-passed.md), and [Rule 3 archive recovery](2026-12-15-rule3-archive-recovery-passed.md). Resume from [Tier C stopped at host routing](2026-12-15-tier-c-stopped-at-host-routing.md) and the [live operations plan](../plans/2026-12-13-suspended-profile-live-operations-plan.md), not from this failed parity attempt.

## What stopped the preflight

The owner authorized a read-only live preflight after the [staging requalification handoff](2026-12-15-stopped-checks-staging-requalified.md). On `desktop-linux`, the stopped `gascity-factory` controller and both live volume identities matched their recorded baselines. Both pinned Linux arm64 images were available. The guarded and candidate runbook renders used the expected volumes and network, published no ports, and differed from each other only by image.

The preflight failed at `installed-compose-parity`: the installed controller uses the HTTP-only `CMD` check. The runbook applies [`compose-guarded-health.yaml`](../../infra/worker-guard-exact/compose-guarded-health.yaml) to both replacement images, adding a `CMD-SHELL` check that the resolved Cursor provider uses `cursor-guard`. The [live plan](../plans/2026-12-13-suspended-profile-live-operations-plan.md#evidence-to-qualify-before-requesting-the-window) says to stop if the render differs from the installed settings beyond the image swap. The stronger healthcheck was rehearsed, but that rehearsal did not qualify restoring the original live healthcheck on rollback.

No probe containers were created. The protected writable layer, live filesystem, suspension file, provider digest and journal were not freshly checked in this attempt. No authoritative store query ran. Final Docker checks confirmed the same exited controller, timestamps, image, healthcheck and mounts, and no active users of either live volume. There was no live write, start, backup, model call or dispatch release.

## Recommendation for the next session

The owner asked to carry this recommendation into a new session. The procedure is proposed, not implemented or approved for live use.

1. Leave the existing stopped controller unchanged. Use its installed HTTP-only healthcheck when starting that same guarded controller for the baseline in a future approved window. Keep the guard-aware healthcheck on the recreated migration candidate. If rollback is permitted, recreate the guarded image with the **original HTTP-only healthcheck** so reversal restores the service settings as well as the image and config. Keep the independent provider digest and guard-route checks for the baseline and rollback, along with all existing health, doctor, store and event gates.
2. Update the [live plan](../plans/2026-12-13-suspended-profile-live-operations-plan.md) and the [runbook's Compose references and rollback steps](../../PILOT_RUNBOOK.md#suspended-option-c-and-composer-profile-migration) to name the exact settings for each phase. Verify that the candidate render differs only by the pinned image and the exact intended healthcheck, and that the guarded rollback render matches the installed service settings. Do not waive the parity gate, adopt newly observed data as the baseline, or add the isolation-only staging network override to live. Get a focused review of the revised procedure.
3. Rehearse the revised create-and-rollback sequence on the isolated retained clone, with no live mounts, network, published ports or model calls. Verify the actual healthcheck on each container and preserve the independent guard verification on the HTTP-only rollback. Leave the clone stopped and capture the receipts. The [stopped-check recipe](../evidence/suspended-profile-rollout/stopped-operator-checks.md#retained-staging-requalification) records which checks already passed and what the earlier staging run covered.
4. After staging passes, rerun the live read-only preflight against the original approved baseline and complete the checks that this attempt did not reach. Use inspected read-only jobs for the stopped file and journal checks; the historical full runner uses a writable Beads probe and is not the read-only recipe. Request a named Tier C window only if preflight passes. The window still requires fresh Rule 1 archives and the separate verified pairing backup under the [operator policy](../OPERATOR_POLICY.md). Dispatch release is a separate decision.

## Evidence and checkout

- Machine-local `~/.local/state/gascity/operator/suspended-live-readonly.MHfxeNg2/`: `healthcheck-comparison.json` shows the exact installed and rendered commands; `result.json` records the failed parity gate; `controller.before.json`, `controller.after.json`, `volumes.*.json` and `final-verification.txt` record the unchanged live target. Keep the raw evidence private.
- The [prior handoff](2026-12-15-stopped-checks-staging-requalified.md) points to the retained clone, reviewed helper inputs and staging evidence. The live plan points to the original approved guarded files, provider and journal baselines; this failed run does not replace those records.
- Resume in this checkout. The reviewed staging helpers, tests and plan changes remain uncommitted on `fix/rule1-volume-snapshot`; a clean checkout at `bb5be25` does not contain them. This session added only this follow-up handoff to the checkout. The original handoff is unchanged. No live operation, commit or publication is authorized by resuming.
