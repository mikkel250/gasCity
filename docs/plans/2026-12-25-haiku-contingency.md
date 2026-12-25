# Haiku contingency and faster roadmap

**Date:** December 25, 2026 · **Status:** proposed; nothing here is in force until the owner answers [Decisions](#decisions)

**Goal:** Cursor limits must not stop roadmap work, and the rest of the roadmap should fit the owner's included subscriptions, mainly the planned $100 Claude plan. [The work queue](frontier/README.md) still decides order and dependencies.

## What limits us now

| Limit | State on December 25 | Effect |
|---|---|---|
| Unfinished code | PRs #58 to #61 are open; items 6, 8, 14 and 15 follow | **The current bottleneck.** The first live factory work is item 16, the batch is item 17 |
| Codex | Both accounts at 100% of the week; reset about December 26, 23:00 | Reviews of Claude-written code wait |
| Cursor | 94%, 84% and 80% of three allowances; the first two reset January 6, the third about December 27 | Would stop the batch if it were ready today |
| Claude | 44% of the week on the current plan; reset about December 30 | Shared by the Opus session, its subagents, reviews and any Haiku workers |

Haiku therefore needs to be ready by item 16. It must not delay items 4 to 15.

## Part 1: Haiku factory profile

`haiku-pilot-v1` runs every worker role on pinned `claude-haiku-5-5` through Claude Code, on the Claude subscription. `composer-pilot-v1` stays the baseline.

### Switching rules

1. The host may start **new** runs on Haiku when Cursor reports a quota error, or when a Cursor allowance that Composer uses is at 95% or more.
2. Never switch inside a run. A stopped Composer run stays recorded as blocked; its work starts again as a new run with its own ID.
3. A batch uses one profile from start to finish. Results from two profiles are never pooled.
4. Switch back for the next batch after Cursor resets.
5. Haiku quota errors pause dispatch. There is no third fallback and no move to a larger model.
6. Pause Haiku dispatch when Claude reaches 75% of the weekly limit, so the host session can keep working. Paid overage stays off.

### Work

| Step | Work | Depends on | Merge |
|---|---|---|---|
| H1 | Offline probe: does Gas City 1.5.1 have a usable Claude provider, does `gc` accept it with a wrapper command, and does an interactive worker leave per-session token records? Fake CLI, no model calls | – | Ordinary |
| H2 | Pin Claude Code in the factory image. Pass the login as `CLAUDE_CODE_OAUTH_TOKEN` by name, never in Git, logs or manifests; unset API-key variables | H1 | **Owner** (credential) |
| H3 | Make the guard handle either CLI with the same hold, time limit and suspend behavior. Extend its offline suites to both | H1, PR #60 merged | **Owner** (guard) |
| H4 | Add the profile, and let the validator accept exactly these two provider and model pairs. Record the profile name and hash as today | H1, slice 3 (item 14) for final wiring | **Owner** (profile schema) |
| H5 | Telemetry: tokens and API-equivalent cost per run; 5-hour and weekly percentages before and after each batch. Mark missing data unavailable, never zero | H1 | Ordinary |
| H6 | Qualify: offline rehearsals on both profiles, then one live `help` pilot on Haiku | H2 to H5, item 16 | Evidence only |

H1 and H5 can start now. H3 waits for PR #60 because both edit the guard.

**If H1 fails** because interactive workers record no usage, use account percentages per batch, as for Cursor. If Gas City can't run Claude interactively, stop and choose between one-shot workers and dropping the profile. Don't build a second dispatcher.

**Login risk:** workers in the container can read the Claude token, as they can already read the Cursor login. That is acceptable under the charter's trusted-repository model. Use a separate token that can be revoked by itself.

### Measurement

- `claude -p --output-format stream-json` was checked on December 25. It reports tokens, API-equivalent cost and both limit percentages. Interactive mode is unchecked.
- A percentage of a Claude week and a percentage of a Cursor month are not comparable. Compare profiles on accepted beads, first-pass success, attempts and time. Report quota separately.
- During a measured Haiku batch, no other Claude use: the host session waits or runs on Codex.

## Part 2: Guardrail changes

### Loosen

| # | Rule now | Change | Risk accepted |
|---|---|---|---|
| G1 | Phase 1b: no second provider. Invariant 10: no fallback on quota errors | Allow the Haiku profile under the switching rules above | Two profiles to maintain |
| G2 | Phase 1b exit gate 3 implies a Composer batch | Accept a complete batch on either profile, with quota in that provider's units | The Composer baseline may come later |
| G3 | The owner merges every gate, guard and profile PR; invariant 8 requires human review | Until Phase 1b acceptance, the host may merge gate, guard and profile PRs after a full review by the other model family, no open P0 to P2 findings, and passing canaries. The owner gets a list of them | A gate bug both models miss gets in. The factory has no production use, and a revert is cheap |
| G4 | Every PR's final review needs a different model family | When that family is out of quota, an ordinary PR may merge on a fresh Opus review plus CodeRabbit. G3 PRs still wait | Shared blind spots on lower-risk code |
| G5 | Fix every valid finding, whatever its severity | Fix P0 to P2. Fix a P3 only if it takes a few lines; otherwise log it | Small defects accumulate |
| G6 | Phases 2 and 3 run a broad set of comparisons | Run only comparisons that can change a default. Start with five paired tasks, once each, and repeat only when the result is unclear | Weaker evidence: small samples show large differences only |
| G7 | Phase 4 includes optional OS sandboxing and an attempt-budget classifier | Drop both unless untrusted repositories are admitted | None for trusted repositories |

G3 ends at Phase 1b acceptance unless the owner renews it.

### Keep

These protect against losses that a revert can't undo, or they are what makes a result mean anything:

- No paid overage, metered route or unapproved provider.
- Credentials, worker isolation, oracle access and the agents' operating rules stay owner-merge.
- Tests come before implementation, and workers can't edit them.
- Hidden oracles and publishing credentials stay outside the worker container.
- The factory stops at an open PR, and the owner merges factory output.
- Security scans stay on, and a verified snapshot precedes destructive volume changes.

## Part 3: Order of work

1. **Until Codex resets:** Opus writes new work: H1, H5, and item 6 (W2) on top of #58. It also reviews #58, #60 and #61 where a review is due. OpenAI models wrote those three, so their fixes stay with Codex and Opus stays their independent reviewer.
2. **After the reset:** Astra reviews the queued Claude-written PRs. Codex finishes fixes to its own PRs. Items 8, 9, 10, 11 and 13 proceed as the queue unblocks them, at most three writers at once.
3. **Items 14 to 16:** wire and install both profiles, then run H6.
4. **Item 17:** run the batch on Composer if Cursor has room for all of it; otherwise run all of it on Haiku.
5. **Phases 2 to 4:** apply G6 and G7. Re-plan them from the batch's measured quota per bead.

**Roles:** Opus runs the session and decides. Sonnet writes code from a clear brief, Haiku searches and summarises, and an Opus subagent takes subtle code. Astra reviews Claude's work. Use one session per goal or PR.

**Budget check:** record the Claude weekly percentage at the start and end of each day. If the projected week passes 100%, move routine work to Sol before reducing reviews. Whether the entire roadmap fits one month of the $100 plan is unknown until item 17 gives a measured cost per bead.

## Decisions

1. **Haiku:** approve `claude-haiku-5-5` on the Claude subscription as a second factory profile, under the switching rules. *Recommended: yes.*
2. **Guardrails:** approve G1 to G7, or name exceptions. *Recommended: yes. G3 is the one to weigh most carefully.*
3. **Login:** run `claude setup-token` once when H2 is ready.

After approval, one owner-merge PR makes the matching edits to the charter, `AGENTS.md`, `REVIEW.md` and the queue.
