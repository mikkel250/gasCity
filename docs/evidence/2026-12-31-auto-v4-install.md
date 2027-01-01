# Auto factory v4 install, December 31, 2026

`gascity-factory-auto-v4` was the current factory until January 1, 2027, when [`gascity-factory-auto-v5`](2027-01-01-auto-v5-install.md) replaced it. It ran an image built from `main` at `9e81116` with [`auto-pilot-v1`](../../profiles/auto-pilot-v1.json), and replaced `gascity-factory-auto-v3`. A single-bead live pilot and one live batch passed on it. One batch shows that the new image works. It says nothing about whether quality changed.

All times are UTC. Host evidence is under `~/.local/state/gascity/host-notes/` on the factory host: `auto6`, `live-auto4` and `batchJ`.

## Image

| | |
| --- | --- |
| Image | `sha256:cd4bd23f7e4773dea1e8dd5f57ec112d82d20e66eaa525dff8fbf2986085179b` (`gascity-factory-batch:auto-pilot-v1-auto-v4`) |
| Built from | `9e81116`, on the pinned Option C image |
| `profile_sha256` | `7f75604c7ea8cb612aa1c9562a2e384ed581d17677491c7c3787cd934f43394f`, as on `auto-v3` |
| `config_sha256` | `a82d90e7cb143f60a7c4095c97cef4cfcd68419517541e7d788b6e1e93d73722` |
| Offline image checks | All exit 0, the `installed-single`, `installed-planted` and `installed-full` cases among them (`auto6/logs/checks.status`) |
| [Canaries](2026-12-23-gate-canaries.md) | 243 cases, 224 closed, 19 open, 0 failed (`~/.local/state/gascity/gate-canaries/cd4bd23f7e47-20261231T200816Z.json`) |

The 55 gate and batch files in the running container equal the hashes in the canary receipt (`live-auto4/live.txt`). No entry on the container's `PATH` is exactly `/go/bin`.

## Install and live runs

- Installed on fresh volumes. The Cursor login was copied volume to volume from `auto-v3`, which is stopped with its volumes kept.
- **Single-bead pilot (`help`):** `run-oBcnEKMk` passed, and `pilot-run review` verified the commit.
- **Batch J:** `run-RBAguapA`, on the plan that [batch H](2026-12-30-auto-batches.md#runs) used (`p57c/runs/catalog-2/plan.json`, `1f4a3fe882f0…`).

| Check | Result |
| --- | --- |
| Stages | 10 of 10, with 0 failed attempts and 0 refused launches |
| `verify`, launch record and plan | Match |
| Lineage verifier | Pass |
| Held-out oracle (the base passes 14) | 24 of 24 |
| Public fixture tests (diagnostic) | 27 of 27 |
| Public faults caught by the workers' tests (diagnostic) | 29 of 32. Missed: `batch-flag-prefix`, `stdout-error-after-first-record-ignored`, `stderr-error-after-first-record-ignored` |
| Worker tests that reject the correct reference | None |

Both Cursor pools read 100% before and after the batch. Auto names no model.

The volume snapshot taken after the batch is `~/.local/state/gascity/backups/20261231T224920Z-gascity-factory-auto-v4`. It holds `city-data`; `city-home`, which has the login, is not archived.

## What `auto-v3` lacks

Its image (`sha256:31f1bfc9c1b3…`, built from `76c9a1e`) predates these changes to image inputs, all in `auto-v4`'s:

| Change | PR |
| --- | --- |
| S4: formulas for 1 to 4 beads, and worker prompts that don't name Catalog | [#133](https://github.com/mikkel250/gasCity/pull/133) |
| S1: the bead judge accepts a `stockroom` plan | [#132](https://github.com/mikkel250/gasCity/pull/132) |
| S8: an empty struct must be a struct | [#137](https://github.com/mikkel250/gasCity/pull/137) |
| S2: the launcher accepts a `stockroom` plan | [#138](https://github.com/mikkel250/gasCity/pull/138) |
| S3: context packs rendered at dispatch | [#142](https://github.com/mikkel250/gasCity/pull/142) |
| The single-bead gate's own Go build cache | [#143](https://github.com/mikkel250/gasCity/pull/143) |
| A `PATH` without `/go/bin`, where workers can write | [#144](https://github.com/mikkel250/gasCity/pull/144) |

No `stockroom` task has run on this image.
