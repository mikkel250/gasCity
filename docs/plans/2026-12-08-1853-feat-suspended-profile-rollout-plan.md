---
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
title: Plan the suspended Option C and Composer profile rollout
type: feat
date: 2026-12-08
---

# Suspended Option C and Composer profile rollout

## Goal Capsule

Give the operator a rehearsed way to install Option C and `composer-pilot-v1` on the existing city, verify the installation while workers remain paused, and restore the exact current setup if verification fails.

**Authority:** This plan authorizes no live changes. Build the migration helper, rehearsal, and runbook as one offline PR. After review and rehearsal, request separate approval for a specific suspended maintenance window and exact image/config pair. Dispatch release is a later decision. No dependence on the offline attribution PR.

## Product Contract

### Problem frame

The live city runs the exact worker-guard image. The Option C/profile candidate passed from fresh volumes, but the existing city still has local pilot formulas and old prompts. Replacing only its image would leave stale files in use; the new launcher is designed to refuse that layout. Reinitializing would put run history and local login state at risk.

### Requirements

- R1. Keep native suspension in force throughout cutover and rollback. No live prepare, launch, worker wake, Cursor invocation, or smoke workflow belongs to acceptance.
- R2. Preserve both live volumes, credentials, pilot `main`, existing runs and gate evidence, and guard incident history. Preserve the existing Cursor provider and guard, one model seat, `composer-2.5`, role separation, skill revision, and gate behavior.
- R3. Pair the candidate image with a narrow, checked update of the existing city files. Start only after the pair and suspension have been independently verified.
- R4. Restore the actual guarded preimage, not the earlier stock rollback image or its provider config. Stop on an unknown file state rather than overwriting drift.
- R5. Prove upgrade, interrupted migration recovery, and rollback on disposable storage before requesting live approval. Verify health and configuration separately from a future live worker test.
- R6. Preserve completed legacy results as historical evidence. Do not rewrite old manifests to satisfy the new verifier or treat `status` as new verification.

**Out of scope:** GC/Beads/Dolt/Cursor version changes, source-image replacement, new models, provider or profile options, unrelated gate changes, Phase 1b, dispatch release, and served-model or billing validation.

## Planning Contract

### Observed baseline, not maintenance authorization

Read-only inspection on Dec 8 matched Docker context `desktop-linux`, Compose `gascity-factory` / `city`, `first-factory`, container `737a974dabec…`, start `2026-12-08T10:45:15.178266928Z`, healthy with no restarts. The existing `gascity-factory_city-data` and `gascity-factory_city-home` volumes are mounted at `/factory` and `/home/factory`. Native suspension was `true`; bootstrap was complete with no pending markers. `city.toml` matched installed SHA `d73b3db3…`. Both catalog formulas and both old prompt files were present on the data volume. This does not attest to runtime quiescence at a later maintenance window.

| Image | Local image ID |
| --- | --- |
| Current guarded image and rollback target | `sha256:da1706de4ce53edc8fc113b5e0f37d1f6b1551d4055bdcdda08d929cac31acfc` |
| Profile candidate from fresh-volume rehearsal, rejected for the existing-volume rollout | `sha256:ed57dcbbdb38f584dbbe8a4439dbd80c3ff0f2fd63b28315edcbfa977d9e4501` |
| Gate-path derivative selected for the existing-volume rehearsal | `sha256:fa60fe64f773243d44c02f219bf87d6c025f07d780c441a621a1e84c6e5d38e9` |

The fresh-volume image booted on migrated disposable storage and reported the protected formula source, but compiled the checks against the legacy city-local wrappers. A stopped-volume probe proved that explicit protected paths compile correctly for both formulas with the wrappers still present. The owner chose to fix the candidate rather than expand the volume migration. [`build-gate-paths.sh`](../../infra/pilot-profile/build-gate-paths.sh) builds the local derivative with those four paths and the validator's exact path assertion changed. The `composer-pilot-v1` JSON is unchanged. Neither candidate ID is approved for live use. A rebuilt image needs its own identity check and rehearsal; a matching tag is not enough.

### Key technical decisions

- KTD1. Install Option C and the profile together using the additive profile derivative of the exact guarded image. A separate Option C live stop/start would add a second migration without resolving the profile contract. Preserve the existing entrypoint, versions, guard, shared gate helper, and Compose service settings. In the profile derivative, make both formulas' gate paths absolute so they cannot resolve to legacy city-local wrappers. Make the validator require those exact paths. Do not rebuild the default image.
- KTD2. Apply an explicit migration to the stopped city's data volume. Add only the protected pack import to `pack.toml`, replace the two managed prompts with the candidate template bytes, and retire the two verified local `catalog-*` formulas so they cannot shadow the imported pack. Leave `city.toml`, role agent settings, and old gate wrapper files unchanged. If more paths need changing or operator customizations conflict, stop and revise the plan. Do not run `install-config` or bootstrap on the live volume to make it fit.
- KTD3. Treat suspended, stopped, and idle as distinct checks. The health override checks the guard route, not suspension, idle workers, or pairing. Before either controller start, independently verify the stopped volume’s native suspension, complete bootstrap with no pending markers, readable pilot `HEAD`, unchanged `refs/heads/main`, and the existing `pilot` rig at `/factory/pilot` as seen by the entrypoint's rig lookup. The entrypoint can reseed or register a rig even when the city bootstrap marker exists. Prove the read-only rig check works without starting the controller; if it cannot establish the registration, do not start. Use create–inspect–start with pinned images and existing mounts, never plain `docker compose up`.
- KTD4. Snapshot only the files and metadata needed for recovery and record a manifest of protected, unchanged inputs. Store private preimages off-volume; do not copy `city-home`, auth files, or the database. Stage same-filesystem replacements with an interruption record that can distinguish approved old and new states. A multi-file update is not one atomic rename; do not boot from a partial state.
- KTD5. Use the new launcher’s `status` only to inspect historical runs under the candidate. New `wait`/`review` require launch-time identity that legacy runs lack; they can also rerun the green check on eligible runs. Do not use either command as live installation verification. Keep authoritative closed/pass state and existing evidence bytes intact.

### High-Level Technical Design

```mermaid
flowchart LR
    A[Guarded city suspended] --> B[Verify target and quiescence]
    B --> C[Stop controller and capture private preimage]
    C --> D[Pair checked config with candidate image]
    D --> E[Inspect created container before start]
    E --> F[Verify candidate while suspended]
    C -- "stop before a write" --> S[No config change]
    D -- "known interruption" --> Q[Reconfirm suspension and quiescence]
    E -- "bad image or config" --> Q
    F -- "health or config fails only" --> Q
    F -- "unexpected work or lost suspension" --> H[Leave stopped for operator resolution]
    Q -- "all safety checks pass" --> R[Restore guarded files while stopped]
    Q -- "unknown state or wrong mounts" --> H
    R --> G[Verify and restart guarded preimage suspended]
    R -- "unknown file state" --> H
```

The host operator selects the exact project, mounts, and images. A network-disabled one-shot job with only the verified data volume pairs files while the controller is stopped. The candidate controller starts only after host inspection and pair verification. No pairing job starts GC or mounts the login volume.

## Implementation Units

### U1. Build an offline pairing and recovery helper

**Covers:** R1–R4. **Depends on:** The verified exact image inputs and real layout above.

**Files:** New `infra/option-c/config-pair.py`, `infra/tests/test_option_c_config_pair.py`. Use `infra/worker-guard-exact/config-pair.py` as the reference, not as the migration command.

**Approach:** Define a versioned private backup with path allowlist, expected pre/post SHA-256, presence, ownership, mode and mtime. Validate target context/container/mounts on the host, then check native suspension, bootstrap and each expected file inside the job before any write. Check the pilot and rig before each controller start (KTD3). Refuse symlinks, unexpected links/metadata, partial backups, unexpected file content, or a second running mount user. Reject any planned delta other than KTD2, including an existing conflicting pack import. Keep backups and an interruption record available even if container creation fails. When suspension and quiescence are confirmed, recover only recognized pre/post states, then verify the full original set. Keep raw config and provider values out of logs.

**Test scenarios:** Exact preimage produces only the planned pack, prompt, and formula changes; rollback restores bytes, metadata and original presence. A missing file, edited prompt/formula, wrong guard/config identity, conflicting import, link, bad backup, or unavailable suspension refuses without mutation. Interrupt after each managed write/retirement; recover to the original set from the recorded state, and refuse an unrecognized third state. Repeated verification performs no update.

### U2. Rehearse the migration and reversal on an existing city

**Covers:** R1–R6. **Depends on:** U1.

**Files:** New `infra/tests/rehearse-suspended-profile-rollout.sh`; use `infra/tests/rehearse-worker-guard-exact.sh`, `infra/tests/rehearse-option-c.sh`, and `infra/tests/rehearse-pilot-profile.sh` as references. Keep the historical harnesses and source checksum sets intact.

**Approach:** Use uniquely named disposable volumes checked before every creation and cleanup, a dedicated Compose project, no network, and read-only fake Cursor fixtures. Follow the stock leg of the previous exact-pair rehearsal to seed the city with a completed sling-format fake run. The exact guarded image still has the stock bootstrap template; before using it as the baseline, stop the fixture, pair its config using the previous procedure and verify the resolved guard route and live-equivalent config shape and metadata. Retain the original sling evidence without a new snapshot. Add a closed native-cook fake run under the verified guarded baseline so the inventory handles both record shapes. Capture baseline hashes and quiesce/suspend the fixture. On the same volumes, prove cutover, suspended acceptance, and full rollback to the original guarded image. In a separate disposable case, exercise the migrated candidate with one new fake native workflow and check its profile launch snapshot and red/green acceptance. Never resume the rollback rehearsal fixture to demonstrate that second result.

**Test scenarios:** The paused cycle preserves mounts, bootstrap, `main`, the full inventory of sling and cook runs, guard history and suspension. Wrong image, volume, non-quiescent state, or malformed/unmatched dispatch refuses before a write. A missing rig or unreadable pilot `HEAD` refuses before either entrypoint runs. Bad candidate config triggers the checked rollback path; an unexpected worker start, changed queue/session/incident, or lost suspension leaves the fixture stopped without restoring or restarting it. Wrong compiled check paths fail the candidate or rollback check even if the formula source is correct. In the separate fake workflow, both roles request `composer-2.5` in their own stages and native `wait`/`review` accept the new run with the exact profile and config snapshot. No real CLI can be invoked in either fixture.

### U3. Write the operator procedure and the approval gate

**Covers:** R1–R6. **Depends on:** U2 evidence.

**Files:** `PILOT_RUNBOOK.md`, `FACTORY_SETUP.md`, new `docs/evidence/suspended-profile-rollout/README.md`.

**Approach:** Record the exact rehearsed pair, scoped deltas, redacted comparisons and stop rules in the repo. Require a fresh approved maintenance-window preflight: exact context/project/container/start/mounts; both local image IDs; operator freeze; no open workflow, ambiguous dispatch, active or sleeping model session, guard `hold`/`inflight`, worker descendant, or concurrent volume user. Inventory every existing dispatch, including older sling records, and match each confirmed root to its run and formula in authoritative GC state. An empty, malformed, unreadable, duplicate, or mismatched record blocks the cutover; record prepared-only directories separately without treating them as confirmed runs. Snapshot each run's manifest/dispatch/gate inventory, pilot `HEAD` and `main`, rig registration, resolved provider and both formulas’ source and compiled gate paths without logging secrets. Compare the full run inventory after both starts; restore the captured original sources and gate paths on rollback. Recheck exclusive mounts and suspension before any write. The plan does not give permission to execute that runbook.

## Verification Contract

| Gate | Evidence required |
| --- | --- |
| Before requesting maintenance approval | Pairing tests pass, including interruption and drift. The exact existing-volume rehearsal verifies both directions on the same volumes. The separate fake-worker case verifies the migrated profile and its native gates. Previous source checksum sets still pass. Record image IDs, hashes, Compose settings, and results. |
| After a separately approved candidate start | Confirm exact image and protected formula sources. Inspect both formulas with `gc formula show … --json` to verify the compiled checks resolve exactly to `/opt/factory/pilot-gates/assets/pilot/check-red` and `/opt/factory/pilot-gates/assets/pilot/check-green`. Check pinned skills, launcher, helper, and profile hashes and file protection. Run the read-only profile validator in the city directory. Verify HTTP 200, the four bounded doctor checks (`config-valid,config-refs,config-semantics,controller`), guard route, and unchanged provider/role inputs. Confirm suspension, zero worker starts, unchanged sessions/queues/incidents, unchanged pilot refs and legacy outcomes, and unchanged full run inventory over at least one normal reconciliation interval (35 seconds in the prior rehearsal). A health check alone is not acceptance. |
| If health, image or config verification fails | Keep dispatch frozen and stop the candidate if started. Roll back only if the exact target, private preimage, persisted suspension, exclusive data volume, and unchanged queue/session/guard state can still be verified. Restore only recognized file states. Inspect the recreated **current guarded image** and prove KTD3 before starting. Repeat baseline health, suspension, queue/incident, full run inventory, and original formula source/compiled check path comparisons. |
| If a worker starts, queues/sessions/incidents change, or suspension is lost | Stop and leave the city stopped for operator investigation. Do not continue routine restoration or start either image: exclusive mounts alone do not explain what ran or changed. Preserve evidence; do not clear latches, reset volumes, or rewrite run records. Unknown target, mount, backup, or recovery state also blocks restart. |

## Definition of Done

The reviewed offline helper, rehearsal, and runbook give the operator enough evidence to request a suspended install. The rehearsal proves that the existing guarded layout can be migrated and restored without touching login state, moving `main`, rewriting legacy runs, or starting workers during the suspended cycle. The signed-off rehearsal report does not grant installation or dispatch release. No live mutation is part of executing this plan.

### Sources

- [Setup brief, §§2.6, 4.1–4.2, and 13](../../gas_city_software_factory_setup_brief.md): phase gates and approval boundaries.
- [Exact guarded install](../evidence/2026-12-08-worker-guard-package/suspended-installation.md) and [exact rollout procedure](../evidence/2026-12-08-worker-guard-package/exact-rollout.md): installed pair and previous stopped-controller pattern, not authority for this upgrade.
- [Option C evidence](../evidence/2026-12-08-option-c/README.md) and [Composer profile evidence](../evidence/2026-12-08-pilot-profile/README.md): fresh-volume candidate checks; no existing-volume migration proof.
- [`infra/start-city.sh`](../../infra/start-city.sh), [`infra/option-c/verification.sh`](../../infra/option-c/verification.sh), and [`infra/pilot-profile/validate-profile.py`](../../infra/pilot-profile/validate-profile.py): bootstrap, protected formula lookup, and what can be checked without dispatch.
