---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-25T00:29:38Z"
title: "Faster roadmap kickoff on Opus"
summary: "Owner approved the Haiku factory profile, G1 to G8 and Opus sessions. Start H1, H5 and W2; #58 and #60 wait for Astra."
keywords: ["phase-1b", "haiku", "guardrails", "restart", "W2", "opus"]
cwd: "/Users/mikkel250/coding/gasCity"
branch: "main"
resume_focus: "Take the factory to Phase 1b acceptance, starting with H1, H5 and W2"
---

## Goal and authority

The owner wants the whole roadmap finished as fast as the included subscriptions allow, with Cursor limits not stopping it. On December 25 the owner approved the [Haiku contingency plan](../plans/2026-12-25-haiku-contingency.md) in full: the Haiku profile, G1 to G8. The owner said they are "pretty sure" they will upgrade Claude to the $100 plan; don't assume it has happened.

[The queue](../plans/frontier/README.md) decides order. The owner answered its decisions 1 to 4 yes in earlier sessions.

**The rule changes are in [PR #65](https://github.com/mikkel250/gasCity/pull/65) and take effect only when the owner merges it.** Until then the current `AGENTS.md` applies: no host merges of gate, guard or profile PRs, and no reduced review. Building and opening PRs can start now.

## State at 00:30 on December 25

| Item | State | Next |
|---|---|---|
| #65, rules | Open, **owner merge**. Includes #63 | Owner |
| #58, W1 | Head `1272854c`. Fixes pushed, checks green. Both families wrote parts | Astra review of the final head after the Codex reset |
| #60, slice 1 (guard) | Head `a49d99aa`. Fixes pushed, checks green. Both families wrote parts | Same |
| #61, slice 0 | Head `7ab56ab7`, ordinary. Checks green. P6 refusal recovery is unqualified | Qualify P6 or adopt the design's fallback **before #60 merges**; reconcile review findings and the PR description |
| #59, W5 part 1 | Head `2c3411d7`, ordinary, written by Opus. Checks green | Confirm the five P2s from the December 23 Astra review are fixed, then recheck. Whichever of #58 and #59 merges second moves cases F5 and F11 to closed |
| H1, H5 | Not started, no dependencies | Start |
| Item 6, W2 | Not started; branch from #58's head | Start |
| G8 restart script | Not started; needs #60 and item 8 to finish | Draft and test against a fake guard if a lane is free |

The state rows for #58 and #60 come from another Pi session's final report at 00:06 (session `01a2a7b7`); GitHub confirms the heads and checks, but its test claims were not rerun. Recheck heads before acting. The older handoffs' notes about unpushed slice 1 work are out of date: both worktrees are clean.

## Quota at 00:30

| Provider | State |
|---|---|
| Claude | 5-hour 27%, resets 03:40 Friday. Weekly 44%, resets Wednesday December 30, 01:00 |
| Codex | Both accounts at 100% of the week; reset Saturday December 26 at 22:25 (account 2) and 23:03 (account 1) |
| Cursor | 94%, 84% and 80% of three allowances. Keep it for the factory: `review-pr --skip grok` |

Read Claude's percentages and reset times from the `rate_limit_event` line of `claude -p 'Reply OK' --model claude-haiku-5-5 --output-format stream-json --verbose`, with `ANTHROPIC_API_KEY` unset.

## Things that will trip you up

- **Reviews of Claude-written code:** pass `--author-family claude` to `review-pr`, which selects Astra. The default reviewer is still Claude.
- **Code handoff on an Opus session:** `adaptive:engineering` runs in the session itself. To use Sonnet, launch `worker` with `pi-claude-cli/claude-sonnet-5-6:high`. An unnamed `worker` runs on the session model.
- **GitHub:** the active account `mikkel250-alt` is read-only here. Use `GH_TOKEN=$(gh auth token -u mikkel250)` per command. Don't switch accounts or print the token.
- **Main checkout:** it is on `docs/phase-1b-review-log` with an uncommitted review-log change and two untracked handoffs from other sessions. Leave them, or commit them separately with an accurate message. That log still lacks rows for the latest #58 and #60 rounds. Work in new worktrees from `origin/main`.
- **H1 leads:** the local image `gascity-pilot-rehearsal-city:latest` has `gc` 1.5.1 and no `claude`. `infra/security-audit/run-audit` shows a pinned Claude Code with `CLAUDE_CODE_OAUTH_TOKEN` passed by name. `infra/pilot-profile/validate-profile.py`, `cursor-guard`, `infra/pilot-telemetry` and the Compose health check all assume Cursor.
- **One-shot usage is verified, interactive is not.** `claude -p` reports tokens, cost and limits. Whether interactive factory workers leave the same data is H1's question.

## Needed from the owner

1. Merge #65.
2. Run `claude setup-token` when H2 is ready.
3. Close the other Pi sessions in this checkout, so only one session coordinates.
