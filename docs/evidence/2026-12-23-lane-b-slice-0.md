# Lane B Slice 0: offline lifecycle probes

Gas City **1.5.1**, local rehearsal image `sha256:1f6128cfb85398d80d41511d0b82216c0c4f7d3c6fcfbff841ece137e9baf535`. The [probe runner](../../infra/tests/catalog-batch/lane-b-probes) uses the Catalog rehearsal formula renderer and fake edit fixture, one disposable container per case, and probe-only guard and gate stand-ins. It uses no network beyond the container's loopback, no factory volumes, and no credentials or real Cursor calls.

**Result:** P1–P5 passed. P6 decline passed; refusal recovery remains unqualified.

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

**Assertion correction.** The original `expected pass with 2 closed attempt(s)` failures were probe errors. For example, `lane-b-p1-2d9beb2a` includes worker attempts `ff-3yy` and `ff-3qw` and a separate retry-control bead `ff-kb8`; `lane-b-p2-suspend-3f042365` likewise has `ff-6vi`, `ff-soq`, and retry-control bead `ff-9hb`. All three rows carried `gc.attempt`, but only the two worker attempts had `gc.iteration` and claims. Replaying both snapshots (also restart `3eaaa8ae` and HUP control `f21c29dd`) through the corrected filter returned the closed passing control; each log recorded fail then pass. The serial recheck ran one probe container at a time and allowed up to 360 s for final settlement; the pass conditions and two-attempt budget were unchanged.

Reproduce from the checkout root with `infra/tests/catalog-batch/lane-b-probes --evidence /tmp/gascity-lane-b-slice0-evidence [CASE ...]`. Raw per-run observations are `<run-id>.jsonl` in that directory. The process identities include PID, `/proc` start time, and the container PID 1 start time; attempts are checked against the native bead store.

Cleanup was also checked by interrupting `lane-b-p3-f0fdd322`: the runner exited 143 and Docker no longer had the container.
