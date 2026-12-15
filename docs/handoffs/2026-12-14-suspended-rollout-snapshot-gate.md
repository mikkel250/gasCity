---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-14T09:08:59Z"
title: "Suspended profile rollout blocked at the snapshot gate"
summary: "The pinned-image rehearsal and stopped-city checks passed; the snapshot helper cannot identify the correct controller and volumes on this Docker context."
keywords: ["gascity", "snapshot", "stopped-preflight", "option-c", "composer-profile", "staging"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Repair and rehearse Rule 1 snapshot and clone tooling offline before resuming the suspended rollout."
repository: "gasCity"
repo_root_sha: "fa01f28bd755a86020cd1d41b15c49acd936defa688bdb835fe6ca6a1455f0cd"
branch: "main"
head: "bb5be25fb727fedde5d963c03f7ab9664b77277df8cf8499467617175734ba6b"
---

## Status at the stop

The owner asked to install Option C and `composer-pilot-v1` on the existing live volumes, with Rule 1 backups, a full staging migration, and a staging restore drill first. The owner forbade dispatch release, wakes, launches and model probes without a separate message. The [operator policy](../OPERATOR_POLICY.md) and [suspended rollout runbook](../../PILOT_RUNBOOK.md#suspended-option-c-and-composer-profile-migration) govern the remaining steps. This session did not reach the Tier C cutover checkpoint.

Live `gascity-factory` remains stopped with native dispatch suspension set. Its controller is still the guarded image `sha256:da1706de4ce53edc8fc113b5e0f37d1f6b1551d4055bdcdda08d929cac31acfc` and uses the same two volumes. Option C and `composer-pilot-v1` remain offline-verified. No snapshot, narrow pairing backup, staging clone, restore drill, migration or live replacement was run. No dispatch or model spend occurred. This handoff is the only repo change and is uncommitted.

## Evidence

- Offline: `bash infra/tests/rehearse-suspended-profile-rollout.sh` exited `0` in `event-audit`. The full disposable replay is machine-local at `${TMPDIR%/}/gc-profile-cutover.2xGrHWyJ/`; its two volume pairs were retained. The three source checksum sets, exact image ancestry/config comparison, shell syntax, 31 pairing tests and 47 event cases passed. The existing-volume candidate is `sha256:fa60fe64f773243d44c02f219bf87d6c025f07d780c441a621a1e84c6e5d38e9`.
- Stopped preflight: machine-local `$HOME/.local/state/gascity/operator/stopped-preflight-supervised.ZVEqNjLx/` records the earlier authoritative store check: zero session records, 34 closed beads, three matched closed workflow roots, no latches, sustained suspension and journal head `12013`. The live controller and approved volume identities still matched that evidence. The previous probe source predates stricter session-state handling; its empty session result does not depend on that predicate. The current probe's writable store phase was not rerun without a Rule 1 snapshot.
- Machine-local `$HOME/.local/state/gascity/operator/suspended-rollout-snapshot-gate.RsbFDsCI/` contains the fresh read-only `postcheck.json` (`ok`, zero drift, three journal records), job inspection and removal, live identity and exclusivity checks, and copies of the replay result and event index. The protected-layer diff still exactly matched the previous Docker-init entries. The read-only job mounted only live data, checked no `hold`, `inflight` or `history`, and did not start the controller. No candidate controller was created.

## Blocking backup defects

`$HOME/.local/state/gascity/operator/suspended-rollout-snapshot-gate.RsbFDsCI/snapshot-prerequisites.txt` records the failures reproduced with read-only Docker queries. On `desktop-linux`, the snapshot helper's historical controller selector returned the exited `/zen_banzai` one-shot first, not the inspected `/gascity-factory-city-1`. Its volume ID lookups failed because this Engine's named-volume inspect has no `.ID` field. The selector and lookups are in `infra/operator/volume-snapshot.sh` at revision `649552f` (lines 59 and 89–90). The helper also uses `alpine:3.20` for archiving and cloning; that image was not present locally, and no pull was attempted. The helper was not invoked on live with these known defects. No existing stopped containers or volumes were removed.

The next safe step is an offline snapshot/clone repair and rehearsal: require exactly one non-one-shot controller, retain verified volume metadata supported by this Engine, fail closed on errors from exclusivity checks, use an inspected local archive image by ID, and prove file metadata survives clone/restore. Only after that should an approved window continue through Rule 1, the narrow `config-pair.py` backup, the staging clone and restore drill. Report staging evidence and confirm Tier C before any live pairing. Dispatch release remains a separate decision.

Phase 1b planner/context packs and multi-bead batch, external PR publishing/integration queue, Phase 2 reviewer, stage-N replay and compare tooling remain outside this rollout.
