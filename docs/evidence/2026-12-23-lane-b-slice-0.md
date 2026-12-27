# Lane B Slice 0: offline lifecycle probes

Gas City **1.5.1**. The historical table below used image `sha256:1f6128cfb85398d80d41511d0b82216c0c4f7d3c6fcfbff841ece137e9baf535`; its build commit was not recorded, and that image is no longer present on this host. The documented builder for the local rehearsal image is `infra/tests/rehearse-pilot.sh catalog`. The [probe runner](../../infra/tests/catalog-batch/lane-b-probes) uses the Catalog rehearsal formula renderer and fake edit fixture, one disposable container per case, and probe-only guard and gate stand-ins. It uses no network beyond the container's loopback, no factory volumes, and no credentials or real Cursor calls. The runner accepts `--image` with a local tag or ID and records the resolved image ID in each JSONL.

**Current runner verification (commit `0602b0e`):** P1 and P4 passed using explicit image ID `sha256:9707b7b3caad321bd25d36f35ebc8b948f9bf54f18a25bf04be58dfb98b8b6fa`; raw runs are in [`2026-12-23-lane-b-slice-0-current/`](2026-12-23-lane-b-slice-0-current/). The 15 focused unit tests pass, including selected-image handling, failed evidence capture, and interrupted cleanup failure. P2, P3, P5, and P6 were not rerun with the current runner. P6 refusal recovery remains unqualified.

**Historical result:** P1–P5 passed. P6 decline passed; refusal recovery remains unqualified. These runs predate 12:36 UTC; the exact source revision was not captured, so no commit can be assigned to the table. The runner and fixture were later revised in `a5948fa`, `5923744`, `ad082ea`, and `0e62cac`. Do not attribute this table to the current runner.

| Probe | Verdict | Run ID and observation |
|---|---|---|
| P1 — drain at barrier | **Pass** | `lane-b-p1-64e23c4e` (`ff-59y`): gate PID 8227 saw the seat busy and then free while still waiting on `ff-o2k`. `ff-wisp-a22` acknowledged drain without a further claim and exited. A different worker and session (`ff-wisp-koz`) claimed retry `ff-707`. |
| P2 — city suspension | **Pass** | `lane-b-p2-suspend-42867add` (`ff-408`): after `gc suspend`/`gc resume`, a new gate process reran `ff-xxl` at iteration 1 with no charge. The deliberate failure then spent attempt 1; `ff-0ro` passed at iteration 2. |
| P2 — native dispatcher stop | **Pass** | `lane-b-p2-session-b784f111` (`ff-7x6`): `gc session kill` changed the gate process (10791 → 16359); `ff-rt8` reran at iteration 1 with no charge. The deliberate failure then spent attempt 1; `ff-ruh` passed at iteration 2. |
| P2 — container restart | **Pass** | `lane-b-p2-restart-c5c823fd` (`ff-x4v`): a new PID namespace reran `ff-56m` at iteration 1 with an empty attempt log. The deliberate failure then spent attempt 1; `ff-c6t` passed at iteration 2. |
| P2 — default-HUP control | **Pass (one charge)** | `lane-b-p2-hup-d065b425` (`ff-mqj`): HUP killed only the unprotected gate for `ff-ct7`, not dispatcher PID 5662. Gas City logged failed attempt 1 and issued `ff-cj9`, which passed at iteration 2. |
| P3 — long check | **Pass** | `lane-b-p3-ce987e19` (`ff-9ez`): 608.3 s, one control (`ff-9mn`), one claimed attempt (`ff-5io`), zero observed dispatcher recycles, and a normal pass. |
| P4 — pre-start work | **Pass** | `lane-b-p4-dbdc71c9` (`ff-xe0`): `gc bd list` and `git worktree add` took 0.97 s before the fake worker started; session `ff-wisp-ckq` reached `active` inside 60 s with one launch. |
| P5 — stop with detached child | **Pass** | `lane-b-p5-44aa4654` (`ff-991`): `gc session suspend ff-wisp-uvl` stopped one launch. The guard recorded `ECHILD`, removed `inflight`, and exited; the worker and TERM-resistant detached PID 6726 were gone. |
| P6 — decline | **Pass** | `lane-b-p6-decline-a6baf3ce` (`ff-d3x`): one no-work exit, no fake worker and no quarantine during observation. Cooking ready work produced one normal launch and claim (`ff-je3`). |
| P6 — refuse | **Inconclusive** | `lane-b-p6-refuse-549c1292` (`ff-xmg`), run alone: one hold refusal, no worker or quarantine. After clearing and resuming, `gc bd ready` still reported `ff-4k8`, the city was not suspended, and at least five native patrols completed. No normal launch or claim in 180 s. Earlier `lane-b-p6-refuse-5e9faa3d` also timed out. |

**Still open for slice 1:** P6 tests the guard's refusal path. The owner merged slice 1 on December 25 before this was settled. Settled on December 27: [recovery works](2026-12-27-guard-refusal-recovery.md), and the 180 s window here was too short to see it. Slice 2 still needs an end-to-end retry check.

**Other early inconclusive runs:** `lane-b-p1-866dd17e` had one drained worker and a second claim, but no gate-enter event within 100 s; it did not establish the P1 barrier condition. `lane-b-p2-session-9e013c42` stopped after `gc session wake` failed; the later `lane-b-p2-session-b784f111` used native `gc session kill` and passed. `lane-b-p2-session-e81d5561` ended after the drain acknowledgement without a result event. None of these runs is counted as a pass.

**Assertion correction.** The original `expected pass with 2 closed attempt(s)` failures were probe errors. For example, `lane-b-p1-2d9beb2a` includes worker attempts `ff-3yy` and `ff-3qw` and a separate attempt-2 scope-check bead `ff-kb8`; `lane-b-p2-suspend-3f042365` likewise has `ff-6vi`, `ff-soq`, and scope-check bead `ff-9hb`. All three rows carried `gc.attempt`, but only the two worker attempts had `gc.iteration` and claims. Later snapshots recorded `gc.kind = scope-check` for the extra bead (for example `ff-e6u` in `lane-b-p2-suspend-42867add`); the step still had one Ralph control. Replaying both snapshots (also restart `3eaaa8ae` and HUP control `f21c29dd`) through the corrected filter returned the closed passing control; each log recorded fail then pass.

**P2 timeouts and seat release.** These five runs were inconclusive at the old 150 s workflow-settlement limit: `lane-b-p2-hup-74675e6a`, `lane-b-p2-restart-36653512`, `lane-b-p2-restart-f3d804ee`, `lane-b-p2-session-9da797d4`, and `lane-b-p2-suspend-9c36f1c4`. Each retry worker acknowledged drain but had no `seat-releasing` event before cleanup. The last of these runs recorded SIGTERM at the gate. These timeouts are separate from the counting error above.

In the original completed P2 runs in the table, elapsed time from drain acknowledgement to the same worker's `seat-releasing` event was 18.3 s / 139.6 s for city suspension, 19.3 s / 141.1 s for native stop, 14.7 s / 145.5 s for restart, and 2.5 s / 165.8 s for the HUP control (first worker / retry worker). P1's two workers took 7.5 s / 4.1 s. The serial P2 recheck used a 360 s settlement limit to allow slow release without changing the pass conditions or attempt budget. **Slice 2 input:** drain acknowledgement does not mean the seat is free. The gate can still be waiting on a drained worker for over two minutes; that time counts against the worker deadline.

**P2 signal-recording reruns** (one container at a time). The orphan-exit record now includes the first signal the gate caught, even if it observes the parent change before writing a separate signal event.

| Rerun | Verdict and gate signal | Drain to seat release, first / retry worker |
|---|---|---|
| `lane-b-p2-suspend-9a55340a` | **Pass.** The old gate caught SIGTERM (15); a new gate reran `ff-wec` at iteration 1 without a charge. | 19.3 s / 136.2 s |
| `lane-b-p2-session-39bdea7d` | **Pass.** The old gate caught SIGTERM (15); a new gate reran `ff-cjl` at iteration 1 without a charge. | 18.1 s / 149.1 s |
| `lane-b-p2-restart-160ea2dd` | **Pass.** The old gate caught SIGTERM (15); a new gate reran `ff-rgy` at iteration 1 without a charge. | 17.2 s / 145.5 s |

**P5 timing.** From observing the detached child to `seat-releasing`, 238.8 s elapsed in `lane-b-p5-44aa4654` and 39.1 s in `lane-b-p5-1a3ff65f`. These measure observed time to native stop and release, not signal delivery to process exit.

**Testing gaps.** The default-HUP control signals only the gate; it does not test an unprotected gate during a native dispatcher stop. P3 did not exercise a dispatcher recycle. The raw runtime interruption probe covered startup, not a live container whose cleanup fails; the focused unit suite now checks that cleanup and evidence failures are reported.

For current runs, reproduce from the checkout root with `infra/tests/catalog-batch/lane-b-probes --evidence /path/to/evidence --image <local-image-tag-or-ID> [CASE ...]`. For the two current-run JSONLs, the selected image was `sha256:9707b7b3caad321bd25d36f35ebc8b948f9bf54f18a25bf04be58dfb98b8b6fa`; the old image ID above is unavailable locally. Raw per-run observations are `<run-id>.jsonl` in the evidence directory. The process identities include PID, `/proc` start time, and the container PID 1 start time; attempts are checked against the native bead store.

Cleanup was also checked by interrupting `lane-b-p3-f0fdd322`: the runner exited 143 and Docker no longer had the container.
