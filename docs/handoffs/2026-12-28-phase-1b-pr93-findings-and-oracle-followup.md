---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-28T10:25:25Z"
title: "Phase 1b: PR #93 review findings and the oracle follow-up"
summary: "Slice 3 is open as #93 with untriaged P1 findings; the #84 follow-up is committed but its Docker tests have unexplained failures"
keywords: ["phase-1b", "slice-3", "pr-93", "pr-84", "oracle", "review-loop", "w11", "h4", "w5b"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Triage and fix #93's review findings, settle the oracle follow-up's Docker failures, then bring W11, H4 and W5 part 2 onto slice 3"
repository: "mikkel250/gasCity"
repo_root_sha: "fa01f28bd755a86020cd1d41b15c49acd936defa688bdb835fe6ca6a1455f0cd"
branch: "docs/handoff-dec28"
head: "e122210519fe2adc4ed4f70b29660912b016048e772ff8f11d9a9bf505f95587"
worktree_path: "/Users/mikkel250/coding/gasCity-handoff-dec28"
---

# Phase 1b: #93 findings and the oracle follow-up

Follows `2026-12-28-phase-1b-slice-3-and-remaining-lanes.md` in this folder, which still describes what W11, H4 and W5 part 2 need. `N` is the machine-local notes folder `~/.local/state/gascity/host-notes`; `N/host-progress.md` is the running log. Worktrees are under `~/coding/`.

## Objective

The owner's goal is Phase 1b acceptance, working unattended, then Phase 2. The session ended because its context was large and the owner was moving, and perhaps shutting down, the computer. At 10:24 UTC no subagents or containers were running.

## State

| Work | Where | State |
|---|---|---|
| #84, benchmark oracle | merged as `5d3d5e3` | Complete, with three valid CodeRabbit findings deferred to the follow-up |
| #92, agent rules | merged by the owner as `7faf5fa`, current `main` | Complete |
| Slice 3, #93 | `feat/lane-b-slice-3` at `07e1dba`, `gasCity-slice3` | Open, GitHub green. **Not ready:** review findings not triaged |
| #84 follow-up | `fix/oracle-coderabbit` at `52dd321`, `gasCity-oracle-cr` | Committed and pushed, no PR. **Docker tests not passed** |
| W11, H4, W5 part 2 | `gasCity-w11`, `gasCity-h4`, `gasCity-w5b` | Untouched this session. They wait for slice 3 |

All these worktrees are clean. #93 and the follow-up both lack #92, a docs-only change, so both need `main` before merging.

## #93

Every check passed on `07e1dba`: the image build, the `pilot-run-v2-*` and `start-city` tests, `installed-single`, `installed-full` with its damage cases, the security scan and 33 unit tests. `batch-stage/run` passed on `084eb5d`, before the merge of #84. `N/slice3/logs/ledger-rest.sh` reruns the image checks; `installed-full` alone took about 37 minutes.

The full review is in `~/.local/state/pi-reviews/gasCity-slice3-pr93-20261228T092259/`: `summary.json`, then `frontier.out` (Astra, led), `adversarial.out` (Opus) and `grok.out`. CodeRabbit's review is on the PR. **No finding has been checked against the source.** Where reviewers overlap:

- **An exhausted plan can run again without `--trial`** (two Astra P1s, two Opus P2s, one Grok P1). Two routes: a final attempt that leaves no verdict (`pilot-batch:87`), and a second run prepared before the first is exhausted (`pilot-run:96`, `202`).
- **Beads are dispatched in the plan's stored order**, not preflight's dependency order (Grok P1, CodeRabbit major; `pilot-run:107`).
- **`installed-full` can miss its manifest fault**, because the worker is released before the manifest moves (Astra P2, CodeRabbit major; `lane-b-batch:670`).
- **A timed-out `verify` can leave judge tools running** (Astra and Grok P2; `pilot-batch:135`).

Grok's P0, that `wait` and `verify` trust a plan and snapshot workers can write, overlaps the limits stated in the PR text (decision 4 and "One set of ledger rules"). It still needs a ruling. The remaining findings are in `summary.json`.

The host kept the rule that a damaged earlier run blocks `prepare`, even with `--trial`. The owner was told of it and didn't comment.

## #84 follow-up

`N/oracle-cr/notes.md` has the changes, the time budget and the exact command to rerun. In short, `repro` now stops before its caller's 300 s kill, the host sandbox keeps to the task's deadline, and the READMEs describe cleanup time correctly.

Passed on `52dd321`: reviewer, admission, the oracle tests without Docker, the Catalog oracle with Docker, the security scan and the real `repro` Docker test.

The Docker run of `test_bench_oracle.py` was stopped before it finished, with several `CaseContainers` subtests already failing (`N/oracle-cr/bench-docker.log`). The worker suspects host load, because those tests use 1 s limits, didn't change, and pass without Docker. That is unproven: tracebacks print only at the end of a run, so none were kept. The host planned a rerun on a quiet machine before opening the PR.

## Owner decisions from this session

These are in `AGENTS.md` on `main` through #92:

- Valid CodeRabbit findings are fixed in the same PR before it merges. After a major, the frontier review checks the fixes; another CodeRabbit review is requested if it won't hold up work.
- The host merges oracle PRs itself once the review, fix, recheck loop leaves no P1 or above.
- Fixes go to subagents by default, to keep the session's context small.

The host's own additions, merged by the owner in #92: valid P2s are fixed too, and changes to who can read held-out suites stay with the owner.

The owner asked for no new subagents before the computer move. That pause was for the move only.

## Traps

- **Stale rules in the main checkout.** `~/coding/gasCity` is on `docs/opus-host-trial`, well behind `main`, so a session started there loads an old `AGENTS.md` without #91 or #92. The current rules are in `git show origin/main:AGENTS.md`. The checkout also holds untracked files that aren't this session's work.
- **Subagent launches.** An `adaptive:` launch with `label` and `cwd` set was refused. The same launch with only `agent`, `model` and `task` worked.
- **"Tool open" alerts.** The worker's alerts were all long test waits, not hangs.
- **After a shutdown** Docker Desktop has to be running before any rehearsal.

## Also left

- Review-log rows: drafts are in `N/review-log-rows.md`. #84, #88 and #93 need their final outcomes. This docs PR was planned last.
- Cursor's included pools were last read at about 95% and 85%. `--skip grok` was passed for #93, but Grok ran anyway.
- Quota was last read at 08:36 UTC: Claude 73% of the week and Fable 99%, both resetting December 30 at 01:00 Lisbon time.
