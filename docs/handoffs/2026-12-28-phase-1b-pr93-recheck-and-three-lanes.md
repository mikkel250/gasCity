---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-28T16:44:27Z"
title: "Phase 1b: recheck and merge #93, then W11, H4 and W5 part 2"
summary: "#94 is merged; #93's review fixes are pushed at b9dd088 with all local checks passing and need a recheck; three finished lanes wait for it"
keywords: ["phase-1b", "slice-3", "pr-93", "w11", "h4", "w5b", "idle-timeout", "f7", "w9"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Get #93 rechecked and merged, then open the W11, H4 and W5 part 2 PRs, with the pre-W9 follow-ups in parallel"
repository: "mikkel250/gasCity"
repo_root_sha: "fa01f28bd755a86020cd1d41b15c49acd936defa688bdb835fe6ca6a1455f0cd"
branch: "docs/handoff-dec28"
head: "4909dfdf6d1017cedac0d3cb2e8c337198838fbc0ed0faa4bd662a1168c1ce4e"
worktree_path: "/Users/mikkel250/coding/gasCity-handoff-dec28"
---

# Phase 1b: #93 recheck and the three waiting lanes

Follows `2026-12-28-phase-1b-pr93-findings-and-oracle-followup.md` in this folder. `N` is the machine-local notes folder `~/.local/state/gascity/host-notes`; `N/host-progress.md` is the running log, including every ruling. Worktrees are under `~/coding/`.

## Update, 17:30 UTC (overrides what follows)

- **#93 is now `96f9f31`:** `b9dd088` plus `main` (#94). Pushed. GitHub checks and a CodeRabbit re-review were still running.
- **Astra's recheck has not happened.** The host started one and the owner had it stopped before it reported. The `reviewer` agent can't run Git, so the diff is saved at `N/slice3-fix1/fix.diff`. `openai-codex-account-2` had 0% of its five-hour limit used; the first account had 94%.
- **Two CodeRabbit threads on #93 are open.** The host confirmed both fixes in the source: dispatch follows preflight's order, and the manifest moves before `hold-submit` is released. They still need a reply and resolving.
- **Owner instruction:** sessions continue indefinitely. Don't stop or hand off because of context size. The rule is in the global `AGENTS.md`; #95 changes the project file and waits for the owner's merge.
- **`~/.pi/agent/extensions/cache-guard.ts`** now tells only the user, never the agent, that context is large. It passes a syntax check but has not been run in a session. The original is `N/cache-guard.before-notify-only.ts`. The owner said the extension may be overkill now that sessions run on Opus, but hasn't asked for it to be turned off.

## Objective

The owner's goal is Phase 1b acceptance, working unattended, then Phase 2. On December 28 the owner said to work as much as we want because quotas are essentially reset, and later that more parallel work is welcome. The session ended because its context was too large, not because anything is blocked. No subagents, containers or background jobs are running.

## State

| Work | Where | State |
|---|---|---|
| #94, oracle follow-up | merged as `855f764`, current `main` | Complete |
| #93, slice 3 | `feat/lane-b-slice-3` at `b9dd088`, `gasCity-slice3` | Fixes pushed, all 14 local checks pass. **Not rechecked, and behind `main`** |
| W5 part 2, batch canaries | `gasCity-w5b` at `8500a68` | Done on slice 3 at `2eb9aa0`. Not pushed, no PR |
| W11, replay | `gasCity-w11` at `a6e0c79` | Done on slice 3 at `2eb9aa0`, except `installed-single`. Not pushed, no PR |
| H4, Haiku profile | `gasCity-h4` at `c03490f` | Done on slice 3 at `2eb9aa0`, except `haiku-installed-full`. Not pushed, no PR |

All these worktrees are clean. `b9dd088` merges into W11, H4 and W5 part 2 without conflicts.

## #93

- **What was fixed:** 15 rulings in `N/slice3-fix1/brief.md`; results and proofs in the PR text. The fix diff is `07e1dba..b9dd088`. Statuses are in `N/slice3-fix1/logs/checks.status` and `mutants.status`; `N/slice3-fix1/checks.sh` reruns the checks.
- **Left before merge:** an update from `main` (#94 only; no conflicts and no shared files), Astra's recheck of the fix diff, handling of the CodeRabbit threads, a CodeRabbit re-review if it doesn't hold up work, and green GitHub checks. The original review found P1s, so the recheck is required. The host may merge under the temporary host merge.
- **PR text:** the host briefly replaced the description with only the review-fix section, then restored it from `N/slice3/pr.md` with that section below. CodeRabbit's generated summary was not restored.
- **Codex:** both accounts hit their five-hour limits this morning and reset about 14:30 UTC. Current usage was not checked.

Two limits are documented in #93 rather than fixed (host rulings, not the owner's):

- A worker that fails its own first attempt keeps its seat, so attempt 2 waits up to 30 minutes and the guard then holds. No attempt is lost and nothing passes falsely.
- `pilot-run wait` reports a failed run only at its timeout, because Gas City sent no `bead.closed` event for the two failed workflows examined. `status` shows the failure at once.

## The three lanes

Each needs #93's final commit merged in, affected checks rerun, then a PR and review. Each has `notes.md` and `pr.md` in its `N` folder.

- **W5 part 2 (`N/w5b`):** `scripts/final.sh` reruns everything, but has the batch image ID hardcoded, so it needs the ID of an image built from the new head.
- **W11 (`N/w11`):** `installed-single` failed twice on slice 3's launch race. That race is fixed in `14a303a`; the case passed twice with an equivalent wait in a scratch copy. `installed-full` has not been run on W11's image.
- **H4 (`N/h4`):** `haiku-installed-full` has never run on the slice 3 merge. Two owner questions are in `pr.md`: keep Composer as the planner, and keep Haiku's effort at `low`. The branch does both. The container's Claude login is unsolved.

`N/lanes-dec28/docker-slot COMMAND...` shares two Docker slots between lanes. Heavy load caused false timing failures before, and `installed-full` took 47 minutes in the last round.

## Follow-ups before W9

None is started. They were ruled separate PRs by the host. They could be built from `feat/lane-b-slice-3` while #93 is in review.

1. **Session setting.** `idle_timeout = "3m"` instead of `sleep_after_idle` in the v2 image may remove the stall and about two minutes per launch. That rests on one probe run. Exact lines, evidence and two open checks are in `N/slice3-fix1/notes.md`, "Follow-up: idle_timeout". The main unknown is whether it would end a real worker that is silent during a long step.
2. **Late `wait`** on failed workflows, in `infra/pilot-profile/v2/pilot-run`.
3. **F7 filter gap.** `batch-stage` prepare still runs clean and smudge filters named in the shared repository's config, which workers can write. The W5 part 2 canary `batch-prepare/filter-not-run` records it as open and should become closed. This changes a gate path.

W9's requirements are in `docs/plans/frontier/roadmap-phase-1b.md`, section W9.

## Traps

- **Stale rules.** `~/coding/gasCity` is on `docs/opus-host-trial`, well behind `main`, so a session started there loads an old `AGENTS.md`. The current rules are in `git show origin/main:AGENTS.md`. Untracked files there aren't this session's work.
- **"Needs attention" alerts** from workers were all long tests or planned waits.
- **Subagent launches** with only `agent`, `model` and `task` work; one with `label` and `cwd` was refused earlier.

## Also left

- **Review log:** drafts are in `N/review-log-rows.md`; #84, #88 and #93 need final outcomes. #94 has no draft yet. Its rows: a failed run (`gasCity-oracle-cr-pr94-20261228T130809`, Codex limit, 212 s) and a full Astra run on `5eeb350` (`...T143118`, 1435 s, 0/0/5/2, all fixed in `642e6b5`). CodeRabbit found 2 minors, then 1 on the second review, all fixed.
- **This branch**, `docs/handoff-dec28`, holds three handoffs and has no PR. It was planned last, with the review-log rows.
- **Quota** at 15:55 UTC: Claude 76% of the week and Fable 99%, both resetting December 30 at 01:00 Lisbon time.
- **Final report** must list host merges: #94 so far from this session.
