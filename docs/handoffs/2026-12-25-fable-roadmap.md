---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-25T03:04:06Z"
title: "Phase 1b roadmap: handoff to a Fable session"
summary: "H1, H5, W5 part 1 and slice 0 merged. W2 is in PR #69 reviewed, with 2 P1 and 16 P2 findings to triage and fix. Slice 2, W4, W7, W8 and H2 to H4 come next."
keywords: ["phase-1b", "fable", "W2", "bead-judge", "slice-2", "haiku", "needs-cross-review"]
cwd: "/Users/mikkel250/coding/gasCity"
branch: "main"
resume_focus: "Land W2 (#69), then run the queue to Phase 1b acceptance and into Phase 2"
---

## Goal and authority

The owner wants the factory at Phase 1b acceptance as fast as the included subscriptions allow, then Phase 2. They asked for no check-ins, and one list when their merges or logins are all that blocks the work.

Read first, from up-to-date `main`:

1. `AGENTS.md`: the temporary host merge and the cross-family review pause (PRs #65 and #67, both merged by the owner).
2. [The queue](../plans/frontier/README.md): order, dependencies and Status.
3. [Haiku contingency plan](../plans/2026-12-25-haiku-contingency.md): approved in full, H1 to H6 and G1 to G8.

This replaces the [kickoff handoff](2026-12-25-faster-roadmap-kickoff.md). Its "Things that will trip you up" section still applies, except the review-family and Claude quota notes.

**Owner decisions this session:** they merged #58 and #60 themselves without waiting for Astra. They waived the full-depth review for simple PRs in this session only, to speed up this handoff. W2 did not get that waiver, by my choice, because it is a gate.

## State

| Work | State |
|---|---|
| Slice 0 (#61), W5 part 1 (#59), H1 (#68), H5 (#66) | Merged |
| W1 (#58), slice 1 guard (#60), rules (#65, #67) | Merged by the owner |
| **W2, bead judge ([#69](https://github.com/mikkel250/gasCity/pull/69))** | Open at `9e48ef0d`, worktree `gasCity-w2`. Built, tested and fully reviewed; findings not fixed |
| Everything else | Not started. No worker is running |

### W2: what remains

- **The full review is done and its findings are not fixed.** Opus gave 1 P1, 14 P2 and 6 P3; CodeRabbit gave 1 major and 2 minor. I have not checked them against the source. Details and reproductions: `~/.local/state/pi-reviews/gasCity-w2-pr69-20261225T023828/` (machine-local; `summary.json`, `frontier.out`, `coderabbit.out`). It reviewed `ae0efcfb`; the head has only taken merges since.
- The two at P1 level:
  - `judge.py:395` (Opus): a hanging implementation is called an infrastructure failure when the test prints "signal: killed". That holds the city and gives the worker no retry.
  - `gosource.go:142` (CodeRabbit): red accepts a test that always fails when its loop data comes from a `var` declaration.
- The P2s fall into four groups: false passes (duplicate events, source-text tests, incompatible signatures, reading stdin), single timeouts blamed on the commit, rules with no test that would notice their removal, and no total deadline.
- P1 fixes need one focused recheck.
- It may merge under the host-merge exception once P0 to P2 findings are fixed. Label it `needs-cross-review`, and mark item 6 merged in Status.
- **Contract for slice 2 and A2:** green takes both `--parent` (the commit the bead starts from) and `--test-commit` (the accepted red commit). Lane B's ledger uses the red commit as green's parent, so slice 2 must pass both. Exit 0 is pass, 10 is quality failure, anything else is infrastructure.

## What is unblocked

- **After W2:** slice 2 (item 8), which is the critical path, and A2 (item 11, owner merge). Both can branch from #69 before it merges.
- **Now:** W4 (item 10), W7 (item 9, owner merge), W8 (item 13), H3 (guard for either CLI) and H2 (owner merge, credential). H4 can start; its final wiring waits for slice 3.
- **P6** needs a lane too: recovery after a refused launch was inconclusive with a stand-in guard. Test it with the merged guard, or adopt the design's fallback, before slice 3 installs it. Tool: `infra/tests/catalog-batch/lane-b-probes`, case `p6-refuse`.
- G8, the restart script, can be drafted against a fake guard; finishing it needs slice 2.

My suggestion for the first three lanes: slice 2 (critical), W4 and H3.

## Learned this session

- **Live factory accepts a forged `green.json`.** Image `fa60fe64…` has no `verify_green_gate`; the checkout does. It is recorded as an open canary case and closes when W9 installs a new image.
- **A gate-image build step fails.** Building the `gate-paths` layer against the current checkout stopped at its hash check. Nobody has investigated. W9 needs that build.
- **H1 for H2 to H4:** Gas City runs a wrapped Claude worker on `claude-haiku-5-5`, proven only with a fake CLI. Drained workers sometimes stay up for over two minutes. The built-in provider defaults to `effort = max`, and `validate-profile.py:85` rejects every Claude profile. The next check is the pinned real CLI under Gas City with no network, which needs no model call. See the [probe note](../evidence/2026-12-25-haiku-h1-provider-probe.md).
- **G8 needs its own quota handling.** `quota-snapshot --provider claude` gives no snapshot if an exhausted window makes its call fail.
- **Gate canaries** need `infra/planner/requirements.txt` installed; system `python3` lacks it.
- **Subagents:** `adaptive:*` launches are refused if you add `cwd` or `label`. Put the worktree path in the task. Long Docker test runs trigger "needs attention" notices that are not hangs.
- **The owner uses GitHub's "Update branch" button**, so fetch before pushing to an open PR. README Status rows conflict on nearly every merge.
- A failed `scan (selftest)` on #59 was a Docker Hub login error; rerunning the job fixed it.

## Quota at 03:03 UTC, December 25

Claude: 28% of the 5-hour window (resets 06:40) and 2% of the week (resets December 30, 01:00). The weekly figure was 44% earlier, so the larger plan is probably active; the owner hasn't said so. Codex resets December 26 at 22:25 and 23:03. Cursor is reserved for the factory, so use `review-pr --skip grok`. The GitHub CodeRabbit app ran out of free reviews around 02:00; the CLI still worked.

**After the Codex reset:** Astra reviews the PRs labelled `needs-cross-review` (#59, #66, #68). #58 and #60 also reached `main` without Astra reviewing their final heads; I recommend including them, starting with the guard. Valid P0 to P2 findings must be fixed before the live batch (item 17).

## Needed from the owner

Nothing now. Later: `claude setup-token` when H2 is ready, and merges of H2, W7, A2 and W9's Compose snapshot change.
