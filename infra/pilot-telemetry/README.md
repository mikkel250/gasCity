# Phase 1b batch telemetry

`batch.py` is a host tool. `validate` and `compare` use only local JSON files;
`quota-snapshot` runs the host's `cursor-agent usage --json`, never a model prompt.
None of the commands reads factory state or verifies the underlying gate,
oracle, plan, or PR. Keep run evidence outside Git unless it is synthetic.

```sh
python3 -I infra/pilot-telemetry/batch.py quota-snapshot /private/run-a/quota-before.json
python3 -I infra/pilot-telemetry/batch.py validate /private/run-a/batch.json
python3 -I infra/pilot-telemetry/batch.py compare /private/run-a/batch.json /private/run-b/batch.json
```

The snapshot command uses the host login with only `HOME`, `PATH`, `USER` and
`TMPDIR` inherited and a 30-second timeout. It requires the CLI to report
`payAsYouGo.mode: "disabled"`. It saves only the local UTC `captured_at`, numeric
`usedPercent`, UTC `resetsAt` and `payAsYouGo: {"mode": "disabled"}` in a **new**
0600 file. Raw output and diagnostics are never printed or saved. The validator is
silent on success; refusals exit 2. A rejected comparison does not print a table.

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
| `run_id`, `workflow_id`, `profile` | Factory run, native workflow and profile IDs. |
| `config_sha256`, `plan_sha256`, `spec_sha256`, `base_commit` | Recorded config digest, accepted plan and spec digests, and trusted base commit. Digests are 64 lowercase hex characters; Git commits are 40. |
| `tool_versions` | Nonblank version strings keyed by tool, including `gas_city` and `cursor_agent`. Record the skill revision here if applicable. |
| `requested_models` | Exact requested slugs keyed by `red` and `green`, not inferred served models. |
| `beads` | All plan bead IDs in dispatch order, without duplicates, including beads not reached. |
| `ledger` | Array of judged attempts in order; see below. Empty if no verdict was recorded. |
| `outcome`, `block_reason` | `complete` for a batch with all gates passed (`block_reason: null`), or `blocked` with a nonblank reason (including a hold after gates finished). |
| `quota` | `before` and `after` are the saved snapshot objects, or `null` for a missing reading. `usedPercent` is finite, from 0 to 100. |
| `oracle` | `suite_sha256` identifies the approved suite. `batch` is `pass`, `fail`, `not_run`, or `inconclusive`. `beads` maps accepted green bead IDs to independently recorded `pass` or `fail`; omit a bead with no verdict. Never substitute a batch verdict or a gate verdict for a per-bead oracle. |
| `pr` | Opened GitHub pull request URL, or `null` if none. |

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

Batch `model-attribution.py` support waits for copied per-attempt worktree
paths and CLI launch windows tied to native attempt IDs. The single-bead
helper's two fixed paths and gate mtimes cannot separate retries or relaunched
sessions in a batch. Interactive token usage remains unavailable.

Offline checks (including a fake Cursor CLI):

```sh
python3 -B infra/tests/test_batch_telemetry.py
python3 -B infra/tests/test_model_attribution.py
```
