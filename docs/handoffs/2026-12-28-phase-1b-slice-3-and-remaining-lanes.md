---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-28T07:07:24Z"
title: "Phase 1b: slice 3 on the new ledger, then the remaining lanes"
summary: "#88 is merged and #84 waits for the owner; slice 3 needs its image rehearsals, then W11, H4 and W5 part 2 adopt the ledger and open PRs"
keywords: ["phase-1b", "slice-3", "ledger", "pilot-batch", "w11", "h4", "w5b", "canaries", "benchmark-oracle"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Run slice 3's remaining checks, open its PR, then bring W11, H4 and W5 part 2 onto it"
repository: "mikkel250/gasCity"
repo_root_sha: "fa01f28bd755a86020cd1d41b15c49acd936defa688bdb835fe6ca6a1455f0cd"
branch: "docs/handoff-dec28"
head: "21951f6ce0c12d70ebf59ad12202ba285668569b3b2c905635f5ba677be4dcf8"
worktree_path: "/Users/mikkel250/coding/gasCity-handoff-dec28"
---

# Phase 1b: slice 3 and the remaining lanes

Follows `2026-12-27-phase-1b-slice-2-ledger-and-open-lanes.md`. `N` is the machine-local notes folder `~/.local/state/gascity/host-notes`; `N/host-progress.md` is the running log.

## Objective

The owner's goal is Phase 1b acceptance, working unattended, then Phase 2. The session was handed off because its context was full, not because anything is blocked. No subagents, test runs or containers of this session were left running.

## State

| Lane | Branch, worktree | State |
|---|---|---|
| #88, slice 2 | merged as `21951f6` | Complete |
| #84, benchmark oracle | `feat/phase-2-p2` at `9190966`, `gasCity-p2-p2` | Ready. GitHub is green and it contains current `main`. **The owner merges it.** |
| Slice 3, live wiring | `feat/lane-b-slice-3` at `084eb5d`, `gasCity-slice3` | Code complete, `main` merged, pushed, no PR. Image rehearsals not run |
| W11, replay | `gasCity-w11` at `2bcabdb` | Security scan passes. Seeds must adopt the new ledger |
| H4, Haiku profile | `feat/haiku-h4-profile` at `b9f7841`, `gasCity-h4` | Its own checks pass. Needs slice 3 merged in |
| W5 part 2, batch canaries | `test/gate-canaries-batch` at `30d9153`, `gasCity-w5b` | Its own checks pass. Needs slice 3 merged in |

All these worktrees are clean. Any merge to `main` before #84 makes #84 stale again.

## What each lane still needs

**Slice 3.** On `084eb5d`, `batch-stage/run` and 33 unit tests pass. No image has been built from this code.
- `N/slice3/logs/ledger-rest.sh` runs everything left: build, `start-city`, `pilot-run-v2-*`, `installed-single`, security scan, `installed-full`. It runs detached and writes `ledger-rest.status` beside it. The damage cases in `installed-full` have never run.
- `pilot-batch` now loads the installed `batch-stage`, so both apply the same ledger rules. This moved code inside `batch-stage` into `read_records` without a behaviour change. Reasons are in the last section of `N/slice3/notes.md`.
- Then the PR. Its text is `N/slice3/pr.md`. It changes a gate contract, so it takes `review-pr --full`; with Claude as author, the adversarial pass must be Astra.
- A damaged earlier run of the same plan now blocks `prepare`, even with `--trial`, until its directory is moved away. The worker chose this and recommends keeping it; the host has not objected or ruled on it.

**W11.** It copies the source run's verdicts under the old identity, which `batch-stage` refuses. "W11 must change its seeds" in `N/slice2-ledger/pr.md` gives the required record sequence. The PR text is unfinished.

**W5 part 2.** The forged-green case is recorded as open (F1) for one exact `verification.sh` hash. Slice 3 fixes it, so after the merge it must be marked closed and the canaries rerun. Tests that edit the ledger need the chain rebuilt (`sealed` in `infra/tests/batch-stage/test_batch_stage.py`).

**H4.** After slice 3 is merged in, the two full rehearsals need a rerun. Open questions for the owner at PR review, neither urgent: should Composer stay as planner in the Haiku profile, and should Haiku's effort be fixed at `low`? The branch does both. Passing the Claude login into the container is unsolved, and H6 needs it.

**Housekeeping.** Review-log rows are drafted in `N/review-log-rows.md` and need the final outcomes for #84 and #88. That docs PR was planned last, so it doesn't make open PRs stale.

## Known gaps in finished work

- **#88:** all 14 native cases passed on `b6d9756`. The merged head `90949a1` differs by one file mode (0666 to 0600, already the effect of its umask); the offline suite, two native cases and the scan were rerun on it. Astra has not seen its last fix (`b6d9756`), which follows Astra's proposal. The PR text lists what was declined.
- **#84:** the full chain passed on `5b1704c`. `9190966` adds only the `main` merge, with oracle files unchanged; the non-Docker oracle tests and GitHub checks were rerun on it. Commit `7ea12a9` was read by the host but not independently reviewed. One round 5 mutation is missed because two later checks cover the same fault. `test_counts_do_not_reveal_which_case_failed` failed once in a stopped run, cause unknown, and has passed since.

## Owner decisions from this session

- Opus plans at xhigh (plan file only) and implements at High at most. Fable does architecture and second or third opinions at High. Astra leads reviews. This is in `AGENTS.md` through #91 and in `~/.pi/agent`. A new session loads the `plan` and `architecture` profiles, which have not been launched yet.
- The owner holds Fable resets and wants to be told when one is worth using. The host's suggested test was a real need plus at least three or four days left in the week.
- The owner doesn't want a message for each subagent ping.
- The owner said to push harder while five-hour usage is light.

At 07:20 on December 28, Claude was at 2% of five hours and 73% of the week, and Fable at 99%; both weeks reset December 30 at 01:00 Lisbon time. Codex was last read at 0%, before several Astra checks.

## Traps

- **Hung workers.** A worker blocked in one long `bash` call can't receive messages. Twice a test opened a FIFO under the old reader and hung, for 163 and 48 minutes. Repeated "tool open" alerts for one command deserve a look at its process.
- **Docker load.** Six Docker lanes at once caused false timing failures. Two or three were fine.
- **Main checkout.** `~/coding/gasCity` is on `docs/opus-host-trial`, already merged and behind, with untracked `.pi/` files that aren't this session's work.
