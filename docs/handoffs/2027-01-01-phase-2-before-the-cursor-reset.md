---
artifact_contract: "ce-handoff/v1"
created_at: "2027-01-01T09:38:10Z"
title: "Phase 2: build and rehearse on Auto until the Cursor reset, then run E0 to E4"
summary: "Owner approved Phase 2 on January 1, 2027. E0's run loop is built but not reviewed, three owner PRs are open, six dev tasks passed live on Auto, and the Composer image is nearly through its offline checks."
keywords: ["phase-2", "e0", "composer-pilot-v2", "auto", "held-out", "review-fix-round"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Finish everything that needs no quota before January 6, then run E0 to E4 to the Phase 2 exit gate"
repository: "mikkel250/gasCity"
repo_root_sha: "fa01f28bd755a86020cd1d41b15c49acd936defa688bdb835fe6ca6a1455f0cd"
branch: "docs/handoff-jan1"
---

# Phase 2 before the Cursor reset

The owner asked to pause this session at 09:45 local time, or at 99% of Claude's five-hour window, and to continue in another session. **`N`** below is `~/.local/state/gascity/host-notes` on the factory host (machine-local). `N/host-progress.md` is the running log; its last 30 lines are the newest facts, newer than this file where they differ.

## What the owner decided (January 1, 2027)

[PR #154](https://github.com/mikkel250/gasCity/pull/154) holds all of it: charter changes, `phase-2-design.md` §8, `stockroom-dispatch.md` §8, `review-fix-round.md` §8. In short:

- **Goal:** work on without asking between milestones until the Phase 2 exit gate: a written comparison report that separates artifact quality from oracle outcomes, with a recommended default for each decision.
- **Until the reset** (provider data said `2027-01-06T20:26:54Z`; recheck), all factory work runs on Auto. Auto runs are operational evidence only, never an experiment.
- **E0 to E4 run on `composer-pilot-v2`.** E4's other reviewer is `gpt-6-luna-medium`, through the included Cursor subscription only. Confirm its pool before E4.
- **Ceilings per experiment:** 40 points of Cursor's own pool, 10 of the third-party pool. Nothing else uses Cursor during a block.
- **Owner-merge PRs wait for the owner again.** An earlier permission in the last session to merge them has ended. Build on unmerged branches, and send the owner one short list if only those PRs stand in the way.
- **Held-out set:** a separate, fresh session writes it (prompt P3, `phase-2-design.md` §6). The operator session never reads it.
- He also changed the workflow to balance use across accounts. [PR #146](https://github.com/mikkel250/gasCity/pull/146) is his; this session left it alone.

## Open PRs

| PR | State |
|---|---|
| [#154](https://github.com/mikkel250/gasCity/pull/154) charter decisions | Owner-merge. Compared with his message and completed at `bc19434` |
| [#153](https://github.com/mikkel250/gasCity/pull/153) records `gascity-factory-auto-v5` as current | Owner-merge. Reviewed, all findings fixed, checks green. Until it merges, `main` still names `auto-v4` |
| [#155](https://github.com/mikkel250/gasCity/pull/155) a failed review as its own outcome | Based on #154. P2s and P3 from its review are fixed and pushed. Before merging: the P1 below, and the **owner must confirm** counting failed reviews in E4. My view of the merge class: owner-merge, because it applies his E2 rule and asks him about E4 |
| [#152](https://github.com/mikkel250/gasCity/pull/152) zizmor bump | Dependabot, ordinary. Not looked at |

**Open P1 from #155's review:** the ledger has one `cursor` pool, one cap and one combined reading, so it can't enforce 40 and 10 points separately. I recorded that limit in `phase-2-design.md` §8 instead of fixing it. Proposed fix, in a PR of its own: split the pools in registrations and snapshots, and refuse E4 without both readings. It changes the analyzer, so do it before E0 is registered. E0's own script already checks both ceilings before each run.

Also waiting for the owner: [Catalog PR #1](https://github.com/mikkel250/gascity-catalog-pilot/pull/1).

## In progress

**1. E0's run loop: built, not reviewed.** Worktree `../gasCity-e0`, branch `docs/e0-registration` at `c09af48`, pushed, no PR yet. It has `infra/operator/experiment-run`, its tests and the revised plan `docs/plans/frontier/e0-run.md`. `N/e0/notes.md` has the worker's results, what each review finding became, and what is untested.

- **Worker's report, which I haven't checked:** 53 new tests, the experiment and benchmark-run suites, ShellCheck and Gitleaks pass, and 87 broken guards were each caught. Semgrep found nothing but timed out on large files the branch doesn't touch. I haven't read the diff.
- **Design (my call, after an Astra review found four P0s in the first plan):** the script automates only the clean path and pauses for a person on anything else. It audits transcripts before `collect`, because a receipt is final, and never launches a run twice.
- **Left:** read the diff, open the PR with a `--full` review, rehearse without a model (cancelling under a suspended city and real factory creation are untested), then use its rehearsal mode live on Auto. Nothing is registered.

**2. Composer image for E0.** `gascity-factory-batch:composer-pilot-v2-e0`, `sha256:d13b734d1761825508a5cb68fd631619efeef56722190bf5705c1bd9431251fa`, built from `main` at `0d44332`. Every offline check so far exits 0, canaries included. The D1, D7 and D8 rehearsals were still running detached at the pause: `N/composer1/logs/checks.status` ends with `done`. A live Composer pilot has to wait for the reset.

**3. Live Auto runs of the dev tasks (exploratory): six of six passed.** One run each, on `auto-v5`'s image. All passed the gates and the oracle.

| Task | Run | Oracle | Workflow | Failed attempts |
|---|---|---|---|---|
| D2 | `run-VKBox6C9` | 38/38 | 1015 s | 0 |
| D3 | `run-gt4jrjXq` | 30/30 | 1101 s | 0 |
| D4 | `run-JEUksSzg` | 61/61 | 759 s | 0 |
| D5 | `run-TCQbGCTW` | 11/11 | 343 s | 0 |
| D6 | `run-F9pdrRwC` | 15/15 | 664 s | 1 (`red:test-output`) |
| D9 | `run-Ny2WaWem` | 34/34 | 632 s | 0 |

- **D7 and D8 have not run live.** The script stopped at its 09:30 cut-off. Before starting `N/devruns/run.sh D7 D8`, change its two time checks, and stop `auto-v5` first. Its status line prints the oracle as `null`, because it reads the wrong field: use `.verdict.passed` in `score.json`.
- **Possible ceiling:** if Composer also passes nearly everything, E0 will say `harder_tasks`. Six Auto runs don't show that, but the held-out author should know that the dev tasks may be easy.
- Every run had one or two more launches than attempts, as D1 did. Nobody has looked into why.
- These runs have no transcript audit and no evidence document yet. They must not enter a registered experiment. Their `gascity-dev-*-auto1` projects are stopped, with their volumes kept.
- `gascity-factory-auto-v5` is running again.

## Not started

- **P8, the review-to-fix round:** R1 is merged. R2 to R5 are in `docs/plans/frontier/review-fix-round.md` §6. R2 changes the reviewer's runner, so it must merge before E2 is registered.
- **Held-out set and review corpus:** start the separate session. It can use `infra/reviewer/corpus.py check --set DIR` and `benchmark/admit.py`. It also checks its plans as `stockroom-dispatch.md` §5.2 step 2 says.
- **E2's other gap:** the ledger can't remove a package found to be at fault (`infra/reviewer/README.md`).
- **Live reviewer:** no model has ever run `infra/reviewer/review.py`. Trying it on the public dev corpus with Auto would be exploratory; check first that it accepts an Auto profile.
- **E3's wiring:** `review-fix-round.md` §7, after E0 and E2.
- A `ce-compound` note could be worth it: an Astra recheck found holes in a hand-written Go tokenizer twice, and matching key names replaced it (#150).

## Merged on January 1

#147 (P8 plan), #148 (D7 and D8 rehearsals), #149 (P8 rules), #150 (practice corpus and scorer), #151 (a retry sees the failed tests). `auto-v5` runs #151 and passed a live pilot and Catalog batch K.

## Worth knowing

- **Launches on `adaptive:critical` and `adaptive:engineering` were refused** with "Not approved" when they resolved to a Codex model, three times. One `engineering` launch that resolved to Sonnet worked, and explicit `reviewer` launches on Astra work. I didn't work around it. The owner has been told about the first two.
- `. N/s3/env.sh` sets the test environment, but also overwrites `N` and changes directory. Set both again afterwards.
- `N/merge.sh <PR>` checks threads, rules and ancestry, then merges. Use it only for PRs that the agent may merge.
- Docker test jobs go through `N/lanes-dec28/docker-slot`. Semgrep can time out on a busy host; rerun it alone.
- At 100%, both Cursor pools still serve Auto. No refusal has been seen.
- 30 rehearsal volumes were deleted without a snapshot on December 31, before the rule was applied to them; the owner knows.
