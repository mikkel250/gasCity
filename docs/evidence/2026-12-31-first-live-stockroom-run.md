# First live stockroom run, December 31, 2026

Benchmark task D1 (`balance --nonzero`) went through the live factory and passed every step. It is the first run of the benchmark's program with a real model. D1 is the easy control task and isn't scored.

| Item | Value |
| --- | --- |
| Run, workflow | `run-Q3z4jN3Y`, `ff-7do` |
| Project, image | `gascity-bench-d1-v1` on fresh volumes, `sha256:d23a09ee1e617b5552925cae428f913f6b3b1ae1e9d0dfadd7338e0e15f123d5` |
| Image source | `main` plus #138 before its last commits. Its inputs equal `main` at `69444eb`, where the host tools ran |
| Profile | `auto-pilot-v1`. Cursor picks the model, so none is identified |
| Base, plan | `d7b47a5d7991`, `62c978a1e686` (the frozen plan, one bead) |
| Stages | Red and green each passed on the first attempt |
| Commands compared | 44 of 44 |
| Workflow time | 277 s |
| Lineage | Pass |
| Benchmark oracle | 16 of 16. The unchanged base passes 6 |
| Candidate | `774671771c34` |

**Before the run:** gate canaries on this image, 212 cases, 193 closed, 19 open, 0 failed (receipt `d23a09ee1e61-20261231T045942Z.json`). The 55 gate files in the container matched the receipt.

**Host evidence:** `~/.local/state/gascity/benchmark/runs/run-Q3z4jN3Y/` (approval, receipt, verdict) and `~/.local/state/gascity/host-notes/liveD1/`.

## Two launches in the first red attempt

The guard launched the test author twice, 41 seconds apart, within one attempt. The city's log has a `config-drift` line for that session, so Gas City probably restarted it when it saw the session's configuration change. That cause is inferred, not confirmed. No attempt was charged. The green session has the same kind of line but was launched once.

## What this does not show

- One run of the easiest task says nothing about pass rates or about harder tasks.
- Both Cursor pools read 100% before and after, so the run's cost in quota can't be measured. Worker tokens aren't available.
- The packs were rendered at `prepare`. Rendering them at dispatch (S3) is still to do.
