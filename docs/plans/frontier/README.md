# Frontier designs: index and work queue

December 22, 2026. Four designs take the factory from its current state to Phase 1b acceptance and then into Phase 2. They were written in parallel and then reconciled. Nothing in them has been built.

| File | Use it for | Wins on |
|---|---|---|
| [lane-b-design.md](lane-b-design.md) | Worker time limit, clean retries, the batch gate. Slice prompts 0 to 3 | How the guard and gate behave |
| [roadmap-phase-1b.md](roadmap-phase-1b.md) | Path to Phase 1b acceptance. Prompts W1, W2 and W4 to W12 | Shared contracts, workload spec |
| [gate-audit.md](gate-audit.md) | Reproduced false passes F1 to F14. Prompts S3 and A2 | What a gate must refuse |
| [phase-2-design.md](phase-2-design.md) | Benchmark, experiments, reviewer, planner. Prompts P1 to P9 | Plan schema and Phase 2 |

This file wins on order, dependencies and merge class.

## Work queue

Take the first item whose dependencies are met. Run at most three writers at once. If a dependency is finished but waiting for the owner's merge, start from its branch, then rebase and rerun the affected checks once it merges. W9 and W10 are the exceptions noted in their rows.

| # | Item | Prompt | Author | Merge | Depends on |
|---:|---|---|---|---|---|
| 1 | Merge this directory; stop the old Lane B "keeper" experiments | Opening message below | Sol session | Ordinary, docs only | – |
| 2 | Lane B slice 0: probes P1 to P6 | `lane-b-design.md`, Slice 0 | Sol | Ordinary | 1 |
| 3 | S3: bind the oracle to its suite | `gate-audit.md`, S3 | Sol | **Owner** | 1 |
| 4 | W1: spec, schema 2 plan checks, protected paths, risk flags | `roadmap-phase-1b.md`, W1 | Sol | **Owner** | 1; decision 1 to merge |
| 5 | Lane B slice 1: guard | `lane-b-design.md`, Slice 1 | **Astra** | **Owner** | 1 |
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
| 20 | Phase 2, P1 to P9 | `phase-2-design.md`, section 6 | Sol | Per prompt | P1 and P6 can fill spare lanes from now; live runs need 19 |

**Critical path:** 4, 6, 8, 14, 15, 16, 17, 19.

**If slice 0 fails P1 or P2, don't start slice 2.** Apply the fallback in the design's Probes table first, and record the choice there.

All owner-merge PRs and item 13 get a `--full` review. Pass `--author-family openai` when Astra wrote any of the change. The reviewer is Claude, so it stays independent.

### Replaced prompts

Gate-audit S1, S2, S4 and A1 no longer exist as separate work. S1 is W5, S2 is W1, S4 is W9 and A1 is W2. Phase 2's P4, P5 and P7 now extend W1, W4 and W6.

## Owner decisions

Answer these once. Items 1 to 3 have a recommended answer.

1. **Catalog spec.** Approve R1 to R8 in `roadmap-phase-1b.md`, "Proposed workload spec", and Catalog as the Phase 1b target. *Recommended: yes.* Merging W1 records it.
2. **Batch limits.** Two attempts per step instead of the charter's target of three, 30 minutes per worker session, and a pause for your acknowledgment after a time overrun. The planner becomes a new role on `composer-2.5`, with no provider or billing change. *Recommended: yes.*
3. **Catalog fork and one PR.** `mikkel250-alt` forks `gascity-catalog-pilot`, gets a ruleset that blocks updates to and deletion of published branches, and opens one PR that stays open for you. *Recommended: yes.*
4. **Cursor allowance.** From W9 until W10 ends, keep Cursor for the factory: host sessions use an `openai-codex*` account, reviews skip Grok, and you avoid using Cursor during measured runs.
5. **Merges.** Eleven PRs need you, in about three sittings: S3, W1, slice 1 and W2; then slice 2, W7, W4 and A2; then slice 3, W9 and W11.
6. **Possible Cursor login.** Only if the saved container login has expired at W9.

**Later, before Phase 2 live runs:** the alternative reviewer model for E4, the quota cap per experiment (default 40 points), and the charter changes marked † in `phase-2-design.md`, section 7.

## Opening message for a new Sol session

Start Pi in `/Users/mikkel250/coding/gasCity` on GPT-6.2 Sol, using an `openai-codex*` account. Edit the decisions line if you disagree with any answer, then paste:

```text
Goal: take the Gas City factory to Phase 1b acceptance by working through the queue in docs/plans/frontier/README.md, from the first item to W12.

My answers to the owner decisions in that file: 1 yes, 2 yes, 3 yes, 4 agreed. I will merge owner-merge PRs when you list them as ready.

Start here:
1. Read AGENTS.md. The designs aren't on main yet: they are uncommitted in /Users/mikkel250/coding/gasCity-frontier/docs/plans/frontier/ on branch docs/frontier-designs. Read README.md there, commit that directory, open a docs-only PR and merge it per AGENTS.md.
2. An older Lane B session may still be running "keeper" tests from /Users/mikkel250/coding/gasCity-lane-b/infra/tests/catalog-batch/guard-deadline. The design drops the keeper. If one of its runs is active, let its own cleanup finish or stop it, then remove only its leftover disposable container. Leave every file in that worktree as it is, and start no more keeper runs.
3. Work the queue. Start with Lane B slice 0, S3 and the plan-check part of W1, each in its own clean worktree from origin/main. Give each worker its prompt from the named file as written, plus its worktree path. Astra items go to the critical profile as one scoped task each; you keep the checks, the review, the PR and the merge.

How to run it:
- README.md decides order, dependencies and who merges. If a prompt and a design disagree, the design file named as winning in README.md decides. Record the choice in the PR.
- Keep going until you are finished or blocked. When owner-merge PRs are all that blocks you, first finish everything else that can proceed, then give me one list of PRs to merge, in order, with one line each.
- If slice 0 fails P1 or P2, stop slice 2, apply the design's fallback, and consult the reviewer before building it.
- Only W9 and W10 may touch the live factory. Never read held-out oracle contents. Never merge the Catalog PR.
- If you stop with work unfinished, write a /ce-handoff that names the queue item you were on.
```
