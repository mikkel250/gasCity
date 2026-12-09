---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-08T20:34:00Z"
title: "Phase 1a Composer pilot profile"
summary: "The versioned baseline is verified on a disposable Option C derivative and is not installed."
keywords: ["Phase 1a", "pilot profile", "Composer", "Option C"]
repository: "mikkel250/gasCity"
branch: "feat/composer-pilot-profile"
head: "462825d"
resume_focus: "Review the draft PR; keep the live city suspended. Model attribution remains a separate offline task."
---

# Composer pilot profile handoff

**Draft PR:** [mikkel250/gasCity #3](https://github.com/mikkel250/gasCity/pull/3), branch `feat/composer-pilot-profile`. The profile implementation is `462825d`, on top of the unpublished exact guard/image checkpoint `e3f7620` and offline Option C `16af4c6`. The profile derivative needs those predecessors; their original files and hashes remain intact. The host's uncommitted CE setup edits were left in the checkout and excluded from the PR.

- [Plan](../plans/2026-12-08-001-feat-versioned-pilot-profile-plan.md): scope and acceptance conditions for this slice.
- [Profile evidence](../evidence/2026-12-08-pilot-profile/README.md): `run-mLYbGgtM` / `ff-egb`, successful native red/green and terminal acceptance with two fake Composer starts. The same rehearsal rejected a wrong role model, profile drift and missing/edited identity, and preserved Option C's `main` and `config_sha256` checks. The stock wait suite passed 82 checks. Both historical checksum sets and the new profile source checksums passed. The rehearsal uses no network and no live mounts.
- [Option C evidence](../evidence/2026-12-08-option-c/README.md): the preceding hardening and its verification limits. Do not repeat the guard diagnosis. Old dispatches have no profile identity; the new verifier does not accept them retroactively.

## Live boundary

The owner authorized offline work only. A read-only inspection matched container `737a974dabec…`, the original start time, and exact installed image `da1706de4ce53edc8fc113b5e0f37d1f6b1551d4055bdcdda08d929cac31acfc`. Docker reported healthy and native suspension persisted. **Option C and the profile derivative are not installed.** No live edits, rebuild/recreation, rollback, launch, resume, wake, factory model calls, or dispatch release. Do not run plain `docker compose up` against the live volumes. See [suspended installation](../evidence/2026-12-08-worker-guard-package/suspended-installation.md) and the [exact rollout/rollback reference](../evidence/2026-12-08-worker-guard-package/exact-rollout.md) for the installed pairing, not as approval to use it.

## Remaining work

Served-model attribution from `ai-code-tracking.db` remains open; the configured slug is only the requested model. Alternate profiles, Phase 1b, and any production migration remain out of scope. Installation would need a separate reviewed migration and explicit owner approval. Dispatch release is a separate approval. Leave the PR as a draft; no merge, direct push to `main`, or auto-merge was authorized.
