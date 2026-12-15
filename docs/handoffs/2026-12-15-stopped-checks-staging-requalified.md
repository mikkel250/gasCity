---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-15T01:52:21Z"
title: "Stopped rollout checks passed staging requalification"
summary: "The corrected checks passed on disposable volumes and the retained clone. The next step is a fresh read-only live preflight, not a cutover."
keywords: ["gascity", "option-c", "composer-profile", "stopped-preflight", "staging", "rollout"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Confirm the read-only live preflight; only after it passes, prepare a request for a named Tier C maintenance window. No live write, controller start, dispatch release or model use is authorized."
repository: "gasCity"
repo_root_sha: "fa01f28bd755a86020cd1d41b15c49acd936defa688bdb835fe6ca6a1455f0cd"
branch: "fix/rule1-volume-snapshot"
head: "bb5be25fb727fedde5d963c03f7ab9664b77277df8cf8499467617175734ba6b"
---

> **Superseded for resume (2026-12-15):** [Tier C stopped at host routing](2026-12-15-tier-c-stopped-at-host-routing.md). [Tier C approval request](2026-12-15-read-only-live-preflight-passed.md#tier-c-approval-request-owner-sign-off) and [live operations plan](../plans/2026-12-13-suspended-profile-live-operations-plan.md). This document keeps the staging requalification record and evidence paths only.

## Completed

- The owner approved qualifying the stopped-state checks on disposable volumes and on staging if required. Plan and implementation reviews are recorded separately in the [host review log](../evidence/host-review-log.md). The implementation review required repeating the staging round trip. It did not approve live operations.
- The [operator recipe and evidence](../evidence/suspended-profile-rollout/stopped-operator-checks.md) records the corrected checks. They compare a digest of every store record from before startup, verify the five managed files at both running candidate checkpoints, retain read-only postchecks after a failed writable probe, and require all four doctor results. The disposable run exercised the failure paths, including stopping the exact started candidate after prompt drift without reversing or restarting it. All 84 Python tests, 47 event cases, and the new shell refusal tests passed. The full Python suite emitted SQLite resource warnings but exited zero.
- Requalification passed on `gascity-factory-staging-drill-pipff1ps` with the exact guarded/candidate pair, without network, published ports, or live mounts. Both running candidate checkpoints passed `verify-migrated`. The 6 running and 9 stopped observations revalidated through sequence `12027` with no work events. All store receipts matched: 0 sessions, 34 closed beads, 3 workflow roots. Guarded formula hashes and compiled paths matched the baseline. The clone was restored to the exact guarded pair, reverified, and left stopped. No fault was injected on this clone.
- Live stayed stopped. Its Docker ID, image, timestamps, and mounts matched before and after; all four volume identities matched and had no active users at exit. No live data was mounted, written, or freshly inspected during the requalification. No account commands, real worker startup, model calls, or dispatch release ran.

## Start here in the new session

1. Use the [live operations plan](../plans/2026-12-13-suspended-profile-live-operations-plan.md) for the exact image/config pair, live target and evidence required before a window. The recommended next step, after confirming scope on resume, is **read-only live preflight** against the original approved guarded baseline. The recipe's `--files guarded` and `--journal` commands are the read-only parts; use inspected data-only read-only jobs and the original expected files, exact prior journal, provider digest, layer and Docker identity checks. Do not start the controller. The historical runner's full invocation mounts data writable for Beads locks, so it is **not** the read-only preflight. Treat any mismatch as a stop, not a new baseline.
2. If preflight passes, present a Tier C request with the exact image/config pair and a start/end time and timezone. The [operator policy](../OPERATOR_POLICY.md) and [migration runbook](../../PILOT_RUNBOOK.md#suspended-option-c-and-composer-profile-migration) govern the window. The stopped-entry sequence requires fresh live Rule 1 archives before any writable probe, another after the guarded baseline stop before pairing, and another if a started candidate stops for permitted reversal. The fresh, verified `config-pair.py` backup is separate. Neither the older live archives nor the staging manifests qualify for the new window. Partial pairing, uncertain work state, or missing runtime evidence leaves the city stopped; interrupted-layout recovery is outside this request. Dispatch release needs separate explicit approval.

## Evidence and continuity

- Machine-local `~/.local/state/gascity/operator/suspended-checks-requalify.4WuhLBxJ/`: `result.json`, `inputs.sha256`, phase results, manifest directories, `observations.tsv`, final stopped receipt, and the guarded/candidate health and pairing receipts. Retain the clone and keep raw data and private backups out of Git. The [prior Rule 3 handoff](2026-12-14-rule1-backup-and-staging-drill-passed.md) distinguishes the clone startup drill from restoration of the live tarballs.
- Machine-local `${TMPDIR%/}/gc-profile-cutover.cqbyuyRC/operator/` holds the corrected disposable fault evidence and may expire. The repo recipe points to the durable commands. The one-off private staging scripts are evidence, not a live recipe.
- The reviewed and tested changes are **uncommitted** on `fix/rule1-volume-snapshot`, including new helpers and tests. Resume in this checkout; a clean checkout at `bb5be25` does not have them. Preserve unrelated work and do not commit, publish, start live, or expand scope simply by resuming. No changes were installed on live.
