# Phase 1b batch telemetry

`batch.py` is a host tool for runs on `composer-pilot-v1` (Cursor) and
`haiku-pilot-v1` (Claude). `validate`, `compare` and `usage` read only local
files. `quota-snapshot` asks the provider's host CLI. None of the commands reads
factory state or verifies the underlying gate, oracle, plan, or PR. Keep run
evidence outside Git unless it is synthetic.

```sh
python3 -I infra/pilot-telemetry/batch.py quota-snapshot /private/run-a/quota-before.json
python3 -I infra/pilot-telemetry/batch.py quota-snapshot --provider claude /private/run-b/quota-before.json
python3 -I infra/pilot-telemetry/batch.py usage --run-id run-b /private/run-b/sessions > /private/run-b/usage.json
python3 -I infra/pilot-telemetry/batch.py validate /private/run-a/batch.json
python3 -I infra/pilot-telemetry/batch.py compare /private/run-a/batch.json /private/run-b/batch.json
```

The validator is silent on success. Refusals exit 2, and a rejected comparison
does not print a table.

## Quota snapshots

Both providers' commands inherit only `HOME`, `PATH`, `USER` and `TMPDIR`, so
API keys and base-URL overrides never reach them. Each snapshot goes to a **new**
0600 file. Raw output and diagnostics are never printed or saved by this tool.

**Cursor** (the default) runs `cursor-agent usage --json`, never a model prompt,
with a 30-second timeout. It requires the CLI to report
`payAsYouGo.mode: "disabled"` and saves the local UTC `captured_at`, numeric
`usedPercent`, UTC `resetsAt` and `payAsYouGo: {"mode": "disabled"}`. A Cursor
snapshot has no provider tag. It holds one figure, so the
[Phase 2 ledger](#phase-2-experiments) refuses it: it needs both Cursor pools.

**Claude** has no usage command, so it makes one small model call on the
subscription, from an empty temporary directory, with a 60-second timeout:

```sh
claude -p 'Reply OK' --model claude-haiku-5-5 --output-format stream-json --verbose
```

It saves `provider: "claude"`, `captured_at`, and `usedPercent` and `resetsAt`
for `five_hour` and `weekly`, read from the `rate_limit_event`
(`unifiedWindows.five_hour` and `.seven_day`: a `utilization` fraction and epoch
seconds). It refuses if a window is missing or malformed, if `isUsingOverage` is
anything but `false`, if `overageStatus` is anything but `rejected` (paid extra
usage must be off), if the CLI reports an API key source, or if the call fails.
So an exhausted window that makes the call fail gives no snapshot. Claude Code
itself still loads the host user's settings and hooks, and writes its own
transcript of the call under `~/.claude/projects/`. The call counts against the
quota it measures. Event shape checked with Claude Code 2.1.351.

## Claude token usage

`usage --run-id ID PATH...` totals Claude Code session JSONL files and prints one
JSON object to put in that run's manifest as `usage`. Pass every session file of
**one run** and no others; the tool can't attribute a file to a run. A directory
is read recursively. A named file also brings in
`<file name without .jsonl>/subagents/`. A message ID is counted once across all
files, using its last finished record (one with a `stop_reason`), so streamed
repeats and copied history don't add up. The output holds counts and costs, never
message contents.

Whether interactive Gas City workers leave these files is not yet established
(step H1 of the
[Haiku contingency plan](../../docs/plans/2026-12-25-haiku-contingency.md)), so
the files are an input here and nothing collects them from a container. Without
them, leave `usage` out or record the `unavailable` result; compare runs on the
account percentages.

```json
{"run_id": "run-b", "status": "available", "price_table": "2026-12-25",
 "models": {"claude-haiku-5-5": {"input_tokens": 2, "output_tokens": 4,
            "cache_write_tokens": 11998, "cache_read_tokens": 9682, "cost_usd": 0.00249862}},
 "cost_usd": 0.00249862}
```

`cost_usd` is the API list-price equivalent from
[claude-prices.json](claude-prices.json), which cites Anthropic's
[pricing page](https://platform.claude.com/docs/en/about-claude/pricing) and the
date read. It is not a charge. Haiku 5.5 is priced per request by prompt length,
so cost is computed message by message. Change the table's `version` whenever
its prices change.

The result is `{"run_id": ..., "status": "unavailable", "reason": ...}` (exit 0),
never zero, for a model without a price, a missing, unreadable, empty or
truncated file, no assistant usage, a message with no finished record, a
cache-write breakdown that disagrees with its total (zero included), or a usage
shape the table can't price (fast or batch tier, web search, advisor or
other extra iterations).

Treat available totals as a lower bound. Model calls that Claude Code doesn't
record as assistant messages (such as titles or summaries) are not counted, and
the tool can't tell that a whole session or subagent file is absent. The
subagent layout is covered only by synthetic fixtures.

## Manifest version 1

Assemble a JSON object with the following fields from the accepted plan,
profile, workflow result, gate ledger and host receipts. Do not copy raw CLI
usage, a hidden oracle suite, or transcripts into the manifest. Example
manifests: [clean](../tests/pilot-telemetry/clean.json),
[retries](../tests/pilot-telemetry/retries.json),
[blocked](../tests/pilot-telemetry/blocked.json).

| Field | Value |
|---|---|
| `schema_version` | Integer `1`. |
| `run_id`, `workflow_id`, `profile` | Factory run, native workflow and profile IDs. The profile sets the quota provider: `haiku-pilot-v1` is Claude, any other is Cursor. |
| `config_sha256`, `plan_sha256`, `spec_sha256`, `base_commit` | Recorded config digest, accepted plan and spec digests, and trusted base commit. Digests are 64 lowercase hex characters; Git commits are 40. |
| `tool_versions` | Nonblank version strings keyed by tool, including `gas_city` and `cursor_agent` (Cursor) or `claude_code` (Claude). Record the skill revision here if applicable. |
| `requested_models` | Exact requested slugs keyed by `red` and `green`, not inferred served models. `composer-pilot-v1` and `composer-pilot-v2` require `composer-2.5`, `auto-pilot-v1` requires `auto`, `luna-pilot-v1` requires `gpt-6-luna-medium` and `haiku-pilot-v1` requires `claude-haiku-5-5`, each for both. |
| `beads` | All plan bead IDs in dispatch order, without duplicates, including beads not reached. |
| `ledger` | Array of judged attempts in order; see below. Empty if no verdict was recorded. |
| `outcome`, `block_reason` | `complete` for a batch with all gates passed (`block_reason: null`), or `blocked` with a nonblank reason (including a hold after gates finished). |
| `quota` | `before` and `after` are the saved snapshot objects of the profile's provider, or `null` for a missing reading. `usedPercent` is finite, from 0 to 100. |
| `usage` | Optional, Claude only: the object printed by `usage`, with the same `run_id`. |
| `oracle` | `suite_sha256` identifies the approved suite. `batch` is `pass`, `fail`, `not_run`, or `inconclusive`. `beads` maps accepted green bead IDs to independently recorded `pass` or `fail`; omit a bead with no verdict. Never substitute a batch verdict or a gate verdict for a per-bead oracle. |
| `pr` | Opened GitHub pull request URL, or `null` if none. |

Schema version 1 covers both providers; existing Cursor manifests are unchanged.
Use the named fields only. IDs are ASCII tokens (letters, digits, `.`, `_`, `-`,
starting with a letter or digit). Times use `YYYY-MM-DDTHH:MM:SS[.fraction]Z`
with up to six fractional digits.

Project each gate verdict from the [Lane B ledger](../../docs/plans/frontier/lane-b-design.md#3-gate-barrier-one-verdict-or-wait)
onto these fields:

- `run` (the manifest's `run_id`), `profile`, `config_sha256`, `plan_sha256`.
- `bead` (plan ID), `stage` (`red` or `green`), `attempt_bead` (unique native
  attempt ID), and positive native `iteration` increasing within each stage.
- `parent` (last accepted commit, or base first), `commit` (judged SHA, or
  `null` for a quality failure with no commit), `class` (`pass` or
  `quality_failure`), `check` (stable failed-check identifier, `null` on pass),
  and nonblank `reason`. Keep the original ledger for any extra details.
- `started_at` and `ended_at` are the recorded attempt window. Windows are ordered
  and do not overlap. Red must pass before green, and green before the next bead.

Holds, launches and infrastructure retries aren't judged attempts. Do not
synthesize verdicts for missing evidence or count launches as attempts. Record
an unresolved hold in the manifest outcome and reason instead.

## Reading a comparison

Use distinct runs with the same plan, bead order, base, spec and approved
oracle suite. A paired test changes only the intended variable; the tool can't
verify that the two runs are a controlled experiment.

Runs on different profiles compare on the bead table: gates, first-pass, attempts,
time and oracle. Each run's quota is printed separately with its provider.
Percentages from different providers are never subtracted, averaged or pooled.
When either run is Claude, a `usage` line per run shows its token totals and
cost, or `unavailable` with the reason.

- First-pass `pass` means both stages passed at iteration 1. `fail` means a
  judged failure or an observed retry; `incomplete` means the first stage has
  evidence but green has not yet passed. `unreached` means no judged evidence,
  not necessarily that no worker launched. Attempts count ledger verdicts;
  failed checks appear in ledger order, including repeats. Wall time spans the
  first through last recorded attempt for the bead, including retry gaps. No
  time is inferred beyond those windows.
- Wins/losses are from the first run's perspective. A bead earns credit for an
  oracle pass, or for passing both gates when no per-bead verdict is available
  and the batch oracle did not fail. Missing evidence alone does not break a tie.
  Among beads that earn credit, fewer judged attempts wins. Beads with no credit
  on either side tie. The batch oracle remains the primary result; the table
  does not assign a batch failure to particular beads.
- Quota is `after − before` in percentage points (`pp`), an **account-level
  estimate**. The average divides the delta by the number of distinct beads
  with at least one ledger verdict, including judged beads that did not pass.
  The delta is unavailable if a reading is missing, the reset period changes,
  or usage falls. With no judged beads the average is unavailable even if a
  delta is observable. Snapshots must be ordered, precede their own resets,
  and bracket the recorded attempts when present. The operator must verify the
  same account is in use, avoid concurrent Cursor workloads, and allow for
  reporting lag before taking the after snapshot. The figure is not attribution
  to a batch, model, or bead.
- Claude quota reports `five_hour` and `weekly` separately under the same rules,
  so a five-hour window that resets during a batch leaves only the weekly figure.
  The provider reports whole percentage points (as observed), so small batches
  can show 0. Keep other Claude use idle during a measured batch, the host
  session included.

Batch `model-attribution.py` support waits for copied per-attempt worktree
paths and CLI launch windows tied to native attempt IDs. The single-bead
helper's two fixed paths and gate mtimes cannot separate retries or relaunched
sessions in a batch. Interactive Cursor token usage remains unavailable.

Offline checks (including fake Cursor and Claude CLIs and synthetic transcripts):

```sh
python3 -B infra/tests/test_batch_telemetry.py
python3 -B infra/tests/test_model_attribution.py
```

## Phase 2 experiments

`experiment.py` uses committed [registrations](../../docs/experiments/README.md),
W6 batch manifests and quota snapshots. It does not launch runs, collect
quota, open an oracle suite, read transcripts or enforce live isolation. The
operator gathers receipts, keeps the account idle, and admits only the approved
inputs. `--repo` optionally selects the checkout holding the registration.

1. Prepare private `units.json`: an array of objects with `id` (opaque token),
   `class` (report label token), and `kind`. E0 and E1 include a `control` in
   addition to `scored` tasks; E2 and E4 have `defect` and `clean` packets. E3
   uses `scored` entries for every gate-passing scored E1 candidate eligible
   for comparison, with `task` (original E1 task ID), `candidate_sha` (original
   commit), and `before` (`pass` or `fail`, from E1's oracle receipt). Give
   each candidate its own unit ID even when two came from the same task.
2. Save `observed.json` from fresh input receipts. Its keys are `arms`, `pools`,
   `task_set_sha256`, `plans_sha256`, and all members of `freeze` (flattened).
   Include `baseline_evidence_sha256` for E3, and `retry_of` for a registered
   retry. Collect these from the actual inputs; copying them from registration
   does not verify a run. Recheck the observed inputs before executing each
   half-block. `record` checks them again and voids on reported drift. The
   tool itself hashes the analyzer and unit metadata and checks the committed,
   staged and working registration bytes.
3. Run `check`, then `order` for the initial schedule. The seed shuffles sorted
   unit IDs per repetition. Physical arm order alternates by block. A/A assigns
   report label A to the chronological first run and B to the second, regardless
   of physical arm. One-arm E3 can have short leftover blocks and never launches
   a second worker. `init` creates a new 0600 ledger; one operator records its
   events in order. Follow each report's `next`, not a stale copy of `order`.

```sh
python3 -I infra/pilot-telemetry/experiment.py check E1-aa-baseline --units units.json --observed observed.json
python3 -I infra/pilot-telemetry/experiment.py order E1-aa-baseline --units units.json --observed observed.json
python3 -I infra/pilot-telemetry/experiment.py init E1-aa-baseline ledger.json --units units.json --observed observed.json
python3 -I infra/pilot-telemetry/experiment.py record E1-aa-baseline ledger.json event.json --observed observed.json
python3 -I infra/pilot-telemetry/experiment.py analyze E1-aa-baseline ledger.json
```

For a registered A/A reserve swap, pass `--prior-ledger <earlier-ledger.json>`
to `check`, `order`, and `init`. Use the earlier ledger exactly as written by
the runner. The new private ledger embeds and replays the hash-pinned prior
ledger, so `record` and `analyze` need only the new ledger. The new order
contains only replacement slots, and quota already spent still counts.

Each `event.json` holds one event:

| `event` | Other fields |
|---|---|
| `run` | `slot` (the scheduled `number`), `status`, `data` (see below). |
| `quota` | `block`, `arm`, `before`, `after` (ledger snapshots, below, or `null` if missing). The receipts must bracket all recorded W6 attempts in the half. For E0 add `idle`: true only if there was no other account use during this half or the gap since the preceding half. An E0 reset, missing snapshot or inter-half drift invalidates calibration. |
| `oracle` | `slot`, exported `candidate_sha`, `verdict` (`pass` or `fail`). Only record when prompted, after that round's runs and quota are complete. Check for infrastructure errors during runs without revealing quality outcomes. |
| `extend` | No other fields. Accepted once if `ab-v1` requires it after the first two repetitions per arm. |
| `stop` | `reason` (`provider` or `quota`) and `receipt_sha256`. Save the evidence; never retry the slot. The open half may still record its final quota. |

A Claude ledger snapshot is the W6 one. A Cursor one reads both pools:

```json
{"provider": "cursor", "captured_at": "2027-01-07T10:00:00Z", "payAsYouGo": {"mode": "disabled"},
 "own": {"usedPercent": 12, "resetsAt": "2027-02-06T00:00:00Z"},
 "third_party": {"usedPercent": 40, "resetsAt": "2027-02-06T00:00:00Z"}}
```

A snapshot that lacks either reading is refused, never read as zero. Each half
accounts for every pool of its arm's provider, under the registration's
`quota_caps`: reaching any cap stops further runs. A pool that reads 100 is
unmeasured, since a full meter shows no use. E0 calibration, E3's added quota
and the totals by arm use only the arm's own pool.

For `run` with `status: "ok"`:

- E0, E1, A/B: `data` holds the W6 `manifest`, terminal `end`
  (`gates_passed`, `blocked`, `capped` or `timeout`), `wall_seconds`, and
  `hygiene` (`[]` or violations from `test_edits`, `scope_breach`, `moved_main`).
  Withhold oracle quality (`batch: "not_run"`, empty `beads`) in this projection;
  use the `oracle` event for quality later. A gate pass alone is not task success.
  The first manifest must match the committed profile digest for its arm. The
  manifest profile, aggregate `config_sha256` and tool versions must then match
  that arm's first manifest (one shared pin for both arms of `aa-v1`).
- E2, E4: `data` holds `signal` (true if that planted defect was caught, or if
  changes were requested on that clean packet; `"failed_review"` if the reviewer
  got the packet and gave no usable answer), `wall_seconds`, and the scoring
  receipt's `receipt_sha256`. No private findings or oracle output go in the ledger.
- E3: `data` holds the post-review `candidate_sha`, `attempts`, and `wall_seconds`.
  Keep the original SHA if review did not make a fix. Reveal the post-review
  result through the `oracle` event, not the run event. An unchanged candidate
  must keep its E1 verdict; the runner refuses a contradictory result.

For `status: "infra"`, `data` holds `reason` (`guard_latch`, `docker`,
`controller`, or `oracle`) and `receipt_sha256`. Repeat the same slot once. For
`status: "contaminated"` use reason `cross_run_read` and `receipt_sha256`; there
is no retry. If excluded, both sides of that task-run drop (both repetitions
for E2). The third exclusion voids the experiment. Record cap/timeout/blocked
quality failures as such; they are not exclusions.

The JSON report keeps reviewer-artifact scores separate from oracle outcomes.
Its paired table includes class, attempts, wall time and escape outcomes. It
lists exclusions and each measured half-block plus totals by arm and pool, and
`quota_used`, the points that count against each cap. The
quota ranges allow ±1 point per snapshot pair and are account-level estimates,
not per-task charges; E0 instead uses the outer pair for its calibration range.
An unaccounted quota gap in any pool blocks more runs and any extension on that
provider. If the before snapshot is missing but the preceding same-provider after
snapshot and this half's after snapshot are in the same reset period, the
runner uses the enclosing delta plus one point for cap accounting only. For
an unresolved gap, record another `quota` event for that half with a valid,
bracketing pair; it fills only the pools that were unmeasured. Do not run ahead of the ledger to get a new reading. Missing
quota cannot justify E3 adoption. When all runs are finished, the ledger still
scores their results and reports any quota gaps or pools at the cap; the cap
blocks extensions. Do not compare or sum different pools.
Use the report for the §3.6 experiment page and record any owner override and
its reason separately, without changing the scripted decision.

```sh
python3 -B -m unittest discover -s infra/tests -p 'test_experiment*.py'
python3 -I infra/pilot-telemetry/experiment.py simulate
```
