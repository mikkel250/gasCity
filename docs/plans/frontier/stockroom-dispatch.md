# Running stockroom tasks through the factory

**Date:** December 30, 2026 · **Status:** built. [D1 passed live](../../evidence/2026-12-31-first-live-stockroom-run.md) on December 31, 2026 · **Base:** `90883ec` · **Charter:** §2, §4.1, §11 · **Wins on:** units S1 to S8 below. [`phase-2-design.md`](phase-2-design.md) still decides the experiments.

E0 to E4 need the live factory to run `benchmark/stockroom` tasks. Today it can run only Catalog plans. This plan gets one dev task, D1, through prepare, red, green, verify, lineage, export and the benchmark oracle. Then it gets E0 ready.

## Summary

- **One path.** A run carries its own spec, and the accepted plan's hash covers both the spec and the base. The approved Catalog spec keeps every rule it has.
- **Two targets, not "anything that isn't Catalog".** A run may be Catalog or `stockroom`. Every other program is refused (section 2.1).
- **Commands are still compared.** For `stockroom`, the judge compares 44 fixed, public command lines between the parent and the candidate. All nine dev references keep them (section 3).
- **The host decides what was approved.** Records inside the container are evidence. The host compares them with originals it wrote before the run (section 2.2).
- **D1 needs S1, S2, S4, S5, S6 and S7.** S3 (packs at dispatch) and S8 (one missing type check) are needed only for E0.

## 1. What blocks a stockroom plan

"Ran" means I ran it. "Read" means the source says so.

### 1.1 The bead judge and preflight

| # | Gap | Where | Evidence and effect |
|---|---|---|---|
| J3 | Every file must be ASCII, the base's included | `infra/bead_judge/judge.py:448` | Ran. D1 stops here first, at `input:base`: five lines of the seed's README hold a dash or an ellipsis |
| J1 | Every plan is checked against the Catalog spec | `judge.py:652` | Read. With J3 fixed, a `stockroom` plan ends as `input:plan` |
| J2 | For any other spec, preflight imports `markdown_it` | `infra/planner/preflight.py:328` | Ran. Neither the pinned Go image that lineage uses nor `gascity-factory-batch:luna-pilot-v1` has it |
| J4 | The rules on test count, missing symbols, stubs and names apply only to Catalog | `preflight.py:507` | Ran. All 20 beads of D1 to D9 already pass all but "code stays in the root package" |
| J5 | Outside Catalog, a bead may have several test files, or one that exists. The judge takes exactly one new file | `preflight.py:932`, `judge.py:664`, `725` | Read. Ran: every dev bead has one new, unshared file |
| J6 | The command comparison never reaches `stockroom`'s behavior | `judge.py:1162` | Ran. Of 184 generated calls only `help` isn't a usage error, and none gets an answer from the log |
| J7 | `contract()` accepts a map, slice or array for a struct planned without fields | `infra/bead_judge/gosource.go:506` | Ran. Only D7 is affected (`type Totals struct{}`) |
| J8 | An implementer may not delete a file | `judge.py:766` | Ran. D7's reference deletes `internal/cli/load.go`; leaving `package cli` in it passes. Nothing tells the worker |

### 1.2 The launcher, batch stage and image

| # | Gap | Where |
|---|---|---|
| F1 | The base comes from `catalog-v1.json` and the spec path is fixed | `infra/pilot-profile/v2/pilot-run:12`, `113` |
| F2 | Neither caller passes the judge a spec, and both drop verdict fields they don't know | `infra/pilot-workflow/batch-stage:1053`, `infra/pilot-profile/v2/pilot-batch:317` |
| F3 | A run directory with an extra file, such as a spec, is refused before launch | `pilot-batch:64` |
| F4 | Packs are rendered once, at prepare, without excerpts. Retry text is added afterwards and can push a pack over 32 KiB | `pilot-run:138`, `batch-stage:750` |
| F5 | The launch record has no pack hash | `batch-stage:831` |
| F6 | Formulas exist for 5 to 8 beads; dev plans have 1 to 4 | `render-batch-formulas.py:20`, `validate-profile.py:30`, `verification.sh:9`, `pilot-run:256` |
| F7 | Prompts say "Catalog pilot" and tell the test author to use `package main` | `infra/pilot-profile/v2/agents/*/prompt.md` |
| F8 | The pilot repository holds only the Catalog seed | `infra/start-city.sh:24` |
| F9 | `commit_packs.py` runs Git without `GIT_NO_LAZY_FETCH`, in a repository whose configuration workers can change | `infra/planner/runner.py:103` |

### 1.3 The host side

| # | Gap | Where |
|---|---|---|
| H1 | Lineage passes the judge no spec and sends only the Catalog one | `infra/lineage/catalog.py:70`, `90` |
| H2 | The steps after a run live in a host script outside the repository, with Catalog's base and suite fixed in it. It handles only passing runs | `~/.local/state/gascity/host-notes/postrun.sh` |
| H3 | The experiment ledger needs a batch manifest assembled by hand | `infra/pilot-telemetry/README.md:95` |

**These already work on reference chains for D1 and D7:** lineage's plan, bundle, history and scope checks accept both, and `bench.py score` passes D1's bundle, 16 of 16.

**Time is not a blocker.** With J1 to J3 changed in a scratch copy, one judgement took 21 to 29 s of the 110 s allowed, on one CPU. S7 records the slowest.

## 2. One path, two targets

**Why not a second path for stockroom?** It would copy about 2,900 lines of launcher, batch stage and lineage, and E0 would then measure the copy. **Why not specs in the image?** Held-out specs may not sit in an image.

### 2.1 Which plans may run

Preflight gets a **run mode**, used by the judge, `prepare` and `commit_packs.py`. Everyone else keeps today's checks, title scan included. Run mode accepts two targets:

- **Catalog:** the spec has the approved bytes, exactly as today. Nothing else about Catalog changes, and `prepare` still requires the fixed base.
- **Stockroom:** all three must hold.
  1. The base's `go.mod` is byte for byte `stockroom`'s, a hash in root-owned code. All nine dev bases have it; Catalog's names another module.
  2. The base is neither Catalog's commit nor its seed files, as today.
  3. The spec never says "catalog", in any disguise. The check decodes HTML entities, normalizes and folds the text, removes tags, keeps only letters and digits, and searches. It needs no Markdown package.

Anything else is refused. No plan field chooses a target.

**This check only guards against an operator's mistake.** A program that copies `stockroom`'s `go.mod` would pass it. That can't loosen a Catalog run, and the approval that counts is the host's (section 2.2). A list of approved tasks inside the container would be no stronger: workers can write the run directory, and a list in the image would need an image per task set and would put held-out digests in front of workers.

I ran a draft of the text check: it refuses all 50 disguised Catalog headings in `test_planner_schema2.py` and none of the ten dev specs. It is stricter than the title scan in one way, since any mention of Catalog is refused, and weaker in another: a word split by an image could slip past it. That is why the `go.mod` rule stands beside it, and why the host still runs the full title scan before a plan enters the container.

`stockroom` plans get Catalog's bead rules (J4), with two changes. "Code stays in the root package" becomes "a Go file goes in a directory where the base already has Go code that workers build". `cli_changes` must be empty, because the judge couldn't check it. Every bead has exactly one new test file that no other bead uses.

The planner's own preflight doesn't use run mode. Of 26 plans it wrote for these specs, 25 name more than one red test in some bead. E0 to E4 use the frozen plans, so this can wait.

### 2.2 What the records prove

- **A changed spec, alone, is caught.** Its digest is in the plan, and the plan's hash is in the manifest and the launch snapshot.
- **A coordinated rewrite is not caught inside the container.** Workers can write the whole run directory. One that rewrites the spec, plan, manifest, ledger and launch record together passes every check there, `verify` included. The [runbook](../../../PILOT_RUNBOOK.md#run-a-batch) already says this. The launch snapshot is evidence of what was launched, not of what was approved.
- **So the host holds the approval.** Before a run, S6 writes the approved base, spec digest and plan hash to a file that never enters the container. Afterwards launch, verify and lineage must all match that file. No approved value is ever taken from the launch.
- **Lineage judges the exported code again on the host**, with the approved plan and spec, so a forged ledger can't carry bad code past it.

## 3. Commands for stockroom

The generated Catalog calls make no sense here, but dropping the comparison would lose something real. D1 could accept `--help` by accident, and no seed test or D1 criterion forbids that. So the judge gets a second, fixed set.

**The set, `stockroom-v1`,** is a constant in `judge.py` beside `invocations()`, and `compare_commands()` runs it as it runs Catalog's: parent and candidate side by side, status and both streams, slowdowns, and a second try before blaming the commit.

| Group | Calls | Standard input |
|---|---|---|
| Help | `help` | Held open |
| Unknown options (12) | `--help`, `-h`, `-help`, `--version`, `--bogus`; `--help` after `check`, `help`, `balance`, `history` and `report`; `--bogus` after `balance` and `report` | Held open |
| Usage errors (19) | No command, an unknown one, extra arguments, and missing, bad and repeated values for `balance`, `history`, `find` and `report` | Held open |
| Ordinary use (12) | `check`; `balance` alone and filtered; `history` for a known and an unknown SKU; `find` by kind, warehouse and quantity, note, and with `--count`; `report` and `report --format text` | One clean nine-line log |

- **Where the calls come from:** `stockroom`'s public README and seed tests. No oracle case was used, and nobody may add one because of an oracle result.
- **Checked today:** I built the seed and reference of D1 to D9 and compared 47 candidate calls. Eight tasks keep all 47. D4 changes three, all malformed `find` queries, because it adds column numbers to query errors. Those three are out, which leaves 44.
- **The rule for a conflict:** if any admitted task's reference changes a call, that call is dropped for every task before the plans freeze. There are no per-task exceptions, so no plan, spec or worker can loosen the check. The cost is that the call protects no task.
- **Held-out tasks:** their author's session runs the same comparison on its references and reports only pass or fail for the whole set. If it fails, that session settles it privately, by changing its own task. If that isn't possible, it says only that the set must be reviewed. Images built before a change to the set are never used for E0.
- **Frozen from E0 to E4.** The set is part of `config_sha256`. A change after E0 starts voids the experiment.

**Every record says what was compared.** A green verdict carries `"commands": {"set": "stockroom-v1", "compared": 44, "complete": true}`; Catalog's names its own set. `complete` is true only when the comparison ran to the end. A verdict that failed before the comparison says `"compared": 0, "complete": false`. The ledger, the `verify` file and lineage copy the field, and all three refuse a green pass that isn't complete.

**What it doesn't show.** One log and 44 calls are not coverage. A change to old behavior on any other log, in CSV output or in query errors can still pass. The seed's own tests and the plan's criteria guard part of that, and the oracle counts the rest as escapes. The set isn't tuned to leave E3 enough escapes; E3 may end as inconclusive.

## 4. Contracts the units share

- **Judge:** `judge.py --spec FILE`, default the installed Catalog spec. Every caller passes it.
- **Run directory:** gains a read-only `spec.md`, for Catalog runs too.
- **Reading the spec:** once per check, as a regular file, without following a link or waiting on a FIFO. Those bytes are hashed against the plan and then used. This happens at prepare, launch, stage prepare, gate and verify. The gate checks before it returns a recorded verdict, so replaying one is covered. A spec over 64 KiB is refused, as a file in a commit is. The largest dev spec has 3.3 KB.
- **Seeds:** `prepare --plan FILE --spec FILE --seed BUNDLE`. Without the last two, `prepare --plan` works as today. The bundle is unpacked in a private temporary repository, and all of this must hold before the shared repository sees any object:
  1. It has one ref, to a commit without a parent that is the plan's `base_commit`.
  2. It holds no object that this commit doesn't reach, and passes strict `fsck`. In my test, a bundle with a valid ref also brought in an unreachable blob; comparing the object counts found it.
  3. The export passes `export_commit`, which already refuses links, unsafe paths and agent configuration files.
  4. The plan passes preflight in run mode.
- **One seed per volume:** a volume belongs to the first seed it takes. After every check in the private repository, and before the shared one gets an object, `prepare` writes the seed's commit durably to `/factory/pilot-runs/seed.claim`. It refuses any other seed from then on, so what an interrupted import leaves is of the claimed seed, and repeating the import completes it. `launch` needs the claim to match a `stockroom` run's base. `prepare` also refuses, before it claims, if the shared repository holds any other parentless commit with `stockroom`'s `go.mod`, reachable or not. D5 and D6 are the common seed with a planted fault, so the common seed beside them would show the fix.
- **ASCII:** the only exemption is a file that isn't Go, has the same path and blob as in the base, and is UTF-8 without control characters. Unicode format characters count as control characters here, because they can hide or reorder text: a byte order mark or a zero-width joiner in the base, for example, stops the run at `input:base` with nobody charged. Authors of held-out tasks must leave them out. Everything a worker writes stays plain ASCII, commit messages and author names included. S4 tells both workers.

## 5. Units

All are owner-merge unless the owner has said otherwise for the session, and all need a `--full` review with a pass from another model family. Each new check gets a passing control and a failing case with its expected reason.

### 5.1 Needed for D1

**S1. The judge accepts a stockroom plan**

- **Needs:** [#130](https://github.com/mikkel250/gasCity/pull/130) merged, because both edit `preflight.py`.
- **Files:** `infra/bead_judge/judge.py`, `infra/planner/preflight.py`, their READMEs, `infra/tests/test_bead_judge.py`, `infra/tests/test_planner_schema2.py`.
- **Contract:** `--spec`, run mode, the ASCII exemption, the command set and the `commands` field.
- **Accept when:**
  - Every existing judge and preflight test passes unmodified. Catalog verdicts differ only by the new field.
  - The D1 and D7 reference chains pass red and green in the pinned image, without the Markdown package.
  - A test builds every dev seed and reference and finds all 44 calls unchanged.
  - Refused, each by its own check: Catalog's base with another spec; one changed Catalog seed file under a new root commit with a Catalog-titled spec; a `stockroom` base whose spec mentions Catalog; a third program; a spec that differs by one byte, is a link or is a FIFO; two test files in a bead, a shared one and an existing one; two red tests; a new package; a nonempty `cli_changes`; new non-ASCII text, a changed README that keeps its dashes, and a control character; and a D1 candidate that accepts `--help`.
  - A candidate that fails before the comparison reports `complete: false`.

**S4. Formulas for 1 to 4 beads, and neutral prompts**

- **Needs:** nothing to write it. It **merges after U4's image is built**, because U4 measures the prompts as they are now.
- **Files:** `infra/pilot-profile/v2/render-batch-formulas.py`, `formulas/`, `validate-profile.py`, `verification.sh` (the formula list), `agents/*/prompt.md`, `infra/tests/test_pilot_profile_v2.py`.
- **Contract:** the generator also writes `catalog-batch-1` to `-4`. The profiles don't change: the validator keeps the counts a profile declares (5 to 8) apart from the counts installed (1 to 8), and the short formulas take the batch limits, as the replay formula does. The names stay. The prompts say:
  - Both: write only plain ASCII, in files and commit messages.
  - Test author: use the package name of the directory your file goes in.
  - Implementer: when the pack has `excerpts`, use them, and prefer the real declaration where it differs from the plan. Never delete a file; leave its package clause.
- **Accept when:** the 5 to 8 bead formulas are unchanged except for the word "Catalog" in step text, the validator refuses a missing or changed formula, and no prompt names a `stockroom` command, message or fault.

**S2. Launcher and run directory**

- **Needs:** S1, and S4, because `prepare` asks Gas City for the formula of the plan's bead count.
- **Files:** `infra/pilot-profile/v2/pilot-run`, `pilot-batch`, `verification.sh`, `infra/pilot-workflow/batch-stage` (reading the spec, calling the judge, recording its verdict), `infra/tests/test_pilot_batch.py`, `infra/tests/pilot-run-v2-*.sh`, `infra/tests/batch-stage/`, `infra/tests/gate_canary_batch_cases.py`, `PILOT_RUNBOOK.md`, and the run fixture in `infra/tests/catalog-batch/lane-b-batch:242`, which creates runs without a spec.
- **Contract:** the run directory, spec reads and seeds from section 4; formulas for 1 to 8 beads; `commands` in the ledger and the `verify` file. Replay outside Catalog is refused.
- **Accept when:** D1 and D8 prepare from a bundle, and Catalog prepares with today's command. Refused: a seed with a parent, one with an extra object, one that isn't the plan's base, one with an agent configuration file, a second root in the volume, and a spec that doesn't match the plan. After every one of these refusals the shared repository has no new object. A spec that is changed, missing, linked or a FIFO stops launch and verify, and at the gate it holds without charging the worker.

**S5. Lineage takes a spec**

- **Needs:** S1.
- **Files:** `infra/lineage/catalog.py` and README, `infra/tests/test_catalog_lineage.py`.
- **Contract:** `--spec FILE`, the operator's copy, checked against the plan before the bundle is opened. A plan outside Catalog without it is refused. The result carries `commands` for each green commit.
- **Accept when:** Catalog's result differs only by the new field, the D1 chain passes in the real container, a wrong or missing spec exits 3, and an edited accepted test in `internal/` exits 1.

**S6. Host driver for benchmark runs**

- **Needs:** nothing to start; S2 and S5 to finish. **Owner-merge**, because it decides whether a run counts as verified.
- **Files:** new `infra/operator/benchmark-run` and `infra/tests/test_benchmark_run.py`; `benchmark/README.md`.
- **Contract:** three commands, whose files stay on the host, and `clear-stop PROJECT` (below).
  - `approve TASK` builds the documented seed commit, runs full preflight with the title scan, and writes the seed bundle and the approval: base, spec digest, plan hash, bead order, bundle digest and suite hash. On fresh volumes, after the first `prepare` and before the first launch, it also records `config_sha256`, the profile and `main`. No worker has run there yet, so those values can be trusted.
  - `collect RUN --end END` compares the launch snapshot with the approval and writes one receipt: the end, the reason, start and end times, every attempt from `report`, and the hash of each file it kept. Each try keeps its evidence apart, and only a whole one becomes the receipt. It also keeps the validated raw ledger, because `report` leaves out native attempt IDs, parents, failed commits and reasons that the experiment's manifest needs. Each END needs its own evidence:

    | END | Needs |
    |---|---|
    | `gates_passed` | `verify` passes; its chain matches the approval, the run and the current `main`, and isn't a replay; then snapshot, export and lineage with the approved plan and spec agree on one candidate and one bundle, with 44 comparisons for every green commit |
    | `blocked`, `capped` | A closed workflow that didn't pass, and a readable ledger that shows why. A gate lost to infrastructure is `infra`; one that the worker skipped is `capped`; if the evidence can't tell, both are refused |
    | `timeout` | A closed workflow that ran over the wall-time limit, whether it was cancelled or finished late. No other END but the last two is over the limit |
    | `infra`, `contaminated` | A written reason. The receipt's hash is the one `experiment.py` asks for |

    Only `gates_passed` exports anything. It holds the launcher's `launch.lock` while it checks for open workflows and until the container has stopped, and confirms right before the stop that it still has it.
  - `score RUN` runs the oracle on a `gates_passed` candidate. It runs straight after `collect`, because an infrastructure failure must be retried in the same slot, with `--reconcile`. For an experiment it prints only whether the oracle ran, and seals the quality result until the round ends.
- **Rules that keep a result honest:**
  - A task outside `benchmark/dev` runs only as part of an experiment, so that a held-out task isn't spent by accident.
  - `gates_passed` is refused while any other workflow in the factory is open, because the snapshot stops the factory.
  - **Every value read from the factory again must match the approval again**, `main` included, and the receipt holds only checked values.
  - **Only a pass or a fail ends the oracle's work, and it is never asked again after one.** After anything else, `infra` and an empty answer included, the operator first records why there was none. The one automatic retry is for an oracle that provably never started.
  - **A refusal by the snapshot, the export or lineage stands on a retry**, unless the operator records why it was infrastructure. Each decision is on record before anything follows from it. A repeat reads that record, not the tool's raw answer, and a step without one runs again.
  - **A stop of the factory is on record before it happens.** That record goes only when Docker shows a later start of the container, or by `clear-stop`.
  - **A missing verdict is `capped` only if the ledger and Gas City's own bead agree** on the bead, stage and attempt number.
  - **For a private task or an experiment, the command prints only sentences from a fixed list** and fields it makes itself. All else goes to a file in the state directory.
  - Two runs of one task never share a volume, and the ledger as a whole must fit the approval: step order, parents and the attempt limit.
  - If section 3 drops a call before the freeze, S6's count of 44 changes with it.
- **Accept when:** D1 to D9 give exactly the bases their plans name; the bundle holds no `suite.json`, `reference.patch`, `seed.patch`, `wrong/` or `task.json`; a launch, chain and ledger rewritten together are refused, since they no longer match the approval; each END is refused without its evidence; an interrupted command can be repeated; no output for a suite outside `benchmark/dev` shows more than pass, fail or infra; and a sealed result can't be printed before the round ends, while an infrastructure failure is reported at once.

**S7. Rehearse, build, run D1**

- **Needs:** the five units above. The operator session does it.
- **Files:** `infra/tests/catalog-batch/lane-b-batch` and `lane-b-worker` (one PR), `docs/evidence/`, `FACTORY_SETUP.md`.
- **Steps:**
  1. A rehearsal without a model: a fake worker takes D1's reference solution through the real launcher, gates, verify, export, lineage and oracle. Add one wrong test, one fix that breaks another package, and one blocked run that `collect` records. The Catalog rehearsal must still pass.
  2. Build the image and run all gate canaries.
  3. Install on fresh volumes as a separate Compose project. Copy only the login file.
  4. Run D1 live.
- **Done when:** D1 passes every step and the oracle's 16 cases.

### 5.2 Needed only for E0

**S3. Packs rendered at dispatch**

- **Needs:** S2's run directory, and S7's rehearsal PR, because both edit `lane-b-batch`.
- **Files:** `batch-stage` (stage prepare), `infra/planner/commit_packs.py`, `infra/planner/runner.py` (Git environment only), `infra/tests/batch-stage/`, `infra/tests/test_planner_commit_packs.py`, `infra/tests/gate_canary_batch_cases.py`, `lane-b-batch:1151`, which reads a replay's pack before dispatch, and the hash line in `phase-2-design.md` §5.6.
- **Contract:** for every batch, the pack is rendered at each launch, after the clean tree and before the launch record.
  - **Size:** the retry text goes in before the pack is fitted to 32 KiB. Excerpts are dropped first, then the retry output is cut. The failed check's name, requirements and criteria always stay. An accepted test that doesn't fit is named in `omitted`, as today.
  - **Hash:** the final bytes are hashed into that attempt's launch record, and `verify` copies each attempt's hash into its file. The manifest isn't touched, because its own hash is bound at launch.
  - A missing name (`interface_drift`) or a failed render makes prepare fail. The guard holds the seat and no attempt is spent. Nobody could retry the accepted code then, so the bead judge refuses such a commit first, by the same rule (`green:produces`). A `reads` name that is gone only goes to `omitted`. Go helpers use a private build cache, and Git may not fetch.
- **Accept when:** the implementer's pack holds the accepted test or names it as omitted, and shows declarations at its own parent commit; attempt 2 with full retry text and a large test stays within 32 KiB; two attempts have two hashes that match their files; and prepare stays under 15 s of its 30, not counting the wait for a claim. Rendering D7's largest pack took 4.6 s with an empty cache.

**S8. An empty struct must be a struct**

- **Needs:** S1, because both edit `test_bead_judge.py`.
- **Files:** `infra/bead_judge/gosource.go` and README, `infra/tests/test_bead_judge.py`.
- **Contract:** for a struct planned without fields, `contract()` finds the type's declaration and refuses anything but a struct. At red the type exists only in the judge's stubs, so it looks there too.
- **Accept when:** a map, slice or array for `type Totals struct{}` fails `green:produces`, a struct with fields passes, and D7's chain passes red and green.

**Then, before E0 starts:**

1. **Done on January 1, 2027.** Rehearse D7 and D8 without a model, D8 for its four beads. Both pass from the approval to the oracle (23 of 23 and 37 of 37 cases) on the current factory's image, `gascity-factory-batch:auto-pilot-v1-auto-v4` ([cases](../../../infra/tests/catalog-batch/README.md#a-stockroom-task-from-its-approval-to-the-oracle)).
   - **Gates:** in D8 the third bead's first implementation passed its own test and broke the second bead's. The gate refused it (`green:test:TestCommitBlock`), and the second attempt passed.
   - **Packs:** each of the 15 launches got a pack rendered from its own parent commit. Later beads saw the declarations that earlier ones had really made, D7's `Totals` with its real field beside the planned `struct{}` included. No excerpt had to be left out; the largest pack was 23 KB of 32.
   - **Time:** the slowest whole prepare took 8.3 s, 7.0 s of it for the pack. No launch had to wait for a claim. The workflows took 6 and 10 minutes.
   - **Weak spot, not fixed:** a retry is told at most 4 KiB of test output, and the lines of passing tests use most of it. The judge cuts the middle (`shorten`, `judge.py:1310`), where a failed assertion can be. In four of seven faults tried on the host the text was cut. One failed assertion was still visible each time, but in D8's last bead only one of two. Leaving the output of passed tests out of `Suite.output` (`judge.py:613`) should fix it without changing a verdict. It needs a new image.
2. The held-out author's session checks its plans in run mode, checks the 44 calls (pass or fail only), and checks that no plan uses a declaration form the judge can't compare (section 9). Then freeze.
3. Build the E0 image, run the canaries and one live Catalog batch. If S3 and S8 merged before S7 built its image, that image serves and only the batch remains.
4. Set up **at least ten fresh environments**, plus one for each rerun after an infrastructure failure. Nine tasks make three blocks of three per repetition. D5 and D6 can't share a volume with another task, which adds two. That is five per repetition, for two repetitions.

## 6. Order

| Step | Work | In parallel |
|---|---|---|
| 1 | Merge #130, then build U4's image from `main` | S4 and S6 are written |
| 2 | S1; S4 merges once U4's image exists | S6 continues |
| 3 | S2 (needs S1 and S4) | S5 and S8 (need S1), S6 |
| 4 | S7: rehearsal PR, image, D1 live | S3, which merges after S7's rehearsal PR |
| 5 | The four E0 steps in section 5.2 | – |

- **Critical path to D1:** #130, S1, S2, S7. S4, S5 and S6 must be merged by the time S7 needs them.
- **Shared files** are why some units wait: `batch-stage` (S2, then S3), `verification.sh` (S4, then S2), `lane-b-batch` (S2, S7, then S3) and `test_bead_judge.py` (S1, then S8). Otherwise, units in one step share none.

## 7. Fit with P8 and U4

**P8 (review-to-fix round).** A fix round is a new run whose plan starts from the reviewed candidate. It can reuse the formulas, packs, run mode and lineage. It can't use `--seed`, which takes only a parentless commit. P8 needs its own input: a bundle of the reviewed chain that the host has verified to descend from the approved seed. It must also let a fix plan cover only the findings, because preflight refuses a plan that leaves a requirement uncovered.

**U4 in [`worker-test-strength.md`](worker-test-strength.md).** Its three Catalog batches measure the U2 and U3 prompts. Its image is built from `main` right after #130 and pinned by digest, so S1 and S4 can merge while the batches run.

## 8. Owner decisions

1. **Which profile E0 runs on.** On December 30 both Cursor pools read 100% while Auto still worked. E0 has to measure pool points per task, and a full pool can't show any. Auto also picks its own model, which can change between runs. *Recommended:* use Auto now for D1, and run E0 after the January 6 reset on the profile that E1 to E4 will use, Composer or Luna.
2. **Merging S1 to S8,** S7's rehearsal PR included, unless the session's merge permission already covers them.

## 9. Postponed until after E0

- Refusing the other declaration forms that `contract()` can't compare: generic functions, types and methods, receivers in parentheses, generic embedded fields, and constants or variables planned without a type. No dev plan has any of them.
- Replay outside Catalog. E1 needs it only if 12 tasks × 2 runs doesn't fit the quota cap.
- Publishing. Experiment candidates are never published.
- D8 live as a separate trial. E0 runs it anyway.
- Building the experiment's batch manifest automatically. Until then the operator fills it in from S6's receipts.
- A wrong-command probe outside the root package, the run-mode rules in the planner's prompt, new packages in a plan, and neutral formula names.

## 10. Risks and what is not proven

- **No model has worked from these plans or packs.** Everything above ran on reference solutions, with tests written on the host.
- **The command check compared the seed with whole references,** on the host. S1 repeats it, and the D1, D7 and D8 chains test it bead by bead.
- **Inferred:** that Gas City runs a one-bead formula without trouble. The generator's shape is the same and the replay formula already has one step. S7's rehearsal is the first proof.
- **Inferred:** that pack rendering stays inside prepare's limit on a busy factory. One host was measured.
- **Shared volume.** A later task can read an earlier task's accepted code. The design allows that between different tasks. Two runs of one task never share a volume.
