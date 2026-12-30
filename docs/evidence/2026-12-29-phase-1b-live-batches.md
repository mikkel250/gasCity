# Phase 1b live batches, December 29 and 30, 2026

Three live batches passed every factory gate on `luna-pilot-v1` (GPT-6 Luna, medium effort, through Cursor). Run A passed the held-out oracle and is published as an open pull request, [gascity-catalog-pilot #1](https://github.com/mikkel250/gascity-catalog-pilot/pull/1). Run B, a repeat of the same plan, failed the oracle on 1 of 24 cases. Run C used a plan the live planner wrote, and passed the oracle.

All times are UTC. Host evidence is under `~/.local/state/gascity/host-notes/` on the factory host, in the directory named for each run.

## Factory

`gascity-factory-luna-v2` on fresh volumes, image `sha256:a9859aa2cf339228447751600602b848647d52b6e86c398a830797d07817f0bb`, built from `f639302`. The [canaries](2026-12-23-gate-canaries.md) on this image: 203 cases, 184 closed, 19 open, 0 failed (receipt `a9859aa2cf33-20261229T212819Z.json`). The 48 gate files listed in the receipt had the same hashes in the running container. `profile_sha256` is `0262508deec09ff3251f1f76c4c955e6a1c56f2906dd9e11674177e87516b88c`. A single-bead pilot (`whitespace`, `run-Pe2sagTj`) passed `wait` and `review` first.

## The accepted runs

Base `2aff2b21b6a5fb9d9b192013db169ab83738b9b6`, `config_sha256` `1c07c1e2dca18569e3c7dc7ebe32baf6b94ff54e38ec1a094ff6032e641f0916`, five beads each.

| | Run A | Run B | Run C |
| --- | --- | --- | --- |
| Run, workflow | `run-cUl6bVFV`, `ff-3ca` | `run-B1apwbW3`, `ff-qm5` | `run-vG1TiUCz`, `ff-8frr` |
| Notes directory | `batchA5` | `batchB` | `batchC` |
| Plan | Hand-written `catalog-batch-v3.json` as it was in `4ebb6c2`, `1725dc1c36ed…` | Same file, prepared with `--trial` | The live planner's, `f122a8f641dc…` |
| Stages passed on the first attempt | 10 of 10 | 10 of 10 | 10 of 10 |
| First launch to last verdict | 14 min | 16 min | 13 min |
| `verify` and the host's own launch record | Match | Match | Match |
| Lineage verifier | Pass | Pass | Pass |
| Held-out oracle | **24 of 24** (the base passes 14) | **23 of 24, refused** | **24 of 24** |
| Public fixture tests (diagnostic) | 27 of 27 | Pass | Pass |
| Faults caught by the workers' tests (diagnostic) | 25 of 32 | 25 of 32 | 23 of 32 |
| Candidate | `c531435e463e` | `72cfe7179938` | `31bb800ff68f` |
| Published | Open PR, `main` unchanged | No | No |

The publisher's secret scan and integration run passed for run A. It wasn't run for B, because the oracle had refused it, or for C, because the target takes batches only until its first PR merges and one PR is enough for the exit gate.

### Why run B failed

Its `runBatch` splits the input itself instead of calling `readRecords`, and removes a CR from a final line that has no LF. R3 allows that only directly before an LF. I found this by reading the candidate against the public spec; nobody read the suite. Every worker test passed, because the plan tested R3 only through `readRecords`, and not with a CR on a final line without an LF. The public fixture tests missed it too. The plan now has a case for it in both beads (C2.3 and C3.6) and says to call `readRecords`. That version has not run live.

So the factory's gates accept some wrong code when the tests are thin, and the external oracle caught it before publishing. One refusal in three runs is far too small a sample for a rate.

## Quota

Luna draws on Cursor's third-party pool. Cursor's own pool was at 100% throughout. Figures are percentages of the third-party pool read from the host's provider data, which lags by minutes and covers the whole account.

| Run | Before | After | Per bead |
| --- | --- | --- | --- |
| A | 99.29 (23:33) | 99.44 (23:56) | about 0.03 |
| B | 99.44 (23:56) | 99.60 (00:20) | about 0.03 |
| C, with its planner calls | 99.60 (00:20) | 99.78 (00:37) | at most 0.04 |

The first reading for A was taken after its C1 red stage. For comparison, four worker launches on Auto had used about 7.7 points of the same pool earlier that day. `batch.py quota-snapshot` figures were not taken, so the manifests for A and B (`batch.json`) hold `null` for quota and `compare` reports it as unavailable. No Cursor refusal happened, so behavior at an exhausted pool is still unobserved.

## Comparison of A and B

`batch.py compare`: no failed stage in either run and two attempts per bead (one red, one green), so stage pass rates show no variance. It also prints "5 wins" for A. That is one fact counted five times: there are no per-bead oracle verdicts, so B's failed batch oracle takes the credit from all five of its beads. Wall time is listed but never scored. These figures are provisional: one dependent chain, run twice.

## The runs that stopped first

| Run | Profile | Stopped at | Cause | Fix |
| --- | --- | --- | --- | --- |
| `run-mKAHFUBk` | `auto-pilot-v1` | B5 green, 9 of 10 stages | The planner's B4 required `["--batch"]` to fail, which B5 then changed | [#108](https://github.com/mikkel250/gasCity/pull/108) |
| `run-TAbSB02j` | `luna-pilot-v1` | B1 red | The plan named a second red test for existing behavior; `go` was missing from login shells | [#118](https://github.com/mikkel250/gasCity/pull/118) |
| `run-Chvg6KVZ` | `luna-pilot-v1` | C1 green | "Compare imports" became a `go list` test that no correct code could pass | [#121](https://github.com/mikkel250/gasCity/pull/121) |
| `run-YacDm21b` | `luna-pilot-v1` | C1 green | "Invoke the CLI" became a `go run` test, and `go run` always exits 1 | [#121](https://github.com/mikkel250/gasCity/pull/121) |

Every stop came from the plan, or from a test the plan led to, plus one missing tool. Red can't tell an impossible test from a good one, since both fail. What helped was criteria written as function calls with exact results. Runs A to C used #121's plan or planner prompt. Its change to the test author's prompt is not in the installed image, so these runs say nothing about it. The gates, guard and formulas were unchanged between the stopped and the accepted Luna runs. Counting all seven batches, two failed attempts were spent at the stage where each stopped batch ended, and none anywhere else.

## The live planner

- On Auto it produced two accepted plans, both of which stopped as above.
- On Luna, the first two calls ended with CLI exit 1 and `Checkpoint persistence failed`. An identical call then worked, so the fault comes and goes; its cause is unknown. The CLI reports the model as `GPT-6 Luna 272K Medium` ([#120](https://github.com/mikkel250/gasCity/pull/120)).
- The next call was refused twice by preflight. With #121's prompt, the call for run C was accepted on its second answer.

## Transcripts

No worker transcript (38 files after run C) mentions the setup repository or `raw.githubusercontent.com`. Cursor's own chat store is encrypted and wasn't searched.
