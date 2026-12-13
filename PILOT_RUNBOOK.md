# Catalog CLI pilot workflows

**Live status:** The worker-only guard and native-cook launcher are [installed with dispatch suspended](docs/evidence/2026-12-08-worker-guard-package/suspended-installation.md). Do not run the launch, resume, or wake commands below without separate dispatch approval. For container recreation, use the [pinned image-pair procedure](docs/evidence/2026-12-08-worker-guard-package/exact-rollout.md), not plain `docker compose up`.

The original pilot task is to accept surrounding whitespace on an otherwise valid catalog code: ` AB-123 ` should print `AB-123`; malformed codes, lowercase, and internal whitespace should still be rejected. Task implementations stay on run-specific branches. Nothing is pushed, merged, or published.

## Frozen comparison workload

The CLI is a test workload, not a product choice. Three independent tasks share the original Go seed (`2aff2b21b6a5fb9d9b192013db169ab83738b9b6`): normalize surrounding whitespace, implement a standalone `--help`, and validate `--quiet CODE` without printing successful output. Each task preserves baseline behavior outside its own change. In particular, quiet validation does **not** inherit whitespace normalization or `--help`.

Run `bash infra/tests/rehearse-pilot.sh catalog` to exercise the workload without a model. After installing the current image and formulas (see below), select a live task with `docker compose exec -T city pilot-run prepare --task help` (or `quiet` or `whitespace`). Preparation does not dispatch. Keep the existing `launch`/`status`/`review` sequence below. Bare `prepare` still selects whitespace from the pilot's current `main`.

For comparison, match the task ID, base and config checksum in each manifest. Keep the role model, attempt cap, gates and CLI oracle fixed; vary only the stage being studied. The historical whitespace run used a different base and gate revision, so it is context, not a matched comparison arm.

## Run one job

From a normal terminal in the repo, prepare the run:

```sh
docker compose exec -T city pilot-run prepare
```

This prints a `run-…` ID and creates two worktrees from the same commit of the pilot’s `main`. It does not send anything to a model.

Only after dispatch release is separately approved, replace `RUN_ID` below with the printed ID and run this **once**:

```sh
docker compose exec -T city pilot-run launch RUN_ID
```

It prints the Gas City workflow bead ID. Launch can use Cursor allowance. The template pins `composer-2.5` for both roles; there is no fallback. Close any manual smoke session first so it doesn’t occupy the worker seat.

```sh
docker compose exec -T city pilot-run status RUN_ID
docker compose exec -T city pilot-run wait RUN_ID --timeout 15m
docker compose exec -T city pilot-run review RUN_ID
```

Use `status` while the workflow runs; allow time for the controller to reconcile. The two repeated task titles are the model’s attempt and the controller’s check. `wait` uses a bounded `gc events --watch` subscription matching the exact root ID, workflow kind and run ID, then re-checks authoritative root identity, status and the green gate. An event alone never proves success. Default watch timeout is `30m`; override with `--timeout 15m`. Positive ASCII-unit durations such as `250ms`, `1.5s` and `1m30s` are supported (`ns`, `us`, `ms`, `s`, `m`, `h`); zero, negative, malformed or zero-effective-nanosecond durations are rejected.

Exit status is `0` for pass with passing green evidence, `1` for closed non-pass (including cancellation), `2` for timeout with the authoritative workflow still open, and `3` for invalid/unavailable or inconsistent state (including pass without passing green evidence), event-command failure or interruption. Timeout is not a failed workflow: after the bounded watch, a final authoritative read can still settle pass or non-pass. INT/TERM to the waiter stops and reaps its watcher and removes temporary files; it does **not** cancel the workflow. Launch saves a pre-dispatch `events_after` cursor. For legacy runs without it, `wait` checks state again after capturing the current cursor, closing the read/subscription race without polling. On timeout or exit `3`, use `status`, inspect `/factory/pilot-runs/RUN_ID/dispatch.json` and `artifacts/`, and do not relaunch an ambiguous dispatch. `review` shows the verified local diff only after pass; you decide whether to keep it. The pilot’s `main` stays unchanged.

The reviewed helper is installed in the running Linux container. The isolated regression suite passed all 82 assertions on macOS Bash 3.2 and Linux Bash; both scripts passed `bash -n`. Run `bash infra/tests/wait-pilot-unit.sh` with Bash, jq and Python 3; no city or model is needed. Installed-command smoke checks returned pass for two existing completed runs. These checks and historical event replay do **not** prove fresh event delivery or numeric cursor continuity across event-store rotation/restart. Cancellation coverage uses a cooperative isolated watcher, not arbitrary uncooperative descendants or hangs in synchronous API reads. Launch ordering and ambiguous-launch recovery were preserved, not newly exercised in this verification. ShellCheck was unavailable. Streaming shell output is not a Pi model-turn notification; that integration remains unverified.

### Option C candidate (offline only)

`bash infra/tests/rehearse-option-c.sh` tests a separate exact-image derivative on fresh, disconnected volumes with fake Cursor. Its run acceptance adds `dispatch.json.pre_launch`: `wait` and `review` return exit `3` on drift in `refs/heads/main`, `config_sha256`, or protected formula provenance, or if launch evidence is missing or invalid. `status` still shows raw GC state; a closed `pass` there does not override the verifier. Preserve the dispatch, worktrees and artifacts after a refusal; do not rewrite the snapshot or relaunch to obtain a pass.

The candidate cannot retroactively verify pre-Option-C dispatches. `install-config` is not a migration for existing volumes. Neither this candidate nor its new behavior is installed in the live city. See [the isolated verification and limitations](docs/evidence/2026-12-08-option-c/README.md).

### Versioned profile derivative (offline only)

The [Composer pilot baseline](profiles/composer-pilot-v1.json) is baked into a separate Option C derivative. `prepare` checks the active GC configuration against it before allocating worktrees. `launch` verifies the same identity before native cook; terminal `wait` and `review` require the current profile, prepared manifest, and pre-launch snapshot to agree, in addition to Option C's `main` and `config_sha256` checks. `profile_sha256` covers the exact JSON bytes; `config_sha256` covers the wider pilot inputs. Earlier manifests and dispatches lack the required profile identity, so this derivative cannot verify them. Do not edit old records to make them pass.

Reproduce the fresh-volume profile checks with `bash infra/tests/rehearse-pilot-profile.sh`. The [offline results](docs/evidence/2026-12-08-pilot-profile/README.md) do not cover the existing city. Its local gate wrappers require a different candidate. See [the suspended migration procedure](#suspended-option-c-and-composer-profile-migration) for that image and the exact guarded rollback. Neither derivative is installed.

## What the city does

1. The test author commits only `main_test.go` in the `tests` worktree. The source red check requires the committed baseline file to be an exact byte prefix, rejects additional paths, and expects exactly the named flat test (no subtests) to fail with the selected task’s marker. The existing live image predates the exact-prefix and flatness checks. A passing test, build error, or unrelated test failure is not a valid red result.
2. The red check fast-forwards the separate `implementation` worktree to the accepted test commit. Only then can the implementer claim its bead. The implementer commits a `main.go`-only change on top of that exact test commit.
3. The green check tests a clean export of the commit, builds the CLI, and runs an independent set of inputs and exit-code checks. It rejects edits to the accepted tests, any other committed path, and unexpected worktree changes. A failed gate does not generate another model attempt or advance to review.

The formula supplies the selected task’s instructions. The [checks](infra/pilot-workflow/check) live outside the pilot repo, and review is against the checked commit, not whatever later happens to be in the worktree. These are engineering checks for a trusted, disposable pilot; the roles and controller share a container user, so this is not an OS-level trust boundary for hostile code or agents.

## Inspect or stop

Each run’s worktrees, `manifest.json`, `dispatch.json`, and `artifacts/` live under `/factory/pilot-runs/RUN_ID` inside Docker. The manifest records the base commit, profile, config checksum, requested model, tool versions, and skill revision. Gas City records workflow and attempt status. Actual model served and billed usage are not inferred from the configured slug. Check the Cursor dashboard separately for allowance.

To inspect an **existing** run safely, use its recorded ID with `status`, `wait RUN_ID --timeout 10s` and, after pass, `review` as above. An already-completed run settles from authoritative state and green evidence without watching. These observation commands do not prepare, dispatch or cancel work; do not run `prepare` or `launch` just to inspect it.

If a gate fails, `status` shows the outcome and the worktrees are retained for diagnosis. A new run starts from `main`, not from a failed branch. For a comparison, pass the recorded base SHA to `pilot-run prepare` and compare the manifest’s config checksum too. A fresh volume creates its own rig-registration commit; its `main` is not necessarily the recorded base, even with the same Go source.

### Cursor model attribution (offline)

After independently verifying a completed pass, use a private copy of `run-<ID>` containing `manifest.json`, `dispatch.json`, and `artifacts/{red,green}.json`. Preserve the original gate file modification times. Use a standalone SQLite backup of Cursor’s `ai-code-tracking.db`, not a copy of just the main database from an active WAL database. The backup can contain tracked file contents; keep it out of Git and PR artifacts.

```sh
python3 -I infra/pilot-telemetry/model-attribution.py \
  --run-dir /path/to/copy/RUN_ID \
  --tracking-db /path/to/backup/ai-code-tracking.db
```

Replace `RUN_ID` with the actual `run-…` directory name. On success, save stdout as `model-attribution.json` beside the copied manifest if you need to retain the report. It includes conversation IDs, so keep it with private run evidence. The tool does not modify its inputs, contact Gas City, or run Cursor. It does not verify a workflow result, even for legacy runs with passing gate artifacts.

`worktree_window_only` describes the evidence: edits in `tests/` from prepare through red, and in `implementation/` from red through green. These are not worker session boundaries. For example, a CLI edit after prepare but before launch can appear in the `tests/` window. With native-cook dispatches, both gate bead IDs must match their iteration IDs in the dispatch. Legacy dispatches without that mapping are labeled `legacy_unverified`.

`cli_tracked` means the matching edits agree on one CLI model label and one conversation that is not shared with another worktree. `no_evidence`, `incomplete`, and `ambiguous` leave the model label unset rather than substituting the requested slug. Rejected inputs exit `2` without a report. Edit telemetry cannot cover read-only calls, prove a server-served model, or measure token use or billed usage.

Test the helper without Docker or a model: `python3 -B infra/tests/test_model_attribution.py`.

### Stop or abandon a run

If you need to stop a live run immediately, `docker compose stop` pauses the container without deleting state. To abandon a workflow while the city is running, `gc convoy delete` previews which beads would be closed; add `--force` only if you intend to abandon that workflow. Leave off `--delete` to preserve the bead history:

```sh
docker compose exec -T -w /factory/city city gc convoy delete WORKFLOW_BEAD_ID
```

If a launch was interrupted before printing the workflow ID, check the run’s `dispatch.json`. If it is incomplete, look up the original run ID in the city store (replace `RUN_ID`):

```sh
docker compose exec -T -w /factory/city city gc bd list --all --limit 0 --metadata-field 'gc.var.run=RUN_ID' --json
```

Look for a `gc.kind=workflow` record whose `gc.formula_name` matches the run manifest. A matching root lets you inspect the original workflow with `gc bd show`; it is not a reason to launch a replacement. No match or multiple roots is inconclusive. Keep the dispatch record for diagnosis; the launcher deliberately refuses to retry an ambiguous submission.

## Provider-error diagnostic and current limitation

`bash infra/tests/probe-provider-error.sh quota` builds the separate rehearsal image and runs a synthetic failing Cursor CLI in a disposable container with no network, login or live volumes. It submits one workflow and observes at most two failed CLI starts or 120 seconds, saves evidence to the printed temporary directory, and removes the container. Exit 1 with `automatic_retry_observed` means a second startup was seen; exit 2 is inconclusive or a diagnostic/precondition error, never acceptance. Other command failures may also exit nonzero; inspect `result.json` and logs rather than interpreting the exit alone. `rate-limit` and `model-unavailable` modes exist but have not yet been exercised.

The historical unguarded quota probe saw two `composer-2.5` invocations about 31 seconds apart with the workflow pending. It did not establish the real CLI's error format or account exhaustion behavior; formula `max_attempts = 1` is not a provider-start retry cap. The [original slung-root recovery failures](docs/evidence/2026-12-07-cursor-guard/README.md) and [native cook controls](docs/evidence/2026-12-07-guard-diagnosis/README.md) are separate checkpoints. `bash infra/tests/rehearse-cursor-guard.sh quota entrypoint restart cook` reproduces passing recovery of an original **cook-created** workflow; the default `quota` control still uses sling. Both are network-disabled disposable tests, never live recovery commands. Unit checks: `bash infra/tests/cursor-guard-unit.sh` and `bash infra/tests/native-cook-unit.sh`. The installed launcher uses native cook for future launches; none was dispatched during installation. Do not clear markers, change root status, resling, or copy the diagnostic PATH override into the live city.

If a **real** provider/quota failure occurs, do not relaunch, tier up or switch providers; preserve evidence and use the existing container pause command (`docker compose stop`, without deleting volumes) if dispatch must be stopped. Resume only after diagnosing the failure and checking the approved route/allowance.

<a id="worker-only-guard-stop-recover-or-roll-back-candidate-not-installed"></a>

## Worker-only guard: stop, recover, or roll back

This procedure is for the **GC provider command** layout, not a global `cursor-agent` replacement. `cursor-agent status/login/models` are operator commands; `/opt/factory/pilot-workflow/cursor-guard status` reports the guard. The passing offline paths and the two misleading stop signals are in the [worker-guard evidence](docs/evidence/2026-12-07-worker-guard/README.md). None of the following authorizes a live change.

**Stop and verify.** Freeze all operator launches and resumes. Record the Compose project, container ID/start, mounts, current session IDs/workflow roots, and `pilot-run status RUN`. In the target city's `/factory/city`, run `gc suspend --json` and verify `.city.suspended == true` in `.gc/runtime/suspension-state.json`. This prevents new starts; it is **not** a kill switch for a running CLI. Use `gc session list --state all --json` to identify each active/creating/draining model session; run `gc session suspend EXACT_SESSION_ID --json`. Do not wake sleeping sessions to test the stop. Check the recorded runtime PIDs **and their descendants** (PID plus process start ticks, not PID alone); inspect the process table for any remaining Cursor/guard runtime. Do not log argument lists containing prompts or credentials. In the rehearsal all four identities had to stop executing within 60s and the session subsequently had to settle to asleep/suspended. A reply saying `suspended`, an empty tmux list, and TERM to the wrapper alone are not proof. If any CLI cannot be accounted for, times out, or another start occurs, stay stopped: no clear, rollback, or resume. If needed, use the existing container-stop procedure without deleting volumes. Treat a later restart as a separate operational decision.

**Choose recovery by state**, under `/factory/city/.gc/runtime/cursor-guard/`:

- **Complete `hold/incident.json`:** preserve the incident, `last-cli`, native-suspend log, run manifest/dispatch, gate results and worktree state. Verify the original workflow ID, claimed leaf and whether it already committed; check the provider condition and allowance without a paid probe. With work reconciled and authority to recover, `cursor-guard clear EXACT_INCIDENT_ID --reason 'specific reason'` (use the absolute guard path above) archives the incident under `history/`. Verify history and native suspension. Clearing the incident does not release session holds. Before resuming, use `gc session list --state all --json` and the recorded workflow/leaf to identify any held sessions needed for recovery; verify unrelated smoke sessions remain suspended. If a required held session cannot be identified unambiguously, stay paused rather than waking by role or alias. Only with explicit approval to release dispatch, run `gc resume --json`. City resume does not clear individual holds: recheck session state, then with explicit approval for the identified sessions, run `gc session wake EXACT_SESSION_ID --json` only for required sessions that are still held. Leave unrelated sessions suspended. Observe the **original** run with a bounded wait. Never re-sling to get around a hold. Child exit 129 is held conservatively; wrapper HUP is not proof of child success.
- **`inflight/` or incomplete `hold/`:** could be an active CLI or a crash before its result was recorded. Stop as above. An empty marker, an available lock, and the absence of `incident.json` are not proof of failure or success. Do not use `clear`, manufacture an incident, or delete the marker. Preserve the entire guard state and work evidence with restricted permissions. If there is unaccounted-for work, ambiguous spend, or a live descendant, leave the latch in place. Manual repair requires an explicit operator decision. In an exclusive maintenance window, hold the launcher's `launch.lock` and the guard's existing `lock` with nonblocking `flock` (never unlink a lock); recheck native suspension, stopped runtimes and unchanged state **under the locks**. Archive the original marker by same-filesystem rename to a unique, never-overwritten history directory together with `last-cli` and a record of the evidence, operator, reason, and unresolved outcome. If verification or archival fails, retain the deny state and stop. Verify the archive and that native suspension remains set before releasing the locks. Do not resume as part of repair. This exceptional manual repair has not been rehearsed on production.

**Paired recreation or rollback (maintenance approval required):** Follow the [exact image-pair procedure](docs/evidence/2026-12-08-worker-guard-package/exact-rollout.md). Do not swap in the source-built opt-in target: it changes the gate and baked template. Do not roll back to the prior live image alone: its baked launcher differs from the actual installed preimage. Use the two pinned images and the paired Compose override; stop, verify suspension, save the stock config preimage (reuse the saved stock backup if already guarded), pair and verify the config while stopped, then use **create → inspect → start**. Preserve both volumes and incident history. Verify the full provider route, health, existing completed run and absence of new worker starts while suspended. Never bypass pending work or an unresolved guard incident by restoring the unguarded launcher. Installation while suspended and dispatch release require separate approvals.

## Suspended Option C and Composer profile migration

**Do not run this procedure without separate maintenance approval.** Request approval only after the exact pair passes the uninterrupted disposable replay and the rollout changes pass review. The approval must name the maintenance window and the image/config pair. This procedure is for the existing guarded city; it does not release dispatch. Use the [pinned images and offline evidence](docs/evidence/suspended-profile-rollout/README.md) and the [rollout plan](docs/plans/2026-12-08-1853-feat-suspended-profile-rollout-plan.md). The `candidate` and `guarded` below are the full local Linux arm64 image IDs recorded there. Do not substitute a tag, the original fresh-volume profile image, or the stock seed.

1. **Freeze and capture the baseline.** In the approved window, verify Docker context `desktop-linux`, project `gascity-factory`, service `city`, the exact running container ID and start time, and both existing local volume identities: `gascity-factory_city-data` at `/factory` and `gascity-factory_city-home` at `/home/factory`. Confirm the guarded image, expected service settings, and local availability of both pinned images. Match the installed `city.toml` digest and metadata to the [guarded installation record](docs/evidence/2026-12-08-worker-guard-package/suspended-installation.md). Require the approved role settings and resolved provider, including `command = "/opt/factory/pilot-workflow/cursor-guard"`. Compare the running launcher, guard, gate helper, CLI and symlinks to the [reviewed guarded image](docs/evidence/2026-12-08-worker-guard-package/exact-verification.json), not just the container image ID: recreation discards writable-layer edits. Stop if anything differs from the approved baseline; do not adopt drift by taking a new backup. Freeze operator prepares, launches, resumes and wakes, and any other access that could write the volumes. Verify persisted `.city.suspended == true` and complete bootstrap with neither pending marker. Require no open or ambiguous workflow, queued work, active or sleeping model session, worker or descendant, or guard `hold`/`inflight`. Check the process tree as in [Stop and verify](#worker-only-guard-stop-recover-or-roll-back); closed session records alone do not establish that start or nudge processes have exited. Do not clear a latch to make preflight pass.

   Capture all sessions, the authoritative bead inventory (`gc bd list --all --limit 0 --json`), the durable event sequence, guard history, pilot `HEAD` and `refs/heads/main`, and the exact `pilot` rig path. Census every `/factory/pilot-runs/run-*`: record hashes and metadata for the manifest, dispatch, native `cook.json` where present, and gate evidence. Include older sling dispatches. Match each confirmed root one-to-one to a closed `gc.kind=workflow` root with the same `gc.var.run` and `gc.formula_name` in GC, and account for every pilot workflow root. Record `gc.outcome` separately from identity. For a closed red failure, preserve the failed red evidence and record green as absent; do not require both passing gate files as the successful fixture does. Compare the recorded inventory, including absences and outcomes, after each start. List truly prepared-only directories separately; an empty or malformed dispatch, a partial launch, a duplicate, an unreadable record, or an unmatched root blocks maintenance. Do not infer dispatch state from a directory name or `pilot-run status`. Record private digests of the full resolved Cursor provider, `city.toml`, `packs.lock`, both role `agent.toml` files and both old gate wrappers, plus both formulas' source paths, hashes and compiled gate paths. Do not print raw provider config, process arguments, or credentials.

2. **Stop, recheck, and save the guarded preimage.** Stop the verified container ID with its 45-second grace period. Recheck both mounts and zero running users of either volume. Run the stopped-volume checks before each write and again before either controller start: persisted suspension, bootstrap marker and no pending markers, matching readable Git commits, `gc --city /factory/city rig list --json` showing exactly one `pilot` at `/factory/pilot`, unchanged protected files and run census, and a complete, [classified event range](#check-the-suspended-event-range) since the recorded cursor. A normal controller shutdown is allowed; a worker/session/queue/incident change is not. Use a data-only read-only job, not the bootstrap entrypoint, for the rig and Git checks. Compare its results to the running preflight. If any check cannot be established while stopped, do not start a controller to fill the gap.

   Use the [pairing helper](infra/option-c/config-pair.py) through the inspected one-shot job pattern below. Before `backup`, check that the five managed files have no extended attributes and that each parent directory has no default ACLs that would change replacement permissions; the helper refuses both conditions during `backup` and pairing. Save `backup` from the guarded image to a new `0600` file on persistent off-volume storage in a `0700` directory (`umask 077`, no clobber). Record its checksum and run `verify-guarded` with that file on stdin. Save the actual guarded preimage, not the stock backup from the earlier guard installation. Do not back up `city-home`, auth files, or the database, and do not log or commit the private backup.

3. **Pair and start only the inspected candidate.** Run `install` with the candidate and the saved backup on stdin. It adds the protected pack import, replaces only the two managed prompts, and retires the two verified local catalog formulas. It leaves `city.toml`, role settings, and the old gate wrappers in place. Do not use `install-config` or bootstrap to change the layout. Create the replacement with the three reviewed Compose files below; inspect the sole `created` container before starting by full ID. Require the exact candidate image, the normal bootstrap command and user, `init`, capability drop, `no-new-privileges`, the reviewed healthcheck and expected network/port settings, and only those two existing mounts. Independently run `verify-migrated` and repeat the stopped-volume checks using the candidate before start. No job may still be running when the controller starts.

4. **Accept while suspended.** From inside the inspected container, require HTTP 200 at `http://127.0.0.1:8372/v0/city/first-factory/status`. Require Docker health and all four bounded checks from `gc doctor --check config-valid,config-refs,config-semantics,controller`. The healthcheck confirms the guard route, not quiescence. Compare the resolved provider and role settings to baseline. For both `catalog-cli` and `catalog-whitespace`, `gc formula list --json` must report the source under `/opt/factory/pilot-gates/formulas`; separately, `gc formula show FORMULA --json` must compile exactly the red then green exec checks at `/opt/factory/pilot-gates/assets/pilot/check-red` and `/opt/factory/pilot-gates/assets/pilot/check-green`. Compare pinned skill, profile, launcher, guard, validator and gate hashes and protection with the exact candidate image, then run `python3 -I /opt/factory/pilot-workflow/validate-profile.py` from `/factory/city`. Recheck suspension, pilot refs, full run census and authoritative roots, sessions, queues, guard history, and absence of new worker activity at startup and over at least one normal reconcile interval (35 seconds in rehearsal). Check continuous durable event coverage and process state; a quiet final process list alone cannot rule out a transient start. Use `pilot-run status` only to inspect legacy runs. Do not run legacy `wait`/`review`, rewrite legacy records, prepare, launch, wake, resume, or invoke Cursor, including account commands.

5. **Reverse only from a known state.** For an image, health or config failure, collect the runtime comparison if the candidate started and stop it. Restore only once the running and stopped evidence affirm unchanged work/incident state, persisted suspension, exclusive mounts and the exact target and backup. For an interrupted pair, use `recover` with the guarded image and original backup; it restores the recognized guarded preimage. For a completed migration, first verify `verify-migrated`, then use `rollback` with the guarded image and original backup. `recover` and `rollback` both refuse unknown file states. For a partial import, use the image that can resolve the verified current pack layout for the read-only rig check; do not start either entrypoint to diagnose it. Run `verify-guarded`, recreate the exact **guarded** image with the same Compose files, inspect it, and repeat all stopped checks before starting. Repeat health, provider, suspension, activity and full inventory comparisons for another reconcile interval. The guarded formulas must have the captured source hashes and compiled paths under `/factory/city/assets/pilot`, not the candidate paths.

**Stop and leave stopped** if a worker starts, suspension is lost, sessions/queues/incidents change, or target, mounts, backup, events, or file state cannot be verified. Do not restore, restart, remove volumes, or bypass a latch. Preserve the evidence for investigation. Successful installation or rollback leaves the city suspended.

### Command references for an approved window

- **Docker target:** Use `docker --context desktop-linux` for every operation, including inspect, volume checks, jobs, stop and cleanup. Use `exec` against the inspected full container ID for HTTP, GC and file probes; the service has no published host port.
- **Compose:** From the repo root use `docker --context desktop-linux compose --env-file /dev/null -p gascity-factory -f compose.yaml -f infra/worker-guard-exact/compose.yaml -f infra/worker-guard-exact/compose-guarded-health.yaml`. Clear conflicting Docker/Compose environment overrides and check the resolved config and both volume identities first. Set `GC_WORKER_GUARD_IMAGE` to the verified local ID for the current step. Use `create --no-build --pull never --force-recreate city`, inspect, verify the pair again, then `docker --context desktop-linux start` the inspected full ID. Never use `compose up` for the swap. Both endpoints here are guarded, so use the guarded-health override for both.
- **One-shot job:** Adapt the inspected `job` and `paused_probe` patterns in the [disposable harness](infra/tests/rehearse-suspended-profile-rollout.sh); do not run the harness or its successful-fixture census against the live city. Use `docker --context desktop-linux create -i --pull never --network none --read-only --cap-drop ALL --security-opt no-new-privileges:true --log-driver none`, `--tmpfs /tmp:rw,nosuid,nodev,mode=1777,size=64m --env HOME=/tmp/gc-home`, and only the verified data volume with `volume-nocopy` at `/factory`. Use `--entrypoint /usr/bin/timeout`, the exact image ID and `-k 2 40 python3 -I -c "$(<infra/option-c/config-pair.py)" ACTION` for pairing; pass the backup on stdin except for `backup`. Do not set fixture or city-root override variables. Use a read-only data mount for probes, backup and both verify actions; use read-write only for `install`, `recover` and `rollback`. Inspect the created job's image, user, command, mounts and isolation, recheck exclusivity and run by full ID with `start -ai`. Verify its exit and remove only that job by ID. The pairing helper checks files and suspension; the operator must enforce Docker identity, volume exclusivity, the rig probe and the runtime comparisons.

### Check the suspended event range

Capture the starting and ending sequence with bounded `gc events --seq`. For the stopped check, take the end from the final line of the persisted journal; it must be at least the last sequence observed while running. From `/factory/city/.gc/events.jsonl`, collect a private JSON Lines file containing only `seq` and `type`. Verify the journal is readable and, when stopped, still contains the original starting sequence. Before using the final collected sequence as `END`, reject the journal if any collected record has a sequence greater than that final sequence. The running check stays bounded by the observed API head instead. The check below takes numeric `START` and `END` and the private `EVENTS` path. Require an integer `seq` on every collected record before filtering to the requested range. In the verified suspended intervals, including the guarded and candidate stop paths from the exact disposable replay, only `controller.started` and `storage.binding.not_configured` occurred; an unfamiliar type is not proof of quiescence. A sequence gap, unexpected type or unclassifiable journal blocks a start or restoration. The rehearsal check uses this same allowlist.

```bash
jq -es --argjson start "$START" --argjson end "$END" '
  def integer: type == "number" and . == floor;
  all(.[]; (.seq | integer)) and
  ($end >= $start) and
  (map(select(.seq > $start and .seq <= $end)) |
    length == ($end - $start) and
    all(to_entries[];
      .value.seq == ($start + .key + 1) and
      (.value.type == "controller.started" or .value.type == "storage.binding.not_configured")))
' "$EVENTS"
```

## Operator-only helper rollout and rollback

The completed install replaced only `/opt/factory/pilot-workflow/pilot-run`; `/usr/local/bin/pilot-run` remains a symlink to it. It used root execution for this root-owned file, syntax/checksum-verified staging, preserved backups and atomic rename. City health remained HTTP 200, session locks were unchanged and no workers started. No image build, restart, `install-config`, reload or pilot launch was required. Per-run checksums, backup paths and smoke results are retained in scratch `operator-install.json` and `final-verification.json`.

For a future reviewed CLI-only replacement (run from the repo root; do not overwrite an unexpected installed version):

1. Record `docker compose ps`, `docker compose exec -T -w /factory/city city gc session list` and the city health response. Verify `docker compose exec -T city readlink /usr/local/bin/pilot-run` is `/opt/factory/pilot-workflow/pilot-run`. Record host `shasum -a 256 infra/pilot-workflow/pilot-run` and installed `docker compose exec -T city sha256sum /opt/factory/pilot-workflow/pilot-run`; compare host bytes with the accepted review snapshot, not just an arbitrary checkout. Record the actual installed preimage for rollback: in the completed install it differed from the host pre-fix snapshot.
2. As root (`docker compose exec -T --user root city sh -ec '…'`), choose a unique backup name under `/root/operator-backups/`, create that directory if needed, and `cp -p /opt/factory/pilot-workflow/pilot-run "$BACKUP"`. Record its checksum and verify it matches the pre-install file. Keep this root-owned, metadata-preserving backup; the completed install also kept a volume-backed copy under `/factory/operator-backups/`, owned by `factory` because of volume permissions.
3. Require an unused staging path, then copy **only** the reviewed host helper: `docker compose cp infra/pilot-workflow/pilot-run city:/tmp/pilot-run.staged`. As root, run `bash -n /tmp/pilot-run.staged`, compare `sha256sum /tmp/pilot-run.staged` with the accepted host hash, and set mode `0755`; confirm owner `root:root`. Confirm staging and target share a filesystem (`stat -c %d` on each). Only then run `mv /tmp/pilot-run.staged /opt/factory/pilot-workflow/pilot-run` as root. If any check fails, stop without replacing the target; remove the stage.
4. Verify installed hash, `0755` mode, `root:root` owner and unchanged symlink. Use `pilot-run status` and `pilot-run wait RUN_ID --timeout 10s` via Compose for a recorded completed run, not a new launch. Recheck health and sessions against the baseline and remove any staging leftovers.

To roll back **only this helper**, select the recorded root-owned backup (set `BACKUP` to its exact path inside the container). Require an unused rollback staging path. As root, `cp -p "$BACKUP" /tmp/pilot-run.rollback`, verify the staged checksum against the recorded pre-install hash, run `bash -n /tmp/pilot-run.rollback`, and check owner/mode and same-filesystem placement as above. Then `mv /tmp/pilot-run.rollback /opt/factory/pilot-workflow/pilot-run`; verify the restored hash, symlink, health and existing-run `status`. Do not restore the whole workflow directory or change live config/state. The root backup, like the replacement, is in the container’s writable layer; preserve it separately before recreation. Rollback is available by this file-replacement method; an actual rollback/reinstall cycle was not part of the completed verification.

## Reproduce the setup

Host `infra/pilot-workflow/pilot-run` already contains the reviewed helper. The Dockerfile copies the workflow directory into the image and creates the command symlink, so a future authorized rebuild includes it without relying on the running container’s replacement. The operator-only install did not update the existing image: recreating from that old image would revert the helper. A CLI-only update needs no `install-config`; use it only when installing formula/template changes.

Fresh city volumes seed the pilot config from the image. The commands below build the **stock** image; do not use them against a volume configured for the worker guard.

**Before a separately authorized stock upgrade on an existing city, freeze new launches and verify quiescence.** Let already-dispatched workflows finish on the current image, or explicitly cancel them and verify closure. Check Gas City state and the run dispatch records: no open or in-progress workflows, no unresolved dispatches, and no workers or gates still running. Close or durably suspend idle model sessions, including smoke sessions; Gas City can resume an asleep conversation after a restart. Do not rebuild unless these checks pass, and keep new launches frozen through the upgrade. `pilot-run launch` checks `config_sha256` before dispatch, but the gates do not recheck it, so a resumed workflow could otherwise run against different gates.

Then build the image and, if installing new pilot config, install those files into the live volume once:

```sh
docker compose up --build --wait --wait-timeout 180
docker compose exec -T city pilot-run install-config
```

`install-config` adds the pilot formulas, two roles and check entrypoints and updates the bootstrap cap. It refuses to overwrite a locally edited pilot file. Gas City 1.5.1 counts the native deterministic control dispatcher as a session, so the workspace cap is two: dispatcher plus one model seat for the sequential workflow. The helper only launches one pilot workflow at a time.

The image verifies and extracts two skills from a pinned Superpowers revision: test-driven development and verification before completion. Gas City 1.5.1 does not copy skills into Cursor’s discovery directories. The role instructions instead tell Cursor to read the pinned `SKILL.md` files directly from `/opt/factory/pilot-workflow/skills/`. The stock Superpowers formula and CE are not imported.

Run `bash infra/tests/rehearse-pilot.sh` for the gates, `bash infra/tests/rehearse-pilot.sh isolation` for scope and failed-run isolation, or `bash infra/tests/rehearse-pilot.sh restart` for the restart drill. These replace Cursor with a fixture in a disposable container with no network or access to live volumes. The isolation suite rejects a test edit and a separate non-test out-of-scope file, retains failed commits plus injected dirty/untracked residue, then checks that a successor starts clean at the same base/profile/config and passes without inheriting either failed commit. Failed runs remain unreviewable and `main` remains unchanged. This is engineering isolation for the disposable pilot, not a hostile-worker sandbox. The restart drill restarts after the implementer claims its bead but before it writes anything; it checks that a second launch is refused and the original workflow reaches a reviewable commit. It does not establish recovery from partial edits or an unreported commit.
