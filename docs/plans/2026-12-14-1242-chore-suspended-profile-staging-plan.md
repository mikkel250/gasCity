---
title: Suspended Option C and Composer profile staging - Plan
type: chore
date: 2026-12-14
---

# Suspended Option C and Composer profile staging - Plan

## Goal Capsule

- **Objective:** Give the owner evidence that the pinned Option C and Composer profile pair can start against the factory's existing data and be reversed, without changing pilot history or starting workers.
- **Means:** Run the [suspended migration and rollback procedure](../../PILOT_RUNBOOK.md#suspended-option-c-and-composer-profile-migration) on the retained staging clone, from the exact guarded preimage back to that same preimage.
- **Authority:** The owner confirmed planning only. The host operator supervises the staging window directly under [Tier B](../OPERATOR_POLICY.md#agent-autonomy-standing-tiers). The runbook supplies commands and refusal conditions; this plan supplies the staging target, evidence, and differences from the live recipe. No repository implementation, publishing, or live operations are part of this plan.
- **Stop boundary:** If identity, exclusivity, suspension, journal continuity, or work state cannot be proved, stop the verified staging controller if it started. Retain the clone and evidence; do not restore or restart it on an uncertain preimage.

---

## Product Contract

### Summary

Prove a complete no-model staging round trip: capture the guarded preimage, pair and accept the pinned candidate, restore and re-accept the guarded baseline, then leave staging stopped. Test interruption recovery only when needed; the injected failure belongs to the disposable rehearsal, not this clone.

### Problem Frame

The December 14 [handoff](../handoffs/2026-12-14-rule1-backup-and-staging-drill-passed.md) records a passing guarded startup on copied volumes, not a candidate migration. The [disposable replay](../evidence/suspended-profile-rollout/README.md) proved the migration and rollback mechanics, but its seeded runs and fake Cursor do not substitute for this clone's actual guarded layout and history. The live tarballs were not used to start the staging drill.

### Requirements

**Isolation and continuity**

- R1. All jobs and controller starts target only the named clone. Both live volumes and the live controller remain untouched by writes or lifecycle operations.
- R2. Stage stays natively suspended throughout. No new work, queue, session, or incident changes are allowed. Do not wake, resume, prepare, launch, run Cursor account commands, or invoke a model.
- R3. Both endpoints preserve pilot refs, the rig and the full historical run/store inventory, including outcomes, file metadata, and absent artifacts.

**Migration and reversal**

- R4. The candidate passes the runbook's exact image/config, health, profile, and protected formula and compiled gate checks.
- R5. A verified off-volume pairing backup restores the actual guarded files and formula resolution. The restored guarded controller passes the runbook checks before the operator stops it and retains both volumes.

### Scope Boundaries

- No rebuild, pull, image substitution, worker fixture bind mounts, network access, or data/volume deletion. Do not change `city.toml`, the roles, provider setting, or legacy evidence to get a pass.
- No tarball-restore drill, Cursor login test, real worker startup, served-model attribution, or dispatch release. A staging pass is evidence for a later decision, not authority to act on live.

---

## Planning Contract

### Target and evidence

- Use `desktop-linux`, Compose project `gascity-factory-staging-drill-pipff1ps`, service `city`. The only allowed controller mounts are `gascity-factory-staging-drill-pipff1ps_city-data` at `/factory` and `gascity-factory-staging-drill-pipff1ps_city-home` at `/home/factory`.
- Pin Linux arm64 guarded `sha256:da1706de4ce53edc8fc113b5e0f37d1f6b1551d4055bdcdda08d929cac31acfc` and candidate `sha256:fa60fe64f773243d44c02f219bf87d6c025f07d780c441a621a1e84c6e5d38e9` from the [offline evidence](../evidence/suspended-profile-rollout/README.md#exact-local-images-linux-arm64). The fresh-volume parent is not a substitute.
- Machine-local drill record: `~/.local/state/gascity/operator/rule1-restore-drill.pipff1pS/`. Use `clone/manifest.json` for both source and clone volume identities. Use `stage-preflight.json`, the staged event observations and `live-post-drill.json` for the last verified state. The clone's last store check recorded three sling runs, no prepared-only directories or sessions, and 34 closed beads including three verified roots. `run-F0EVhmfk` / `ff-w2y` is the known passing spot check, not the whole census. The old private scripts and failed renders are evidence, not commands to replay.
- Machine-local source backup and drill receipt: `~/.local/state/gascity/backups/20261214T203329Z/`. The source and clone manifests agree on the two verified home socket omissions. Read-only planning checks matched the four volume identities to the clone manifest, saw both guarded controllers exited and all four volumes without active users, and confirmed both pinned images are present. These checks do not establish today's config, store, or journal baseline for a later window.

### Key Technical Decisions

- KTD1. **Reuse the drilled clone only if its identity and baseline still match.** This compares the candidate against the actual guarded layout and exercises the exact reversal on the same volumes. Stale evidence is a stop, not a reason to switch projects, recreate volumes, or recopy live on the fly.
- KTD2. **Bind external volumes by explicit names and disable networking.** Render with `compose.yaml`, `infra/operator/compose-staging.yaml`, both pinned-image and guarded-health overrides under `infra/worker-guard-exact/`, and a last, private staging-only override. Set both external `name` values from the clone manifest and require `network_mode: none`. Use explicit context and project, `--env-file /dev/null`, and clear conflicting Docker/Compose overrides. Validate the rendered config and the created containers independently. Require the normal `factory` user and bootstrap command, `init`, dropped capabilities, `no-new-privileges`, guarded healthcheck, no restart policy, no published ports, no build or pull, and exactly the two cloned mounts. No binds or extras.
- KTD3. **Separate the volume snapshot record from the narrow pairing backup.** The source Rule 1 record predates this staging window. Record the stopped staging target in a new manifest before the first staging write; a manifest-only snapshot is sufficient for the staging target record. This does not replace the five-file `config-pair.py backup` taken at the last confirmed guarded stop, checked by checksum and `verify-guarded`. Immediately before each `install`, `recover`, or `rollback`, compare the recorded checksum to the exact private input that will be passed on stdin. A mismatch blocks the write: `verify-migrated` checks that the retired formulas are absent, so it cannot independently establish their original metadata. Keep backups and evidence in a new private, persistent host directory and never log backup contents.
- KTD4. **Use a continuous journal plus authoritative store and process checks.** Start the strict audit from a verified retained staging cursor and confirm the retained journal still matches the drill through its last verified stop. Carry one covered range across guarded baseline, candidate, rollback, and final stop. Use the runbook's running and stopped modes, retain each boundary and compare startup and end-of-interval observations. Allow only `controller.started` and `storage.binding.not_configured`. A healthy endpoint or a quiet final process list is not enough.
- KTD5. **Verify the stopped pair after creation and before start.** For each replacement, create without build or pull and inspect the sole `created` container and both mounts against KTD2. After inspection, run the endpoint's `verify-*` action and repeat the stopped checks against that endpoint. Confirm all jobs exited, neither clone volume has an active user, and the inspected ID is still the sole `created` controller. Start only that full ID. Never use `compose up`.

### High-Level Technical Design

```mermaid
flowchart TB
    A[Stopped clone and recorded baseline] --> B[Guarded running capture then stop]
    B --> C[Verify stopped state and save guarded pairing backup]
    C --> D[Pair and accept candidate while suspended]
    D -->|Accepted then stopped| H{Verified safe to reverse?}
    D -->|Failure then stopped| H
    H -->|Complete migrated pair| E[Roll back to guarded]
    H -->|Recognized interruption| I[Recover guarded pair]
    E -->|Restore succeeded| F[Verify and re-accept guarded pair]
    E -->|Interrupted| H
    I -->|Recovery succeeded| F
    F --> G[Stop, verify and retain clone and evidence]
    H -->|Unknown or work drift| J[Leave stopped without restoring]
```

The failure branch is not a success path. A clean rollback after a candidate failure does not count as a passing migration.

---

## Implementation Units

### U1. Qualify and freeze the two targets

- **Requirements:** R1, R2, R3; KTD1–KTD4. **Dependencies:** Passing disposable replay, source backup and prior staging drill.
- **Approach:** Serialize operator work for the window. Use only read-only live observations to compare the exact stopped controller, mounts, protected preimage, volume identities, exclusivity, suspension, and journal to the prior live evidence. Do not run the writable live store probe. On staging, verify the exact recorded exited controller, mounts, image, no-network configuration and expected volume identities. Record the new staging snapshot manifest before any staging write, including the stopped authoritative store probe. Recheck guarded data, bootstrap markers, pilot commits, rig, session/queue/incident state, and the retained journal before restarting that exact inspected clone controller. Capture the runbook's full running guarded baseline before stopping it with the 45-second grace period. Check health and quiescence before using that capture as a baseline.
- **Patterns:** `infra/operator/volume-snapshot.sh`, `infra/operator/live-stopped-preflight-run.sh`, `infra/operator/live-stopped-preflight-probe.py`, `infra/operator/live-stopped-preflight-postcheck.py`. Reuse the inspected-job and postcheck patterns, not the live wrapper or its fixed historical journal shape.
- **Verification:** Missing evidence, mismatched volume identity, duplicate controller, any active volume user, layer drift or changed baseline blocks the first start or write. Record the full one-to-one run/root census by workflow ID, run, formula and outcome, including artifact hashes/metadata and explicit absences, plus pilot refs, full store and provider comparisons, formula sources/digests and compiled checks, protected city files, and guard/process checks. Retain digests instead of private provider values or process arguments.

### U2. Back up, pair, and accept the candidate

- **Requirements:** R1–R4; KTD2–KTD5. **Dependencies:** U1.
- **Approach:** While stopped, recheck volume users, bootstrap, suspension, guard, Git/rig, census, store, and the event range. Use inspected, bounded, networkless one-shot jobs against the clone's data volume only; no `city-home` or bootstrap. Filesystem/Git/rig/backup/verify probes mount read-only. Only store probes that need Beads locks and the pairing writes get a writable data mount. Follow store probes with a read-only comparison of the expected files for that phase and the journal. Confirm no extended attributes on the five managed files and no default ACLs on their parents. Save `backup` with no clobber to a `0600` file in a `0700` directory, checksum it, then run `verify-guarded`.
- **Approach (switch):** Run `install` with the candidate and the verified backup per KTD3. Preserve the stopped guarded container's evidence before Compose replaces it. Follow KTD5 with `verify-migrated` and the candidate image, which can resolve the imported pack during the stopped checks. Do not tear down the project.
- **Verification:** Require HTTP 200 on the in-container status endpoint, Docker health within 180 seconds, and the four `gc doctor` checks (`config-valid,config-refs,config-semantics,controller`). For both `catalog-cli` and `catalog-whitespace`, verify formula provenance independently from the compiled red/green exec paths. Both sources resolve under `/opt/factory/pilot-gates/formulas`; the compiled checks must be exactly `/opt/factory/pilot-gates/assets/pilot/check-red` then `/opt/factory/pilot-gates/assets/pilot/check-green`. Match the protected image assets and permissions, run the baked `validate-profile.py`, and compare resolved Cursor provider and roles to baseline. Match R2 and R3 at startup and after at least 35 seconds of normal reconciliation. Use `pilot-run status` for the historic spot check, not `wait` or `review`.

### U3. Prove exact reversal and leave the clone stopped

- **Requirements:** R1–R3, R5; KTD2–KTD5. **Dependencies:** U2 for a passing round trip.
- **Approach:** Capture the candidate's running comparison if it started, then stop it and repeat the stopped checks. Both observations must support reversal when the candidate started. For a completed migration, require `verify-migrated` before guarded `rollback`. For a recognized interrupted install or rollback, use guarded `recover` instead after rechecking the same stopped-state vetoes. Apply KTD3 before either write. An unknown state, lost suspension, unfamiliar event, model activity, or changed session, queue or incident vetoes restoration. If `install` refused and the pair is still verified guarded, no restoration is needed. Do not start a controller to diagnose a partial import.
- **Verification (running):** After successful `rollback` or `recover`, follow KTD5 with the exact guarded image and `verify-guarded`. Verify health, doctor, role/provider identity, guard state, R2 and R3 for another 35-second reconcile interval, and the original formula hashes and compiled checks under `/factory/city/assets/pilot`.
- **Verification (final stop):** Stop the verified guarded ID. Repeat the stopped census, authoritative store, persisted suspension, pilot/rig and guard checks. Follow the writable store query with the read-only comparison of protected files and the contiguous journal through shutdown, then run `verify-guarded` and confirm final exclusivity. Check the live stopped controller and volumes again with read-only observations and verify the live journal and protected data have not drifted.

---

## Verification Contract

Use [runbook steps 1–5 and the suspended event range check](../../PILOT_RUNBOOK.md#suspended-option-c-and-composer-profile-migration). The [pairing unit suite](../../infra/tests/test_option_c_config_pair.py), [suspended-event unit suite](../../infra/tests/suspended-event-unit.sh) and [disposable replay](../../infra/tests/rehearse-suspended-profile-rollout.sh) are the evidence for deliberate fault cases. Do not inject their faults or run their seeding code against the staging clone.

At each transition, save the checked IDs and mount mapping, before/after comparison, journal start/API head/stopped end, allowed event summary, and action outcome before moving to the next phase. Keep full inspection and backup artifacts private; publish or commit none of them. A partial run has a failed or blocked phase and the last verified state, not a pass.

## Definition of Done

The pinned candidate passed on the original staging clone, the exact guarded preimage was restored and re-accepted on those same volumes, and staging finished stopped and suspended. Report the private evidence path and phase outcomes, the preserved run/queue/session/guard state, and the final read-only live comparison. Retain the clone and backup; no cleanup of persistent volumes. A later live cutover still requires a fresh Rule 1 snapshot and explicit per-window approval; dispatch release is a separate owner decision.
