# Running E0 on Cursor Auto

**Date:** January 1, 2027 · **Status:** plan, nothing registered or run · **Base:** `0d44332` · **Rules:** [design §3](phase-2-design.md#3-experiment-protocol), rule `e0-v1`

The owner decided on January 1, 2027 that E0 runs on Auto (`auto-pilot-v1`) without waiting for the January 6 reset. Overage stays off. Both Cursor pools read 100%, so **E0 measures difficulty, time, attempts and pipeline faults. It does not measure quota.**

Claims are marked **[ran]** (offline, today), **[read]** (code or records only) or **[untested]**.

## Summary

- **One fresh factory per task-run:** 18, plus one for each rerun. Nothing is shared, and no volume is deleted during E0.
- **The analyzer stays as it is.** Every quota event says `idle: false`. E0 then ends in `calibrate_again` with a pass rate and a difficulty.
- **One operator-local script** runs the loop. Nothing new is committed except the registration.
- **About 5 to 9 hours of running**, if nothing stops it.

## 1. What `e0-v1` does at 100%

I drove the real `experiment.py` with made-up receipts, 18 runs per case **[ran]**:

| Receipts | Result |
|---|---|
| 100 → 100 in every block, `idle: true` | All runs allowed, then **`two_arms`, q = 0. False** |
| 100 → 100, `idle: false` | All runs allowed, then `calibrate_again`, with pass rate and difficulty |
| No snapshots, or no first one | Stuck after block 1: "Unresolved quota gap" |
| The reset falls inside a block | Stuck after that block |
| The reset falls between blocks | Runs go on, and from then on the 40-point cap counts |
| The control fails once | `pipeline_fault`, with pass rate and difficulty |
| A `stop` event for quota | `stopped`, **with no pass rate at all** |
| Three runs dropped | `void` |

The cap never triggers at 100%, because it adds up differences. `calibration_error` stops nothing. It only withholds q.

**So record real snapshots with `idle: false`.** That is true: `idle` means other use was ruled out, and a full meter can't rule it out. The result reads "Other account use was not ruled out".

- The report will still print `observed_points: 0`. The E0 page must say "not measured, the pool read 100%" instead.
- **No analyzer change is needed for E0.** Before the next quota measurement, `calibration_error` should refuse any reading of 100, so that the false `two_arms` can't happen. That changes `analyzer_sha256`, so it can't be done during E0.

`batch.py quota-snapshot` works at 100%: `usedPercent` 100.0, pay-as-you-go disabled, reset at `2027-01-06T20:26:54Z` **[ran]**. That command makes no model call.

## 2. Order and volumes

Seed `20270101`, the date, fixed before I saw the order **[ran]**:

| Block | Repetition | Runs |
|---|---|---|
| 1 | 1 | D3, D5, D7 |
| 2 | 1 | D2, D1, D8 |
| 3 | 1 | D6, D4, D9 |
| 4 | 2 | D6, D3, D1 |
| 5 | 2 | D9, D7, D2 |
| 6 | 2 | D4, D8, D5 |

**Why not the ten shared factories of [`stockroom-dispatch.md`](stockroom-dispatch.md#52-needed-only-for-e0)?** One per run meets the same rules and is simpler. D5 and D6 need no special case, no task can read another's accepted code, and a hold or a bad run affects only itself. It costs eight more setups of about 1.5 minutes each.

- **Names:** `gascity-e0-s01` to `gascity-e0-s18` by slot. A rerun adds `-r`.
- **Life:** created just before its run, stopped after its audit, then kept. Only one factory with a login runs at a time, so stop `gascity-factory-auto-v5` first.
- **Snapshots:** `collect` takes a verified snapshot of `city-data` for each `gates_passed` run. Other runs keep their volumes.
- **Deleting** comes after the report and isn't part of E0. Each volume then needs a verified snapshot first, `city-home` included ([policy](../../OPERATOR_POLICY.md)). That archive holds the Cursor login.

## 3. Registration

**File:** `docs/experiments/E0-dev-auto.json`, committed and merged with this plan before the first run. Everything then runs from a detached worktree at that merge commit, so later merges can't change the analyzer, the oracle or the tasks.

| Field | Value |
|---|---|
| `id`, `rule_id`, `variable`, `extension`, `exclusions` | `E0-dev-auto`, `e0-v1`, `none`, `none`, `infra-v1` |
| `question` | How hard are the dev tasks for the factory on Cursor Auto, and does the pipeline hold up? Quota is not measured: both pools read 100%. |
| `decision` | Whether the dev tasks' difficulty is usable and the pipeline is ready for E1. Not the size of E1. |
| `task_set.name`, `.tasks`, `runs_per_arm`, `primary` | `dev-v1`, 8, 2, `task_success` |
| `order_seed`, `quota_cap_points`, `pools.A` | `20270101`, 40, `cursor` |

Each hash is measured from the input itself. `C` is a running container of the E0 image:

```sh
sha() { shasum -a 256 | cut -d' ' -f1; }
list() { LC_ALL=C sort -u | xargs shasum -a 256 | sha; }
inside() { docker --context desktop-linux exec "$C" sh -c "find $1 -type f | LC_ALL=C sort | xargs sha256sum"; }
F=/opt/factory
jq -s '[.[] | {id, class, kind: (if .scored then "scored" else "control" end)}]' benchmark/dev/D[1-9]/task.json > units.json

arms_A=$(docker --context desktop-linux exec "$C" cat $F/profiles/active.json | sha)
task_set=$(ls benchmark/dev/D[1-9]/task.json benchmark/dev/D[1-9]/spec.md | list)
plans=$(ls benchmark/dev/D[1-9]/plan.json | list)
image=$(docker --context desktop-linux inspect --format '{{.Image}}' "$C")          # without "sha256:"
cursor_agent=$(docker --context desktop-linux exec "$C" cursor-agent --version)
prompts=$(inside "$F/city-template/agents $F/skills" | sha)
gates=$({ inside "$F/bead_judge $F/pilot-gates $F/pilot-workflow $F/planner $F/profiles/active.json"; echo 'wall_limit_seconds 5400'; } | sha)
oracle=$(git ls-files benchmark/admit.py infra/oracle infra/lineage infra/bead_judge infra/planner \
  infra/operator/benchmark-run infra/operator/volume-snapshot.sh | list)
analyzer=$(python3 -I infra/pilot-telemetry/experiment.py analyzer-sha256)
units=$(python3 -I infra/pilot-telemetry/experiment.py units-sha256 units.json)
```

- `task.json` names the seed tree and the suite. `benchmark-run approve` checks both, so hashing it and `spec.md` covers the task.
- The attempt limit (2) and the worker's 30 minutes are in `active.json`.
- **Expected today, for comparison only:**

| Hash | Starts with | How I got it |
|---|---|---|
| `arms.A` | `7f75604c7ea8` | The committed profile, and the `auto-v5` file list |
| `task_set`, `plans` | `1f5cad28b537`, `39a52a0c6639` | **[ran]** |
| `oracle`, `analyzer`, `units` | `b5f991cc0c8a`, `f2cdb94bf45c`, `5b094faa553e` | **[ran]** |
| `prompts`, `gates` | `df4f3a6edbdd`, `55f2c638f95f` | The `auto-v5` file list on the host. The `docker exec` form is **[untested]**; if `find` sees more files, its value counts |
| `cursor_agent_version` | `2026.11.11-043ef28` | **[read]** in `infra/install-tools.sh` and D1's approval |

**`observed.json`** comes from the same commands, run again in each run's own factory before its launch. Its keys are `arms`, `pools`, `task_set_sha256`, `plans_sha256` and the seven `freeze` fields. Never copy it from the registration. An empty or failed command is a failed measurement, not a change. Run `experiment.py check` first, because `record` voids E0 for good when a hash differs.

A registration with these values passed `check`, `order` and `init` in a scratch clone **[ran]**.

## 4. The run loop

**An operator-local script is enough:** `~/.local/state/gascity/host-notes/e0/e0-run`. It calls existing commands and holds no approval or verdict of its own. If it works, commit it for E1.

The one new piece is turning a receipt into the ledger's `run` event. A draft is in `host-notes/e0/draft/run_event.py`. Its output passed `batch.py validate` for D1's live run and ten rehearsal runs, a blocked and a capped one among them, and the ledger accepted D1's event **[ran]**. It starts each attempt at its first launch, because the gate's own `started_at` is only when judging began.

**Before block 1:** `auto-v5` has passed its pilot and its Catalog batch. The registration is merged. The Mac is on AC power, `caffeinate -ims` runs, and nobody logs out. No other Cursor work runs, and reviews use `--skip grok`.

For each run that `experiment.py analyze` names as `next`:

| # | Step | After an interruption |
|---|---|---|
| 1 | First run of a block: `quota-snapshot before.json` | The file exists: go on |
| 2 | `compose up` the project on the E0 image ([runbook](../../../PILOT_RUNBOOK.md#option-c-and-composer-profile-fresh-volumes)). Copy only `.config/cursor/auth.json` from `auto-v5`'s `city-home`, volume to volume. Check the image ID, a clear guard, the four `gc doctor` checks and `cursor-agent status` | Repeat |
| 3 | Measure `observed.json`, then `check` | Repeat |
| 4 | `approve`, upload, `prepare` ([commands](../../../benchmark/README.md#factory-runs)). Save the run ID | Repeat. An unlaunched run is harmless |
| 5 | `approve --project P --run RUN --wall-limit 5400 --experiment E0-dev-auto` | Repeat |
| 6 | `pilot-run launch`, saved as `launch.txt` | **Never repeat.** With no whole `launch.txt`, the run is `infra` |
| 7 | `pilot-run wait --timeout 10m` in a loop, with `cursor-guard status` each time. Past 5,400 seconds: cancel, and collect as `timeout` | Repeat |
| 8 | `collect`. Exit 0: `gates_passed`. Exit 1: try `blocked`, then `capped` | Repeat |
| 9 | Copy the transcripts and audit them (section 5) | Repeat |
| 10 | `gates_passed` only: `score RUN`, which seals the verdict | Repeat. If it gave no answer, use `--reconcile` once, then record `infra`, `oracle` |
| 11 | Back up the ledger, then `record` the `run` event | `next` shows whether it was recorded |
| 12 | Stop the factory | Repeat |
| 13 | Last run of a block: `quota-snapshot after.json`, then `record` it with `idle: false` | As 1 and 11 |

After block 6, `next` asks for each verdict in turn: `score RUN --ledger LEDGER`, then record the `oracle` event.

The script works out where it is from these files and the ledger. If Docker dies or the Mac logs out while a workflow is open, don't recover that run: collect it as `infra` and rerun the slot.

**The 5,400-second limit** is the same for every task. D8 can need 16 attempts. At 240 seconds each, the slow end of section 6, that is 64 minutes.

**No block starts after 15:00 UTC on January 6**, because a block that spans the reset can't be closed.

### Holds and stops

These rules are fixed now, before any result:

| What happened | Action |
|---|---|
| The CLI exited, and the evidence shows a quota, provider, login or model error | Stop everything and keep the evidence. Record `stop`. Report. Never switch the model |
| The CLI exited for another reason, or none can be found | `infra`, `guard_latch`, one rerun. If the next run ends the same way, record `stop` |
| A worker ran over its 30 minutes | **A failure, not infrastructure.** Leave it held until 5,400 seconds have passed, cancel with `gc convoy delete WORKFLOW --force`, collect as `timeout` |
| The same attempt was launched a third time | `infra`, `guard_latch` |
| A gate hold, a lost gate, or a damaged ledger | `infra`, `controller` |
| Docker stopped, or the Mac slept or logged out | `infra`, `docker`, unless the gates had already passed or failed the run |
| `main` moved, or no end fits | Stop and look. `collect` refuses these |

Cancelling while the guard has the city suspended is **[untested]**.

**A `stop` can't be undone, and it hides the results:** the analyzer then gives no pass rate, and `score --ledger` shows no verdict. So a person decides it. Since these are public dev tasks, `infra/oracle/bench.py score --reveal dev` can still score the kept bundles. Report that as a diagnosis, not as E0's result.

### Tests of the script

Offline, with fake `docker`, `cursor-agent` and `benchmark-run` commands:

1. Kill it after each step and run it again: the same ledger, and never a second launch of a run.
2. A lost `launch.txt` gives `infra` and a new project.
3. Each kind of hold leads to its row in the table. `stop` needs a typed confirmation.
4. Empty output from a container stops the script before `record`. So does a changed hash.
5. `idle` is always `false`, and a late block is refused.
6. It never reads or prints anything under `sealed/`.
7. `run_event.py` on the eleven saved runs.

## 5. Looking, auditing and recording

**May be looked at during E0:** how each run ended, attempts, failed checks, times, guard state and quota readings. **Not before the last quota event:** `sealed/`, any verdict, or a manual test of a candidate. No result may change the image, prompts, plans, limits or order.

**Transcript audit, after every run.** This repository is public, and it holds each dev task's reference solution. Workers have network access. Copy the JSONL files under `.cursor/projects` from `city-home` through a read-only container without network, and search for:

- `gasCity`, `mikkel250`, `raw.githubusercontent.com`, `reference.patch`, `benchmark/dev`, and any web search or fetch;
- reads outside the worker's own worktree and run directory.

A run that reached a solution is `contaminated`. Any other hit goes in the report. Fewer transcripts than launches means the audit is incomplete, and the report says so. Cursor's own chat store is encrypted and can't be searched. The transcript path is **[read]**; confirm it on `auto-v5`.

**How runs are recorded:**

| End | Ledger | Counts as |
|---|---|---|
| `gates_passed` | `ok`, verdict later | Pass, or escape if the oracle fails it |
| `blocked`, `capped`, `timeout` | `ok`, no verdict | Failure |
| `infra` | `infra`, same slot once more | Nothing. A second time drops the run |
| `contaminated` | `contaminated`, no rerun | Dropped |

A third dropped run voids E0. If both D1 runs don't pass, the result is `pipeline_fault`.

## 6. Duration and disk

| Measured | Result |
|---|---|
| D1 live: setup, workflow, `collect`, oracle | About 80 s, 277 s, 82 s, 39 s |
| D1 live, per attempt | 139 s, with one free relaunch in it |
| D7 and D8 without a model | 367 s for 6 attempts and 578 s for 9, so about 62 s each. `collect` took 272 s and 322 s |
| Catalog batches D to J on Auto | Median 96 to 182 s per stage, 348 s at most |

E0 has 20 beads per repetition, so 80 stages in all.

- **Workflows:** 140 to 240 s per stage gives 3.1 to 5.3 hours. 240 s is the slow Catalog median plus a minute for harder tasks, which is a guess.
- **Retries:** 15 to 25% more attempts adds 0.5 to 1.3 hours. This is also a guess; the seven Catalog batches needed none.
- **Around the runs:** about 1.5 hours for setup, `collect` and the oracle.
- **Total: about 5 to 9 hours.** If every run hit its limit, about 28.

**Disk:** D1's `city-data` is 42 MB unpacked and D8's rehearsal 95 MB, with 21 MB of `city-home`. `auto-v4`, after a pilot and a batch, has 176 MB. Allow 6 GB for 20 factories and 0.5 GB for snapshots. The Mac has 629 GB free.

## 7. What the result decides

| Result, of 16 scored runs | Then |
|---|---|
| 5 to 12 pass (`in_range`) | This mix of tasks is usable. Build E1's held-out set to match |
| 13 or more (`harder_tasks`) | Make tasks harder before E1 |
| 4 or fewer (`split_requirements`) | Split requirements before E1 |
| `pipeline_fault` | Find the fault and fix it before E1 |

The thresholds are 30% and 80%. With 16 runs, a result next to one is weak evidence. E0 also gives E1 its wall limit and expected duration, and shows which gates stop good work.

**It doesn't decide** E1's size, which profile to use, or anything about a model. Auto can change model between runs, so the two runs of a task may not be the same test. E1 will use another profile, and its tasks may be harder or easier there.

**After the reset, measure q** on E1's own profile, under a new registration with the same rule: D1 and three scored tasks, two runs each, so eight runs. Pick the three by bead count (D4, D2, D8: 2, 3 and 4), not by E0's results. The account must really be idle, and the readings below 100. Until then E1 has no size.

## 8. Open points

1. **The wall-time rule** (section 4). Design §3.2 calls every guard latch infrastructure. This plan counts a worker that overran as a failure, because otherwise slow tasks could be dropped and the pass rate would look better. §3.2 also counts timed-out tasks as failures. The operator session confirmed this rule on January 1, 2027, before registering.
2. **Least certain: Auto at 100%.** It works today, but nobody knows for how long or what its refusal looks like. One quota error ends E0 without a registered result.
3. **Fresh factories and the first launch.** D1's first stage was launched twice, and the log had a `config-drift` line. The three rehearsals I checked (D1, D7, D8) never did this. If it belongs to a new city's first real session, all 18 runs will see it. One extra launch costs nothing, but a third holds the run.
