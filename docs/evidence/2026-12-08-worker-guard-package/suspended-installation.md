# Live worker guard installation — dispatch suspended

**Installed December 8, 2026 UTC, with explicit owner approval for a suspended installation only.** No workflow launch, worker wake, `gc resume`, real Cursor command, or factory model call was part of installation.

| Item | Verified identity |
|---|---|
| Target | Docker context `desktop-linux`, Compose `gascity-factory` / `city`, Gas City `first-factory` |
| Retired container | `b7f4dab93dee6747d7f81baf76e5d67d1c5bb000320206e62e79f6068bd84a4d` |
| Installed container | `737a974dabec93412c1c2ca2f078c0808f19a38bd72a42c3769c6c74494e5c15`, started `2026-12-08T10:45:15.178266928Z` |
| Installed image | `sha256:da1706de4ce53edc8fc113b5e0f37d1f6b1551d4055bdcdda08d929cac31acfc` |
| Prepared rollback image | `sha256:a8deb1e8034fb505bc1137a8bd46a09582e2ab571d8bd45f42086dd1965e88cf` (rehearsed offline, not started in live) |
| Persistent volumes | Existing `gascity-factory_city-data` at `/factory` and `gascity-factory_city-home` at `/home/factory`; volume identities, mounts and Compose network unchanged |
| Config preimage → installed SHA-256 | `19fac00219226e973544372e372f053feb4228ceeb47b927908083ed0833853b` → `d73b3db3ef96652c827d8c21026e6929bf7db3b6ad3678d7616d770c04d4941c`, uid/gid `10001:10001`, mode `0600`, same nanosecond mtime |

1. Matched the live preimage and both image IDs to [offline evidence](exact-verification.json). Verified all three existing dispatch records, no ambiguous dispatch, no open work, no sessions and no worker processes. Persisted native suspension and rechecked quiescence before stopping the old controller.
2. Backed up the actually installed launcher (`261bd808…`) and exact `city.toml` with metadata off-container. The private backups and operator checks are in `~/.local/state/gascity/operator/worker-guard-20261208.qKeIxMma/` (directory `0700`); the config backup is `city.toml.private.json` (`0600`). No home volume or credential file was copied. A network-disabled one-shot with only the data volume verified and paired the config with the candidate.
3. Used the pinned [Compose override](../../../infra/worker-guard-exact/compose.yaml) to create, inspect and then start the candidate. Checked mounts, health/security settings, bootstrap entrypoint and suspension before starting. Neither the stock image tag nor the default Compose build was changed.
4. Verified HTTP **200**, Compose healthy with restart count **0**, and all **four** doctor checks. A full canonical provider comparison, made without exporting provider environment values, matched the preimage except for `command = "/opt/factory/pilot-workflow/cursor-guard"`. The launcher (`85bcbb6c…`) and guard (`b497495c…`) matched the reviewed bytes and modes. The live gate (`20de1a30…`), baked test-author prompt (`0174d0fa…`), real CLI and both command symlinks were unchanged.
5. Existing `run-F0EVhmfk` / `ff-w2y` remained closed/pass in authoritative state, `status` and bounded `wait`. All three dispatch hashes and that run's gate-artifact hashes remained unchanged. There was no incident history before the install and none was created; no `hold` or `inflight` appeared. Suspension-state bytes matched across the replacement. Over **35 seconds** of suspended observation, process-name samples, session/workflow state and controller log checks showed no worker starts.

For future recreation and rollback, use [the exact image-pair procedure](exact-rollout.md), not plain `docker compose up` or the prior image alone. Dispatch release is a separate decision. No live guarded workflow or live rollback was exercised here; real mid-session quota/429 behavior and manual abandoned-reservation repair remain unverified.
