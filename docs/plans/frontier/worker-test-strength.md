# Stronger worker tests

**Date:** December 30, 2026 · **Status:** U1 to U3 done. U4 is installed and its batches have run, but its blinded assessment of untested cases is still to do, before E0. U4's target that no test rejects correct code was missed in 1 of its 3 batches ([evidence](../../evidence/2026-12-30-auto-batches.md)). Revised after an Astra consult · **Base:** `a80722c` · **Charter:** §4.1, §8, §11.4, §13 Phase 2

Run B passed every gate and failed the held-out oracle, because no test covered a rule its code broke ([evidence](../../evidence/2026-12-29-phase-1b-live-batches.md#why-run-b-failed)). This plan says why the tests were thin and what to change.

## Summary

- **The plans were thin, not the test authors.** In runs A to C the authors turned every criterion into a test, one for one. Every fault their tests missed traces to a missing or wrong criterion.
- **The 23 to 25 of 32 score overstates the problem.** Two misses come from how the diagnostic scores a test that demands too much. The green gate already refuses three more in runs A and B, and four in run C. Two real gaps remain in runs A and B, and three in run C, plus the fault that escaped.
- **Run B's worker wasn't given the rule it broke.** The context pack for that bead left out R3.
- **Recommendation:** fix what the planner and implementer are told (U2, U3). Separately, add a host report that lists code no test constrains (U1). Add no gate. On this evidence, a gate that stops on weak tests would have stopped runs A and C, which were correct, and no pass mark separates them from run B.

## 1. Diagnosis

I reran the workers' tests from all three runs against the 32 public faults, in the diagnostic's own networkless sandbox. I then planted the missed faults in the workers' accepted code and ran the real bead judge on the result. No held-out suite was opened.

The saved `batchA5/test-quality.json` says 16 of 32 for run A, because it predates the diagnostic's reference dispatch fix in #121. The 25 of 32 used here comes from a rerun with the fixed diagnostic.

These are three runs, and A and B shared a plan but only B was wrong. They show which criteria were missing. They don't prove that the authors could not have added a useful case.

### 1.1 Faults the worker tests missed

| Fault | Runs | Bead | Cause | Does the green gate refuse it? |
|---|---|---|---|---|
| `reader-error-ignored`, `reader-error-after-first-record-ignored` | A, B, C | C3 / B3 | Plan demanded too much. C3.3 and B3.3 required output that R5 doesn't promise, so the test also rejects the correct reference and the diagnostic discards it | Not tested |
| `batch-flag-prefix` | A, B, C | C4 / B4 | Plan tries one wrong spelling, `--Batch` | Yes, `green:cli-changed` on `--batchx` |
| `help-flag-ignores-case`, `help-aliases` | A, B, C | C5 / B5 | Plan has no wrong spelling of `--help` | Yes, on `--HELP` and `-h` |
| `validator-unanchored` | C | B1 | Plan has no code with extra characters | Yes, on `CCW-373` |
| `stdout-error-after-first-record-ignored`, `stderr-error-after-first-record-ignored` | A, B, C | C3 / B3 | Plan's writers fail on the first write only | **No** |
| `batch-empty-is-error` | C | B3 | Plan has no empty input for `runBatch` | **No** |
| Run B's own fault: a CR removed from a final line without LF | B | C3 | Plan tests R3 only through `readRecords`, and not with this input | **No** |

- With C3.3 and B3.3 loosened to accept either outcome R5 allows, the tests catch 27, 27 and 25 of 32.
- Each judge result comes from one run's code: A for the flag, write-error and CR faults, C for the other two. One planted fault stood for both write-error faults.
- None of these faults is invisible to a per-bead test. Each needed one more criterion, or a corrected one.
- The test author's prompt caused none of them. The image of runs A to C predates [#121](https://github.com/mikkel250/gasCity/pull/121)'s change to that prompt, so those runs don't measure it.

### 1.2 Why run B's code was wrong

Three things lined up, and all three runs shared them:

1. **The pack hid the rule.** `context_packs.py` includes only the requirements a bead's own criteria cite. C3 cited R2, R4 and R5, so R3 was in neither worker's pack. They could only infer it from the earlier code and tests. Run C's planner made the same omission.
2. **Nobody said to call `readRecords`.** The plan lists it under `consumes`, and the pack shows it under `interfaces.available`. The implementer's prompt never mentions that field. In all three runs `runBatch` split the input again itself.
3. **The plan made calling it awkward.** Each run's `readRecords` returned no records after a read error, but C3.3 and B3.3 demanded the records before the error. I infer that this pushed the workers to write a second splitter; I can't prove it.

The hand-written v3 plan now covers all three points for this one case. U2 and U3 change the planner and implementer prompts so that other specifications benefit too. The pack is unchanged.

### 1.3 What generic mutants show

A mutant is the accepted code with one small mechanical change, such as `<` to `<=` or a deleted statement. If every test still passes, the mutant survives, and the tests don't constrain that code. I mutated only the lines each accepted green commit changed, and ran the suite as it stood at that commit.

There were 274 mutants. 19 did not build, 218 were caught (5 of those by a crash or timeout) and 37 survived. Nine of the 15 beads had no survivors. The other six:

| Bead | Mutants that built | Survived | Caught | Seconds (4 CPUs) |
|---|---:|---:|---:|---:|
| A C2 | 22 | 10 | 55% | 7 |
| A C3 | 33 | 4 | 88% | 8 |
| B C2 | 29 | 2 | 93% | 7 |
| **B C3 (the faulty code)** | 56 | 10 | 82% | 13 |
| C B2 | 21 | 4 | 81% | 25 |
| C B3 | 43 | 7 | 84% | 16 |

- **It points at the fault.** Seven of run B's ten C3 survivors sit on the two lines that wrongly strip the CR.
- **A pass mark can't work here.** The faulty bead scores 82%. Correct beads score from 55% to 100%.
- **Survivors are mostly real.** By my own reading, 8 of 37 are noise: nil against an empty slice, or a short write without an error. The other 29 reduce to about six untested cases, such as input that ends in LF.
- **Mutants can take down the sandbox.** My first attempt used the diagnostic's shared runner and ended in `infra_error` partway through run A's C3, probably because a mutant used up the memory. With memory and time limits per mutant, the run finished.

## 2. Options

| Option | Would it have helped in run B? | Cost and risk | Decision |
|---|---|---|---|
| Planner prompt: rules for choosing cases | Likely; the plan is where the gap was | More criteria mean more chances of one that no code can pass. Four of seven batches already stopped, mostly on such tests | **Do (U2)** |
| Packs carry the requirements of code the bead calls | Yes: both workers would have seen R3 | Larger packs can hit the size limit, which the judge also enforces. `consumes` includes types and code being modified, and a producer's requirements include unrelated ones | Only if U2 and U3 leave omissions |
| Tell the implementer to call existing declarations | Yes: B's own `readRecords` was right | One sentence | **Do (U3)** |
| Mutant report on the host, never a verdict | Yes: it names the faulty lines | Someone has to read about 12 survivors per batch | **Do (U1)** |
| Mutant gate that stops or retries at green | Yes, but it also stops A and C | The implementer can't edit tests and the test author has finished, so a retry can't fix a survivor. Equivalent mutants would use up both attempts | Not now (section 5) |
| Gate: a bead must use what it `consumes` | Yes | Would have charged one attempt in each run, two of them correct. The six-bead v2 plan's C4 `consumes` a function it edits rather than calls, so a simple rule refuses good code | Not now (section 5) |
| Test author's prompt: invent extra cases | Perhaps | Authors already follow the criteria fully. More freedom means more tests nobody can pass, and red can't detect those | No |
| Finer requirement-to-test traceability | No | Every missed fault except run B's belongs to a requirement the bead already cites. An ID proves a link, not a good case | No |
| Preflight refuses a plan with thin criteria | No | A script can't tell which cases matter, and a refusal uses one of the planner's two tries | No |

**Avoiding teaching to the test.** I have seen the 32 public faults, so these rules bind whoever builds this:

- The case list in U2 comes from the reviewer prompt in [`phase-2-design.md` §4.2](phase-2-design.md#42-prompt). It was committed on December 22 (`317d6c1`), before the fault list (December 25, `b5710b4`) and the live runs.
- The other two U2 rules come from run B's escape and from C3.3, both seen in live runs, not from the fault list.
- No prompt names a Catalog or `stockroom` flag, message, function or fault.
- The 32 faults are now a regression check. They don't decide whether this worked. Mutants of new code and the `stockroom` wrong solutions do.
- Nobody edits a prompt because of one fault's result.

## 3. Work, as PRs

### U1. Mutant report (host only, independent of the rest)

- **Files:** new `infra/oracle/mutants.py` and `infra/oracle/mutate.go`; `infra/oracle/README.md`; new `infra/tests/test_mutants.py`.
- **Contract:** input is an exported bundle and the accepted green commits with their parents. For each commit it mutates only the changed, non-test Go lines and runs `go test ./...` at that commit. Operators are a fixed generic list: swap comparisons, `&&` and `||`, `+` and `-`; force a condition true or false; add one to an integer; delete a statement. It works on any Go module.
- **Output:** JSON with `"gate": false`: per bead, mutants made, not built, caught, ended abnormally and survived, with the place and change for each survivor. Infrastructure failures are counted separately. The exit status says only whether it ran.
- **Sandbox:** one bounded, networkless container per mutant with no shared writable state. The diagnostic's shared runner can't be reused: one mutant that uses up the memory ends the whole report. Bundle code never runs on the host.
- **Accept when:** a strong fixture suite leaves no survivors and a weak one leaves the expected ones; a mutant that hangs and one that allocates without limit are reported as abnormal while the rest finish; a failing unmodified suite is refused; the same input gives the same mutants; test files are never mutated; and on run B's bundle the report lists the CR lines in `runBatch`.
- **Merge:** the oracle rule in `AGENTS.md`.

### U2. Planner rules for choosing cases

- **Files:** `infra/planner/planner-prompt.txt`, its README and `infra/tests/test_planner_runner.py`.
- **Contract:** three rules in the prompt: pick the most telling boundary and failure cases within the limits; when new behavior depends on an earlier rule, cite it and give one case through the new function; assert only what the requirement guarantees. The wording doesn't ask for every case, because a bead has at most eight criteria and each extra one can be impossible to satisfy.
- **Accept when:** the runner's tests pass and the diff adds no Catalog or `stockroom` term. The design §5.7 check runs after P5, which builds its scoring.
- **Merge:** owner class.

### U3. Reuse existing code

- **Files:** `infra/pilot-profile/v2/agents/pilot-implementer/prompt.md`.
- **Contract:** the implementer is told what `interfaces.available` lists, and to use one of those declarations where it already does what is needed. Packs don't change, so P4's byte-identical check still holds.
- **If beads still break earlier rules:** add `inherited_requirements` to packs behind an explicit pack version, with the text marked as context rather than new obligations, tests of retries near the size limit, and the frozen plans checked again.
- **Merge:** owner class.

### U4. Install and measure

- **Work:** rebuild the batch image with U3, run the canaries, install on fresh volumes and fill in the Catalog part of section 4. U2 needs no rebuild, because the planner runs from the host checkout.
- **Depends on:** U2 and U3. U1 supplies the survivor figures but doesn't block it.

**Using the report.** Survivors are leads and never block publishing. A survivor becomes a finding only when an input shows the **unmodified** candidate breaking the specification. The held-out oracle stays the authority.

## 4. Measuring before and after

| Measure | Before (runs A, B, C) | After: U4 (G, H, I) | Apart: D, E, F (no U3 line) |
|---|---|---|---|
| Gates passed, oracle failed | 1 of 3 batches | 0 of 3 | 0 of 3 |
| Survivors among mutants that built (U1) | 44 of 256 | 10 of 217 | 15 of 241 |
| Distinct untested cases, noise removed | About 6 over three runs | To do before E0 | To do before E0 |
| Tests that reject the correct reference | 1 criterion in each run | **Target missed:** 1 criterion in G (B3.4). None in H or I | None |
| Beads that ignore a function they `consume` | 1 in each run | None | None |
| Batches stopped on a test or plan nobody could satisfy | 0 of 3 since #121. The 4 earlier stops had causes that are already fixed, so they are not the baseline | 0 of 3 | 0 of 3 |
| Public faults caught (regression check only) | 25, 25, 23 of 32, all lower bounds (27, 27, 25 with C3.3 and B3.3 loosened) | 27, 29, 27 of 32. G's is a lower bound | 27, 28, 29 of 32 |

Measured on December 30 on `auto-pilot-v1` ([evidence](../../evidence/2026-12-30-auto-batches.md)). Runs A to C used `luna-pilot-v1`, so the columns differ in model as well as prompts, and the table doesn't show which change caused what. Survivors were not triaged. In G no mutant of bead B1 built, so B1 is unjudged.

1. **Recompute "before" with U1.** Done. Section 1.3's figures came from a throwaway script with slightly different operators (37 of 255); the table uses U1's.
2. **Catalog:** three batches with live planner plans on the new image. The hand-written v3 plan already contains the fix, so it can't show whether the prompt works.
3. **`stockroom`:** run U1 on every E0 candidate, which costs no extra model quota. Also run the worker tests against the 59 public `wrong/*.patch` solutions wherever they compile together.

**What this can show.** Three batches are far too few for a rate. One escape in three allows a true rate anywhere from about 1% to 91%, and even no escapes in ten allows up to 26%. Survivor counts give many observations per batch, but they cluster by plan, so report them per batch and don't claim significance. A comparison of the old and new planner prompts would need its own registered experiment under `ab-v1`.

**Success:** no candidate that passed the gates fails the oracle, no test rejects correct code, and no batch stops on an unsatisfiable test or plan. Count stopped batches by cause. If one stops on a criterion that follows from a U2 rule, fix or revert that rule before the next batch.

## 5. No gate

A pass mark would refuse correct beads that score below run B's 82%, and a retry can't help because the implementer can't edit tests. Reconsider only on new evidence, as its own gate proposal.

## 6. Overlap with Phase 2

| Item | Overlap | Order |
|---|---|---|
| **P4** ([#126](https://github.com/mikkel250/gasCity/pull/126)) | None in packs now that U3 is a prompt line. Its D1 to D9 plans were rewritten to these rules before freezing | Independent |
| **P5** | Both touch `planner-prompt.txt`, `infra/planner/README.md` and the runner tests | U2 first, so that P5 scores the prompt we will use |
| **P8** | No shared files. Red refuses a test that already passes, so P8 can't add tests for correct code. Only a survivor that proves a real defect becomes a finding | Independent |
| **P6, E2, E3** | Survivors must not go into the reviewer's packet, which excludes gate results. The reviewer is already asked whether a wrong implementation would pass the tests | Giving it survivors would be a new experiment |
| **E0 to E4** | Prompts, packs and plans freeze when E0 starts. Stronger plans may also leave fewer than four escapes, and then E3 can't answer its question | Finish U4 before E0, or wait until E4 ends |

**Order:** U2 and U3 together, U1 in parallel, then U4, then E0.

## 7. Open questions

1. **Tool (host):** charter §11.4 suggests Gremlins. I propose a small Go program instead: it needs no download or pinning, and it can mutate each bead's own commit. If the reviewer prefers Gremlins, U1's contract stays the same.
2. **Planner samples (December 30, on Auto):** the merged wording gave four accepted Catalog plans out of four, each on the first answer and each citing R3 again for `runBatch`. It blocked D10, whose R2 and R5 conflict, in three runs of three, as `main`'s prompt did. Two earlier wordings failed: one produced criteria needing an `os.Stdin` that fails partway, and one planned D10 instead of blocking it, twice in two runs. Rerun D10 after any change to the blocking rules.
3. **First batch on a U2 plan (`run-PmdRLyms`, Auto):** 10 of 10 stages on the first attempt, oracle 24 of 24, 28 of 32 public faults caught, and no test rejected correct code. It used an earlier wording and an image without U3, and it is one run.
4. **The open-result rule did not hold every time.** Batch G's plan (made during [#130](https://github.com/mikkel250/gasCity/pull/130)'s planner checks) has B3.4, which demands output for the records before a read error. R5 leaves that open. It is the same fault as C3.3 and B3.3 in runs A to C. The batch passed, because the workers' code did what the test asked. Whether to change the wording or check for this another way is not decided.
5. **Unproven:** whether Luna follows the U2 rules without writing criteria that no code can pass. The U4 batches ran on Auto, so they don't show it.
