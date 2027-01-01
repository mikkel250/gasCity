# Role qualification: the right model for each role, and why

**Date:** January 1, 2027 · **Status:** proposal, version 2; nothing here is built, run or registered · **Base:** `5128b4b` · **Charter:** §4.1, §9, §10, §11 · **Reads with:** [`phase-2-design.md`](phase-2-design.md) ("the design"), [`review-fix-round.md`](review-fix-round.md). Tags: **(M)** measured, **(C)** calculated from stated inputs, **(A)** assumed. "#158" is the open PR with the experiment runner and a ceiling for each Cursor pool; its files aren't on `main` yet.

## 1. Conclusions

1. **Define the role, then test models for it.** Among the models that pass its exam, compare the full cost of a correct result, not the cost of a call. A larger model gets one fair trial even if Composer does well, because it may need fewer turns.
2. **The error cascade starts as a "profile rescue":** a dev task that fails its gates runs again, whole, as a new run on the next approved profile. Moving up inside a run waits for evidence.
3. **The reviewer's pass mark goes up,** and every launch gets a receipt that says which rule chose the model.
4. **There is nothing to rescue yet.** On Auto, seven of the eight scored dev tasks passed gates and oracle. D8 passed its gates, but a host outage took it over its time limit, so it wasn't scored (M, host notes `devruns/status`).

## 2. The mental model

Ask five questions about every part of the factory:
1. **Contract:** what goes in, what comes out, which failures matter? No model is named.
2. **Exam:** does this model do the job on work with known answers? The pass mark is fixed first.
3. **Fair cost:** among models that pass, what does a correct result cost, failures included?
4. **Recovery:** when it fails visibly, what happens next, and at what cost? A cascade never sees a silent failure. Only the exam does.
5. **Place:** are finished results better with this role than without it?

| Role | Must do | Fails visibly | Fails silently | Exam | "Without it" means | Today |
|---|---|---|---|---|---|---|
| Planner | Turn a spec into beads, or block with questions | Preflight refusal, timeout | A missing case; guessing at a conflict | Ten dev specs, three runs each (design 5.7) | The task author's plans | Scorer `infra/planner/score.py`. Auto was `ready`; it blocked D10 in 2 of 3 runs (M) |
| Test author | Write tests that only correct code passes | Red gate | Thin tests; a test that rejects correct code | Tests accept the reference and reject wrong solutions | Not testable: invariant 3 needs separate tests | Answers in `benchmark/dev`; no script for `stockroom` |
| Implementer | Pass them within the declared files | Green gate, attempt cap, time limit | Passes the gates but is wrong (an *escape*) | Gates and oracle on frozen plans | No output; only the model is in question | Live. No Composer result on a dev task yet |
| Reviewer | Find real defects in code that passed its gates | Failed review | A missed defect; a false alarm | Private review packets (section 5) | The same candidate before review (E3) | Runner and scorer; no live review yet |
| Fix planner | Turn findings into fix beads, or decline them | Refused answer, failed fix run | Declines a real defect; accepts a wrong one | Findings with known answers; not written | No arm of its own; E3 shows what it breaks or misses | `infra/reviewer/fix_planner.py`; units R3 to R5 not built |

**Blame:** record the nearest cause, allow "unknown", and keep every failure in the count. The planner and test author are models too, so a bad plan counts against the planner's model. In the [four stopped Phase 1b batches](../../evidence/2026-12-29-phase-1b-live-batches.md#the-runs-that-stopped-first), none was shown to be the implementer's fault. Whether a stronger planner or test author would have avoided them is untested.

## 3. Is a larger model cheaper overall?

**Measure:** `(first try + chance of a visible failure × (restart + rescue)) ÷ chance of a correct result`, over every role, retry and failed task. **Example; every number is invented.** The small model takes 10 turns at 0.10 points. It gets 70% of tasks right, fails visibly on 20% and silently on 10%. A rescue costs 1.50 plus 0.10 to restart, and saves 60% of the visible failures. The larger model costs three times as much per turn and gets 95% right.

| Policy | Spend per task | Correct | Spend per correct result |
|---|---:|---:|---:|
| Small only | 1.00 | 70% | 1.43 |
| Small, then rescue | 1.00 + 0.20 × 1.60 = 1.32 | 82% | 1.61 |
| Larger first, 4 turns | 1.20 | 95% | **1.26** |
| Larger first, 8 turns | 2.40 | 95% | 2.53 |

Turns decide it: the larger model wins at 4 and loses at 8. **Always read the last two columns together.** "Small only" beats the rescue on cost because it leaves 30% of the work to a person.

**There is no exchange rate.** The report gives a range for each quota pool and never adds or converts pools, beside wall time, launches, stops that needed a person, and escapes. A policy that is lower on everything is cheaper. Otherwise, such as Cursor points against Claude's week, the owner weighs them.

**The smallest fair trial:** D2 to D9 once each, as whole tasks, with E0's plans, bases, gates and limits. The larger model is both test author and implementer, because one profile sets both. A seed fixes the order beforehand, and no task is picked because Composer failed it. Compare with Composer's 16 scored runs in E0.
- **It can show** a large gap in launches, failures or time, and the larger model's rough cost.
- **It can't show** "no worse": eight passes out of eight still fit a true rate of 69% (C, one-sided 95%). It compares whole profiles, tool included, and says nothing about harder or real work.
- **It changes no default.** That takes a registered `ab-v1` comparison, 12 held-out tasks × 2 runs, which also needs a Claude ceiling from the owner. Held-out tasks are never used to explore.

**The profile doesn't exist, and the owner must approve its route** (hard stop 2 in [`AGENTS.md`](../../../AGENTS.md#hard-stops-ask-the-owner-first)). Section 8, unit 6 lists the work.
- **Claude subscription (recommended).** Included, and may leave token counts per session. About 2% to 6% of a week, at $0.50 to $2 of list-price use per attempt (A, on the [December estimate](../../evidence/2026-12-27-quota-split.md)). The factory's Claude login has never run live. Workers stop at 75% of the week, and nothing else may use Claude while it is measured.
- **Opus through Cursor.** Less to build: Luna's profile took 14 files and 236 added lines (M). But four Auto launches used 7.7 points of the third-party pool (M). At that rate the trial's 41 or so attempts need about 80 (C), and the ceiling is 10. A weak guide: Auto's model is unknown.

## 4. The error cascade

**Version 1, the profile rescue:** a dev task ends `blocked` or `capped` on a quality failure. All of it starts again as a new run on the next approved profile, with fresh volumes and the same base and plan. After Composer comes Luna. There is no rescue for quota, provider, Docker or controller trouble, a timeout, or an escape, which real work wouldn't reveal.
- **Luna is a different model, not a proven stronger one.** A true step up needs the profile of section 3. Luna has never run `stockroom`, so it passes D1 on a new image first, or the rescue is recorded as an exception.
- **Budget:** one rescue per task, with the normal two attempts per stage, so at most four at any stage. Both runs count as one task. If it fails, a person decides. Infrastructure failures don't use it up.

| | Rescue (new run) | Moving up inside the run |
|---|---|---|
| Work repeated | The whole task: 5.6 stages on average, 2.3 of them already accepted (C; failures equally likely at each of the 38 dev stages) | The failed stage |
| Extra time | A median of 759 s for a dev task on Auto, plus about 200 s of setup, collection and scoring (M). A person starts it | One stage, and nobody |
| Rules that change | `AGENTS.md`, hard stop 2 and the model order: allow one rescue after a quality block on a dev task. Charter §9: give it its own attempts, linked to the first run | Charter invariant 10 ("Nothing switches inside a run"), §4.3 ("No escalation"), §9 ("never a larger cap or a model escalation"); `AGENTS.md` ("Never change the model or provider inside a run or batch"); [Haiku rules](../2026-12-25-haiku-contingency.md#switching-rules) 2 and 3 |
| Code that changes | Receipt and report | `validate-profile.py` (wants `escalation` null and one worker model), each step's fixed `gc.run_target`, and the guard, which reads one provider |

**The in-run version is justified if all of these hold** over at least 20 tasks that weren't selected (thresholds are A):
1. Four or more end in a quality block, despite today's retry on the same model. On Auto that retry saved all three failed attempts (M, D6 and D8).
2. The next profile rescues at least half of them, and starting on it isn't cheaper per correct result.
3. Repeated work, restarts and a person's time are at least a quarter of the cost, and Gas City 1.5.1 can send a retry to another agent, which nobody has checked.

**If Composer never fails on the dev tasks,** we learn nothing about a cascade and don't build one inside a run. Sixteen passes out of sixteen still fit a failure rate of 17% (C, independent runs assumed). E0 would say `harder_tasks`, and rescues would wait for harder dev tasks or real work. It wouldn't show that Composer is cheapest, so the larger model still gets its trial.

## 5. The reviewer exam

Any model may sit it; Composer and Luna go first. It uses the private 24 faulty and 12 clean packets, each reviewed twice, and both reviews count. A pass needs all three:
- **Catches:** at least **30 of 48**. The finding that describes the defect must ask for a change. A failed review is a miss.
- **Clean packets:** false alarms and failed reviews together on at most **4 of 24**.
- **Must-catch:** six named packets with serious bugs, so 12 tries: at least **10 of 12** caught. The finding's command must also reproduce the defect.

The report counts defects described, catches that ask for a change, and catches a fix bead could use. One retry is allowed, only after a prompt change made on the public dev packets.

**Chance of passing (C).** Assumed: each packet is a separate try at the stated rates. "Half repeated": half the time, the second answer copies the first. The retry column is an upper limit, for a prompt change that did nothing and an unrelated second sitting.

| Reviewer (ordinary catch, must-catch, fault on clean) | Today's 12 of 24 | New, independent | New, half repeated | Same, with the retry |
|---|---:|---:|---:|---:|
| Strong: 80%, 95%, 5% | 98% | 97% | 94% | over 99% |
| Good: 70%, 90%, 10% | 89% | 81% | 72% | 92% |
| Borderline: 60%, 80%, 10% | 85% | 42% | 39% | 63% |
| Weak: 50%, 70%, 10% | 68% | 8% | 11% | 21% |
| Poor: 40%, 60%, 10% | 34% | under 1% | 1% | 3% |

**No single miss puts a model out,** because good models miss too. "Every one of the six at least once, five on the first pass" would pass a good reviewer only 59% of the time when half repeated. At 90% per try, 10 of 12 passes 89% of the time, or 85% when half repeated. These packets must be plain: ordinary input breaks a numbered requirement, and a command shows it. The benchmark author names them while writing the private set, one from each category except weak tests and resource use. Nobody else opens it. One sitting is 72 one-shot calls, at unknown cost: no model has reviewed any packet.

## 6. The routing receipt

Written on the host before **every** launch. The served model is added after the run, with its source. One-shot calls report it. For Cursor workers, `model-attribution.py` has only what the CLI recorded, and only for single-bead runs. Otherwise it stays "unknown". This example is invented:

```json
{"run": "run-EXAMPLE2", "task": "D4", "kind": "rescue", "rescue_of": "run-EXAMPLE1", "profile": "luna-pilot-v1", "profile_sha256": "...",
 "roles": {"test_author": {"requested": "gpt-6-luna-medium", "served": "unknown"}, "implementer": {"requested": "gpt-6-luna-medium", "served": "unknown"}},
 "rule": {"id": "profile-rescue", "source": "AGENTS.md", "commit": "..."}, "nearest_cause": "unknown",
 "reason": "run-EXAMPLE1 on composer-pilot-v2 ended capped: green:test:TestFindGrammar twice",
 "alternatives": [{"profile": "haiku-pilot-v1", "eligible": false, "why": "no live pilot yet"}]}
```

## 7. What changes in E0 to E4

- **E0 and E1:** nothing. E1's range of 4 to 9 passes in 12 checks the tasks; it is no pass mark for an implementer.
- **E2** becomes the exam for any model (`e2-v2`), with one registration each.
- **E3** keeps its rule, uses a reviewer that passed, and adds cost per successful fix. If only Luna passes, restate the 50% quota limit first, because Luna's pool isn't the baseline's.
- **E4** runs only if two pass. It keeps its question: four more catches on the first pass, both clean-packet margins, and unique catches. It may reuse the exams if registered with them, with the same prompt, timeout, packets and exclusions.
- **Registered runs stay apart.** They never get a rescue, and every profile keeps `escalation: null`. Rescues and the trial are marked exploratory, use dev tasks only, enter no ledger or quota calibration, and start after E0's ledger closes. Auto is never a rung, or evidence about a model.

## 8. Build plan

One PR each, in this order. #158 merges before units 1 to 3, which edit the same files.

| # | Unit and files | Accepted when | Needs | Before January 6, 20:26 UTC? |
|---:|---|---|---|---|
| 1 | **Rules text:** `AGENTS.md`; charter §9, §10; design 3.1, 3.5, 4.6, prompt P3, 8 | Each decision appears once. No live rule says 12 of 24. §4.1 is unchanged | #158; decisions 1, 2, 4 | Yes; owner merge |
| 2 | **Exam rule:** `experiment_rules.py`, `experiment_contract.py`, `experiment.py`, `corpus_score.py`, `corpus.py`, tests | Right answer on both sides of each mark. A reviewer with only P2 findings fails, and a must-catch needs a reproduced command. A simulation matches section 5 within two points | #158; decision 2 | Yes |
| 3 | **Receipt:** new `infra/operator/routing-receipt` and test; `experiment-run` (#158), `benchmark-run` | The runner won't launch without one, and `collect` refuses a late or missing one. No receipt for a second rescue, or for rescuing a registered or held-out run or an infrastructure or quota end | #158 | Yes, tried on Auto |
| 4 | **Cost report:** new `infra/pilot-telemetry/policy_cost.py` and test | Gives section 3's example. A pool at 100% is "unknown", never 0. Pools never mix. A rescued task counts once | 3 | Yes, on made-up records |
| 5 | **Rescue rehearsal:** a new case in `infra/tests/catalog-batch/lane-b-batch` | Without a model: one factory is capped, a second on another profile finishes, the oracle passes, and the report shows one task | 1, 3, 4 | Yes |
| 6 | **Larger profile:** new `profiles/opus-pilot-v1.json`; `validate-profile.py`, `build-image.sh`, `Dockerfile.haiku`, `claude-factory-up`, `runner.py`, `batch.py`, `claude-prices.json`, tests; the list in `AGENTS.md` | Canaries and offline rehearsal pass. Another model or effort is refused. Live `help` and D1 pass, and the sessions name the right model | Decision 3; the owner's merge, and login if none is stored | Yes, pilots too if Claude is under 75% |
| 7 | **Exam registrations:** two files in `docs/experiments/` | Committed before the first review, with the same packets, prompt and timeout | 2; the private packets | Files yes, reviews no |
| 8 | **Evidence page** for trial and rescues, in `docs/evidence/` | Lists every task in the seeded order, failures and "unknown" included, with its receipt | 4, 5, 6; E0 closed | No |

**After the reset:** Luna's D1 pilot, E0, the two exams, rescues of blocked E0 tasks, then the trial. Nothing else uses Cursor during an experiment block. The runner in #158 handles only Cursor factories, so a Claude trial uses `benchmark-run` by hand. E0 doesn't wait for any of this: it runs from its own checkout, and if unit 3 is late its receipts are written from its registration. **Left for later:** a script that runs a test author's tests against the reference, in the existing sandbox, once a blocked task needs explaining. It must skip D2, whose reference lacks two names its plan requires, and treat a compile failure as "doesn't fit", not as blame.

## 9. Owner decisions

1. **May a dev task that fails its gates run once more, from the start, on the next approved model?** Recommended: yes, outside registered experiments only.
2. **Shall the reviewer's pass mark become 30 of 48 catches, at most 4 of 24 faults on clean code, and at least 10 of 12 tries on six serious bugs?** Recommended: yes.
3. **May we build and test a factory profile for Opus at medium effort on your Claude subscription?** Recommended: yes, for dev tasks only, stopping at 75% of the week.
4. **Shall the reviewer's job go to any model that passes, with a head-to-head only if two do?** Recommended: yes. Composer and Luna go first.
5. **Shall switching models inside a run stay forbidden for now?** Recommended: yes. We ask again if section 4's conditions are met.

## 10. The case against, and when to stop

**The strongest argument: there may be nothing here worth optimizing.** The dev tasks pass on Auto, and a plain retry fixed every failed attempt. A Luna bead cost about 0.03 points (M), so the choice of cheap model may hardly matter. Eight tasks and 36 packets separate good from bad, not good from slightly better. We could pick by judgment, run E2 and E3, and watch real work for escapes. Even then, build units 2 and 3: a reviewer that misses half the bugs gives false comfort, and a receipt costs almost nothing.

**We stop when:**
- **The trial shows no clear gap,** about a factor of two in cost or launches (A). Keep Composer until real work gives a reason to look again.
- **Fewer than four of 20 unselected tasks block.** No cascade inside a run.
- **No reviewer passes after its retry** and no larger one is approved, or **E3 rejects review.** Review stays off, however good an exam was.

**Least certain:** that a good reviewer catches must-catch packets nine times in ten. The exam's odds rest on it, and nothing has measured it.
