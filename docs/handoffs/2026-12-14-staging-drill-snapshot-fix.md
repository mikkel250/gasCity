---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-14T10:18:02Z"
title: "Snapshot label fix verified offline; staging drill still pending"
summary: "The disposable Docker rehearsal reproduced and verified the archive-job label fix; the live Rule 1 snapshot has not been retried with it."
keywords: ["gascity", "rule-1", "snapshot", "staging", "restore-drill", "compose-labels"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Confirm a fresh stopped window, verify the Rule 1 backup, then run the restore drill on an isolated staging clone."
repository: "gasCity"
repo_root_sha: "fa01f28bd755a86020cd1d41b15c49acd936defa688bdb835fe6ca6a1455f0cd"
branch: "fix/rule1-volume-snapshot"
head: "bb5be25fb727fedde5d963c03f7ab9664b77277df8cf8499467617175734ba6b"
---

## Status and scope

The owner approved a staging restore drill, then a narrow repair and one retry when the snapshot refused four exited helpers. After that retry failed, the owner approved the archive-job label fix. The final fix was tested offline only; confirm before another operational attempt. No further snapshot, staging clone, pairing backup, migration, or restore drill ran. Live `gascity-factory` was last verified stopped, suspended, and unchanged on `desktop-linux`. No writable live probe, dispatch release, wake, launch, or model probe ran.

The changes are **uncommitted** in this working tree. Preserve `infra/operator/volume-snapshot.sh`, `infra/tests/rehearse-volume-snapshot.sh` (untracked), `docs/OPERATOR_POLICY.md`, and `infra/operator/compose-staging.yaml`. The two preceding handoffs remain untracked and unchanged. The branch and recorded HEAD do not contain the repair; a clean checkout will not have it.

## What changed and what passed

- [`volume-snapshot.sh`](../../infra/operator/volume-snapshot.sh) still requires one verified Compose controller. The repeatable `--allow-exited-helper FULL_CONTAINER_ID` accounts for inspected exited helpers without Compose one-off labels. It rejects unaccounted IDs, controllers listed as helpers, writable binds, and writable volume aliases. Both manifests record accepted IDs and stopped states.
- The live retry passed initial selection but failed before GNU tar started. The pinned archive image carries `gascity-factory` / `city` labels, which Docker copied onto the newly created tar job. The source recheck correctly refused that unexpected match. Archive and clone jobs now clear both inherited labels at creation; the selector and rechecks were not relaxed.
- [`rehearse-volume-snapshot.sh`](../../infra/tests/rehearse-volume-snapshot.sh) gives a disposable archive image the exact source project/service labels. Red failed at the controller recheck. Green verified both archives, clones, tar restores, metadata comparisons, and prior refusal cases; disposable test resources were removed. Bash syntax, `git diff --check`, and all 32 stopped-preflight tests passed. Independent review of the label fix found no actionable issues.
- [Operator policy](../OPERATOR_POLICY.md) ties cloning and the restore drill to one `STAGING_PROJECT`; the drill pins the image, disables builds and pulls, and requires inspection before starting the exact container ID.

## Evidence (machine-local)

- `~/.local/state/gascity/operator/staging-restore-drill.xgItu2ep/`: `result.json` records the blocked live retry, not the offline fix. `live-identity.json`, `live-volumes.json`, `live-postcheck.json`, and `expected.json` hold the last stopped baseline and historical run census. `snapshot-controller-labels.json` and `snapshot-controller-shapes.json` record the four helper IDs and mounts; reverify them rather than trusting the saved list. `archive-image-compose-labels.json` records the inherited labels. The scratch `checks.sh` is evidence from that attempt, not a runbook: its `source.sha256` predates the final fix, its staging checks were not exercised, and its project was fixed to the default. Use fresh evidence and the current reviewed source for another window.
- `~/.local/state/gascity/backups/20261214T100946Z/` has no manifest and only a zero-byte partial archive. It is not a backup; do not reuse the directory.
- `${TMPDIR%/}/gc-archive-label-fix.LeLWyxXu/` holds `red.log` and `green.log`; `${TMPDIR%/}/gc-volume-snapshot.ora64xCy/` holds disposable manifests and comparison evidence. The OS can clear these directories. Keep private state, raw logs, and archives out of Git.

## Next window

1. Confirm the scope and use the working tree with the reviewed fix. Repeat the read-only stopped preflight against the last verified controller, image, volume identities, and journal baseline. Check that both live volumes have no active users and inspect any helper IDs before listing them. Stop on drift; do not delete or relabel containers to pass the guard.
2. Follow [Rule 1](../OPERATOR_POLICY.md#rule-1--snapshot-before-any-live-maintenance-write) with the [pinned guarded GNU tar image](../evidence/suspended-profile-rollout/README.md#exact-local-images-linux-arm64), a new private backup directory, `--archive-home`, and the verified helper IDs. Require a successful exit, a published manifest with the expected identities, and matching archive hashes before proceeding. No writable live probe is needed for the restore drill.
3. Follow [Rule 2](../OPERATOR_POLICY.md#rule-2--clone-first-live-apply-only-after-staging-success) to copy both volumes into a fresh staging project with `--skip-archive` and the same verified helper IDs. Match the clone identities and use only the copies for the writable stopped store check. For [Rule 3](../OPERATOR_POLICY.md#rule-3--restore-drill), use the exact guarded baseline image, verified config and persisted suspension, no published ports, and network isolation as in the disposable rehearsal. Inspect before start, require health and all four `gc doctor` checks, verify a closed passing run against its recorded root, and audit for unexpected work. Stop the inspected staging container and record `restore-drill.json` plus final live/staging exclusivity evidence.
4. Report the drill separately from the full suspended Option C/profile migration. The [rollout runbook](../../PILOT_RUNBOOK.md#suspended-option-c-and-composer-profile-migration) still requires the narrow pairing backup and a full staging migration before any Tier C live cutover request. Live cutover and dispatch release are separate decisions.
