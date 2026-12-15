---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-14T09:33:24Z"
title: "Rule 1 snapshot and clone repair passed the disposable rehearsal"
summary: "The helper now passes Docker Desktop archive, clone and tar restore tests on disposable volumes; no live snapshot or staging migration ran."
keywords: ["gascity", "snapshot", "staging", "restore", "suspended-rollout"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Review and integrate the offline repair, then confirm the next stopped snapshot and staging window."
repository: "gasCity"
repo_root_sha: "fa01f28bd755a86020cd1d41b15c49acd936defa688bdb835fe6ca6a1455f0cd"
branch: "fix/rule1-volume-snapshot"
head: "bb5be25fb727fedde5d963c03f7ab9664b77277df8cf8499467617175734ba6b"
---

## Status

The owner confirmed the **offline repair and rehearsal only** after resuming [the snapshot-gate handoff](2026-12-14-suspended-rollout-snapshot-gate.md). That handoff points to the previous stopped preflight, exact image IDs, and run evidence. This session did not recheck the live controller or mount any live or existing staging volume. No live snapshot, pairing backup, staging migration, `gc doctor`/closed-run restore drill, dispatch, wake, launch, or model probe ran.

The repair is uncommitted on `fix/rule1-volume-snapshot`. The previous handoff remains unchanged and untracked. The branch name alone does not preserve the changes; the next session needs this working tree or a reviewable commit of the repair.

## Repair and verification

- [`infra/operator/volume-snapshot.sh`](../../infra/operator/volume-snapshot.sh) selects exactly one exited, non-one-shot controller, verifies its complete mount set, records Docker's actual named-volume metadata, checks for active users, and rechecks source and destination identities. It requires a local GNU tar image by full ID, refuses existing clone volumes, and publishes the v2 manifest only after requested work succeeds. An isolated tar job does not start the controller or pull an image. Tar warnings abort the snapshot, even when tar itself exits zero.
- [`docs/OPERATOR_POLICY.md`](../OPERATOR_POLICY.md#rule-1--snapshot-before-any-live-maintenance-write) gives the updated Rule 1 and clone commands. The clone command no longer archives a second time. Its destinations must be new. No check here is a Docker lock; serialize the stopped window.
- [`infra/tests/rehearse-volume-snapshot.sh`](../../infra/tests/rehearse-volume-snapshot.sh) reproduced the old `.ID` error, then passed on Docker Desktop Engine 29.10.1 with macOS Bash 3.2 and local GNU tar image `sha256:da1706de4ce53edc8fc113b5e0f37d1f6b1551d4055bdcdda08d929cac31acfc`. Both disposable volumes matched their clones and tar restores for contents, numeric ownership, modes, nanosecond mtimes, symlinks, hard links, POSIX ACLs, and `user.*` xattrs. Negative cases include active users, failed Docker queries, ambiguous controllers, wrong/nested/subpath mounts, existing destinations, late clone recheck failure, and tar warnings. Syntax checks, `git diff --check`, and all 32 stopped-preflight unit tests passed. Final disposable containers and volumes were removed.
- Machine-local, temporary fixture evidence: `${TMPDIR%/}/gc-volume-snapshot.iU3TcoPC/`. It contains the v2 manifests, synthetic tarballs, metadata comparisons, and rejection logs. It contains no factory volume data. Fresh-context review identified the nested mount, final clone recheck, and fixture ownership gaps; those were fixed and the rehearsal rerun.

## Remaining rollout gates

The next proposed slice is to integrate the helper and confirm a fresh stopped window against the prior evidence. Verify the stopped state read-only, then take the Rule 1 snapshot before any writable store probe. The narrow pairing backup, full staging migration on copies, and staging restore drill (`gc doctor` and a closed-run check) remain outstanding. The disposable tar restore does not replace that drill. Report staging evidence before requesting Tier C live cutover approval. Dispatch release, wakes, launches, and model probes still require separate direction.
