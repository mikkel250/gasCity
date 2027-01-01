# Frontier designs: index and work queue

December 22, 2026. Four designs take the factory from its current state to Phase 1b acceptance and then into Phase 2. They were written in parallel and then reconciled. [Status](#status) shows what has been built since.

| File | Use it for | Wins on |
|---|---|---|
| [lane-b-design.md](lane-b-design.md) | Worker time limit, clean retries, the batch gate. Slice prompts 0 to 3 | How the guard and gate behave |
| [roadmap-phase-1b.md](roadmap-phase-1b.md) | Path to Phase 1b acceptance. Prompts W1, W2 and W4 to W12 | Shared contracts, workload spec |
| [gate-audit.md](gate-audit.md) | Reproduced false passes F1 to F14. Prompts S3 and A2 | What a gate must refuse |
| [phase-2-design.md](phase-2-design.md) | Benchmark, experiments, reviewer, planner. Prompts P1 to P9 | Plan schema and Phase 2 |
| [worker-test-strength.md](worker-test-strength.md) | Why worker tests miss faults, and units U1 to U4 | Rules for choosing test cases |
| [stockroom-dispatch.md](stockroom-dispatch.md) | Running `stockroom` tasks through the factory. Units S1 to S8 | Units S1 to S8 |
| [review-fix-round.md](review-fix-round.md) | One review-to-fix round per candidate (P8). Units R1 to R5, and what E3's wiring must meet | Units R1 to R5, and how a fix run starts |

This file wins on order, dependencies and merge class. The [Haiku contingency plan](../2026-12-25-haiku-contingency.md) adds side work H1 to H6 and the restart script. The temporary host-merge exception ended with Phase 1b acceptance on December 30, 2026, so "Owner" merge class means the owner again.

## Status

Updated January 1, 2027. Update this section in the PR that changes an item's state. It replaces every handoff written before this date; those are history.

| Item | State |
|---|---|
| 1 | Done. The keeper experiments are stopped, and [PR #54](https://github.com/mikkel250/gasCity/pull/54) is closed unmerged |
| 3 (S3) | Merged in [PR #55](https://github.com/mikkel250/gasCity/pull/55) |
| 2 (Lane B slice 0) | Probes run; see the [results](../../evidence/2026-12-23-lane-b-slice-0.md). P1 to P5 and P6 decline passed, so P1 and P2 no longer hold slice 2. P6 refusal now [recovers](../../evidence/2026-12-27-guard-refusal-recovery.md) with `gc resume`, then `gc reload`; slice 2 still needs the end-to-end check |
| 4 (W1) | Merged in [PR #58](https://github.com/mikkel250/gasCity/pull/58): [Catalog spec v1](../../../infra/planner/specs/catalog-batch-v1.md), schema 2 preflight and context packs. |
| 7 (W5 part 1) | Canary command for today's gates implemented; see the [results, open cases and gaps](../../evidence/2026-12-23-gate-canaries.md) |
| 6 (W2) | Merged in [PR #69](https://github.com/mikkel250/gasCity/pull/69): [bead judge](../../../infra/bead_judge/README.md). Installed with W9 |
| 5 (Lane B slice 1) | Guard merged in [PR #60](https://github.com/mikkel250/gasCity/pull/60). Installed with W9. It [recovers](../../evidence/2026-12-27-guard-refusal-recovery.md) after a refused launch (P6) |
| 12 (W6) | Batch manifest, quota snapshots and comparison implemented; see the [telemetry guide](../../../infra/pilot-telemetry/README.md) |
| 10 (W4) | Merged in [PR #71](https://github.com/mikkel250/gasCity/pull/71): the [planner runner](../../../infra/planner/README.md), tested with a fake CLI. It has since [run live](../../evidence/2026-12-29-phase-1b-live-batches.md#the-live-planner) |
| 13 (W8) | Merged in [PR #74](https://github.com/mikkel250/gasCity/pull/74): suite generator, qualification, `test-quality` and `public-checks`. The real held-out suite was generated and qualified on December 26; its [digest and result](../../evidence/2026-12-26-held-out-suite.md) go into the approved plan record when a plan is accepted |
| 8 (Lane B slice 2) | Merged in [PR #88](https://github.com/mikkel250/gasCity/pull/88) |
| 9 (W7) | Publisher merged in [PR #75](https://github.com/mikkel250/gasCity/pull/75). The Catalog fork is recorded in `infra/publisher/catalog.py`, and the publisher opened run A's PR (item 17) |
| 11 (A2) | Host lineage verifier merged in [PR #89](https://github.com/mikkel250/gasCity/pull/89) |
| 20 (P6) | Offline reviewer runner merged in [PR #72](https://github.com/mikkel250/gasCity/pull/72). No profile enables it, and it has not run against a real model |
| 20 (P6, corpus) | Merged in [PR #150](https://github.com/mikkel250/gasCity/pull/150): the public [dev review corpus](../../../benchmark/review-dev/README.md), its check and the [scorer](../../../infra/reviewer/README.md#the-dev-review-corpus). `repro` runs in the benchmark oracle, and the packet builder no longer refuses ordinary Go code. Before E2, someone must decide how the ledger records a failed review of a clean packet |
| 20 (P8) | [Review-to-fix round](review-fix-round.md). R1's rules are implemented and tested offline. R2 to R5 (calls, run, recheck and rehearsal) remain |
| 20 (P2-P1) | Benchmark seed merged in [PR #76](https://github.com/mikkel250/gasCity/pull/76). D1 to D10 are admitted on the host and in Docker |
| 20 (U1 to U4) | [Stronger worker tests](worker-test-strength.md). U1, the mutant report, is merged in [PR #128](https://github.com/mikkel250/gasCity/pull/128), and U2 and U3, the planner and implementer rules, in [PR #127](https://github.com/mikkel250/gasCity/pull/127). U4 is done: [three batches](../../evidence/2026-12-30-auto-batches.md) on the rebuilt image passed the gates and the oracle, and one of them had a test that rejects correct code. A [blinded assessment](../../evidence/2026-12-30-auto-batches.md#blinded-assessment) found fewer untested cases than before |
| 20 (P2-P4) | Merged in [PR #126](https://github.com/mikkel250/gasCity/pull/126): packs from a commit, and plans for D1 to D9. Each launch renders its worker's pack since S3 |
| 20 (P2-P5) | Scoring merged in [PR #129](https://github.com/mikkel250/gasCity/pull/129). The first live section 5.7 run on Auto was `not_ready`: 7 of 10 specs passed preflight, and D4 blocked in every run. After [PR #130](https://github.com/mikkel250/gasCity/pull/130) it was `ready` on Auto: 10 of 10 passed, D10 blocked in 2 of 3 runs (the minimum), and D3 and D8 blocked once each. D4's three runs were repeated after its spec's last wording change |
| 20 (S1 to S8) | [Running `stockroom` tasks](stockroom-dispatch.md). All units are merged, and [D1 passed live](../../evidence/2026-12-31-first-live-stockroom-run.md). E0 still needs the steps in section 5.2 |
| G8 (Restart script) | Merged in [PR #73](https://github.com/mikkel250/gasCity/pull/73). It resumes nothing until the operator writes `STATE_DIR/same-account-PROVIDER` |
| H1 (Haiku provider probe) | Passed offline with a fake CLI: Gas City runs a wrapped Claude worker pinned to Haiku. [Results, unproven points and what H2 to H4 must change](../../evidence/2026-12-25-haiku-h1-provider-probe.md) |
| H3 (Guard for either CLI) | Merged in [PR #77](https://github.com/mikkel250/gasCity/pull/77). Tested offline with fake CLIs. Factory-image rehearsals are H2 and H4 |
| H5 (Claude telemetry) | Merged in [PR #66](https://github.com/mikkel250/gasCity/pull/66). Collecting transcripts from the container is left for the wiring |
| 16 (W9) | Done. `gascity-factory-luna-v2` ran the batch image with `luna-pilot-v1`, after the [first Auto factory](../../evidence/2026-12-29-auto-factory-install.md). The [current factory](../../../FACTORY_SETUP.md#current-factory) is `gascity-factory-auto-v4`, with `auto-pilot-v1` ([record](../../evidence/2026-12-31-auto-v4-install.md)) |
| 17 (W10) | Done. Run A passed the oracle and is an [open Catalog PR](https://github.com/mikkel250/gascity-catalog-pilot/pull/1); run B failed one oracle case; run C passed on the live planner's plan ([evidence](../../evidence/2026-12-29-phase-1b-live-batches.md)) |
| 19 (W12) | Done. [Exit gates](../../../gas_city_software_factory_setup_brief.md#13-phases-and-exit-gates) recorded in the charter |
| 14 (Lane B slice 3) | Merged in [PR #93](https://github.com/mikkel250/gasCity/pull/93) |
| 15 (W5 part 2) | Merged in [PR #97](https://github.com/mikkel250/gasCity/pull/97) |
| 18 (W11) | Merged in [PR #98](https://github.com/mikkel250/gasCity/pull/98) |
| All others | Not listed here |

- **Keeper code:** the commits are in PR #54's history and in `~/.local/state/gascity/archive/pr54-worker-deadline-guard.bundle`. Slice 0 reads the originals in `gasCity-lane-b`.
- **Don't commit that harness's fixed session UUIDs.** Gitleaks reads them as keys, and its job scans every pushed branch, so one bad branch fails the check on every open PR. Generate IDs at run time.
- **Superseded Phase 2 review kit:** five uncommitted files in `gasCity-review-pilot`. `phase-2-design.md` replaces them. Keep them until P7 has taken any useful rules for missing results.

## Work queue

Take the first item whose dependencies are met. Run at most three writers at once. If a dependency is finished but waiting for the owner's merge, start from its branch, then rebase and rerun the affected checks once it merges. W9 and W10 are the exceptions noted in their rows.

| # | Item | Prompt | Author | Merge | Depends on |
|---:|---|---|---|---|---|
| 1 | Merge this directory (done with this PR); stop the old Lane B "keeper" experiments | Opening message below | Sol session | Ordinary, docs only | – |
| 2 | Lane B slice 0: probes P1 to P6 | `lane-b-design.md`, Slice 0 | Sol | Ordinary | 1 |
| 3 | S3: bind the oracle to its suite | `gate-audit.md`, S3 | Sol | **Owner** | 1 |
| 4 | W1: spec, schema 2 plan checks, protected paths, risk flags | `roadmap-phase-1b.md`, W1 | Sol | **Owner** | 1; decision 1 to merge |
| 5 | Lane B slice 1: guard; qualify P6 refusal recovery before owner merge | `lane-b-design.md`, Slice 1 and the [P6 evidence](../../evidence/2026-12-23-lane-b-slice-0.md) | **Astra** | **Owner** | 1 |
| 6 | W2: judging rules for any bead | `roadmap-phase-1b.md`, W2 | **Astra** | **Owner** | 4 |
| 7 | W5 part 1: canaries for today's gates | `roadmap-phase-1b.md`, W5 | Sol | Ordinary | 1 |
| 8 | Lane B slice 2: prepare and gate | `lane-b-design.md`, Slice 2 | **Astra** | **Owner** | 2, 5, 6 |
| 9 | W7: publisher for the Catalog target | `roadmap-phase-1b.md`, W7 | **Astra** | **Owner** | 3, 4 |
| 10 | W4: planner runner | `roadmap-phase-1b.md`, W4 | Sol | **Owner** | 4 |
| 11 | A2: host lineage verifier | `gate-audit.md`, A2 | **Astra** | **Owner** | 4, 6 |
| 12 | W6: manifest, quota and comparison | `roadmap-phase-1b.md`, W6 | Sol | Ordinary | 1 |
| 13 | W8: held-out suite and outside checks | `roadmap-phase-1b.md`, W8 | Sol | Ordinary | 3 and 4 merged |
| 14 | Lane B slice 3: live wiring | `lane-b-design.md`, Slice 3 | Sol | **Owner** | 4, 6, 8 |
| 15 | W5 part 2: canaries for the batch gates | `roadmap-phase-1b.md`, W5 | Sol | Ordinary | 6, 7, 8 |
| 16 | W9: build, qualify, install | `roadmap-phase-1b.md`, W9 | Sol session | **Owner** (Compose snapshot changes); the install itself doesn't wait | 2, 4, 5, 6, 8, 10, 14, 15 **merged** |
| 17 | W10: live batch, Catalog PR, A/A run | `roadmap-phase-1b.md`, W10 | Sol session | Ordinary for the evidence; the Catalog PR is the owner's | 3, 9, 11, 12, 13 **merged**; 16 installed; decisions 2 to 4 |
| 18 | W11: replay from a test commit | `roadmap-phase-1b.md`, W11 | Sol | **Owner** (new gate formula) | 14 |
| 19 | W12: record acceptance | `roadmap-phase-1b.md`, W12 | Sol session | Ordinary | 17, 18 |
| 20 | Phase 2, P1 to P9 | `phase-2-design.md`, section 6 | Sol | Per prompt | P1 and P6 can fill spare lanes from now; live runs need 19. [U2](worker-test-strength.md#3-work-as-prs) before P5, U4 before E0 |

**Critical path:** 4, 6, 8, 14, 15, 16, 17, 19.

**P6 refusal recovery is qualified offline.** The merged guard [recovers](../../evidence/2026-12-27-guard-refusal-recovery.md) when the operator clears the hold, then runs `gc resume` and `gc reload`. The P6 fallback is not needed; slice 2 still needs an end-to-end check. If P1 or P2 fails in later verification, don't start slice 2; apply the design fallback and record the choice there.

All owner-merge PRs and item 13 get a `--full` review. Pass `--author-family` for whichever family wrote the change, so the other one reviews it.

### Replaced prompts

Gate-audit S1, S2, S4 and A1 no longer exist as separate work. S1 is W5, S2 is W1, S4 is W9 and A1 is W2. Phase 2's P4, P5 and P7 now extend W1, W4 and W6.

## Owner decisions

Answer these once. Items 1 to 3 have a recommended answer.

1. **Catalog spec.** Approve R1 to R8 in `roadmap-phase-1b.md`, "Proposed workload spec", and Catalog as the Phase 1b target. *Recommended: yes.* Merging W1 records it.
2. **Batch limits.** Two attempts per step instead of the charter's target of three, 30 minutes per worker session, and a pause for your acknowledgment after a time overrun. The planner becomes a new role on `composer-2.5`, with no provider or billing change. *Recommended: yes.*
3. **Catalog fork and one PR.** `mikkel250-alt` forks `gascity-catalog-pilot`, gets a ruleset that blocks updates to and deletion of published branches, and opens one PR that stays open for you. *Recommended: yes.*
4. **Cursor allowance.** From now until W10 ends, keep Cursor for the factory: host sessions use an `openai-codex*` account, reviews skip Grok, the testing-review trial waits, and you avoid using Cursor during measured runs. Usage was 68% on December 23, up from 65% the day before, and resets January 6.
5. **Merges.** Eleven PRs need you, in about three sittings: S3, W1, slice 1 and W2; then slice 2, W7, W4 and A2; then slice 3, W9 and W11.
6. **Possible Cursor login.** Only if the saved container login has expired at W9.

**Later, before Phase 2 live runs:** the alternative reviewer model for E4, the quota cap per experiment (default 40 points), and the charter changes marked † in `phase-2-design.md`, section 7.

## Opening message for a new Sol session

Start Pi in `/Users/mikkel250/coding/gasCity` on GPT-6.2 Sol, using an `openai-codex*` account. Edit the decisions line if you disagree with any answer, then paste:

```text
Goal: take the Gas City factory to Phase 1b acceptance by working through the queue in docs/plans/frontier/README.md, from its Status section to W12.

My answers to the owner decisions in that file: 1 yes (I approve Catalog spec R1 to R8 as written), 2 yes, 3 yes, 4 agreed. I will merge owner-merge PRs when you list them as ready.

Start here:
1. Read AGENTS.md, then docs/plans/frontier/README.md on up-to-date main. Its Status section replaces all older handoffs, including the Lane B ones.
2. Check Status before starting anything. Items marked done or merged there are finished; don't redo them. The slice 1 guard is installed in the current factory.
3. Start the first unblocked queue items in parallel, at most three, each in its own clean worktree from origin/main.

How to run it:
- Give each worker its prompt from the named file as written, plus its worktree path. Astra items go to the critical profile as one scoped task each. You keep the checks, the review, the PR and the merge.
- README.md decides order, dependencies and who merges. If a prompt and a design disagree, the design file named as winning in README.md decides. Record the choice in the PR.
- Work without check-ins. Don't stop to report progress or wait for "proceed". Waiting for a review or a worker is not a stopping point: wait for it, handle the result and continue.
- An unmerged owner-merge PR doesn't block the items that depend on it unless README.md says "merged". Branch from it, then rebase and rerun the affected checks after I merge.
- When my merges are all that blocks you, first finish everything else that can proceed, then give me one list of PRs in merge order, one line each.
- P6 refusal recovery is qualified offline: clear the hold, then `gc resume`, then `gc reload`. Slice 2 still needs an end-to-end check. If P1 or P2 fails, hold slice 2, apply the design's fallback, and consult the reviewer before building it.
- Reviews: pass --skip grok to review-pr, and hold the testing-review trial, until W10 ends. Pass --author-family openai when Astra wrote any of the change.
- GitHub: the active gh account is mikkel250-alt, which is read-only here. Use the stored mikkel250 login per command (GH_TOKEN=$(gh auth token -u mikkel250)), and don't switch accounts or print the token.
- Docker Desktop may be stopped. You may start it.
- Only W9 and W10 may touch the live factory. Never read held-out oracle contents. Never merge the Catalog PR.
- Keep the README Status section current as items land. If you stop with work unfinished, write a /ce-handoff that names the queue item you were on.
```
