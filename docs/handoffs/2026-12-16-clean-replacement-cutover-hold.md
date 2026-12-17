---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-17T00:08:57Z"
title: "Clean replacement rehearsed; cutover on hold"
summary: "Two suspended standard-health boots passed on disposable volumes; authority, work-state and routing checks remain before replacement cutover."
keywords: ["replacement-first", "tier-c", "suspension", "cutover"]
cwd: "/Users/mikkel250/coding/gasCity"
branch: "docs/rule3-archive-recovery-handoff"
head: "0565eb6465b8925fe9e8f40967a3f2f63b9bd5c33d34f4f57acfb60a7b718c9a"
resume_focus: "Physical-store qualification parked; cutover on hold. Do not repeat disposable diagnostics or infer live authority."
---

## Where we stopped

The owner plans to commit from Cursor and requested a handoff and context compression. No commit, push, cutover or permanent provisioning was performed. A quota reset is not operational approval. Confirm the intended stopped-only endpoint with the owner before treating it as settled. The older in-place window and default do not authorize replacement cutover.

The [replacement-first policy in force at the time](https://github.com/mikkel250/gasCity/blob/053a3441c6ecf30890adc3b4e55674159cef1de8a7a1d68da4a87f54aaf28fc9/docs/OPERATOR_POLICY.md#upgrade-strategy--replacement-first) covered significant changes and allowed proven narrow changes in place. It was superseded by the [current operator policy](../OPERATOR_POLICY.md). For this pilot, in-place work was tried first but blocked on archive request custody and continuous authority. The fallback uses the pinned Option C + `composer-pilot-v1` candidate on newly provisioned storage, without importing disposable history. Keep the original intact. The [earlier handoff](2026-12-16-tier-c-supervision-and-verified-copy.md) covers the parked in-place plan and why more recovery automation was not pursued.

## Verified evidence and limits

Private paths below are under `~/.local/state/gascity/operator/` on this Mac, not Git. See the [host review log](../evidence/host-review-log.md) for the author and reviewer runs and evidence links.

- `clean-suspended-smoke._awol06v/smoke-attempt/SMOKE.json`: native suspension before supervisor start, two healthy starts of the same isolated controller and final stop. The exact first-start city recomputation corrected zero rows under Beads 1.3.2 and did not repeat on boot two. The fixture-only exception leaves shared journal rules unchanged.
- `clean-standard-health-render.oVVlckPA/standard-health-attempt/STANDARD-HEALTH.json` (SHA-256 `75d2506a5a587fb9bfc7cad8f20f345013f36f5cd7f11ae93cf57df60ce94173`): seven observations, two distinct suspended starts of one unmasked Compose controller, HTTP 200 and four passing `gc doctor` checks per boot, two ≥35-second windows, no observed dispatch, final verified stop. The packet passed 33 offline tests. Held attempts and disposable volumes are not deployment inputs. The network was disabled, no credentials were used, and authoritative stores were explicitly unverified. No network-enabled, credentialed, or cutover proof follows.
- The ordinary pilot Beads query returned zero issues but restarted a proxy after quarantining a stale PID record; strict read-only is unsupported in proxied mode. Do not assume status, doctor or work-store queries are nonmutating. The narrowed disposable test did not waive cutover work-state checks.
- Last read-only inspection of original `desktop-linux` `gascity-factory/city` matched `tier-c-preflight.YoreyYWr/controller.json` byte-for-byte; neither original volume had a running user. This does not establish current authoritative work state or continuous custody. Repo defaults still reference the old project; a name-filtered `launchctl list` found no matching jobs but was not a complete consumer inventory.

## Later checkpoint: stop here

PR #15 merged and local `main` was fast-forwarded to `fbc84ac`. The owner approved continuing toward a designation-only endpoint, not a live window. The final disposable inventory diagnostic completed: city, sessions and pilot each returned zero records and passed exact response checks. The candidate was stopped and retained. See the [host review log](../evidence/host-review-log.md) for the `DIAGNOSTIC-HOLD.json` receipt and storage comparison. Scope disclosures and proxy roots support routing but do not attest to the exact physical database for each query. Unchanged manifest hashes do not prove unchanged logical working state. Stock commands did not yield both proofs; the owner directed us to proceed with parking this qualification rather than add instrumentation. Do not rerun the diagnostic. The old work boundary also remains unresolved; no provisioning, cutover or dispatch release is approved.

## Remaining cutover gates if reopened

The draft `clean-cutover-design.rapZpvZh/CHECKLIST.md` and independent review `a1a0b859-7550-4fa4-9721-d778f1800e57` are design evidence, not commands to run. The review supersedes the draft's registry suggestion: if the audit confirms no active consumers, use one explicit, pinned context/project/Compose invocation in the runbook. If there are consumers, enumerate and retarget or disable them under the reviewed procedure. Do not build a registry by default.

1. Finish the read-only routing and old-boundary evidence audit. Affirmatively reconcile outstanding work and incidents; do not substitute historical store counts or Docker metadata for current evidence. Qualify the missing scoped fresh-store observation, including its effects, on disposable storage if the route remains viable.
2. Qualify the exact permanent invocation on a disposable sibling before separately authorized provisioning. Proposed permanent target: `desktop-linux`, `gascity-factory-clean-v1/city`, fresh volumes. Keep both factories stopped and suspended at designation; no credentials, networking, dispatch, import or storage retirement. This endpoint was proposed to the owner, not confirmed.
3. Obtain fresh explicit Tier C approval for the exact designation, operator, window and reversal. A designation-only record with no live maintenance write does not itself trigger Rule 1; fresh stopped manifests are useful boundary evidence, not recovery proof. Reassess Rules 1–3 if the procedure touches existing live state. No inherited window, automatic reversal, or dispatch release.

## Working tree at handoff

Modified: `FACTORY_SETUP.md`, `PILOT_RUNBOOK.md`, `docs/OPERATOR_POLICY.md`, `docs/evidence/host-review-log.md`, `gas_city_software_factory_setup_brief.md`. Untracked: the three prior handoffs dated December 15–16, the supervised in-place rollout draft, the two socket inspector/rehearsal files, and this handoff. Inspect before staging; private operator packets and receipts are outside the repo. No commit or publication was attempted. `git diff --check` passed before this handoff was added.
