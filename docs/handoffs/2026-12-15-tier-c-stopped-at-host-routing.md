---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-15T11:08:09Z"
title: "Tier C stopped at host routing; guarded live controller unchanged"
summary: "The owner approved a suspended rollout for the current session, but the active Sol session cannot supervise live mutations under AGENTS.md. Read-only Docker checks passed; no maintenance step ran."
keywords: ["gascity", "tier-c", "host-routing", "option-c", "composer-pilot-v1", "rule-1"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Have the owner name the verified Composer 2.5 session as operator in an open Tier C window; recheck the stopped baseline before snapshot A."
repository: "gasCity"
repo_root_sha: "fa01f28bd755a86020cd1d41b15c49acd936defa688bdb835fe6ca6a1455f0cd"
branch: "docs/rule3-archive-recovery-handoff"
head: "3ee2922f04a1baed6129b1dde37fbcb651d298bdc03f92f85edc2704ca14d16a"
---

**Tier C scope and owner template:** [read-only preflight § Tier C approval request](2026-12-15-read-only-live-preflight-passed.md#tier-c-approval-request-owner-sign-off). Re-use or edit that template for the next window; name **Composer 2.5**, not Sol, as operator.

## Decision

The owner approved one supervised Tier C window on December 15, 03:06–05:06 PST, with 60 minutes allowed and the final 20 minutes reserved for reversal and safe stop. The approval named “This session” as operator and required host routing. The clock was inside that interval at the check. The runtime reported `openai-codex-account-2/gpt-6.2-sol`, not `cursor/composer-2.5`. [AGENTS.md](../../AGENTS.md#host-assistant-workflow-composer-session-plans-sol-executes-by-default) places direct supervision of live container and config mutations in the Composer session. No session switch or delegate was launched. The approval named this session and was not transferred.

## Live state and evidence

- On `desktop-linux`, the exact `gascity-factory/city` controller `737a974dabec93412c1c2ca2f078c0808f19a38bd72a42c3769c6c74494e5c15` was still **exited** on `sha256:da1706de4ce53edc8fc113b5e0f37d1f6b1551d4055bdcdda08d929cac31acfc`. Both stopped timestamps matched the archived baseline: start `2026-12-13T21:08:42.030437092Z`, finish `2026-12-13T21:08:57.190849585Z`. The original HTTP-only `CMD` check and timing, both live volume identities and mounts, the default network and absence of published ports matched the prior receipts. Docker listed no running container using either named volume. Both pinned Linux arm64 images were present locally.
- A first count of containers tagged `gascity-factory/city` stopped at five IDs, before any further checks. The saved list matched exactly the archived controller ID plus the four previously recorded helper IDs. The separate direct inspection of the approved controller matched. This session did not requalify the helpers for a fresh snapshot. The [snapshot policy](../OPERATOR_POLICY.md#rule-1--snapshot-before-any-live-maintenance-write) and `infra/tests/rehearse-volume-snapshot.sh` already cover why labels alone do not identify a controller.
- The guarded five-file config was not changed and was not reread. The [previous live preflight](2026-12-15-read-only-live-preflight-passed.md#where-things-stand) verified persisted suspension and guarded files. This session confirms the controller remained stopped and did not release dispatch; it did not independently reread suspension, files, journal or the authoritative store.
- **Private receipts:** `~/.local/state/gascity/operator/tier-c-routing-stop.LwTSH4Cd/` holds the routing decision, tagged ID comparison, controller/volume/image observations and named-volume user lists. `exact-controller-metadata-match.json` contains the passing comparisons. The [Rule 3 handoff](2026-12-15-rule3-archive-recovery-passed.md#evidence-and-qualification) points to the verified staging archive recovery; those archives are not snapshot A.
- No live mount, start, stop, snapshot, writable store probe, pairing backup, install or reversal ran. Neither volume was changed by this session. No worker or Cursor account command was run, and nothing was published. Documentation carryover for Rule 3 and this routing stop is on branch `docs/rule3-archive-recovery-handoff` ([PR #15](https://github.com/mikkel250/gasCity/pull/15)).

## What remains

The owner can name a verified Composer 2.5 session as operator and confirm the exact pair and bounded scope in an open window. The [stopped-to-suspended plan](../plans/2026-12-13-suspended-profile-live-operations-plan.md#proposed-stopped-to-suspended-sequence-blocked) starts with a fresh read-only freeze and verified snapshot A before any writable probe or start. The [migration runbook](../../PILOT_RUNBOOK.md#suspended-option-c-and-composer-profile-migration) governs the guarded start/stop, snapshot B and separate five-file backup, candidate inspection and acceptance, and any conditional reversal after a started candidate fails. Dispatch release remains out of scope.
