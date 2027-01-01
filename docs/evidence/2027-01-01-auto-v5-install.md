# Auto factory v5 install, January 1, 2027

`gascity-factory-auto-v5` is the [current factory](../../FACTORY_SETUP.md#current-factory) and replaces `gascity-factory-auto-v4`. A single-bead live pilot and one live batch passed on it. One batch shows that the new image works. It says nothing about whether quality changed.

Host evidence is under `~/.local/state/gascity/host-notes/` on the factory host: `auto7`, `live-auto5` and `batchK`.

## Image

| | |
| --- | --- |
| Image | `sha256:e49cbca3fa551da0b6fee92aecad6c6fdb71e2d0f34cba2b51c505b0e5123967` (`gascity-factory-batch:auto-pilot-v1-auto-v5`) |
| Built from | `7965bf6`, the reviewed code of [#151](https://github.com/mikkel250/gasCity/pull/151), on the pinned Option C image. No image input differs from `main` at `0d44332` |
| `profile_sha256` | `7f75604c7ea8cb612aa1c9562a2e384ed581d17677491c7c3787cd934f43394f`, as on `auto-v4` |
| `config_sha256` | `ee71455df54db1cf05418eaa51aa43f99ef1c57e61f6b10c7d4a07c25e3f2e41` |
| Offline image checks | All exit 0 (`auto7/logs/checks.status`) |
| [Canaries](2026-12-23-gate-canaries.md) | 243 cases, 224 closed, 19 open, 0 failed (`~/.local/state/gascity/gate-canaries/e49cbca3fa55-20270101T052555Z.json`) |

The 55 gate and batch files in the running container equal the hashes in the canary receipt (`live-auto5/live.txt`).

**What `auto-v4` lacks:** only #151, a change to the bead judge. A retry now gets the output of the tests that failed, without that of the tests that passed.

## Install and live runs

- Installed on fresh volumes. The Cursor login was copied volume to volume from `auto-v4`, which is stopped with its volumes kept.
- **Single-bead pilot (`help`):** `run-BUBfqXeO` passed, and `pilot-run review` verified the commit.
- **Batch K:** `run-g7VHDGkY`, on the plan of batches [H](2026-12-30-auto-batches.md#runs) and [J](2026-12-31-auto-v4-install.md#install-and-live-runs). No attempt failed, so this batch didn't try the new retry text.

| Check | Result |
| --- | --- |
| Stages | 10 of 10, with 0 failed attempts and 0 refused launches |
| Lineage verifier | Pass |
| Held-out oracle (the base passes 14) | 24 of 24 |
| Public faults caught by the workers' tests (diagnostic) | 29 of 32. Missed: `batch-flag-prefix`, `stdout-error-after-first-record-ignored`, `stderr-error-after-first-record-ignored`, as in batch J |
| Worker tests that reject the correct reference | None |

Both Cursor pools read 100% before and after the batch. Auto names no model. The volume snapshot taken after the batch is `~/.local/state/gascity/backups/20270101T071302Z-gascity-factory-auto-v5`.

No `stockroom` task has run on this image.
