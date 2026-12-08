# Worker-only Cursor guard + native cook: offline checkpoint

**Accepted for rollout preparation, not installed or authorized for dispatch.** GC manages workers through `[providers.cursor] command = "/opt/factory/pilot-workflow/cursor-guard"`; operators still get the stock `cursor-agent`. Cook creates a new workflow whose leaves keep their role/gate routes but whose root is not addressed to the test author. No repair or re-sling of existing workflows. All results below used fake CLIs in disposable, network-disabled cities without the live volumes or login.

## What passed

| Fixture | Original workflow | Underlying worker CLI starts | Evidence |
|---|---|---:|---|
| Synthetic quota, `help`, restart | `ff-wl5` | 1 failure + 2 after acknowledgement and resume | [quota-help](results/quota-help/) |
| Synthetic rate limit, restart | `ff-mzd` | 1 + 2 | [rate-limit](results/rate-limit/) |
| Synthetic unavailable model, restart | `ff-2yb` | 1 + 2 | [model-unavailable](results/model-unavailable/) |
| Fresh `quiet`, no failure or restart | `ff-9o8` | 2 | [fresh-quiet](results/fresh-quiet/) |

Each original root passed `wait`, red and green; both workers claimed leaves, `main` stayed clean, and every call requested `composer-2.5`. Account status/models/login reached only the fake account command while held; mixed arguments on the worker entrypoint did not reach the underlying CLI. This is a GC-managed route, not a sandbox preventing an operator from invoking the CLI directly.

**Stop and wake:** [settled](results/settled/) is the successful `gc-worker-lifecycle.2l00ZArk` run. GC initialized its own hooks in a calibration session, then the separate measured session `ff-wisp-ijm` ran fresh and resumed with its original synthetic conversation key. Recorded stops were 1s (calibration), 17s and 35s. PID **and start ticks** identified wrapper, CLI, child and grandchild. All stopped; there was no config drift on the measured session. The route, helper/config bytes, symlinks and modes were restored and the final call count stayed fixed through rollback. [Held wake](results/held-wake/) shows premature native resume with a latch cannot start another CLI. [Repeat with history](results/held-wake-rollback/) (`3A9FcdTj`) verifies the **nonempty** incident history was byte-identical before/after rollback, four doctor checks passed, and the city was left suspended. These tests cover the measured process tree, not arbitrary detached descendants or an unresponsive real Cursor service.

**Do not misread the controls.** [City pause only](results/city-pause-only/) left all four processes running after the 60s bound. Wrapper-only TERM also left the tree alive. [Close alone](results/close-race/) returned success but a third CLI start followed the earlier two-call check; GC logged first-use hook config drift in that session. The old harness exit 0 is *not* acceptance. `verified-settled.log` is the earlier **failed** `6GWo8wNH` run, not `2l00ZArk`: after the tree was gone the saved session snapshot still said `draining`. The current test waits separately for `asleep`/`suspended` and the saved key. Do not clear a marker or roll back based on a return code or single snapshot.

## Pinned package and reproduction

| Artifact | SHA-256 |
|---|---|
| Original installed helper / patch preimage | `261bd808e7bce9ac945c9c15f0e49cea7c4120a44d2e21bd1632087a386da3a1` |
| `infra/experimental/cursor-guard` | `b497495c57557de839e24fc51cbde14d7b381d296ac9ed448641ec818b7a8571` |
| `infra/experimental/pilot-run-native-cook.patch` | `9d85490878ecf05760cebe7010113388287703db3e047742a072f4db3c6c99c3` |
| Rendered `pilot-run` used in the settled rehearsal | `85bcbb6cad2683803f46dbc28bc9e399a7185672ed8c2ebd41f6739474c308a7` |

[sources.sha256](sources.sha256) contains the full source and rendered hashes, including the [rendered reference bytes](../2026-12-07-guard-diagnosis/final-pilot-run.txt). To verify these historical pins without installing anything, run from the repo root at `bace3a7` (before the launcher checksum changed):

```sh
shasum -a 256 -c docs/evidence/2026-12-07-worker-guard/sources.sha256
d=$(mktemp -d) && cp infra/pilot-workflow/pilot-run "$d/pilot-run" && \
  patch --batch "$d/pilot-run" < infra/experimental/pilot-run-native-cook.patch && \
  cmp "$d/pilot-run" docs/evidence/2026-12-07-guard-diagnosis/final-pilot-run.txt
```

Representative fixture commands: `bash infra/tests/cursor-guard-unit.sh` (30 exit assertions, including actual child SIGHUP held as 129); `bash infra/tests/native-cook-unit.sh`; `bash infra/tests/rehearse-cursor-guard.sh quota command restart cook help`; `bash infra/tests/rehearse-worker-lifecycle.sh settled`; `bash infra/tests/rehearse-worker-lifecycle.sh held-wake`.

**Independent review:** [report](review.md). No P0/P1 implementation defect found in this bounded review; the requested evidence index, successful settled-run identity and rendered-helper pin are provided here. [Runbook: stop/recover/roll back](../../../PILOT_RUNBOOK.md#worker-only-guard-stop-recover-or-roll-back-candidate-not-installed). An abandoned `inflight/` is not a completed incident; exceptional repair is manual. Real mid-session quota/429 behavior remains unverified. The rehearsal does not package the candidate in the production image, approve installation, or close the separate Phase 1a hardening/profile gates.
