---
artifact_contract: "ce-handoff/v1"
created_at: "2027-01-01T08:00:00Z"
title: "Phase 2: build and rehearse on Auto until the Cursor reset, then run E0 to E4"
summary: "Owner approved Phase 2 on January 1, 2027. E0's run loop is half built, three owner-merge PRs are open, Composer image checks and live Auto runs of the dev tasks run detached."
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
| [#155](https://github.com/mikkel250/gasCity/pull/155) a failed review as its own outcome | Based on #154. Reviewed, findings open (below). **Owner must confirm** counting failed reviews in E4 |
| [#152](https://github.com/mikkel250/gasCity/pull/152) zizmor bump | Dependabot, ordinary. Not looked at |

**Findings on #155, all valid in my view, none fixed yet** (`~/.local/state/pi-reviews/gasCity-e2-pr155-20270101T074856/`, worktree `../gasCity-e2`). The P1 means an Astra recheck after the fix, and the review-log row is still missing.

1. **P1:** the ledger has one `cursor` pool, one cap and one combined reading, so it can't enforce 40 and 10 points separately. Split the pools in registrations and snapshots, and refuse E4 without both readings. This may fit better in a PR of its own; then say in `phase-2-design.md` §8 that it is not enforced yet.
2. **P2:** in E4, Composer's failed reviews can excuse the alternative's false alarms. Require both margins: false alarms alone, and false alarms plus failed reviews.
3. **P2:** a timeout before the reviewer's first stream event is charged to the reviewer. It needs proof of delivery, such as the reported model; otherwise a person decides.
4. **P2:** E0 goes on dispatching after a pool reads 100. Stop at the first such reading.
5. **P3:** test a pool that fills during E0, such as 98 to 100.

Also waiting for the owner: [Catalog PR #1](https://github.com/mikkel250/gascity-catalog-pilot/pull/1).

## In progress

**1. E0's run loop.** Worktree `../gasCity-e0`, branch `docs/e0-registration`, not pushed. A Sonnet worker (run `2539a534`) is building `infra/operator/experiment-run` and its tests, and revising `docs/plans/frontier/e0-run.md`. Progress is in `N/e0/notes.md`; the last commit message says whether it is tested.

- My design, after an Astra review found four P0s in the first plan: the script automates only the clean path and pauses for a person on anything else. Audit transcripts before `collect`, because a receipt is final. One durable record per slot and retry, and a launch marker; never launch twice. The review is `1190cae2-1424-43ce-979c-76181dc75aee_reviewer_output.md` in `~/.pi/agent/sessions/--Users-mikkel250-coding-gasCity--/subagent-artifacts/`.
- It was redirected mid-way from Auto to Composer: nothing may hard-code a profile, image or date. It also gets a rehearsal mode for Auto.
- Left: finish and test it, PR with a `--full` review, a rehearsal without a model (cancelling a run while the city is suspended is untested), then live Auto rehearsals with the script.

**2. Composer image for E0.** `gascity-factory-batch:composer-pilot-v2-e0`, `sha256:d13b734d1761825508a5cb68fd631619efeef56722190bf5705c1bd9431251fa`, built from `main` at `0d44332`. Offline checks run detached: `N/composer1/logs/checks.status` ends with `done`, and every line should say `exit=0`. They include the canaries and the D1, D7 and D8 rehearsals. A live Composer pilot has to wait for the reset.

**3. Live Auto runs of the dev tasks (exploratory).** `N/devruns/run.sh` runs D4, D5, D2, D9, D6, D3, D7, D8 one at a time, each in a fresh `gascity-dev-*-auto1` project on `auto-v5`'s image. Results: `N/devruns/status`, details in `N/devruns/D*/`. It stops at the first unclean result and starts no task after 09:30 local. Not reviewed code, and its records must not enter a registered experiment.

- `gascity-factory-auto-v5` was stopped so that one factory uses Cursor at a time. Start it again when the runs are over: `docker start gascity-factory-auto-v5-city-1`.
- If a run stops on a guard hold, keep the project and read `guard.json`. Snapshot before deleting any volume.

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
