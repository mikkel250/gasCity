# Role qualification: which model does each role, and does the role earn its place

**Date:** January 1, 2027 · **Status:** proposal; nothing here is built, run or registered · **Base:** `5128b4b` · **Charter:** §4.1, §6, §9, §10, §11 · **Reads with:** [`phase-2-design.md`](phase-2-design.md) (section 3 as on `origin/feat/e2-failed-review`) and [`review-fix-round.md`](review-fix-round.md)

The owner's direction (January 1, 2027): define roles, not models; be able to say exactly why each step landed on its model; judge every part of the factory by whether it earns its place. Cheapest per call is not the goal. Tags: **(M)** measured in this repository's evidence, **(E)** calculated from stated assumptions, **(A)** assumed.

## 1. Conclusions

1. **Two mechanisms, because there are two kinds of failure.** A script can see a failed gate. It cannot see a reviewer's missed bug or a thin test. So every role first passes an **exam with known answers** for the failures nobody sees at run time. Only then may a **step-up on failure** choose between the models that passed.
2. **Step up between runs, not inside one.** A task that ends blocked on a quality failure starts again as a new run on the next model of that role's ladder. This needs wording added in three places and no change to charter §4.1. Stepping up inside a run needs an invariant change and Gas City behavior nobody has checked. Decide that after about 20 step-up records.
3. **Check the blame before stepping up.** Every one of the four stopped Phase 1b batches came from the plan, a test the plan led to, or a missing tool, and none from a weak model (M). A plain cascade would have spent a larger model on each for nothing.
4. **Cost is everything spent, divided by results that were accepted and correct.** Pools are compared by how many such results a month each can carry, which needs no exchange rate. A larger model can save at most what the smaller one wastes, and that bound says when it must be tried anyway.
5. **Raise the reviewer's pass mark.** 12 of 24 passes a reviewer that catches half the defects 58% of the time, and 82% with the allowed retry (E). Proposed: six must-catch packets, 15 of 24 overall, and at most 2 of 12 clean packets with a false alarm or a failed review.
6. **E0, E1 and E3 stay. E2 becomes the reviewer exam for any model. E4 is folded into it.**
7. **The strongest objection is in section 14:** at the measured price of a bead, ranking models by cost may not be worth measuring.

## 2. What exists, and what each piece already gives

| Piece | Gives | Lacks |
|---|---|---|
| `profiles/*.json` (schema 2) and their validator | A model per worker role and for the planner; an `escalation` field | Four fixed routes, one model for both worker roles, and only `escalation: null` |
| Gates, bead judge, ledger | A stable check identifier for each quality failure, kept apart from holds and infrastructure | Nothing says whether the test or the code was at fault |
| `pilot-run prepare --from-test-commit` | One bead's green step again, from an accepted test commit | Built for Catalog; check it for `stockroom` |
| `benchmark/dev/*/reference.patch`, `wrong/*.patch`, `mutants.py` | Known answers for tests: a correct solution and three or more wrong ones per task | No script runs authored `stockroom` tests against them (`catalog_diagnostics.py test-quality` does for Catalog) |
| Planner scoring (design 5.7) | The planner's exam, scored without a model | Ran on Auto only: `ready`, D10 blocked in 2 of 3 (M) |
| Reviewer runner, `corpus_score.py`, the two corpora, `fix_round.py`, `fix_planner.py` | The reviewer's exam, with tokens for each call; the fix planner's contract and checks | No live review yet; no must-catch packets; no reserve of packets; no exam for the fix planner, and R3 to R5 are not built |
| `experiment.py`, `batch.py` | Pinned arms, rules applied by script, quota per half-block and provider, Claude tokens at list price | One Cursor pool and one cap; no Cursor worker tokens; pools are never combined |

## 3. Role contracts

A role is its input, its output and the failures that matter. No model appears in it. "Seen" means a script decides it during the run.

| Role | Takes in | Puts out | Failures seen at run time | Silent failures |
|---|---|---|---|---|
| Planner | Approved spec, clean export of the base, declarations, limits | A schema 2 plan, or `blocked` with questions | Preflight refusal, timeout, `interface_drift` at dispatch | A criterion no test can meet; a missing case; blocking a buildable spec, or guessing on a conflict |
| Test author | Its context pack | One test commit | Red gate: the named tests fail, only `missing_symbols`, nothing else regresses | Thin tests (run B passed every gate and failed the oracle (M)); a test that rejects correct code (batch G, B3.4 (M)) |
| Implementer | Its pack and the accepted tests | One implementation commit | Green gate, scope, test immutability, attempt cap, wall time | Passes every gate and is wrong (an escape) |
| Reviewer | A packet: spec, plan view, diff, changed files, tests | Findings; a script computes the verdict | A failed review; a quote not in the packet; a `repro` that does not reproduce | A missed defect; a false alarm without a `repro` |
| Fix planner | Spec, the candidate's files, the fixable findings | Triage and a fix plan, all declined, or `blocked` | Refused answer, preflight, `red:already-satisfied`, a failed fix run | Declining a real defect; agreeing with a reviewer who misread the spec |

**Where a step-up can work.** For the implementer, whose main failure is seen, and for the red-gate and preflight failures of the test author and planner. It cannot choose a reviewer or a fix planner: their seen failures are format failures, and a reviewer that always answers "no findings" in valid JSON never fails at run time. Every role's silent failures need an exam first. One of them, a test that rejects correct code, shows up as the implementer's failure, which is why section 6 checks the blame.

**The exams.** Each has known answers and a script that scores it. References and wrong solutions never enter a container, and a held-out sitting returns one result per task, as charter §11.5 requires.

| Role | Exam | One sitting costs | Built? |
|---|---|---|---|
| Planner | Design 5.7: ten dev specs, three runs each; blocks D10 and none of D1 to D9 | 30 one-shot calls | Yes |
| Test author | Its tests on the dev tasks must accept the reference and reject the wrong solutions; mutant survival is reported beside it | One test-author session per dev bead; scored on the host | Inputs yes, script no |
| Implementer | Task success on frozen plans: gates and oracle (E0, E1) | A task run | Yes |
| Reviewer | The review corpus, under the pass marks of section 7 | 72 one-shot calls | Runner yes, rule no |
| Fix planner | True findings from the dev corpus and a few authored false ones, so the right triage is known | About 12 one-shot calls | No |

## 4. The cost measure

```text
cost per accepted, correct result =
  everything spent on a fixed task set (all roles, failed attempts, step-ups, infrastructure retries, review, fix rounds)
  ÷ the tasks that passed the gates and the oracle
```

Two counts are reported beside it and never folded in: **escapes** (gates passed, oracle failed) and **stops that needed a person**, with minutes noted by hand.

**Three comparisons, in this order.**

1. **Same pool: points.** Composer against Auto, or Luna against another third-party model through Cursor.
2. **Different pools: results per month.** For each pool, the factory's share of it divided by points per accepted, correct result. Both sides come out as accepted, correct tasks a month, so no pool is converted into another. On fixed subscriptions this is what "cheaper" means: the model that leaves more work possible. The owner sets the shares (section 13).
3. **List-price dollars from tokens, as a cross-check.** One-shot roles report tokens on Cursor, and Claude Code reports them for workers. The [quota split](../../evidence/2026-12-27-quota-split.md) compares models this way already. Nothing is billed at these prices.

**Choosing.** Correctness first, as charter §11.4 requires: a model with more escapes than the other plus one (the `ab-v1` margin) loses whatever it costs. Then results per month. A tie keeps the incumbent.

**What it cannot show.**

- **Whether a point of one pool is worth more than a point of another.** That depends on what else the owner would do with it: the third-party pool is his working pool, and Claude carries the host sessions.
- **Cost per bead.** Pools are account-wide percentages. Luna used about 0.03 points a bead on Catalog (M), so a 10-point block would be about 300 beads. Differences between cheap models are below what snapshots resolve. Large ones do show: four worker launches on Auto used about 7.7 points of the third-party pool, and a five-bead Luna batch about 0.15 (M).
- **Interactive Cursor workers' tokens,** anything at all while a pool reads 100%, and how a provider weights quota against list price (A: roughly in proportion).
- **Escapes and human time on real work.** The benchmark has an oracle. Real work has the PR and the "Missed" column.

## 5. Choosing among models that pass

Stopping at the first model that passes never shows that a larger one costs less overall. Trying every model on every role costs more than it returns. One bound decides: **a larger model can save at most what the smaller one wastes.** Waste is spend on attempts that did not end in an accepted, correct result, plus fix rounds and escapes.

For the ladder, let `p` be the share of tasks the first rung finishes, and `r` the cost of a task on the second rung over its cost on the first. Starting on the second rung is cheaper only if `r < 1 / p`. At `p` = 0.8 the larger model must cost under 1.25 times as much per task; at 0.5, under twice.

**A larger model must be tried when any of these holds** for the incumbent, over at least 24 task runs (thresholds are A; revisit after E1):

- waste is a quarter or more of its spend, or a quarter or more of its tasks stepped up;
- it has two or more escapes among gate-passing candidates;
- the next rung has no cost figure at all. This try is owed even when the incumbent looks good. For the implementer on Composer it falls due after E1.

**How little is enough.** One exploratory pass of the next rung over the same 12 frozen tasks, with upstream artifacts fixed: frozen plans and, for the implementer, replay from the frozen test commits. It gives `r` and a first escape count. If `r` is well above `1 / p` and escapes are no fewer, stop and record why. Otherwise register an `ab-v1` comparison, which decides. Twelve tasks can show a large difference. They cannot show "no worse": the design puts that at about 210 pairs.

## 6. The step-up

| Question | Answer |
|---|---|
| Trigger | A bead blocked on quality: the attempt cap, or the same check identifier twice (charter §9). Ledger class `quality_failure` only |
| Never a trigger | Quota, rate limit, unavailable model, guard latch, a hold, or Docker, controller and oracle faults. Those keep today's rules. A wall-time overrun counts only when the provider's quota data shows no exhausted window |
| From and to | The role whose artifact failed moves one rung up its own ladder. A ladder holds only models that passed that role's exam |
| How many | One step per role per bead, and two per task; then blocked, for a person. Raise this only when records show a second step rescuing work |
| How it starts | A new run with its own ID, on fresh volumes, on a factory whose image has the next rung's profile. Same base and frozen plan. After a green failure, replay from the accepted test commit |
| What the model is told | The same pack, plus the failed check identifier and at most 4 KiB of gate output (the retry rule of design 5.6). Never the earlier diff, the earlier model, or that this is a step-up |
| Clean? | Yes: fresh session and worktree (invariant 2). The failed worktree is kept for diagnosis and never reused |

**Blame checks, before any step-up.** A script runs them in order and records each answer. A failure that is not a quality failure never steps up.

1. **Red failure:** the test author moves up once. A second red failure on the same check goes to the planner.
2. **Green failure with a reference** (benchmark tasks): run the reference against the accepted tests, on the host. If it fails, the test or the plan is at fault: the implementer does not move up, the bead returns to the planner, and the event counts against the test author.
3. **Green failure without a reference** (real work): step up once. If the larger model fails the same check identifier, record `upstream_suspected`, return the bead to the planner and stop. Two different models failing one test is evidence about the test.
4. **A bad prompt** can't be told from one event. The weekly digest groups step-up records by check identifier and prompt hash. A check that fails on both rungs across tasks points at the prompt or the gate.

**What is recorded,** so that "why did this step land on this model?" has an answer:

- **The role record,** `docs/roles/<role>.json`, committed: contract version, the exam and its hash, each candidate's result with its receipt hash and cost line, the ladder, the rule that ordered it, and the pins of section 10.
- **The step-up record,** one JSON file per event in the host's private run directory, with its hash in the new run's launch record: task, bead, role, both runs with their profiles and `config_sha256`, the failed check identifiers, each blame check's answer, pack hash, parent and test commits, the result, and the quota snapshots around it.

**Step-up logs are biased,** because the larger model sees only work the smaller one failed. Ask them only what they can answer: `p`, how often the next rung rescues what the first failed, and the whole policy's cost per accepted, correct result. They do not give the larger model's pass rate or cost on ordinary work, so never print two rungs' pass rates in one table. For "should we start higher?" the larger model needs unselected work: the 12-task pass of section 5 now. Once the factory has real volume, send one task in eight straight to the second rung, chosen by a seeded hash of the task ID before launch.

**Inside a run, later.** The owner's earlier cascade moved up within the job. Here that needs the rule changes of section 11 and three checks of Gas City 1.5.1 that I have not made: whether a retry of a formula step can go to a different agent (`gc.run_target` is fixed per step, and charter §4.4 lists per-attempt routing as new mechanics); whether one city can hold two agents for one role with different model options; and whether one image can run two providers, since each guard reads one provider from the active profile.

## 7. Pass marks

**Proposed for the reviewer,** on the held-out corpus of 24 faulty and 12 clean packets, each reviewed twice as `e2-v1` already plans. A model passes only if all three hold. A failed review of a faulty packet is a miss, as today, and the report gives each number under its own name.

| Part | Rule |
|---|---|
| Must-catch | Six named packets. Missing any one of them in **both** runs means out |
| Overall | At least **15 of 24** planted defects caught on the first run |
| Joint limit | False alarms plus failed reviews on at most **2 of 12** clean packets, first run |

**Chances (E).** Each packet is taken as an independent try at the stated rate (A). The corpus is fixed, so the real spread is somewhat smaller.

| Overall rule passes, at true recall of | 40% | 50% | 60% | 70% | 80% |
|---|---:|---:|---:|---:|---:|
| 12 of 24 (today) | 21% | 58% | 89% | 99% | 100% |
| 14 of 24 | 5% | 27% | 65% | 93% | 100% |
| **15 of 24** | 2% | 15% | 49% | 85% | 99% |

- **Must-catch:** a reviewer that catches each such packet 95% of the time per try is put out 1% of the time; at 90%, 6%; at 80%, 22%; at 70%, 43%; at 50%, 82%.
- **Clean packets:** a true rate of false alarms and failed reviews of 5% passes 98% of the time; 10%, 89%; 20%, 56%; 30%, 25%.

All three parts together, for five kinds of reviewer (ordinary recall, must-catch rate per try, fault rate on clean packets):

| Reviewer | Today's rule | Proposed | Proposed, with the one retry |
|---|---:|---:|---:|
| Strong: 80%, 95%, 5% | 98% | 96% | 100% |
| Good: 70%, 90%, 10% | 89% | 80% | 96% |
| Borderline: 60%, 80%, 10% | 85% | 50% | 75% |
| Weak: 50%, 70%, 10% | 68% | 18% | 33% |
| Poor: 40%, 60%, 10% | 34% | 3% | 6% |

- **Is 12 of 24 too low? Yes.** It passes the weak reviewer two times in three. E3 then spends its quota on a reviewer that rescues two of six escapes less than half the time (E: 47%, if half of caught defects end in an accepted fix (A)).
- **The price of 15:** a good reviewer fails its first sitting one time in five, and 4% of the time after the retry. Keep the retry at one, because each sitting also raises a bad model's chance.
- **Planted defects are probably easier than real ones** (the design's own risk), which argues for the higher mark.
- **The marks cannot rank two models that both pass.** Two equal reviewers trigger the design's four-catch rule 11% of the time. Cost chooses between them.

**The corpus must change for must-catch packets.** Nobody else may open it, so the benchmark author's separate session does this before any model sits the exam:

- Name six of the 24 faulty packets by opaque ID, one from each category where a command can show the defect. That leaves out the weak-test and resource categories. Each must break a numbered requirement for ordinary input, with a proof case that fits the `repro` format. If a category has none, write one in place of a packet of that category, run `corpus.py check --set` again and record the new corpus hash.
- Add `must_catch` to the private unit metadata. `experiment.py` needs a rule `e2-v2` that reads it.
- **Write a reserve of 12 faulty and 6 clean packets.** Without it, every re-exam of section 10 reuses the same 36.

Whether a good reviewer catches these packets nine times in ten is unknown, since no model has reviewed either corpus. Try the rule's mechanics on the dev corpus first; that proves nothing about models.

**Other roles, provisional (A), to be set after E0.** Test author: accepts the reference on every dev task and rejects at least two thirds of the wrong solutions. Planner: design 5.7 as written. Fix planner: declines no true finding and puts at most one false finding in three on a bead. Implementer: E1's range check.

## 8. Does the role earn its place?

The test is the same for every role: finished results with it and without it, on the same work, and what the difference cost.

| Role | "Without" means | Answered by | Affordable? |
|---|---|---|---|
| Reviewer | The same candidates before the review and fix round | E3 | Yes: no second worker run |
| Planner | Plans written by the task author | `ab-v1` with `variable: "planner"`, worker settings fixed (design 5.7) | One comparison, after E1 |
| Test author | **Not testable as a role:** without it the implementer writes its own tests, which invariant 3 forbids | How strong it must be: its exam and mutant survival, per rung | Yes: no implementer runs |
| Fix planner | E3 with every fixable finding put on a bead | Not worth an arm. Count in E3 how many of its declines the oracle later proves wrong | Free |

**What E3 answers:** whether review plus one fix round turns wrong candidates into right ones more often than it breaks right ones, and what that adds in quota.

**What E3 does not answer:**

- **Anything, when the baseline has fewer than four escapes.** Then the honest result is "no answer", and review stays advisory.
- **Whether the same quota buys more elsewhere.** A larger implementer or a stronger test author may remove the escapes that review would find. If E3 adopts review, that is the next comparison, under section 4.
- **Which part did the work:** reviewer, triage or fix run. The round's records show where each finding died.
- **Whether a check without a model would do as well,** such as a minimum mutant kill rate, and anything beyond `stockroom`. What advisory findings are worth to the person reading the PR waits for Phase 3.

## 9. What this does to E0 to E4

| Now | Proposed | Change |
|---|---|---|
| **E0** calibration | **Stays:** `composer-pilot-v2`, dev set | Its test commits also sit the test author's exam on the host, with no extra model calls. Its blocked tasks feed the first step-up runs (section 12) |
| **E1** A/A | **Stays** | Its escape count is also the baseline implementer's silent-failure figure, and sets the first trigger of section 5 |
| **E2** "is the Composer reviewer good enough?" | **Renamed: the reviewer exam.** One single-arm registration per model, same corpus hash, same rule `e2-v2` | Composer and Luna sit it first, under section 7. A model that fails after its one retry leaves the reviewer's ladder |
| **E3** review plus one fix round | **Stays, as "does review earn its place?"** | Runs with the passing reviewer that costs least per packet. If that reviewer's pool differs from the baseline's, "added quota at most 50%" can't be computed, and the owner sets the substitute (section 13) |
| **E4** Composer against one alternative | **Goes as an experiment of its own** | Its paired rule (four more catches) stays as the tie-break when two models pass and cost does not separate them |

**How the step-up and the experiments stay apart.**

- **A registered run never steps up.** While the step-up is between runs, every profile keeps `escalation: null`. A step-up run is a separate, exploratory run, launched with `--trial` and a reason, on dev tasks only. It enters no ledger and no quota calibration, and never touches a held-out task.
- **The step-up is itself one variable.** Whether it pays is tested like any other change: `ab-v1`, a pinned first rung against the same rung with the ladder on. That needs a new `variable` value in the registration checker.
- **Nothing is registered yet,** so these changes cost no rerun. Rule `e2-v2` must be in `experiment.py` before E2's first registration.

## 10. Retesting

A role record pins what it was measured with. A change in a pin has this effect:

| Changed | Effect |
|---|---|
| Model slug, effort, or the name the CLI reports | Full exam. The record is void until it passes |
| Prompt, schema, or the script that computes the verdict | Full exam. A changed prompt is already a new arm |
| CLI version | The six must-catch packets twice (12 calls) and the stream check. Full exam only if that fails |
| Nothing, for 30 days | The same 12 calls. A provider can change a model behind an unchanged slug, and nothing else would show it |
| Price, pool mapping or plan limits | Pass or fail stands. Recompute cost and the order of the ladder |
| A role upstream (planner prompt, pack format) | Pass or fail stands. Cost figures are stale until the next measured block |
| Workload: another repository or language | The record does not carry over. The role is advisory, or keeps its prior ladder, until that workload has its own sample |
| The exam was used to tune | Rotate packets from the reserve before the next sitting |

## 11. Rules that would have to change

**For the step-up between runs (recommended). Charter §4.1 stays as it is.**

1. **`AGENTS.md`, hard stop 2:** "Choose between them only under the switching rules: new runs only, never inside a run or batch." Add: "After a quality block, one new run may also start on the next rung of that role's ladder, recorded as a step-up."
2. **`AGENTS.md`, Model runs and dispatch:** the list under "Which model to use for factory development runs" picks by quota alone. Add: "A recorded step-up run uses the next rung whatever the pools read."
3. **Charter §9, Quality failure:** "After the cap, mark blocked and state what decision or information is needed." Add: "The role's ladder may then start one step-up run." In the next bullet, "never a larger cap or a model escalation" becomes "never a larger cap, and never a model change inside the run".

Unchanged: all of invariant 10; "Never change the model or provider inside a run or batch"; rules 2, 3 and 5 of the Haiku plan; §7's "Classification never authorizes a model tier-up".

**For roles on different models, and the reviewer as a role.** No invariant changes, but each item is the owner's: a new profile for every new mix of role and model (hard stop 2), with the validator's route table (owner-merge); charter §10's "Baseline reviewer: read-only `composer-2.5` …" and "The paired comparison is Composer versus that one pinned alternative", with the Composer reviewer in §4.3 and §13 and "Keep `composer-2.5` as baseline across all factory LLM roles" in §15; and design sections 3.1, 3.5 (E2, E4) and 8, decision 1.

**For a step-up inside a run (not recommended now).** Invariant 10: "Nothing switches inside a run, and nothing switches without a recorded profile name." The smallest change is: "Inside a run the model changes only by a step-up that the run's profile declares, after a recorded quality failure." With it go `AGENTS.md`'s "Never change the model or provider inside a run or batch"; the Haiku plan's rule 2, "Never switch inside a run", and rule 3, "A batch uses one profile from start to finish"; charter §4.3's "No escalation"; the validator's `escalation: None`; and the manifest's one model for red and green.

## 12. First step, and what can be built before January 6

**The smallest step with a useful answer: the reviewer exam for Composer and Luna,** straight after the pools reset (January 6, 20:26 UTC; confirm it from the provider data). It is 72 one-shot calls each, outside the factory, with tokens reported for every call. The owner learns which of the two cheapest models can review at all, and what a review costs on each. It is E2 under its new rule, so nothing extra is spent.

**The second: step-up runs on E0's blocked tasks.** After E0's ledger closes, each dev task that ended blocked gets the blame checks and, if they pass, one run on Luna. That gives the number the cascade idea rests on: how many of Composer's failures a larger model rescues, and how many were never the model's.

**Before January 6,** all without a factory model:

- the five role records, with contracts and empty results, and the cost report: spend over accepted, correct results, by pool, and results per month;
- rule `e2-v2` in `experiment.py`, with fixture ledgers either side of each threshold and a simulation that matches section 7;
- the must-catch naming and the reserve packets, in the benchmark author's session, and the test author's exam script for `stockroom` dev tasks;
- the blame-check script and the step-up record, with the four stopped Phase 1b runs as fixtures: none may come out as the model's fault;
- a rehearsal of a step-up run with scripted workers, and the three Gas City checks of section 6;
- one dev-corpus review on Auto, to check the real CLI stream the runner expects. It proves mechanics only.

## 13. Decisions only the owner can make

| # | Decision | Recommendation |
|---:|---|---|
| 1 | Allow a step-up as a new run after a quality block (section 11, three places) | Yes, for unregistered runs on dev tasks |
| 2 | Replace E2's 12 of 24 with the pass marks of section 7 | Yes |
| 3 | Have the benchmark author name six must-catch packets and write the reserve | Yes |
| 4 | Fold E4 into the exam, so the reviewer is "the passing model that costs least" | Yes |
| 5 | The factory's monthly share of each pool, for results per month | Cursor's own pool 80 points, third-party 30, a Claude week 25 (A: placeholders; you know your own use) |
| 6 | Which larger models may sit an exam. Each is a new route, and its pool must be checked first | One rung at a time, and only when every lower rung has failed or a trigger of section 5 fires. Sitting an exam is not joining the factory |
| 7 | E3's cost limit when the reviewer is on another pool | Review and fixes may lower results per month by at most a third |
| 8 | A price on an escape, or on your hour | None. Correctness ranks first; report the counts |
| 9 | Stepping up inside a run (invariant 10) | Not now. Decide after about 20 step-up records |
| 10 | A run where the implementer writes its own tests, to test the test author's place | No. It breaks invariant 3, and the exam answers the useful part |

## 14. Alternatives, and the case against this design

**A. Keep today's plan: one pinned model per role, chosen by registered comparisons.** Clean statistics and nothing new to build. But each comparison answers one pair, it stops at the first model that passes, and it says nothing about why a given step ran where it did. Rejected as the whole answer; kept as the way any default changes.

**B. The full cascade now, inside the run.** Closest to what the owner built before. Rejected for now: it changes invariant 10, it rests on Gas City behavior nobody has checked, and on the evidence so far no blocked stage was the model's fault, so it would mostly buy larger models for bad plans. It also cannot see a silent failure.

**C. Put the largest model that fits the quota on every role.** No qualification cost, and it may even be cheapest. Rejected because nothing would ever show whether it was, and Claude's quota also carries the host sessions.

**Chosen: exam, then cost, then step-up between runs.** It uses the gates, ledger, corpora and experiment runner that exist, adds a few scripts and one JSON record per role, and leaves §4.1 alone.

**The strongest argument against it:** the stakes may be too low and the samples too small for any of this to pay. A bead on Luna cost about 0.03 points (M). If Composer is anywhere near that, a month of factory work fits in a few points and the cheapest model hardly matters; only escapes and the owner's time would. The samples cannot rank: 24 packets and 12 tasks separate good from bad, not good from slightly better, so after a month the records may say only "Composer passed", which the owner already expects. And five roles, several models and a check every 30 days are a standing cost in host quota and attention, paid whether or not a choice ever changes.

If that is right, the better course is to pick by judgment, run E2 and E3 as planned, and watch escapes on real work. Two parts survive even then: the must-catch packets with the higher mark, because a reviewer that misses half its defects gives false comfort, and the blame checks, because they are cheap and their evidence is already in hand.

**Least certain:** that must-catch packets are easy for a good reviewer, on which the rule's error rates rest and which nothing has measured. After that: that a task's cost barely depends on which tasks a model gets, which is what lets step-up logs give `r`; that results per month is the right common unit, since it treats unused quota as worthless; and the thresholds of section 5, which are judgment.
