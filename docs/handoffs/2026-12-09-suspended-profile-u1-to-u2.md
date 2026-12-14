---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-09T03:44:16Z"
title: "Suspended profile rollout: U1 verified offline, U2 next"
summary: "The Option C pairing helper passes local crash-recovery tests. The next slice is the Composer profile cutover and rollback rehearsal on disposable volumes."
keywords: ["gascity", "option-c", "composer-pilot-v1", "suspended-rollout", "u2"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "U2 only: prove stopped-volume preflight, then rehearse the upgrade and exact rollback on disposable storage."
repository: "gasCity"
repo_root_sha: "fa01f28bd755a86020cd1d41b15c49acd936defa688bdb835fe6ca6a1455f0cd"
branch: "docs/suspended-profile-rollout"
head: "d172e211f4d3dc8a569d727f858628864497291a3e7ce298e4b9447c1ee42bd3"
---

## Resume in the same checkout

The [reviewed rollout plan](../plans/2026-12-08-1853-feat-suspended-profile-rollout-plan.md) is the source of truth. Read U2 and the Verification Contract before changing anything. At capture, the plan, [helper](../../infra/option-c/config-pair.py), [tests](../../infra/tests/test_option_c_config_pair.py), and this handoff are untracked; [AGENTS.md](../../AGENTS.md) is modified. Nothing was staged, committed, or pushed on this branch. A fresh clone or separate worktree will not contain those files. The draft attribution PR #7 is unrelated to the rollout.

The owner asked the session model to own planning, hard debugging, review, and acceptance and use Composer 2.5 only for clear, bounded execution. See `AGENTS.md` for the host routing rule; it does not change the factory profile.

## Verified locally, not installed

U1 changes only the pack import, two prompts, and two local formulas. The helper checks the recorded installed preimage, writes a durable intent tied to the backup before file changes, and restores only a recognized migrated prefix. Use `recover` with the original private backup after any interruption; a partial state without matching intent refuses. `verify-guarded` and `verify-migrated` require suspension and do not write. The helper does not prove Docker target, volume exclusivity, pilot `HEAD`, or rig registration; those are host rehearsal responsibilities.

- `python3 -B -m unittest infra.tests.test_option_c_config_pair -v`: **26 passed**; includes failures before/after file changes, during directory sync, and during recovery itself. The real-volume behavior is not tested yet.
- Tracked and untracked whitespace checks passed. Exact guarded rollout, Option C, and profile source checksum sets passed. The older `package-sources.sha256` has three mismatches (`.dockerignore`, `infra/worker-guard.sha256`, `infra/tests/rehearse-worker-guard-package.sh`); each input is byte-identical to `HEAD`. Do not regenerate the historical pins to make the check green.
- At the last live observation the city was healthy and natively suspended. U1 used only local files and synthetic fixtures; no Docker was run for U1. Installation and dispatch release are separate approvals. This handoff grants neither.

## U2 entry point

1. Prove the read-only pre-start probe on a **stopped disposable fixture**: readable pilot `HEAD`, unchanged `refs/heads/main`, exact `pilot` rig at `/factory/pilot`, and refusal when the rig is missing. `infra/start-city.sh` can seed or register even with the bootstrap-complete marker. If the probe needs a running controller or writable volume, resolve that before relying on it.
2. Use the [historical exact-pair rehearsal](../../infra/tests/rehearse-worker-guard-exact.sh) to seed the disposable sling run with the stock image and pair the fixture to the guarded baseline. The stock seed is **not** the rollback target for this upgrade; roll back to the current guarded image and its verified original config. The rollout plan records the image IDs. Keep the disposable environment network-disabled with fake Cursor mounts and no live storage or credentials.
3. Prove the paused old-to-new-to-old cycle, including interrupted recovery, the full legacy run inventory, and compiled gate paths in both directions. Run the new fake native workflow only in a separate disposable fixture. U3 follows U2 evidence; do not start live maintenance.

Optional machine-local [U2 preparation notes](/Users/mikkel250/.local/state/gascity/operator/suspended-profile-u2.VIdbavPZ/rehearsal-notes.md) compare the old harnesses and flag which checks not to carry forward. The reviewed rollout plan and current source take precedence.
