---
title: Version the Composer pilot profile
type: feat
status: active
date: 2026-12-08
---

# Version the Composer pilot profile

## Goal

Complete only the profile slice of Phase 1a (§§2.6, 4.1–4.2, 13). Keep the live city suspended. No migration, additional profiles, model attribution, or factory model calls.

## Implementation

- **U1 — Bind the baseline in the Option C candidate.** Add a single versioned JSON profile and bake it into an additive offline derivative. Validate its declared settings against GC's resolved city, provider, worker and protected formula configuration. Preserve the two fresh Cursor roles, guard route, session limit, red-before-green gates, and one attempt per worker step. Record the name, schema and digest of the exact profile bytes in the manifest and write-ahead launch snapshot. Recheck identity and config at launch and terminal `wait`/`review`, retaining Option C's `main` and `config_sha256` checks. No backfill of historical manifests; `status` remains observational.
- **U2 — Exercise the contract and record evidence.** Use the exact local base, Option C sources, fake Cursor and fresh Docker volumes with networking disabled. Exercise baseline success, effective config mismatch before prepare and launch, and profile drift before launch and terminal acceptance. Check managed paths and dispatch/artifacts, not just messages. Keep historical rollout and Option C checksums intact; document the boundary for the next operator.

## Definition of done

Positive native red/green run and independent negative profile/config cases pass offline. The new files sit in a separate commit atop the unpublished guard and Option C dependency commits. Publish only that stack after verifying the remote and checking its full diff for unrelated work and private evidence. No live deployment or Phase 1a completion claim.
