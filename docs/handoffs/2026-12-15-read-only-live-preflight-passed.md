---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-15T08:28:47Z"
title: "Read-only live preflight passed; Tier C template and receipts"
summary: "The healthcheck split passed disposable, retained-clone and read-only live checks; live remains stopped. A later Tier C window was approved but stopped at host routing before snapshot A."
keywords: ["gascity", "live-preflight", "healthcheck", "tier-c", "rule-1", "rollback"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Session resume: tier-c routing handoff. For scope template and receipts, use the Tier C request below; live apply needs a verified Composer 2.5 operator in an open window."
repository: "gasCity"
repo_root_sha: "fa01f28bd755a86020cd1d41b15c49acd936defa688bdb835fe6ca6a1455f0cd"
branch: "main"
head: "6e754de22c1e5df98701ccdc1adca2668b5be601527c89f000193885ce146465"
---

> **Superseded for session resume (2026-12-15):** [Tier C stopped at host routing](2026-12-15-tier-c-stopped-at-host-routing.md). Keep using this handoff for the [Tier C approval request](#tier-c-approval-request-owner-sign-off), read-only preflight receipts, and verification history below.

## Where things stand

- PRs #11, #12, and #14 are merged. The owner approved the phase-specific healthcheck split and the read-only retry. That did **not** authorize a live write, controller start, writable store query, model call or dispatch release. A December 15 Tier C window was later approved but [stopped at host routing](2026-12-15-tier-c-stopped-at-host-routing.md) before snapshot A; live maintenance still needs a **new** open window with a verified Composer 2.5 operator named in the approval.
- Keep the existing guarded controller and guarded rollback on the original HTTP-only `CMD` check. Only the migration candidate adds the guard-aware `CMD-SHELL` override. The provider digest and guard route are checked independently in every phase. Both disposable rehearsals and the retained-clone rollback passed; the clone was restored to guarded and left stopped. The focused review caught a dropped prerequisite: the full uninterrupted disposable replay is still required in addition to `--operator-checks`. The runbook restores it, and both runs passed.
- The [read-only live preflight](../evidence/suspended-profile-rollout/stopped-operator-checks.md#read-only-live-preflight) passed on `desktop-linux` against the original approved `gascity-factory` stop. Compose parity, exact controller/image/volume identities, protected layer and files, suspension, guard route and digest, three filesystem runs, and the journal through `12013` all passed. Both probes were removed. The controller remained exited with the original timestamps and neither live volume had active users. No `city-home` mount, writable data mount, archive, pairing backup or authoritative store query took place. The older [healthcheck mismatch handoff](2026-12-15-live-preflight-healthcheck-mismatch.md) is historical, not a current blocker.
- Machine-local evidence: `~/.local/state/gascity/operator/suspended-live-readonly.PSaqVutC/` contains `result.json`, the parity and journal receipts and the before/after manifests; `files-receipt-source` points to the independently validated file probe receipt. Staging evidence is in `~/.local/state/gascity/operator/phase-health-staging.jKiEeQ4n/`; see the [rehearsal record](../evidence/suspended-profile-rollout/stopped-operator-checks.md#phase-specific-healthcheck-rehearsal) for the exact receipts and the staging pre-start correction. Keep raw artifacts private. The private scripts are evidence, not approved live commands.

## Recommended next steps

1. **Owner sign-off on the Tier C request below—not a cutover.** The scoped ask, target table, checklist, and response template are in [Tier C approval request](#tier-c-approval-request-owner-sign-off). Cross-check [target and approvals](../plans/2026-12-13-suspended-profile-live-operations-plan.md#target-and-approvals) for rollback limits and time budget. Reconfirm the original stopped target and current preconditions without starting it or adopting observed drift as a new baseline.
2. **Within the approved window only, follow the [stopped-to-suspended gates](../plans/2026-12-13-suspended-profile-live-operations-plan.md#proposed-stopped-to-suspended-sequence-blocked) and [runbook](../../PILOT_RUNBOOK.md#suspended-option-c-and-composer-profile-migration).** Recheck helpers, archive space and exact home socket omissions. Take fresh Rule 1 archives A before any writable store probe or start, and B after the guarded baseline stop before pairing. Capture and compare the full authoritative stopped store, not just its counts, before starting the guarded controller. Verify a separate fresh five-file pairing backup. Use the historical runner only for the initial stopped phase after snapshot A; use the phase-specific recipe for later stopped probes. Accept the candidate while suspended only after all inspection, health, file, store and event checks pass.
3. **Reverse only from a verified state.** If a started candidate must be reversed, first stop the exact ID and take snapshot C before a writable probe or rollback. Recreate guarded with the two base Compose files and verify the original HTTP-only healthcheck plus the independent guard checks. Uncertain state, incomplete evidence or interrupted pairing means leave stopped and escalate; this procedure does not authorize interrupted-layout recovery or volume restore. Dispatch release is a separate approval even after successful acceptance.

## Tier C approval request (owner sign-off)

This is a **request for a named maintenance window**, not authorization to proceed without your answer. Until you approve the fields below (or send an edited version), operators remain at **Tier A/B only**: no live starts, writable store probes, pairing, or rollback on live volumes.

### What is being asked

Approve **one** supervised window on `desktop-linux` to execute the [stopped-to-suspended sequence](../plans/2026-12-13-suspended-profile-live-operations-plan.md#proposed-stopped-to-suspended-sequence-blocked) and [runbook](../../PILOT_RUNBOOK.md#suspended-option-c-and-composer-profile-migration) for the **first live apply** of the phase-specific healthcheck split (HTTP-only guarded baseline and rollback; guard-aware check **only** on the migration candidate).

Pre-qualification already on record: disposable and retained-clone rehearsals, phase-specific operator checks, and [read-only live preflight](../evidence/suspended-profile-rollout/stopped-operator-checks.md#read-only-live-preflight). This window still requires **fresh** Rule 1 archives, a fresh five-file pairing backup, and live store comparisons—not reuse of rehearsal tarballs alone.

### Exact target (must match at window open)

| Item | Expected value |
| --- | --- |
| Docker context | `desktop-linux` |
| Compose project / service | `gascity-factory` / `city` |
| Exited controller ID | `737a974dabec93412c1c2ca2f078c0808f19a38bd72a42c3769c6c74494e5c15` |
| Last stop (UTC) | `2026-12-13T21:08:57Z` (reverify; do not adopt drift) |
| Live volumes | `gascity-factory_city-data` → `/factory`, `gascity-factory_city-home` → `/home/factory` only |
| Guarded image (baseline + rollback) | `sha256:da1706de4ce53edc8fc113b5e0f37d1f6b1551d4055bdcdda08d929cac31acfc` |
| Candidate image | `sha256:fa60fe64f773243d44c02f219bf87d6c025f07d780c441a621a1e84c6e5d38e9` with protected `pilot-gates` pack import and listed role/formula changes per [plan](../plans/2026-12-13-suspended-profile-live-operations-plan.md#target-and-approvals) |

If any ID, timestamp, mount, or image differs at window open, **stop** and treat as a new decision; do not rebind to a new target.

### Window and scope the owner must name

Please reply with explicit approval of:

1. **Start and end time with timezone** long enough for: Rule 1 snapshot **A** before any writable probe; bounded writable `city-data` store probe(s) with read-only bracketing; one guarded baseline start/stop; snapshot **B**; fresh `config-pair.py backup` and `verify-guarded`; suspended pairing and candidate create/start; acceptance checks (HTTP 200 and Docker health ≤180s; four `gc doctor` checks ≤30s total; ≥35s reconcile); optional conditional guarded rollback; snapshot **C** if the candidate started and must be reversed; **45s** stop grace on every stop; no retries after probe/health timeouts.
2. **This exact image/config pair** (table above)—no tags, rebuilds, pulls, or substitute digests.
3. **Bounded writable store probes** on live `city-data` only for Beads locks in the approved runner/recipe; no `city-home` mount for probes; no authoritative store query outside the qualified recipe.
4. **Conditional guarded rollback only** if acceptance fails after a started candidate—using verified live pairing backup and runbook `rollback` after `verify-migrated`; no volume restore, `recover`, dispatch release, model/Cursor tests, latch clears, or publishing inside this window.
5. **A verified `cursor/composer-2.5` operator session** that will supervise live writes for the whole window. Approving “this session” or a Sol/Codex delegate without a Composer pin does not authorize maintenance (see [host routing stop](2026-12-15-tier-c-stopped-at-host-routing.md) and [AGENTS.md](../../AGENTS.md#host-assistant-workflow-composer-session-plans-sol-executes-by-default)).

**Explicitly not included:** dispatch release, workload runs to test Cursor login or served-model identity, publishing/merge, destructive volume operations, or interrupt-layout recovery.

### Operator pre-window checklist (before the approved start)

- Re-run read-only target checks (controller exited, volumes exclusive, guarded image present).
- Confirm archive disk space for **two** full volume archive sets plus a third if candidate reversal may be needed.
- Render live Compose from the runbook; verify guarded two-file rollback matches HTTP-only healthcheck and candidate override is the only intentional delta.
- Serialize operator access; stage runner, `params.json`, and private evidence per [stopped-preflight inputs](stopped-preflight-live-retry.md#inputs-for-the-approved-window).
- Confirm the named operator session reports `cursor/composer-2.5` (for example via `/model` or `pi --list-models`) before snapshot A.

### Owner response template

Copy, fill, and send (or edit) to approve:

```text
Tier C approved for suspended Composer profile live maintenance:
- Window: [START] to [END] ([TIMEZONE])
- Pair: guarded sha256:da1706de…acfc / candidate sha256:fa60fe64…38e9 as in docs/plans/2026-12-13-suspended-profile-live-operations-plan.md
- Scope: Rule 1 A/B(/C if needed), bounded city-data store probes, one guarded start/stop, pairing, candidate acceptance suspended-only, conditional guarded rollback only
- Not authorized: dispatch release, model tests, publishing, volume restore/recover
- Operator: verified cursor/composer-2.5 session [how identified, e.g. Cursor chat URL or session id]
```

## Checkout and verification

Resume on `main` at the merge commit in `head` (`6e754de`, [PR #14](https://github.com/mikkel250/gasCity/pull/14)). The phase-specific rollout healthcheck split and runbook updates are on `main`; use [PILOT_RUNBOOK.md](../../PILOT_RUNBOOK.md#suspended-option-c-and-composer-profile-migration) and the [live operations plan](../plans/2026-12-13-suspended-profile-live-operations-plan.md) from this checkout.

Historical verification for this handoff: 45 stopped-preflight Python tests, 47 suspended-event cases, rollout helper unit checks, `bash -n`, and `git diff --check` passed. The operational receipts above describe past checks, not the resumed checkout alone.

### Fresh verification after PR #14 merge

On `main` at `6e754de` (re-checked 2026-12-15): 50 stopped-preflight Python tests (`test_live_stopped_preflight_{run,probe,postcheck}`), 47 suspended-event cases (`infra/tests/suspended-event-unit.sh`), 31 `config-pair` tests (`test_option_c_config_pair`), 95 total `python3 -m unittest discover -s infra/tests`, `bash -n` on `live-stopped-preflight-run.sh`, `suspended-rollout-checks.sh`, and `rehearse-suspended-profile-rollout.sh`, and `git diff --check` passed.

Read-only target recheck on `desktop-linux` (no starts, mounts, archives, or store queries): `gascity-factory-city-1` is `737a974dabec…` exited (`2026-12-13T21:08:57Z` finish) on guarded image `sha256:da1706de…`; no running user of `gascity-factory_city-data` or `gascity-factory_city-home`. A separate exited staging-drill controller uses only `gascity-factory-staging-drill-pipff1ps_*` volumes. Stopped timestamps and volume exclusivity still match the [live operations plan](../plans/2026-12-13-suspended-profile-live-operations-plan.md#target-and-approvals); this does not re-query the authoritative store or substitute for a Tier C window.
