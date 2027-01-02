---
artifact_contract: "ce-handoff/v1"
created_at: "2027-01-02T08:30:49Z"
title: "Run to the limits and restart, then Codex, then TOML"
summary: "The factory now merges its own PRs, proven live. Next: pause at a provider's limit and resume by itself, with a spec queue; then the Codex route; then the TOML project."
keywords: ["limits", "restart", "queue", "launchd", "codex", "luna", "toml", "merge", "factory-run"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Build slice 1 of the limits design (pause, wake, queue), then the Codex route, then TOML"
repository: "mikkel250/gasCity"
repo_root_sha: "fa01f28bd755a86020cd1d41b15c49acd936defa688bdb835fe6ca6a1455f0cd"
branch: "docs/handoff-jan2b"
worktree_path: "/Users/mikkel250/coding/gasCity-handoff-jan2b"
---

# Run to the limits, then Codex, then TOML

This continues [the earlier January 2 handoff](2027-01-02-codex-and-first-projects.md). That one still holds for the TOML and Markdown projects, the post, the Codex login questions and the traps. **Where the two differ, this one is right:** merging is no longer manual, and Haiku is no longer a default choice.

`N` is `~/.local/state/gascity/host-notes`, machine-local. `N/host-progress.md` is the running log. Nothing was running when this was written.

## What the owner decided since then

His words are in `N/build/owner-direction.md`, items 10 to 15.

- **The factory merges its own PRs,** because waiting for him at every step defeats the purpose and a merge can be reverted.
- **Use every subscription to its limit,** wait for the reset and carry on, ideally through a reboot. His lever is which subscriptions he pays for; that should only change the speed. Item 14 is the full picture and worth reading.
- **Reuse what exists** for the restart: the rule in the Pi Claude connector and `restart-after-rate-limit.py`.
- **His two Codex Plus accounts are the test bed** for falling back from one subscription to the next. He had seen OpenAI's wording about circumventing rate limits before he said so.
- **Claude is kept for orchestration.** Haiku factory runs only when he says so.
- **A reserve for each subscription:** 85% of the week while he shares it, 100% for one bought only for the factory.
- **Practice PRs #2 to #6 stay unmerged.** They were for practice.

## Where things stand

**Done: merging.** [#166](https://github.com/mikkel250/gasCity/pull/166) is merged (`main` at `85e9433`). `factory-run ... --merge` opens the PR, merges it and updates the bot's fork. Proven live on D1: [practice PR #1](https://github.com/mikkel250/gascity-stockroom-pilot/pull/1) is merged, and both copies of `main` are at `4c165cd`. The factory accepts that commit as a starting point, but no run has started from it. The rule is charter section 4.1 item 7. `docs/RUN_THE_FACTORY.md` covers use.

**Designed, not built: limits.** `N/build/limits-design.md`. Its last section has the changes accepted after Astra's review and overrides the rest. The order:
1. **Pause, wake and queue.** A refusal saves the run with a resume time and exits. `factory-run tick`, started by launchd every 5 minutes, resumes what is due and runs the next spec in the queue. Host code only, no image rebuild. An interrupted batch is redone.
2. **Continue a batch** in the same container after a limit or a reboot.
3. **Fall back between the two Codex accounts.** Needs the Codex route.

**Planned, not built: Codex.** `N/build/codex-plan.md` (last section first) and branch `feat/factory-codex`, which has no commits of its own. The plan predates the limits design. Its rule of one account per run has to allow a later account switch at a limit, and its early 5-hour stops no longer match what he wants.

## Which model can run now

Cursor's pools are at 100% until January 6, about 20:20 UTC; Auto refused calls on January 1. Claude needs his go-ahead. So nothing can run the factory by default until Codex works or Cursor resets. Slice 1 can be built and tested offline meanwhile. A refused Auto call would be a real limit to test it on, if Cursor still refuses.

## Open questions for the owner

Asked on January 2, not yet answered:
1. Should both Codex accounts count as shared, stopping at 85% of the week, with the full 5-hour window used? Recommended: yes, because Pi's helpers use them.
2. May the factory restart after limits as often as needed, asking him after two restarts in a row without progress? Today the rule is two per task. Recommended: yes.
3. May Docker Desktop start when he logs in? Recovery from a reboot needs it.

Also open: he still has to decide whether to sign in to Codex after seeing OpenAI's advice on automation (earlier handoff), and the switch between subscriptions needs a change to charter item 10.

## Unknowns that matter

- Nobody has seen what a building worker does when it hits a limit in the middle of a task. Slice 1 should record it.
- No run has used `new --spec ... --merge` from start to finish.
- His estimates of months, days or hours per plan can't be checked until a few runs have measured how much of each plan one spec uses.

## Rules until January 4, 00:00 UTC

One review per PR; fix only what could leak credentials, spend money, lose data or let bad code through, and log the rest. The session may merge factory-building PRs. The factory's own PRs are merged only by `factory-run --merge`. After that time, restart, account-switching and profile changes are owner-merge again.
