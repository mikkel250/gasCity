---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-14T20:37:26Z"
title: "Rule 1 backup verified and guarded staging clone passed"
summary: "Both live archive hashes matched and the guarded baseline passed on direct clones. Archive restore ran only in the disposable fixture; the Option C/profile migration did not run."
keywords: ["gascity", "rule-1", "snapshot", "staging", "restore-drill", "option-c"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Plan the separate full suspended Option C/profile migration on staging; no live cutover or dispatch release is authorized by this drill."
repository: "gasCity"
repo_root_sha: "fa01f28bd755a86020cd1d41b15c49acd936defa688bdb835fe6ca6a1455f0cd"
branch: "fix/rule1-volume-snapshot"
head: "bb5be25fb727fedde5d963c03f7ab9664b77277df8cf8499467617175734ba6b"
---

## Verified in the confirmed window

- The owner confirmed the stopped backup and staging drill after the [socket-fix handoff](2026-12-14-staging-drill-home-sockets.md). Read-only live preflight on `desktop-linux` matched the stopped controller, guarded image, both volume identities, protected files, suspension and journal baseline. Four exited helpers and two Cursor worker socket paths were verified afresh.
- [Rule 1 and Rule 2](../OPERATOR_POLICY.md) passed. Both archive hashes matched the machine-local manifest listed below. The manifest recorded two verified socket omissions. The separate staging clone manifest recorded the same omissions and two distinct volume identities.
- The guarded controller passed the startup checks on direct clones in `gascity-factory-staging-drill-pipff1ps`: the stopped store check found no sessions and 34 closed beads across three verified roots. The inspected staging controller used the pinned guarded image, only the cloned volumes, no published ports and no network. It became healthy, all four `gc doctor` checks passed, and `pilot-run status` plus the authoritative store matched `run-F0EVhmfk` to the closed passing root `ff-w2y` and its passing red and green gate artifacts. The start-to-stop event audit found no work events.
- The staging controller was stopped and retained with both clone volumes for inspection. The live controller stayed stopped and suspended; the final read-only live check matched the original journal and protected files. Neither volume pair had active users at exit. No model work, live writes, pairing backup, migration, cutover or dispatch release ran. Tarball restoration was verified only in the disposable fixture. No staging controller was started from restored archives in this window, so the [Rule 3 archive recovery drill](../OPERATOR_POLICY.md#rule-3--restore-drill) was not completed. Cursor login and worker startup were not tested.

## Evidence and next boundary

- Machine-local `~/.local/state/gascity/backups/20261214T203329Z/`: `manifest.json`, the two archives, and `restore-drill.json` (`ok: true`, `doctor_exit: 0`, `exclusive_at_exit: true`). The receipt records the successful direct-clone startup, not archive recovery or a fresh Rule 1 snapshot for a future live write.
- Machine-local `~/.local/state/gascity/operator/rule1-restore-drill.pipff1pS/`: `clone/manifest.json`, `stage-preflight.json`, `stage.doctor`, `stage.run-status`, `stage.root.json`, `event-audit.tsv`, `live-post-drill.json`, and final live/staging identity and exclusivity checks. The private scripts and rejected render/inspect attempts are evidence, not a reusable procedure. When using external staging volumes, pin both explicit volume names as the [isolated rehearsal](../../infra/tests/rehearse-suspended-profile-rollout.sh) does; Compose does not project-prefix those volumes by default.
- The snapshot helper, rehearsal, staging Compose override and policy edits from the prior handoff are still uncommitted in this worktree. No code or configuration was installed in the live city. Keep raw archives, socket paths and logs out of Git.
- The next separate slice is the full staging migration in the [suspended rollout runbook](../../PILOT_RUNBOOK.md#suspended-option-c-and-composer-profile-migration), with its narrow pairing backup and candidate-specific checks. This drill proves the guarded baseline can start on the clone, not that the candidate migrates it. Any live cutover still needs a fresh Rule 1 backup and explicit approval; dispatch release requires separate approval.
