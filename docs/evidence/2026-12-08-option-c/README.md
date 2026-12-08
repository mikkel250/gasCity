# Phase 1a Option C — implemented and verified offline, not installed

**Scope:** additive candidate built from the exact suspended-install image, not from the current source image. No live change, rollout, rollback, dispatch release, or factory model call. Read-only comparison found the original `737a974dabec…` container, same start time, exact image `da1706de4ce5…`, healthy and still natively suspended. The [authorized exact rollback and recreation procedure](../2026-12-08-worker-guard-package/exact-rollout.md) is unchanged; its source checksums still pass. This candidate is not an input to that procedure.

## What changed

- The pinned Superpowers files move byte-for-byte to `/opt/factory/skills`. Both prompts explicitly require the pinned files rather than relying on ambient skill discovery. The unchanged skill revision marker remains in `/opt/factory/pilot-workflow`.
- The exact formulas and gate wrappers move byte-for-byte into a root-owned local pack at `/opt/factory/pilot-gates`. Gas City 1.5.1 resolves its original relative paths against the pack. A compile-only probe accepted absolute out-of-pack paths, but the first native rehearsal quarantined that red check (`escapes trusted roots`); the local import stays within GC's existing trust rules. The shared gate helper, guard and catalog are byte-identical to the installed image. This does not install the separate source branch's later append-only/flat-test gate refinements.
- The launcher refuses stale prompt or formula provenance and changed prepared config before cook. It records the actual `refs/heads/main` (not the frozen task `base`), `config_sha256`, run ID and event cursor in a write-ahead `dispatch.json` before the unchanged native cook route. Only validated cook output confirms the root. The checksum includes the pilot city/pack/role files, packaged formula and executable bytes, launcher/helper, guard, catalog and pinned skill files. It is an explicit pilot input list, not a filesystem-wide hash or versioned profile.
- The candidate's `wait` and `review` recheck the authoritative terminal root plus launch snapshot, current `main`, prepared/current config hash and protected formula provenance. Drift and missing or invalid evidence return `3` without reporting acceptance; GC bead outcomes and gate artifacts are not rewritten. `status` remains observational. A historical dispatch without a snapshot cannot be verified by this candidate; the installed helper and completed live runs are unchanged.

## Reproduce and results

From the repository root, check [sources.sha256](sources.sha256), then run `bash infra/tests/rehearse-option-c.sh`. The script needs the exact local image tagged `gascity-worker-guard-exact:20261208-candidate`; it checks the ID before build and layer ancestry after build. No network, no pulls, and no live mounts; both volumes are allocated for the test. It boots the candidate through a disposable Compose project (`infra/option-c/rehearsal-compose.yaml`) using `create`, inspect, and `start`, matching the exact-pair maintenance shape. A read-only fake Cursor mount replaces the real executable. The script prints its evidence directory, keeps logs there and removes its test container/volumes on exit.

| Check | Observed |
|---|---|
| Candidate image | `sha256:07df5d133b4ec203d74230ea7afb482b214df1622d70ff25e3562f3332f4e6c2` (Linux ARM64) |
| Fresh city | HTTP 200, four doctor checks passed, worker-only guard resolved |
| File protection | UID 10001 could read but not append to or rename the gate wrappers, helper, formulas or pinned skill entrypoints; ancestor directories checked non-writable |
| Parity | Exact gate/helper, formulas, catalog, guard, skill revision and skill bytes matched base |
| Native positive | `run-mxnY3B4C` / `ff-awa`: test author then implementer; red and green passed; `wait` and `review` accepted with intact snapshot; exactly two fake CLI starts, each requested `composer-2.5` |
| Scope negative | Protected green wrapper rejected an unauthorized test-file change in a fresh implementation worktree; no second workflow dispatched |
| Pre-launch negative | Stale local formula refused at prepare; config drift refused before dispatch, with no marker or fake worker start |
| Terminal negatives | `wait` and `review` refused moved/missing `main`, changed/missing config, missing snapshot, malformed snapshot SHA with a trailing newline, changed manifest hash string, and local formula shadowing; authoritative GC pass and gate artifact bytes stayed intact |
| Regression checks | `bash -n`; unchanged stock `wait-pilot-unit.sh`: 82 passed; exact rollout source checksums passed |

A focused native Pi Astra High review identified a malformed-snapshot case: an end-anchor match plus shell newline stripping could accept a non-exact JSON hash. The candidate uses absolute regex anchors and direct JSON equality; the final rehearsal checks both malformed snapshot and manifest cases. This is endpoint verification for a trusted single-UID pilot. It does not detect transient changes restored before the check, defend against malicious edits to dispatch evidence, or establish fresh event delivery/cursor persistence. No upgrade of existing volumes or new live rollback was rehearsed; a separately reviewed, approved pairing/migration would be needed before any installation. Versioned profiles and model attribution are separate work.
