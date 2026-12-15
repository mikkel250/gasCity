# Host review log

This log tracks whether Astra finds defects worth the cost and time of an extra host-side review. Keep Astra for eligible plan reviews under [`AGENTS.md`](../../AGENTS.md). Log those reviews separately from non-plan work, so a strong plan review cannot justify a code-review default on its own. This log does not change reviewer eligibility, model routing, spending limits, or factory worker settings. For approved Cursor reviews, use the [pinned host commands](../HOST_CURSOR_CLI.md#read-only-reviews).

## Backfill through December 14, 2026

These are identifiable reviews, not an inventory of every past attempt. A finding count is not a recall estimate. Where the record does not say how many findings were accepted or what the review cost, leave it unknown.

| Date | Use | Result | Evidence |
| --- | --- | --- | --- |
| Dec 8 | Implementation review: exact worker-guard package | One documented fix. Bash conditional error handling let an expected-failure rehearsal ignore failed fixture validation. The fix made create and validation failures explicit before start. | [Exact verification record](2026-12-08-worker-guard-package/exact-verification.json) records `openai-codex/gpt-6-astra:high`. |
| Dec 8 | Implementation review: Option C verifier | One documented fix. End-anchor matching and shell newline stripping could accept a malformed snapshot hash. The final rehearsal checked the malformed case. | [Option C verification](2026-12-08-option-c/README.md) records native Pi Astra High. Exact model ID and usage not recorded there. |
| Dec 8 | Contract review: versioned Composer profile | Completed. The rehearsal exercised accepted recommendations. The source doesn't list the recommendation count or a comparison reviewer. | [Profile verification](2026-12-08-pilot-profile/README.md) records requested `openai-codex/gpt-6.2-astra`, High. |
| Dec 13 | Implementation review attempt: suspended profile rollout, PR #8 | Usage limit. No review returned; not a completed review with zero findings. | [Live preflight handoff](../handoffs/2026-12-13-suspended-profile-live-preflight.md). |
| Dec 14 | Implementation review: volume snapshot helper and policy | Three accepted corrections: Bash `nounset` compatibility, a newline-bearing symlink target, and ambiguous policy after a data-only backup. Disposable rehearsal and stopped-preflight tests passed after the fixes. | [Socket-fix handoff](../handoffs/2026-12-14-staging-drill-home-sockets.md). |
| Dec 14 | **Plan review:** suspended staging migration | Four accepted corrections: digest check before pairing writes, stopped checks after inspecting each replacement, final stopped-store verification, and recovery after interrupted rollback. The revised plan was used for the successful staging round trip. | [Reviewed plan](../plans/2026-12-14-1242-chore-suspended-profile-staging-plan.md) and [execution handoff](../handoffs/2026-12-14-suspended-profile-staging-passed.md). Requested `openai-codex/gpt-6.2-astra:high`. Pi estimated $0.75 across the review turns; first-to-last assistant timestamps span 1m 55s, not full turnaround. The estimate is not billed cost. |

## New attempts

| Date | Use | Result | Evidence |
| --- | --- | --- | --- |
| Dec 14 | **Plan review:** suspended live migration from the existing stopped controller | Three accepted findings: retain and compare the full stopped store before the first startup; qualify exact phase-specific probe and journal checks offline; bound health and doctor checks for every start. Plan tightened; the maintenance request remains blocked on recipe qualification. | [Live operations plan](../plans/2026-12-13-suspended-profile-live-operations-plan.md). Requested `openai-codex/gpt-6.2-astra:high`; Pi run `514a77de-92f1-47a8-808f-fcd3e1c84691`. Pi estimated $0.82; start-to-completion update was 1m 46s. This is not billed cost. |
| Dec 14 | Implementation review: stopped rollout checks and disposable qualification | Four accepted findings: verify running managed files, preserve the read-only postcheck after store failure, prove leave-stopped after a real startup, and require four distinct passing doctor results. The corrected disposable checks and the required retained-clone requalification passed. Live still needs a fresh read-only preflight. | [Recipe and fixture results](suspended-profile-rollout/stopped-operator-checks.md). Requested `openai-codex/gpt-6.2-astra:high`; Pi run `42f53904-29d6-4eb0-86af-544d55072e9c`. Pi estimated $0.94; start-to-completion update was 2m 17s, not billed cost. |

| Dec 15 | Implementation review: Rule 1 volume snapshots and stopped rollout checks | Usage limit. No independent review returned; the session review continued without a fallback route. | [PR #11 at `e121851`](https://github.com/mikkel250/gasCity/pull/11/commits/e121851e9ebb4e1a7970a73969338d71d2f5020bfc6f2deacc235ce20f4c09e9). Requested `openai-codex/gpt-6.3-astra:high`; Pi run `4bea2b96-ce0b-4390-99ee-8bc26d39a4da`. Served model, turnaround, and cost unknown. |

| Dec 15 | Implementation review retry: Rule 1 volume snapshots and stopped rollout checks | Completed. Independently confirmed both session findings (bind-backed volume aliases and stale Docker health); added two verified findings (host-side timeout missing from the rollout probe recipe and job inspection exit status ignored). No fixes applied. | [PR #11 at `e121851`](https://github.com/mikkel250/gasCity/pull/11/commits/e121851e9ebb4e1a7970a73969338d71d2f5020bfc6f2deacc235ce20f4c09e9). Requested `gpt-6.3-astra:high`; child session resolved `openai-codex-account-2/gpt-6.3-astra`, High. Pi run `979f16e7-6458-4d71-97e5-7441ef48ab88`; child session timestamps span 1m 39s, billed cost unknown. |

| Dec 15 | Contract review: phase-specific rollout healthchecks | One P1: the new check must not replace the uninterrupted exact-pair replay prerequisite. Restored it in the runbook; both disposable rehearsals passed. | [Rehearsal evidence](suspended-profile-rollout/stopped-operator-checks.md). Requested `openai-codex-account-2/gpt-6.3-astra:high`; Pi run `dcbadf54-6404-4fd2-bb4b-a394d98c2a0d`. Child assistant timestamps span about 50 seconds; billed cost unknown. |

## Record new attempts

Add one dated entry for each authorized Astra attempt, including no-findings reviews, quota refusals, and other failures. Keep the log short; link to redacted evidence rather than copying raw sessions or prompts.

- **Input and route:** Link the plan, diff revision or diagnosis brief. Record the reason for escalation, risk, and category (`plan`, `implementation/contract`, `design consult`, or `hard diagnosis`). Record the requested provider/model and thinking level. Note the served model only if independently observable.
- **Outcome:** Record completed, no findings, or failed and why. For completed reviews, record how many distinct findings were verified and acted on, their severity, which were already known or duplicated, and any consequential findings the operator rejected. For a design or diagnosis consult, record the verified decision change or root cause instead of counting suggestions. Link the test, diff, or check that confirms each material contribution. Add material issues later found to have escaped the review when evidence supports it.
- **Cost and wait:** Record turnaround and usage when available. Keep a Pi estimate separate from a verified charge. Use `unknown` rather than zero for missing data. Do not inspect or share credentials or private run output to fill gaps.
- **Comparison:** Record what the operator had already found before reading Astra's response, if captured. This measures what Astra added to that review, not whether an independent Sol reviewer would have found the same thing.

## Checkpoint

Review the log after five new non-plan attempts or at the next monthly check-in, whichever comes first. Compare within each use: attempts and completions, reviews that added at least one material verified finding, diagnosis/design decisions changed, and cost or turnaround where observed. Include failures and completed no-findings reviews in the summary. If the sample is thin, keep collecting rather than changing defaults on anecdote.

If the evidence warrants a model comparison, propose a small, separately approved comparison on representative **pre-fix** diffs or diagnosis briefs. Give fresh Sol and Astra reviewers the same redacted inputs and judge their findings against the same tests or evidence without telling the reviewer what the other found. Compare unique actionable findings, misses on known defects, false positives, cost, and time. Do not add a second reviewer to live work or spend extra allowance just to fill the log. Any proposed routing change is for the owner to approve and does not alter plan review.
