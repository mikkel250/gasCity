# Auto batches, December 30, 2026

Six Catalog batches ran on `auto-pilot-v1` (Cursor Auto). All six passed every factory gate, with 10 of 10 stages on the first attempt, passed the lineage verifier and passed the held-out oracle 24 of 24. None of these candidates was published.

- **D to F** ran on `gascity-factory-auto-v2`, on an image without the [U3](../plans/frontier/worker-test-strength.md#u3-reuse-existing-code) implementer prompt line. D used the hand-written `catalog-batch-v3.json`. E and F used live planner plans with the U2 rules.
- **G to I** are the three batches of [U4](../plans/frontier/worker-test-strength.md#u4-install-and-measure). They ran on `gascity-factory-auto-v3`, on the first image with the U3 line, with three live planner plans.
- **One U4 target was missed.** In batch G, a worker test rejects the correct reference. H and I are clean, and so are D to F.

All times are UTC. Host evidence is under `~/.local/state/gascity/host-notes/` on the factory host: `batchD` to `batchI`, `mutants`, `p57`, `p57b`, `p57c`, `p57d`, `planE`, `auto2`, `auto4`, `live-auto2` and `live-auto3`.

## Factories

| | `gascity-factory-auto-v2` | `gascity-factory-auto-v3` |
| --- | --- | --- |
| Batches | D, E, F | G, H, I |
| Image | `sha256:508244620f0f6f57dac1ce5c1e520a530194d3fdd429e82dddd7977ebe005681` | `sha256:31f1bfc9c1b33d39e4044aa972587271b5a40dfc21798cb2a91ca49a458630c6` |
| Built from | `a80722c` | `76c9a1e` |
| `config_sha256` | `e2dbad3104da65d908a62920aabfd548fdc7bd25e5556f35e201d683e1d1d0f6` | `b95ebca7fb048a7f1389cb44f2107d129dcdf7fa977cee8ba9423f9b962ae8c3` |
| [Canaries](2026-12-23-gate-canaries.md) | 203 cases, 184 closed, 19 open, 0 failed (`508244620f0f-20261230T110151Z.json`) | 203 cases, 184 closed, 19 open, 0 failed (`31f1bfc9c1b3-20261230T212517Z.json`) |
| Offline installed checks | `installed-single` and `installed-full` passed | Both passed |
| Batch gate files in the receipt, equal in the container | 41 of 41 | 43 of 43 |
| Single-bead live pilot (`help`) | `run-37AA0dtH` passed | `run-GD60CKVu` passed |

`profile_sha256` is `7f75604c7ea8cb612aa1c9562a2e384ed581d17677491c7c3787cd934f43394f` on both. Between the two commits the image inputs changed in the implementer's prompt and in the planner files, which include preflight.

## Runs

Base `2aff2b21b6a5fb9d9b192013db169ab83738b9b6`, five beads each, one launch per stage, no refused launch.

| | D | E | F | G | H | I |
| --- | --- | --- | --- | --- | --- | --- |
| Run | `run-nlRRzBFL` | `run-PmdRLyms` | `run-3HgiO5iL` | `run-4PQuQuJU` | `run-KtoL1WMo` | `run-4aYI3ViP` |
| Workflow | `ff-p6q` | `ff-yce` | `ff-7s6` | `ff-72n` | `ff-lem` | `ff-upb` |
| Plan | `d6f671c1b8d0…`, hand-written | `5f77519f0a45…` (`planE/p2`) | `ab28a5318cbe…` (`planE/c1`) | `85380c4739f8…` (`p57c/runs/catalog-1`) | `1f4a3fe882f0…` (`catalog-2`) | `f4da4d021ede…` (`catalog-3`) |
| Candidate | `547961e092f3` | `663b6298ae8b` | `03b802967cd7` | `6d61511e7fc3` | `502e00adbf56` | `4a2ff7d780f8` |
| First stage to last verdict | 16 min | 15 min | 15 min | 30 min | 23 min | 17 min |
| Stages passed on the first attempt | 10 of 10 | 10 of 10 | 10 of 10 | 10 of 10 | 10 of 10 | 10 of 10 |
| `verify`, launch record and plan | Match | Match | Match | Match | Match | Match |
| Lineage verifier | Pass | Pass | Pass | Pass | Pass | Pass |
| Held-out oracle (the base passes 14) | 24 of 24 | 24 of 24 | 24 of 24 | 24 of 24 | 24 of 24 | 24 of 24 |
| Public fixture tests (diagnostic) | 27 of 27 | 27 of 27 | 27 of 27 | 27 of 27 | 27 of 27 | 27 of 27 |
| Public faults caught by the workers' tests (diagnostic) | 27 of 32 | 28 of 32 | 29 of 32 | 27 of 32 | 29 of 32 | 27 of 32 |
| Worker tests that reject the correct reference | None | None | None | **B3.4** | None | None |

Each run has a volume snapshot, named in its `SNAPSHOT` file. Batch D's first post-run stopped at the oracle step. The oracle was rerun an hour later (`batchD/postrun.log`); the earlier steps are in `postrun-1-aborted.log`.

`runBatch` calls `readRecords` in all six candidates. In runs A to C it [didn't](../plans/frontier/worker-test-strength.md#12-why-run-bs-code-was-wrong). D to F ran without the U3 line, so this is not evidence for U3.

### The missed target

B3.4 in G's plan gives `runBatch` a reader that yields one complete record, part of a second, and then a read error. It expects `AB-123` on stdout. R5 says a read error returns 1 and leaves the unfinished record unhandled. It doesn't say that the records before the error are written. This is the same fault as C3.3 and B3.3 in runs A to C, although the planner now has a rule against it.

So one of the three U4 batches missed "no test rejects correct code". The diagnostic discards a test that rejects the reference, so G's 27 of 32 is a lower bound.

### Faults the worker tests missed

| Fault | D | E | F | G | H | I |
| --- | --- | --- | --- | --- | --- | --- |
| `batch-flag-prefix` | Missed | Missed | Missed | Missed | Missed | Missed |
| `stdout-error-after-first-record-ignored`, `stderr-error-after-first-record-ignored` | Missed | Missed | Missed | | Missed | Missed |
| `help-aliases` | Missed | Missed | | Missed | | Missed |
| `help-flag-ignores-case` | Missed | | | | | |
| `reader-error-ignored`, `reader-error-after-first-record-ignored` | | | | Missed | | |
| `batch-skips-blank` | | | | Missed | | |
| `help-reads-stdin` | | | | | | Missed |

## Mutant survivors

From `infra/oracle/mutants.py` ([U1](../plans/frontier/worker-test-strength.md#u1-mutant-report-host-only-independent-of-the-rest)), with its reports in `host-notes/mutants/`. "Built" is the mutants made less those that didn't build. A crash or timeout is listed apart and is neither caught nor survived. Survivors are judged in the [blinded assessment](#blinded-assessment). A to C are the [December 29 and 30 batches](2026-12-29-phase-1b-live-batches.md) on Luna, listed for U4's "before" figure.

| Run | Made | Not built | Built | Caught | Crash or timeout | Survived | Survivors by bead |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| A | 77 | 5 | 72 | 50 | 6 | 16 | C2 10, C3 6 |
| B | 105 | 5 | 100 | 64 | 22 | 14 | C2 3, C3 11 |
| C | 88 | 4 | 84 | 64 | 6 | 14 | B2 5, B3 9 |
| D | 85 | 3 | 82 | 58 | 15 | 9 | C2 9 |
| E | 86 | 3 | 83 | 61 | 17 | 5 | B2 5 |
| F | 79 | 3 | 76 | 60 | 15 | 1 | B2 1 |
| G | 82 | 5 | 77 | 62 | 9 | 6 | B2 3, B3 3 |
| H | 70 | 3 | 67 | 56 | 8 | 3 | B2 3 |
| I | 75 | 2 | 73 | 52 | 20 | 1 | B2 1 |

A to C: 44 of 256 built mutants survived. D to F: 15 of 241. G to I: 10 of 217.

In G no mutant of bead B1 built, so B1 is unjudged. Every report also names `validCatalogCode` as a function without a verdict.

## Blinded assessment

On December 31, Astra judged the survivors of all nine batches, in random order and without run names, dates, prompts or bead IDs. It read only the specification, the code, the tests and the survivor lists. "Distinct cases" are inputs whose result the specification fixes and that no test of the bead covered. Noise can't change such a result.

| | A | B | C | D | E | F | G | H | I |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Survivors | 16 | 14 | 14 | 9 | 5 | 1 | 6 | 3 | 1 |
| Noise | 0 | 0 | 5 | 2 | 2 | 0 | 1 | 0 | 0 |
| **Distinct untested cases** | **7** | **6** | **6** | **5** | **2** | **1** | **4** | **2** | **1** |
| Tests that demand too much | 1? | 1? | 3 | 0 | 0 | 1? | 3 | 0 | 1? |

- **It found run B's known bug** (a CR removed from a final line without LF) by reading the code, without being told of it.
- A later bead's test sometimes covers a counted case. Counts are per bead.
- "?" marks a judgement the assessor was unsure of. Three of G's tests and three of C's demand more than the specification says; the diagnostic had flagged one test in each.
- In every sample it could still name three fixed behaviors that no test covers, its limit per sample.
- Run D's plan was hand-written.

Fewer untested cases go with the newer batches, but they also differ in model, plan and image, and there are three batches in each group. This isn't evidence that the prompt rules caused the drop.

The assessment and the key are in `host-notes/blind/assessment.md` and `host-notes/blind-key.json`.

## Quota and tokens

- **Cursor:** every before and after snapshot of D to I reads 100% for both pools. No refusal was seen. Which model served any call is unknown, because Auto picks it.
- **Planner:** the calls saved under `p57`, `p57b`, `p57c`, `p57d` and `planE` are 137, including the five that wrote the plans for E to I. They total 7,350,076 input tokens, 16,328,448 cache read, 3,067,051 output and 2,547,399 reasoning. All five batch plans were accepted on the first answer.
- **Workers:** no token figures are available.

G to I's plans were written during the planner checks for [#130](https://github.com/mikkel250/gasCity/pull/130), before it merged, with the CLI in the `508244620f0f` image. The planner runs from the host checkout.

## What this does not show

- Six batches are too few for a rate. So are the three of U4.
- The plans differ from batch to batch, and survivors cluster by plan.
- Auto names no model. Don't pool these results with Luna's, or with those of any other profile.
- D to F differ from G to I in the image, and A to C also in the model. Nothing here shows which change caused what.
