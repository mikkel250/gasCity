# Worker guard + native cook: source package rehearsal

**Not installed. No factory model calls.** This is the follow-on to the [reviewed experimental checkpoint](../2026-12-07-worker-guard/README.md), not a rerun of the diagnosis. The opt-in `worker-guard` image target verifies the guard, patch, preimage and rendered launcher with [`infra/worker-guard.sha256`](../../../infra/worker-guard.sha256). It pairs them with the provider command for new, empty factory storage. On existing storage it requires a complete bootstrap and the resolved guarded command; it neither edits the config nor starts the controller on a mismatch. The default Compose target remains stock.

## Reproduce

```sh
bash infra/tests/rehearse-worker-guard-package.sh
```

The harness builds local images without tagging the live image, uses only Docker-allocated disposable volumes and read-only fake CLI fixture mounts, and checks `--network none` before startup. The shared base build may fetch pinned tooling; no real Cursor executable is run. The command prints a private evidence directory, captures logs, and removes its containers. It retains the disposable data and home volumes and prints their names for manual cleanup. The earlier fixture review is the evidence for the broader error matrix and stop controls, including the difference between city suspend and session suspend.

## Verification

The results and hashes below describe the original package rehearsal (`bace3a7`), before the launcher began hashing the flatness validator.

- Both image targets built on Linux ARM64. The guard unit suite passed 30 exit assertions plus argv/TTY/state checks; the native-cook unit contract passed valid, ambiguous, partial, wrong-root and multiple-response cases. The original checkpoint’s source hashes still match.
- The packaged city booted from an empty seed, rejected incomplete factory storage without changing its fixture marker, and rejected an existing unpaired config. On the paired volume, the complete resolved provider differed only in `command`; executables were root-owned `0755`, symlinks were unchanged, and operator `status`, `models` and `login` went only to the fake CLI. Mixed worker arguments were denied while held.
- One synthetic quota failure caused a hold and native city suspension. A replacement container on the same disposable volumes still had the identical incident and one CLI start. After exact acknowledgement and explicit resume, the **original** `run-LHU5S3ym` / `ff-j9u` passed `wait`, red and green. Both roles claimed leaves, the root had no worker route, `main` was unchanged, and the three CLI starts requested `composer-2.5`.

- Native wake resumed the exact synthetic session `ff-wisp-z65` with its saved conversation key. Calibration, measured stop and post-wake stop took 4s, 3s and 3s. The wrapper, CLI, child and grandchild were checked by PID and start ticks **before** acknowledgement or wake; all recorded identities were gone.

The full package rehearsal exited 0. [Compact evidence](verification.json) records image IDs, refusals, route and file checks, original workflow and PID observations. [Package source hashes](package-sources.sha256) pin the tested harness and build inputs. Earlier harness attempts stopped at healthy startup-health bookkeeping beads and a redundant ready-delay test edit; the passing run distinguishes those bookkeeping records from open workflows and uses the stock bootstrap’s actual local config.

A focused independent package review identified two offline issues (partial storage treated as fresh, and process-exit proof ordered too late); both are covered by the passing run. The review’s live-image scope and rollback-preimage findings remain open below.

## Disposable rollback

With the city suspended, no open workflow, no latch and all recorded model processes stopped, the harness retired the candidate controller, restored the saved volume config, and recreated the stock image on the **same disposable data and home volumes**. The launcher and city config, ownership/modes, symlinks, complete resolved provider, and nonempty archived incident history matched the preimage. The guard executable was absent, the home marker and original completed workflow survived, HTTP returned 200, and all four doctor checks passed. No fixture CLI started during 35s of suspended observation. This is rollback to the **disposable stock image** with the correct launcher; it is not evidence that the older live image can reproduce its writable-layer preimage.

## Live installation blockers

A read-only comparison against `gascity-factory` on December 8 found the live container healthy; its installed unguarded `pilot-run` was the expected reviewed preimage, the guard and its state were absent, and both command symlinks matched. `city.toml` included its local ready-delay setting and persisted rig. The GET session roster reported only closed sessions, including `ff-wisp-bvk8`; status was unsuspended and partial. This is **not** a maintenance-window idle check and neither live volume was modified.

| File | Running container | Prior image alone | Source candidate |
|---|---|---|---|
| `/opt/factory/pilot-workflow/pilot-run` | `261bd808e7bc…` | `bc6b286c0ce9…` | `85bcbb6cad26…` |
| `/opt/factory/pilot-workflow/check` | `20de1a309fd6…` | — | `a7b79e7c11f1…` |
| Baked test-author `prompt.md` | `0174d0fa52a9…` | — | `456c76a59760…` |
| `/opt/cursor-agent/cursor-agent` (image file, not executed) | — | `2ccc9a8e1677…` | `2ccc9a8e1677…` |

1. **No guard-only live image swap yet.** The current source candidate would change the gate helper actually called by `check-red` and `check-green`, as well as the baked test-author template. Preserve those live bytes in a narrowly based candidate, or review and approve the wider changes separately. Do not use a transient in-place patch as a substitute for a matching persistent package.
2. **The prior live image is not the rollback preimage.** Prepare and verify a rollback image/layer with the backed-up installed helper, or rehearse staging the actual helper into the rollback container before controller startup. An image ID alone would silently restore the wrong launcher. Back up the exact volume config and metadata off-container; do not restore the seed over it.
3. **Recheck under a maintenance freeze before any installation.** Verify the exact target, workflows, sessions, process exit, persistent mount identities and backup/rollback preimages. No installation or dispatch release is authorized by this evidence. Real mid-session quota/429 behavior and abandoned-reservation repair are still unverified; the remaining Phase 1a gates are separate.
