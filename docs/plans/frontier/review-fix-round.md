# One review-to-fix round per candidate (P8)

**Date:** January 1, 2027 · **Status:** approved by the host session after four Astra consults; nothing built · **Base:** `9378aec` · **Charter:** §4.1, §10 · **Wins on:** the units in section 6, and on how a fix run starts (it replaces the P8 paragraph in section 7 of [`stockroom-dispatch.md`](stockroom-dispatch.md)). [`phase-2-design.md`](phase-2-design.md) still decides the reviewer's contract and the experiments.

A reviewer finds a defect in a candidate that passed its gates. This plan turns the finding into one more factory run that fixes it, checks the result once, and records what became of every finding.

## Summary

- **No gate changes, and no new factory image.** A fix run is a normal `stockroom` run with its own seed, spec and plan.
- **The planner decides which findings are right.** Scripts do the rest, dispositions and outcome included.
- **The original candidate stands** unless every step passed and the recheck asks for no change.
- **A result is never repeated.** A step without one stops the round for a person.
- **P8 covers public dev tasks.** What only experiment E3 needs is in section 7, for later.

## 1. What blocks a fix round today

"Ran" means I ran it offline ([section 9](#9-what-was-run-and-what-is-not-proven)). The rest I read in the source.

| # | Gap | Where |
|---|---|---|
| 1 | The packet builder takes ordinary Go for damaged JSON. Ran: it refuses all nine dev references. P6's corpus lane is fixing this now | `infra/reviewer/packet.py:45`, `:99` |
| 2 | A seed may have no parent, and the reviewed candidate has (ran) | `infra/pilot-profile/v2/pilot-batch:654` |
| 3 | A plan must cover every requirement of its spec (ran) | `infra/planner/preflight.py:1248` |
| 4 | Nothing gives the planner findings, and P0 and P1 findings stay `pending` for good | `infra/planner/runner.py:472`, `infra/reviewer/findings.py:196` |
| 5 | `approve` makes a base only from a task package, and `score` takes base and candidate from one run | `infra/operator/benchmark-run:489`, `:596`, `:1072` |
| 6 | `collect --end infra` is accepted for a workflow that passed, with only a note | `benchmark-run:948` |
| 7 | A repeated review calls the model again, even if an answer is on file | `infra/reviewer/review.py:295` |
| 8 | The repro adapter turns every nonzero exit into `repro_failed`, also when the candidate doesn't build | `infra/reviewer/repro.py:35` |

## 2. The round

```text
original run, collected as gates_passed: base B ... candidate R
  review      packets (spec, plan, B to R), one reviewer call each, each repro run against R
  plan-fix    the planner maps each fixable finding to a bead, or declines it
              outputs: seed S (the files of R), the cut spec, the fix plan
  fix run     prepare, approve, launch, collect on fresh volumes: S ... F
  recheck     graft the fix onto R (G), run each repro along the graft, one review of the fix
  round.json  outcome, dispositions, and the candidate that counts
  score       the oracle on G
```

A candidate gets one round: no second fix plan, and no review of a fix run.

### 2.1 Where a fix run starts

The host checks that lineage accepted R in the original run's receipt. Then it makes one commit S from R's tree, with no parent and the author and date that seeds already use. S and R have the same Git tree ID. A bundle of the reviewed chain, as `stockroom-dispatch.md` suggested, would need a new launcher and so a new image.

### 2.2 The cut spec

A script copies the original spec and leaves out each requirement that no criterion of the fix plan names. Every other byte stays. **Requirements that a kept one refers to stay too:** the script follows each `R` number until it finds no more, and adds those IDs to the criterion. Three of the 59 dev requirements need this (ran).

**The fix workers don't see what was left out.** Accepted tests and the 44 fixed commands still run at green, but don't cover all of it: a fix I made for D1's R3 broke R2, and passed both gates once the accepted test left out that case. So the recheck gets the original spec.

### 2.3 What is judged against what

| Check | Base | Spec or suite |
|---|---|---|
| Lineage of the fix run (`collect`) | S, which has R's tree | Cut spec and fix plan |
| Graft: the fix run's accepted commits, in order, with only the parent changed | R | – |
| Each repro on R and on every green commit of the graft | B | The reviewer's stated result |
| Recheck | S to F, the same diff as R to G | Original spec |
| Oracle on G | B | The original, approved suite |

## 3. Who decides, and by what rule

### 3.1 Three questions about a finding

| Question | Yes, if |
|---|---|
| **Does it request changes?** | Today's rule: its quote is in the packet, its repro didn't already match, and it is a P0, or a P1 with confidence of at least 75. No command is needed |
| **May it become a bead?** (*fixable*) | It requests changes, its `repro` ran and the candidate differed, its requirement is one of the packet's, and its command and expected result each fit a criterion field of 600 characters |
| **Does it block acceptance?** | In the recheck: it requests changes, with or without a command. From the first review: it is on a bead, and its repro check failed (3.3) |

A bead needs a command, because one finding that can't go red would fail the whole fix run. Other first findings stay open and go to the recheck, but don't block by themselves, because R has them too. If a candidate needs several packets, every one must be reviewed. Two answers can both hold an `F1`, so the script gives every finding an ID from its review, packet and own ID, such as `first/B2/F1`, and uses only that from then on. The examples here shorten it.

**Both repro paths use one classification,** from the reason that `bench.py repro` already prints:

- **`match` or `differ`:** the command ran.
- **`no_build`** (exit 1 with `build_failed`): not a reproduced defect, so the finding isn't fixable. A fix that doesn't build is never accepted.
- **Anything else** is no answer, so the step has no result (3.5).

### 3.2 The planner's answer

Only the planner creates beads and merges duplicates (invariant 6). It gets the whole spec, the files of R and the fixable findings, and nothing else from the review, the gates or the oracle.

```json
{"schema": 1,
 "triage": [{"finding": "F1", "bead": "B1", "criterion": "B1.1"},
            {"finding": "F2", "bead": "B1", "criterion": "B1.1"},
            {"finding": "F3", "declined": "spec_disagrees", "quote": "exact text from the spec"}],
 "plan": {"schema": 2, "...": "a normal plan"}}
```

It has one of three shapes: a ready plan; `"plan": null` with every finding declined; or a blocked plan with its questions and an empty `triage`. The reasons to decline are `spec_disagrees` (the spec asks for what the code does) and `spec_silent` (it doesn't settle it).

**The script writes each named criterion itself:** the command, the expected result, and the requirements of its findings with those they refer to. So the cut spec keeps every finding's requirement. Values are JSON strings with braces escaped, which the packet builder accepts even for a command full of JSON (ran):

```text
given   command ["balance", "--nonzero", "--nonzero"] with standard input ""
expect  exit status 2, standard output "", standard error "stockroom: duplicate flag \"--nonzero\"\nusage: ..."
```

**Checks on the answer.** A refused one earns one retry with the exact error, as in the planner runner.

- **Unless the plan is blocked:** every fixable finding appears exactly once, with a criterion or a reason, and nothing else appears. Each quote is nonblank and in the spec.
- **For a ready plan also:** every bead has a finding. Findings share a criterion only if command and expected result are equal; if only the results differ, at most one is on a bead. The packet builder accepts the plan's text, and preflight accepts the plan on S with the cut spec, in full mode and in run mode.

**No script can check** whether the planner was right to decline, or missed a duplicate. A missed one fails its red gate (`red:already-satisfied`, ran), and the original stands.

### 3.3 The repro check and the recheck

**First, a script runs every repro on a bead** on R and on each green commit of the graft. It must differ on R and at the commit its bead starts from, and match at that bead's green commit and every later one. If not, there is no recheck.

**Then one review of one packet,** with the first review's model, prompt and runner. It holds the original spec, the fix plan, the diff from S to F, the full changed files and tests, and `defects.txt`: every first finding that requested changes and wasn't declined, with only its ID, requirement, title, `failure` strings and encoded command. The packet is never split or shortened. Its own repros run on G.

### 3.4 Outcome

The first row that applies is the outcome. G counts only after the last one, and R after all others.

| Outcome | When |
|---|---|
| `unreviewed` | The first review failed, or couldn't review |
| `nothing_to_fix` | No fixable finding |
| `plan_failed` | The planner timed out, gave two refused answers, blocked, or its prompt is too large |
| `all_declined` | The planner declined every fixable finding |
| `fix_failed` | The fix run ended without an accepted candidate |
| `returned_to_planner` | The repro check failed, or the recheck requests any change. Charter §10 then wants a redesign, so the record names each gap and its requirement, and the round ends |
| `recheck_failed` | The recheck gave no usable answer, or its packet was refused or too large |
| `fixed` | Everything above passed |

### 3.5 Result or no result

**Only these are results:**

| Step | Results |
|---|---|
| Review, recheck | A valid answer, `cannot_review`, `timeout`, `tool_used`, `invalid_output`, `incomplete_coverage`, each after the runner's own retry for an invalid answer, or a packet refused for its content, shape or size |
| Fix plan | A valid answer, `timeout`, `prompt_too_large`, or `invalid_plan` after the retry |
| Fix run | `gates_passed`, `blocked`, `capped` or `timeout`, if the collector itself establishes it; or a quality or scope refusal by `verify` or lineage |
| Repro check | `match`, `differ` or `no_build` for every commit |
| Oracle | `pass` or `fail` |

**A result is never repeated, whatever anyone writes.** A repeated command prints it again.

**Every other reason, known or not, is no result,** such as a packet builder that can't read or write a file. The round stops for a person, who finds the cause and may then repeat that one step with `--repeat TEXT`. The script first confirms that nothing of the last try still runs: no process, no container, and for a fix run a closed workflow or a stopped factory, with every guard marker settled. So an uncertain clean-up must be settled first. Every try stays on record with its reason. A round that waits before it is closed has no `round.json`, and R stands. A failed oracle try doesn't reopen a closed one.

**Outside an experiment this trusts the operator** not to repeat such a step until the answer suits. The record shows each repeat. E3 needs the stricter rule in section 7.

**In a fix run:**

- **An operator-written end (`infra`, `contaminated`) is refused if the evidence shows one of the four ends.** Otherwise it is no result, and the repeat is a new run of the same files on fresh volumes, bound with `approve --fix --repeat TEXT`.
- **A workflow that passed can still be refused.** If `verify` or lineage finds a real fault, such as `green_failed`, that is a result and gives `fix_failed`. If a check couldn't finish, only `collect` is repeated. Today's `--retry` can replace either kind and doesn't cover `verify`, so for a fix run `collect` records `verify` too and sorts the refusals. `score` keeps its `--reconcile`.
- **Every prepare failure is no result,** also interface drift or a bead that is too big. Only the run's `stage.log` tells them apart; workers can write to it, and nothing may decide from it. The person reads it, and if the plan is at fault, leaves the round unclosed. R stands.

### 3.6 Dispositions

Every finding of both reviews gets a state from section 4.4 of the design and, separately, what is known about the defect. The first row that applies counts.

| Finding | `state` and `reason` | `defect` |
|---|---|---|
| Quote not in the packet | `declined`, `quote_not_in_packet` | `unsupported` |
| The candidate does what the finding asks | `advisory`, `not_reproduced` | `rejected` |
| P2 or P3, or a P1 below 75 | `advisory`, `severity` or `low_confidence` | `unresolved` |
| The recheck requests the change | `declined`, `returned_to_planner` | `unresolved` |
| Requests changes, but can't be a bead | `declined`, `no_command`, `no_build`, `unknown_requirement` or `repro_too_long` | `unresolved` |
| The planner declined it | `declined`, its reason and quote | `rejected` |
| On a bead, outcome `fixed` | `fixed`, with the bead, its test commit and its fix commit in G | `resolved` |
| Fixable, any other outcome | `declined`, `no_accepted_fix` | `unresolved` |

- **`unsupported`** means that nobody showed the defect and nobody refuted it. With **`unresolved`** it stands, and `declined` refers to the change.
- **`carried`** lists the candidates that may have a resolved or unresolved defect, each as `confirmed` (its command gave the wrong answer there) or `not_checked`. One where the command gave the right answer isn't listed.

## 4. Contracts the units share

- **Round directory:** `rounds/RUN/` in `benchmark-run`'s private state directory, where RUN is the original run. Each try of a step gets a numbered directory and a receipt with its digest, on disk before the next step or repeat, also if the round never closes. No record is ever replaced. A try of the fix run names its run ID, approval and collection receipt.
- **Recorded calls.** A model call has a record from before its container starts (prompt digest, model, container name) and one from after it is gone (exit status or timeout, digests of stdout and stderr, seconds). A repeat uses such a call only if both exist, and only as what the runner's own full validation makes of the recorded stdout, stderr and exit status. Without the second record the call has no result.
- **Fix approval:** a task's approval with the fix's own seed, spec, plan and beads, which `collect` and lineage then use. One new field, `fix_of`, holds RUN, B, R, the original spec digest and the kept requirement IDs.
- **Scoring:** `score --round RUN` takes B and the suite from the original task and G's bundle from the round. Its tries live in `rounds/RUN/score`, apart from both runs' own scores, so R's verdict can't be returned as G's. B, G, and the digests of suite and bundle are checked also when a verdict is already on file. Plain `score` refuses a fix run from R3 on.
- **`round.json`** is the decision about the code, written once. The oracle's verdict is a separate record.

```json
{"schema": 1, "run": "run-...", "task": "D1", "outcome": "fixed",
 "original": {"base": "B", "candidate": "R"},
 "fix": {"run": "run-...", "seed": "S", "candidate": "F", "requirements": ["R3"]},
 "candidate": "G, or R", "bundle_sha256": "of G's bundle, or null",
 "findings": [{"id": "F1", "review": "first", "state": "fixed", "reason": "", "defect": "resolved", "carried": {"R": "confirmed"},
               "bead": "B1", "criterion": "B1.1", "test_commit": "...", "fix_commit": "..."}],
 "tries": [{"step": "recheck", "number": 1, "result": false, "reason": "provider_error", "repeated_because": "...",
            "started_at": "...", "seconds": 41, "attempts": 0, "tokens": {}, "inputs": {"prompt_sha256": "...", "model": "..."}}],
 "files": {"path": "sha256"}}
```

**Each try lists its `inputs`:** digests of the prompt and the round's code, the model asked for and the name it reports, image, CLI and tool versions, profile, `config_sha256`, timeout, attempt limit and wall limit. Missing token counts are recorded as unknown, not 0. The record also names the original run's receipt by digest.

**Only the bundle of S, the cut spec and the fix plan may enter a fix run's volumes:** no finding, packet, raw stream, planner's reason, record of the original run, verdict or suite. `approve --fix` refuses a volume that any other run was approved or launched on.

## 5. Gate contracts

**None changes for the factory:** formulas, `check-*`, `batch-stage`, `pilot-run`, `pilot-batch`, `cursor-guard`, profiles, judge, planner, lineage, oracle and telemetry stay byte for byte. Three host-side checks change, and need the owner's merge:

- **The packet rule: the packet builder stops refusing Go that only looks like JSON** (P6's corpus lane). This loosens a check, only for `.go` files. Protected JSON that decodes is still refused there: before, after or between ordinary Go, in a source file and on each side of a diff.
- **The packet builder takes the original spec with a fix plan** (R4), only if the plan's spec digest is that of this spec, cut by the script for this plan.
- **`benchmark-run` approves a second kind of base and scores a grafted commit** (R3, R4). S must have the tree of an R that passed lineage. A graft's parent must be R, and its commits must match the fix run's one for one.

## 6. Units

One PR each. All are owner-merge, as P8 is in the design, and need a `--full` review with a pass from another model family. **Every rule and refusal in sections 2 to 5 gets a passing control and a failing case with its reason.** The lists below add what is easy to miss.

**R1. Rules**

- **Files:** new `infra/reviewer/fix_round.py` and `infra/tests/test_fix_round.py`; `infra/reviewer/README.md`; and the P8 paragraph in `stockroom-dispatch.md`, which should point here; the status row in [`README.md`](README.md).
- **Contract:** everything in 2.2 and section 3 that needs no Docker, state, preflight or model call.
- **Accept when:**
  - Every row of 3.4, 3.5 and 3.6 has a case. No finding stays `pending`, and an unlisted reason is no result.
  - Cutting each dev spec to each requirement keeps that one and those it refers to, unchanged, and no other. An R3 finding on a criterion for R1 keeps R3.
  - Two packets that both answer `F1` give two findings. A packet that can't be written is no result, and an oversized planner prompt gives `plan_failed`.
  - A command full of quotes, braces, line breaks and JSON survives the criterion text, and the packet builder accepts it.
  - A finding left out, and a quote that isn't in the spec, are refused when everything is declined too.

**R2. Calls and the fix planner** (needs R1)

- **Files:** new `infra/reviewer/fix_planner.py`, `calls.py`, `fix-planner-prompt-v1.txt` and `infra/tests/test_fix_planner.py`; `infra/reviewer/review.py`, `repro.py`, `findings.py` and their tests. The planner runner's parts are imported, because `infra/planner/` is in the image.
- **Contract:** the findings, spec and candidate repository go in; triage, S, cut spec and plan come out, or a reason. The image's profile names the model. The prompt keeps the planner's rules for beads, except Go calls in criteria, and adds `stockroom`'s run-mode rules, one bead per cause and the two reasons to decline. Like `review.py`, it looks for a provider error before it reports a timeout.
- **Accept when:**
  - Fake-CLI tests cover the three shapes, two findings merged, one and two refused answers, a timeout and a quota error.
  - For both runners, a cut before, during or after the call, or a sandbox failure, leads to a new call only if what is on file gives no result. A complete answer beside a nonzero exit, a provider error in stderr, another model or no end record isn't used.
  - The adapter tells `build_failed` from a crash with exit 1, from exit 3, from `cleanup_failed` and from a killed sandbox process. A candidate that is killed or times out stays `differ`, as `bench.py` reports it.
  - A planted instruction inside a finding stays data. The container mounts nothing but the checkout, spec, schema and login file.

**R3. Open a round and collect the fix** (needs R2 and the packet rule)

- **Files:** `infra/operator/benchmark-run`, `infra/tests/test_benchmark_run.py`, `benchmark/README.md`.
- **Contract:** `review RUN`, `plan-fix RUN`, and `approve --fix RUN --project ... --run ...`, which binds a prepared fix run to its approval. `collect` follows 3.5 for a fix run. Rounds that end early get their `round.json` here.
- **Accept when:**
  - Refused: a run without `gates_passed`, a task outside `benchmark/dev`, a second review or fix plan, a review of a fix run, and a cut spec or fix plan changed by one byte.
  - `collect --end infra` is refused for a workflow that passed, blocked, capped or ran over, and otherwise allows a new run of the same files. A prepare failure gives no result, whatever `stage.log` says. `green_failed` from lineage gives `fix_failed` and can't be repeated, and an interrupted `verify` can.
  - Plain `score` refuses a fix run.
  - A reviewer that times out gives `unreviewed` and leaves R, its receipt and its bundle unchanged.

**R4. Recheck, close and score** (needs R3)

- **Files:** the same three; `infra/reviewer/packet.py` and its tests.
- **Contract:** `recheck RUN` grafts, runs the repro check and the one review, and writes `round.json`. `score --round RUN` runs the oracle on G.
- **Accept when:**
  - A P0 without a command in the recheck, a G that doesn't build, and a second bead whose repro already matches at its start all give `returned_to_planner`.
  - A realistic recheck packet is accepted and shows the left-out requirements. One byte over the limit gives `recheck_failed`.
  - Refused: a changed graft, a second recheck, and scoring without a `fixed` round, with a changed bundle or with a private suite.
  - Scoring R, then G twice, then R again gives each its own verdict.

**R5. Rehearse without a model** (needs R4, and the D7 and D8 rehearsal merged, because both edit `lane-b-batch`)

- **Files:** `infra/tests/catalog-batch/lane-b-batch`, `lane-b-worker` and `README.md`; canned answers under `infra/tests/stockroom/`.
- **Setup:** every real part, with a scripted worker and, in a second image, a fake Cursor CLI for reviewer and planner. The original is D1 with code that accepts `--nonzero` twice, behind a test that misses it and some flag orders of R2.

| Acceptance case | Rehearsal | Must end as |
|---|---|---|
| Rescue | `installed-fix-rescue` | `fixed`. The oracle fails R and passes G |
| Duplicates merged | The same run: F1 and F2 word one defect differently | One bead, both `fixed` |
| A declined finding | The same run: F3 contradicts R1 | `declined` with its quote, and no bead |
| A recheck that finds a new gap | `installed-fix-gap`: the fix refuses `--nonzero` anywhere but first, which breaks the left-out R2 and passes both gates | `returned_to_planner`, with no way to open another round |
| A reviewer failure | A copy of the state from before the review, with a CLI that hangs | `unreviewed`, with R and its files unchanged |
| A fix that breaks another test | `installed-fix-breaks`: both attempts break an accepted test | `green:test:...` twice, then `fix_failed` |

- **Done when:** these and the four `installed-stockroom-*` cases pass, and the fix run's volumes hold nothing that section 4 bans.

**Order:** the packet rule, with R1 beside it, then R2 to R5, then one live round on an E0 candidate that failed the oracle, or on D1 with R5's planted defect. R2 changes the reviewer's runner, so merge it before E2 is registered.

## 7. E3 wiring, designed later

E3 compares each E1 candidate before and after its round. Its wiring is designed after E0 and E2 have run live, and before E3 is registered. Until then `review` refuses a private task. Two reviews set these requirements:

- **Unit:** the original run's ID, because two units can share R and even G. Before any work and each event, check its task, R, `before` and receipt against E1's, and that the ledger is this registration's. `experiment.py` trusts those fields.
- **Binding:** run events come only from `round.json`. Before a release, compare unit, R, the counting candidate, attempts and time, and refuse a substitute, such as a fixed round entered as unchanged.
- **Two records:** the quality decision (`round.json`), and the experiment's disposition with the oracle's tries, the retry budget and any exclusion. An exclusion is final, also when the oracle fails after a round closed as `fixed`.
- **Events:** a script writes one ledger event per distinct failure receipt, exactly once, and the retry starts only after it. Today a second `infra` event with the same receipt excludes the unit. The ledger must ask for that slot's retry first. A fixed unit gets its run event only after its oracle verdict is sealed, so an oracle failure uses the same slot's retry.
- **Quota events** end every half-block, also after a provider stop. Without them the ledger asks for no verdict.
- **Reasons** map to the ledger's four: `guard_latch`, `docker`, `controller` and `oracle`. The round keeps the exact one.
- **A stricter failure rule:** one infrastructure retry per candidate in the whole round, then exclusion. An interrupted call without a valid answer uses it. A provider, quota, model or login error stops the experiment. An `infra` end that only the operator's words support counts as `fix_failed`. A contaminated run is excluded, even one that passed, on transcript evidence and without changing the round's own receipt. A third exclusion voids the experiment. A retry reuses finished calls and approved inputs, and replaces a fix run only on fresh volumes. The runner's retry for an invalid answer isn't one of these.
- **Verdicts** stay sealed until the ledger asks for that unit. Today `round_ended` (`benchmark-run:1086`) could never release one, because E3 rows have no run ID. An unchanged R keeps its E1 verdict. The operator knows those, so no packet, prompt or volume may hold one.
- **Frozen inputs:** the registration takes one SHA-256 per field, so each is the digest of a manifest of digests. Every command of a round checks them. They cover the round's code, prompts, models, image, configuration, tool versions, limits and the original plans. A fix plan is an output of the treatment.
- **Cost:** add up every call, workflow and worker attempt, failed ones included, and none twice. All fall between the quota snapshots of their half-block.
- **Report** how many findings E2 credits and how many could become beads.
- **Test with the real ledger:** shared R and G, a swapped unit, a repeated failure event, an oracle failure after the round closed, an early release, and a whole half-block with its quota event.

## 8. Owner decision

**Confirmed by the owner on January 1, 2027: what counts when the recheck finds a gap.** The original counts, because charter §10 sends that work back to the planner. The cost is that a wrong recheck finding hides a real rescue. Counting the fixed candidate instead would give the recheck no effect.

## 9. What was run, and what is not proven

**Ran, offline, on D1,** with faulty candidates and fixes I made by hand (scratch files in `~/.local/state/gascity/host-notes/p8/scratch/`):

- **Seed and plan:** `pilot-batch`'s own checks take S on a fresh repository and refuse the chain. Preflight takes the fix plan with the cut spec in both modes, and refuses it with the whole spec.
- **Judge:** on S, a good fix passes red and green with 44 of 44 commands compared. One that breaks an accepted test gets `green:test:TestBalanceNonzero`. A second bead for the same defect gets `red:already-satisfied`.
- **Lineage, graft and oracle in Docker:** both chains pass lineage, each with its own plan and spec. The oracle fails R, and passes the grafted fix against B with the same suite. The repro gives `differ` on R and the test commit, and `match` on the green one.
- **A fix that breaks a left-out requirement** (`installed-fix-gap`): preflight takes the plan with the criterion text of 3.2, both gates pass with an accepted test that misses the case, and the program then refuses `balance --sku AB-123 --nonzero`.
- **Sizes:** with a draft of the Go rule, all nine dev references give packets of 20 to 66 KB, of 96 KiB allowed. D1's recheck packet took 16 KB, without `defects.txt`. Real ones are larger, because short stand-ins replaced the accepted tests. Of the 265 public dev cases, 250 fit the 600 characters of a criterion.
- **E3's ledger class,** with made-up units: it takes run IDs as unit IDs, repeats a slot once after `infra`, and holds two units with the same R and G.

**Only read in the source:** that `approve_run` and `collect` work with files from the fix approval, that the planner runner's parts can be imported, and that validation can be replayed from files.

**Not proven, and worth watching:**

- **A defect that an accepted test asserts can't be fixed,** because nobody may edit that test (invariant 3). One of the [U4 batches](../../evidence/2026-12-30-auto-batches.md) had a test that rejects correct code.
- **All or nothing.** One failed bead takes the good fixes in its plan with it.
- **How many findings are fixable.** No live review has run. If E2 shows many P0 or P1 findings without a command, change 3.1 before E3.
- **A recheck that repeats a declined finding blocks the fix.** If the live round shows this, settle it before E3.
- **A misread spec.** If the reviewer misreads it and the planner agrees, the fix makes right code wrong. Only the oracle can see that.

## 10. Postponed

Taking over only some beads of a fix run; fixing findings that no command can show; programs other than `stockroom`; automatic setup of the factories for fix runs; redesign after `returned_to_planner`, which a person starts from the record; and findings in a PR text.
