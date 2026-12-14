---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-09T08:51:00Z"
title: "Suspended Composer profile rollout: PR #8 open"
summary: "PR #8 publishes the offline rollout and clean disposable proof. The failed-run inventory review and read-only live preflight remain open."
keywords: ["gascity", "option-c", "composer-pilot-v1", "suspended-rollout", "pr-8"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Review the closed non-pass inventory case on PR #8, then do a read-only preflight before any request for suspended maintenance."
repository: "gasCity"
repo_root_sha: "fa01f28bd755a86020cd1d41b15c49acd936defa688bdb835fe6ca6a1455f0cd"
branch: "docs/suspended-profile-rollout"
head: "73c286d017aab741d8e12d79f31c0e34970f275f92d04dd68a1d304372f93e1e"
---

## Published, tested, and not installed

- [PR #8](https://github.com/mikkel250/gasCity/pull/8) is open against `main`. Its nine-file rollout commit is `73c286d`. The owner authorized the PR and this handoff, not merge, live maintenance, or dispatch release. No live preflight or mutation was performed. No ongoing PR watch was armed in the dirty checkout.
- [Offline evidence](../evidence/suspended-profile-rollout/README.md) records the exact candidate and current guarded rollback image IDs, source hashes, the uninterrupted same-volume suspended cutover and rollback, and the separate migrated fake workflow. All 26 pairing tests and the exact guard, Option C, and profile checksum sets passed. The test fixture used no live data or real Cursor process. The stronger runbook event allowlist passed all 18 captured paused event ranges; the harness itself still uses a denylist.
- [Rollout plan](../plans/2026-12-08-1853-feat-suspended-profile-rollout-plan.md) defines the approval gates and unchanged inputs. The old fresh-volume profile is not the existing-volume candidate: its compiled paths reached legacy wrappers despite the correct formula source. The stock seed is not the rollback target.

## Next steps, in order

1. **Finish PR review.** Verify the inventory procedure on an unambiguous closed non-pass with a missing later gate, such as a red failure with no green file. Confirm the workflow identity and terminal outcome against authoritative GC state and retain the failed gate and the absence of green in the census. The successful-fixture census in the harness is not suitable for this live check. The replay covered successful sling and native-cook records and a prepared-only run, not the non-pass case. Review PR feedback and checks separately; local passes do not establish GitHub CI or merge readiness.
2. **Read-only live preflight, after review and current confirmation.** Use the [suspended migration procedure](../../PILOT_RUNBOOK.md#suspended-option-c-and-composer-profile-migration) to verify the target ID/start time, both volume identities, the actual installed launcher/guard/gate and config against the approved guarded preimage, availability of both pinned images, persisted suspension, and quiescence. Reconcile every legacy dispatch and prepared-only directory with GC and preserve the outcomes. Stop on unresolved drift, ambiguous dispatch, an unaccounted-for event, or any worker or guard activity. Do not prepare, launch, resume, wake, invoke Cursor, or change a live file during this check.
3. **Request explicit maintenance approval only if preflight matches.** Give the owner a specific window and exact candidate/guarded image and config pair. Repeat preflight in the window. Installation, if approved, remains suspended; dispatch release requires another decision. The PR does not authorize either operation.

## Local continuity

- This handoff is local and not committed. `.coderabbit.yaml`, `AGENTS.md`, and the two earlier local handoffs were excluded from PR #8. The host-workflow changes were committed separately as `32dfb6c` on `chore/host-workflow-and-coderabbit-tone` while the rollout PR was being prepared. The shared checkout returned to the rollout branch; recheck the active branch and worktree before any follow-up.
- The raw disposable proof is machine-local in `${TMPDIR}/gc-profile-cutover.0lBJa4bk/` and can expire. The durable, redacted record is in the PR. Do not publish raw backup files, process arguments, or logs.
