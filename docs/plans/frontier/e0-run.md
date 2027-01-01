# Running E0 on composer-pilot-v2

**Date:** January 1, 2027 · **Status:** plan, nothing registered or run · **Base:** `0d44332` · **Rules:** [design §3](phase-2-design.md#3-experiment-protocol), rule `e0-v1`

The owner decided on January 1, 2027 that the registered E0 runs on `composer-pilot-v2` after the Cursor reset, about January 6, and that it **measures quota**. Overage stays off. Auto runs of dev tasks come first, as rehearsals. They are operational evidence only and never enter a registered experiment or ledger.

## Summary

- **Script:** [`infra/operator/experiment-run`](../../../infra/operator/experiment-run), tested in `infra/tests/test_experiment_run.py` with the real ledger and `benchmark-run` and fake `docker`, CLI and time. It holds no profile, image or date.
- **One fresh factory per task-run:** 18, plus one for each rerun. Nothing is shared, and no volume is deleted during E0.
- **Only the clean path is automatic.** In any other state the script stops dispatch, keeps the evidence and waits for a person. It classifies no hold.
- **Quota is a result.** Ceilings: 40 points of Cursor's own pool, 10 of the third-party pool.

## 1. Before registration

1. Merge the script and this plan.
2. **Rehearse** on Auto with a qualified image (`sha256:e49cbca3fa55…` passed the canaries, pilot `run-BUBfqXeO` and batch `run-g7VHDGkY` on January 1):

   ```sh
   infra/operator/experiment-run init STATE --rehearsal NAME --image sha256:… --login-volume VOLUME --tasks D1 D2 …
   infra/operator/experiment-run run STATE
   ```

   Same steps, with no registration or ledger. The script prints a quota reading or its refusal before each task, without saving it or enforcing ceilings. Records are marked exploratory, the receipts name no experiment, and the dev verdicts are shown. Include one cancellation under a suspended city, which is **untested**.
3. Merge #155 if it is still open. It makes the analyzer withhold a calibration from a window where a pool read 100, and it changes `analyzer_sha256`.
4. After the reset, build the Composer batch image from `main` and qualify **that exact image**: canaries, a live single-bead pilot, a Catalog batch. The held-out author's checks in [stockroom-dispatch §5.2](stockroom-dispatch.md#52-needed-only-for-e0) don't apply, because E0 uses dev tasks only.

## 2. Quota

What `e0-v1` does with quota receipts, from runs of the real `experiment.py` with made-up receipts:

| Receipts | Result |
|---|---|
| Below 100, `idle: true` in every block, nothing used between blocks | q, and a size for E1 |
| `idle: false`, or usage between blocks | `calibrate_again`, with pass rate and difficulty |
| 100 → 100, `idle: true`, before #155 | `two_arms`, q = 0. **False** |
| No snapshots, or a reset inside a block | Stuck after that block |
| A `stop` event | `stopped`, **with no pass rate at all** |
| Three runs dropped | `void` |

- **Readings:** both pools come from Pi's `~/.pi/agent/provider-failover-state.json` (`primary` is Cursor's own pool, `secondary` the third-party one), and pay-as-you-go from `cursor-agent usage --json` on both the host and the prepared factory. The CLI gives one spending figure only; inherited host API overrides are excluded. Each block's snapshots carry both pools, and the ledger refuses the one-figure form. A reading must be at most 10 minutes old and captured after the most recent finished run, even an infrastructure attempt. Age is checked again immediately before dispatch. **Untested:** whether Pi refreshes often enough; if the reading is refused, refresh it in Pi and repeat `run`.
- **Before every run:** both pools readable, neither reading 100, both under their ceilings, and what is left of the block, plus one retry, ends before the reset at 5,400 seconds and 900 of overhead each.
- **Caps:** the registration names one per pool (`quota_caps`: `cursor:own` 40, `cursor:third_party` 10). The ledger counts both pools in every block, and stops further runs at either cap, or when either pool was reset, fell, read 100 or has no reading. Inside an open block, the script adds the block's use so far to the ledger's count. A run already started can pass a ceiling; nothing more starts. q and E1's size use Cursor's own pool only.
- **Idle** is `true` only when a person attests it: `attest STATE --idle "TEXT"` at each block's end covers that block and the gap before it. A plain `attest` records `false`. So no other Cursor work, and reviews use `--skip grok`.
- **Report:** `experiment-run report STATE` prints each pool's range as the ledger measured it, and "not measured" when a block has no usable reading or no quota event yet.

## 3. Order and volumes

Seed `20270101`, fixed before the order was seen:

| Block | Repetition | Runs |
|---|---|---|
| 1 | 1 | D3, D5, D7 |
| 2 | 1 | D2, D1, D8 |
| 3 | 1 | D6, D4, D9 |
| 4 | 2 | D6, D3, D1 |
| 5 | 2 | D9, D7, D2 |
| 6 | 2 | D4, D8, D5 |

- **One factory per run**, not the ten shared ones of stockroom-dispatch: no task can read another's accepted code, and a hold affects only itself.
- **Names:** `gascity-e0-<id>-s01` to `-s18` by slot, `-r` for a rerun; `gascity-e0-x-<name>-sNN` in a rehearsal.
- **Nothing else runs:** the script refuses while any other `gascity-*` container runs, factory, bench, dev or earlier E0. It stops only its own.
- **Login:** it checks image, profile, guard and `gc doctor` first, then copies only `auth.json` from the read-only source volume, without a network, into a project that had no container or volume.
- **Deleting** comes after the report and isn't part of E0. Each volume then needs a verified snapshot first, `city-home` included ([policy](../../OPERATOR_POLICY.md)). That archive holds the Cursor login.

## 4. Registration

The committed registration is the output of one command, run against a container of the E0 image (`C`):

```sh
infra/operator/experiment-run template --container "$C" --out docs/experiments/E0-dev-composer.json \
  --id E0-dev-composer --task-set dev-v1 --seed 20270101 \
  --question "How hard are the dev tasks for the factory on composer-pilot-v2, what quota do they use, and does the pipeline hold up?" \
  --decision "Whether the tasks and the pipeline are ready for E1, and E1's size."
infra/operator/experiment-run measure --container "$C" --out observed.json
python3 -I infra/pilot-telemetry/experiment.py init E0-dev-composer LEDGER \
  --units docs/experiments/E0-dev-composer.units.json --observed observed.json   # after the commit and merge
infra/operator/experiment-run init STATE --registration E0-dev-composer --ledger LEDGER \
  --units docs/experiments/E0-dev-composer.units.json --repo WORKTREE --login-volume VOLUME --confirm-same-account
```

- **Measured, never typed:** the profile (`arms.A`), image, `cursor-agent` version, prompts and gates inside the container (wall limit 5400 with the gates); the dev tasks, plans and units; the analyzer; and `oracle_sha256` over the Git files that collect, lineage, the oracle and this script run, `batch-stage`, the publisher code and the Compose files among them. A failed command, an empty answer or a missing file fails the measurement.
- **Caps:** `template` writes `quota_caps` from `--own-cap` (default 40) and `--third-party-cap` (default 10).
- `template` refuses a profile that doesn't pin a model, such as `auto-pilot-v1`.
- `WORKTREE` is a detached worktree at the registration's merge commit. `--repo` must resolve to the checkout containing the script that runs. A later merge can't change the analyzer, oracle or tasks.
- `init` needs an empty ledger and binds it to one `STATE`. Keep the `.experiment-run-state` link beside the ledger and the bound state directory together; don't reinitialize a used ledger.
- Before confirming, personally check that the source login volume, host CLI and Pi quota reader use the same Cursor account. `--confirm-same-account` records the time of this statement, not an account identifier. The script checks login and pay-as-you-go, not account identity across the three sources. Do not change accounts during E0.
- Each run's factory is measured again before launch. The approval includes the selected units. `benchmark-run` measures the host files, analyzer, units, tasks and plans at both ends of each collection and oracle try, including a retry. The result carries `inputs_sha256`, the hash of those five fingerprint fields. A cached answer keeps its original hash. The runner compares it with the registration before accepting the result, including at reveal. Missing provenance, drift or a changed input during an operation requires investigation, not a ledger event. A `record` with a changed hash would void E0 for good.

## 5. The run loop

```sh
infra/operator/experiment-run run STATE                  # to the end of a block or of the schedule
infra/operator/experiment-run attest STATE [--idle TEXT]
```

Run it from `WORKTREE`, with `STATE` outside every checkout. Before block 1: the Mac on AC power, `caffeinate -ims` running, nobody logs out. For each run that `analyze` names as `next`, `run` does this:

1. Check quota; create the factory; check it; copy the login.
2. Measure, and `experiment.py check`.
3. Approve, upload and prepare the task ([commands](../../../benchmark/README.md#factory-runs)).
4. Write and sync a launch-intent marker, then launch **once**. With the marker and no complete launch output it never launches again.
5. Wait. Go on only if the workflow closed with a pass, at most 5,400 seconds between its own creation and closure, with a clear guard throughout. If polling pauses and the workflow may still be open, the runner requests city suspension. Already running workers may continue; contain them or act immediately if suspension fails.
6. Audit the transcripts, **then** `collect` as `gates_passed`, then `score`, which seals the verdict. A receipt is final, so nothing is collected before its audit.
7. Record the `run` event from the approval, the receipt and the due action; stop the factory.

After the last run of a block it takes the closing reading and exits for `attest`. The closing reading must be later than the opening one and after the last run. If a stopped block never had an opening reading, `attest` records it without quota readings. After the last block it asks for each verdict and records it. Exit status: 0 done, 2 refused (fix it and repeat), 4 paused, 5 waiting for `attest`. A lock allows one operator; the state and ledger say where to go on after an interruption.

## 6. When it pauses

Each subcommand takes a written reason, and `benchmark-run` and the ledger still refuse an end that doesn't fit: `settle STATE --end END --reason TEXT [--cause CAUSE]`, `cancel`, `clear-audit`, `reconcile` and `stop`. `status` shows where things stand. `clear-audit` and `reconcile` can continue dispatch through the block after the paused run is finished. `stop` first contains any owned factory, even one that never launched a run.

**Rules for the person, fixed before any result.** Read the guard's markers (all of them), the workflow and its attempts together before choosing an end. Stop whatever still runs in the factory first. For `infra` or `contaminated`, `--reason` is also your written statement that you contained the run. Say how. The runner records that statement, not independent proof, and whether it could read the workflow. A quality end requires a closed workflow and a completed or cleared audit.

The runner checks the proposed end with the collector before saving a decision. A failed prerequisite leaves the choice open. Once accepted, the workflow end, cause, outage time and reason are saved together **before** collection or scoring. Repeat those values after an interruption. Neither a collection retry nor an oracle failure changes them.

- A retry needs its own explanation. The collector saves it against the outstanding collection numbers and tools before trying again. Repeating the text resumes that permission. For a new refusal, inspect the new evidence and give a different explanation only if the fault was infrastructure.
- After `gates_passed`, `reconcile` can still finish scoring. If the latest oracle receipt says `infra`, `settle --end infra --cause oracle` records a separate disposition. Repeat that settlement if interrupted. Neither a silent oracle nor a definitive verdict allows this exclusion.
- If the ledger already holds the run, `run` finishes local cleanup and continues. `stop` saves its intent before cleanup and still records the stop; repeat it if interrupted. If the ledger is already void, `stop` only finishes cleanup. Use `run`, then `attest`, to close any open block. Other commands that find unfinished cleanup do only that and explicitly refuse the requested action.

| What you find | What to do |
|---|---|
| A quota, provider, login or model error in the evidence, whatever the exit status or marker | `stop --reason quota` or `provider`, then `run` and `attest` to close the block. Never switch the model |
| A CLI exit for another reason, or none found; any other guard marker, such as `worker_stop_incomplete`, an overdue or unreadable reservation | Contain it, then `settle --end infra --cause guard_latch`. If the next run ends the same way, investigate before going on. A ledger stop is only for the row above; a second `infra` on a slot drops it |
| A worker over its 30 minutes | **A failure, not infrastructure.** Wait until it has been open for more than 5,460 seconds, `cancel`, `settle --end timeout`. If the workflow closed already, settle on how it closed |
| Late: over 5,400 seconds | `settle --end timeout`; cancel first if open and past 5,460 seconds. Exactly 5,400 is in time |
| The workflow closed as fail | `settle --end blocked` or `capped`; the wrong one is refused. A last attempt closed `fail` without a verdict is `capped`. A final `worker:blocked` is `blocked` even after a lost gate |
| A gate hold or lost gate | A held worker need not block a submitted gate, and a recovered gate doesn't spoil the run. Only without any quality end: `infra`, `controller` |
| A third launch of an attempt | The gate refuses it. Settle what the workflow did |
| A damaged run ledger, or no launch output | `settle --end infra --cause controller` |
| Docker stopped, or the Mac rebooted, slept or logged out | If the outage began before the workflow closed, this row wins even if a recovered workflow passed, failed or closed late, **except** that the collector still refuses `infra` if the last allowed attempt closed `fail` without a verdict. That worker skipped the gate: use `capped` for an in-time failed workflow, or `timeout` if late. Don't resume it. Contain it, and try to read the workflow with the city suspended. Use `settle --end infra --cause docker --outage-started-at UTC --reason TEXT`. Get the time from `last reboot`, `pmset -g log` or Docker's `FinishedAt` and name the source in the reason. The runner records your statement and whether it could check closure. If the workflow had already closed, settle on how it closed. A collected different end or a score cannot be replaced. |
| Transcript audit | Read `findings.json`. `clear-audit`, or `settle --end contaminated` |
| The oracle answered `infra`, or nothing | `reconcile`; if it stays `infra`, `settle --end infra --cause oracle`. An oracle that never answers can only be reconciled again |
| `collect` refuses because an earlier host tool failed | `settle --end gates_passed --retry-collect TEXT`, after the audit passed or was cleared. Never retry a lineage refusal about the candidate |
| `main` moved, or no end fits | Stop and look |

Use the runner, not direct `benchmark-run` calls. A matching receipt or verdict can be recovered whoever produced it, but never by relabelling it with today's inputs. A busy benchmark may still be finishing a detached operation: wait for it, then repeat. Never edit state to adopt a result.

**Retry limit:** after an interrupted retry, check that no `benchmark-run` process is left before giving another explanation. A detached child may not yet have acquired the lock that binds its permission to the outstanding refusals.

**A `stop` can't be undone, and it hides the results:** the analyzer gives no pass rate and `score --ledger` shows no verdict. `infra/oracle/bench.py score --reveal dev` can still score the kept bundles. Report that as a diagnosis, not as E0's result.

## 7. Looking, auditing and recording

**May be looked at during E0:** how each run ended, attempts, failed checks, times, guard state and quota readings. **Not before the last quota event:** `sealed/`, any verdict, or a manual test of a candidate. No result may change the image, prompts, plans, limits or order. The script opens nothing under `sealed/`.

**Transcript audit, before collection.** The rules freeze at registration. The repository is public, contains the dev references, and workers have network access. Pause on missing, unreadable or ambiguous coverage, unknown tools, repository or reference names, network indicators, another run's ID or directory, or explicit outside paths (including attached option arguments, traversal, home paths and structured tool paths). Search all shell text, even syntax that cannot be parsed. A bare `/` counts as outside, including in comments and strings. The exception is a division operator with whitespace on both sides in a clearly delimited `python3 -c` argument or Python 3 heredoc. Record shell call locations and counts. Inline Python, heredocs, compound commands, formatters and locally built programs do not by themselves pause the run. `findings.json` contains access evidence, not the outcome or verdict. Review it before clearing the audit or declaring contamination.

This detects signals; it does not isolate a worker. It can miss indirect or computed access, symlinks, network use inside programs, and altered or missing transcripts. Cursor's chat store is encrypted and unsearched. Disclose contamination proved later and withhold reliance on the affected experiment. Never rewrite a final receipt.

Unreadable or unknown entries and missing transcripts are incomplete coverage. A session that used tools must name a single launched attempt through its Gas City commands; naming two cannot cover either. A launch beyond an attempt's transcripts is listed as `relaunched` without pausing: in the six January 1 Auto runs, Gas City sometimes restarted a first session before Cursor wrote a transcript.

| End | Ledger | Counts as |
|---|---|---|
| `gates_passed` | `ok`, verdict later | Pass, or escape if the oracle fails it |
| `blocked`, `capped`, `timeout` | `ok`, no verdict | Failure |
| `infra` | `infra`, same slot once more | Nothing. A second time drops the run |
| `contaminated` | `contaminated`, no rerun, never scored | Dropped |

A third dropped run voids E0.

## 8. Duration and disk

Measured on Auto, **not on Composer**: D1's setup, workflow, `collect` and oracle took about 80, 277, 82 and 39 seconds, and Catalog batches a median of 96 to 182 seconds per stage. E0 has 80 stages in 18 runs, so expect 5 to 9 hours of running, plus the time between blocks and any pause. The rehearsals give a better figure. Disk: allow 6 GB for 20 factories and 0.5 GB for snapshots.

## 9. What the result decides

| Result | Then |
|---|---|
| 30% to 80% of the included scored runs pass (`in_range`) | This mix of tasks is usable. Build E1's held-out set to match |
| Over 80% (`harder_tasks`; 12 of 14 is one) | Make tasks harder before E1 |
| Under 30% (`split_requirements`) | Split requirements before E1 |
| D1 fails or is excluded once (`pipeline_fault`) | Find the fault and fix it before E1 |

Report the pass rate with its numerator and denominator, and judged attempts apart from launches. With 16 runs, a result next to a threshold is weak evidence. **E1's size** comes from q, and only from an attested window with readings below 100. Otherwise it has none yet.

## 10. Open points

1. **The wall-time rule.** Design §3.2 calls every guard latch infrastructure. This plan counts an overrun worker as a failure, or slow tasks could be dropped and the pass rate would look better. The operator session confirmed this on January 1, before registering.
2. **Fresh factories and the first launch.** D1's first stage was launched twice once, with a `config-drift` line in the log. One extra launch costs nothing, but a third holds the run.
3. **Needs a live or no-model rehearsal:** the script against real Docker (factory creation, login copy, cancellation), the audit on a fresh factory's transcripts, and the quota file's freshness.
