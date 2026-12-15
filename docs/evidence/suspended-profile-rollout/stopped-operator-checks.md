# Stopped rollout checks: operator recipe and offline evidence

This sheet supplies the checks for the [stopped live operations plan](../../plans/2026-12-13-suspended-profile-live-operations-plan.md). It is not permission to start a controller, mount live data writable, or pair files. Use the [migration runbook](../../../PILOT_RUNBOOK.md#suspended-option-c-and-composer-profile-migration) for Docker job inspection, backup, lifecycle and rollback. Keep a separately approved window and the exact pair. No part of this sheet releases dispatch.

## Freeze inputs

- Use the exact image IDs, controller, volume identities and working tree identified in the plan and runbook. Clear conflicting Docker/Compose overrides. Preserve the expected install and stopped records; never regenerate them to clear a mismatch. Save script, projector, event helper and `config-pair.py` hashes in the private window directory. Use `umask 077`, no clobber and an unused directory. Verify host `timeout` and `python3` are available. The readiness check uses Python’s monotonic clock to enforce the deadline.
- After snapshot A, only the historical `live-stopped-preflight-run.sh` may use the original three-record comparison. Require its successful cleanup and read-only postcheck. Keep its `expected.json` unchanged as `PRIOR`, `observations.jsonl` as `BASE_STORE`, and `events.jsonl` as the initial `PREV`. The `full-store` record in `BASE_STORE` must be unique and show zero sessions, 34 closed beads and three verified roots. Recover the prior provider digest from the historical approved evidence and require the current `guarded-routing` receipt to match. `ANCHOR` is `PRIOR.journal_anchor` (`12011` for the recorded stop); the initial last API `HEAD` is the verified `journal_observed_head` (`12013`). Keep distinct file names for every checked boundary. Do not replace the original store baseline, anchor or journal prefix after a start.
- Refuse any unknown or interrupted layout in this first apply. The fixture exercised clean migration and rollback only. A pending pairing intent leaves the controller stopped; nothing in this recipe qualifies a live `recover` command.

## Exact probe commands by phase

From the repository root, source the [read-only host helpers](../../../infra/operator/suspended-rollout-checks.sh). For the code injected into each **inspected** job or `exec`, use:

```bash
source infra/operator/suspended-rollout-checks.sh
PROBE=$(<infra/operator/live-stopped-preflight-probe.py)
PROJECTOR=$(<infra/option-c/suspended-event-project.py)
PAIR=$(<infra/option-c/config-pair.py)

# With the phase image, data mount and invocation already inspected:
# Use only the --files invocation that matches the phase layout.
python3 -I -c "$PROBE" --files guarded < "$PRIOR"
python3 -I -c "$PROBE" --files migrated "$PAIR" < "$PRIOR"
python3 -I -c "$PROBE" --journal "$PROJECTOR" "$ANCHOR" < "$PRIOR"
python3 -I -c "$PROBE" --store-digest < /dev/null
```

- In a stopped phase, pass each argument vector to a separate bounded runbook job, with no controller entrypoint or home volume. `--files` and `--journal` use read-only data; `--store-digest` alone uses writable data for Beads locks, after that stop's Rule 1 checks. Reuse the inspected one-shot shell prefix `bash -euc 'mkdir -m 700 "$HOME"; exec "$@"' _` in the private tmpfs home and a 40-second command timeout. Inspect mounts, user, image, label, exact command, capabilities, lack of network/ports and exclusivity before starting a job by full ID; require exited 0, remove only the owned job and recheck zero users. Do not use the historical runner for later stops.
- In a running phase, wrap the same argument vectors with `docker --context desktop-linux exec -i -w /factory/city "$CID" /usr/bin/timeout -k 2 40` on the exact inspected ID. Use separate runbook process, HTTP, profile, asset and accepted health checks. `rollout_ready desktop-linux "$CID" 180` checks Docker health, HTTP 200 and bounded `gc doctor --json`. Require its successful receipt, which requires all four named checks to have status `ok`. Any failure invokes the plan's supervised stop rule, not an automatic retry. Reserve time for the stop before entering the phase.
- `LAYOUT=guarded` uses the guarded image, unchanged frozen files, formula sources under `/factory/city/formulas` and compiled checks under `/factory/city/assets/pilot`. For the initial guarded baseline there is not yet a pairing backup. After capturing it, require `verify-guarded` on the exact backup around guarded restore/start checks. `LAYOUT=migrated` uses the candidate image and checks only **unmanaged** files, protected formula sources and compiled checks under `/opt/factory/pilot-gates`. Require `verify-migrated` on the exact backup before and after the candidate's stopped pre-start checks, at both running acceptance checkpoints, and after any candidate stop before reversal. At each running checkpoint, first verify the private backup checksum, then run `python3 -I -c "$PAIR" verify-migrated < "$BACKUP"` via the same bounded `exec`, with `PAIR` loaded from the verified `infra/option-c/config-pair.py`. Require `action: verify-migrated` and `state: migrated`. This action takes a read-only lock; it does not repair files. `--files migrated` alone does not prove the five-file pair. If the running verification fails, do not advance the acceptance cursor. In both layouts compare the resolved provider digest to the approved value, not just the path of the guard.

## Compare and retain each observation

1. Capture `--files` and `--journal` before the store observation. For a running sample read `gc events --seq` using a bounded `exec` on `CID` immediately before projecting. For a stopped sample use the last **verified running API head**, not a presumed journal tail. Reject a head that regresses. Check `rollout_event_range "$MODE" "$ANCHOR" "$HEAD" "$PREV" "$BEFORE_EVENTS"` and store its output. Here `MODE` is `running` or `stopped`.
2. Capture `--store-digest` to `NOW_STORE` and check `rollout_match_store "$BASE_STORE" "$NOW_STORE"`. The comparison uses every field from both lists, with records sorted by ID and object keys sorted. It does not export raw records. A closed non-root change, extra/missing/duplicate record, unknown session state or open bead blocks acceptance even if workflow root counts match.
3. Regardless of the writable probe result, once the job is quiescent capture read-only `--files` and `--journal` again. Compare the file receipts byte for byte, and verify the provider digest in both. Compare the `filesystem-runs` receipt to the first accepted stopped observation across all phases. It includes `launch_lock` (SHA-256 and metadata, or `null` if absent). When the historical prior lacks this field, the first new receipt is the baseline for the lock; it cannot establish what the lock was before that observation. The follow-on probe cannot make a failed store probe pass. Project against the current bounded API head in `running` mode and the same last running API head in `stopped` mode. Check `rollout_event_range "$MODE" "$ANCHOR" "$HEAD" "$BEFORE_EVENTS" "$AFTER_EVENTS"`; require the two projections to be identical if stopped. Only advance `PREV` to `AFTER_EVENTS` on a passing observation. The observer verifies the raw historical prefix; the range helper also refuses any rewrite of the prior accepted projection, even to allowed event types.
4. Require these receipts before the first guarded start, at both running checkpoints for each image, at the final guarded stop after snapshot B, after creating each replacement and before starting it, and for a permitted reversal. Preserve the layout verification and mount/exclusivity receipts separately. If the candidate started, do not reverse without its affirmative running **and** stopped proof and snapshot C as required by the plan. A shutdown, API outage or failed health check is not proof that no work happened.

## Offline evidence

The `--operator-checks` fixture of [rehearse-suspended-profile-rollout.sh](../../../infra/tests/rehearse-suspended-profile-rollout.sh) uses the same probe commands and host comparison helpers on newly named and labelled volumes. It disables the network, publishes no ports, and binds a fake Cursor. It seeds one closed non-workflow bead and a synthetic run directory with dispatch and gate artifacts and a `launch.lock`. It does not dispatch a workflow. The fixture checks the guarded start and stop, candidate start and stop, and rollback. It rejects an unstarted controller, a layout mismatch, a journal gap, an unfamiliar event, and drift in the closed non-root bead despite unchanged counts and roots. An injected failure in the writable probe preserves its exit code and leaves the read-only file and journal receipts. The fixture also refuses managed prompt drift while the candidate is running and unmanaged protected-file drift after that candidate stops. It does not reverse or restart the rejected controller. The host unit tests cover the startup deadline, incomplete and late doctor reports, a stalled doctor attach, and a journal rewrite that uses only allowed event types.

Latest successful fixture: machine-local `${TMPDIR%/}/gc-profile-cutover.h2Y0OSN3/operator/`, exit `0` at `operator-checks-complete`. Retained disposable data/home volumes are `gc-sprofile-h2y0osn3-operator-data` and `gc-sprofile-h2y0osn3-operator-home`. No live volumes, account commands or model calls. Synthetic evidence does not establish a current live store, test Cursor login, or qualify recovery from partial pairing. The implementation review required a fresh pass on the retained real-data clone before the first live window. That pass is recorded below. Do not copy the live-specific three-record expectation onto the clone.

```bash
python3 -B -m unittest discover -s infra/tests -p 'test_live_stopped_preflight_*.py'
bash infra/tests/suspended-rollout-checks-unit.sh
bash infra/tests/suspended-event-unit.sh
bash infra/tests/rehearse-suspended-profile-rollout.sh --operator-checks
```

## Retained staging requalification

Passed December 15, 2026 UTC on `gascity-factory-staging-drill-pipff1ps`. The controller used only the two cloned volumes with no network or ports. After inspecting the existing guarded controller, the operator captured a fresh staging manifest, ran the guarded baseline, paired and accepted the candidate, then restored and accepted the exact guarded pair. All three starts passed bounded HTTP, Docker health and the four named doctor checks. Both running candidate checkpoints independently passed `verify-migrated`. No fault was injected on staging.

All 6 running and 9 stopped observations were rechecked with the retained journal prefix from the earlier pass. The sequence advanced from `12021` to `12027` with only allowed events. Every store receipt matched the same full digest for 0 sessions, 34 closed beads and 3 workflow roots. The historical spot check and guarded formula hashes and check paths matched. Final `verify-guarded` passed. The clone is stopped and both volume pairs had zero active users. The live controller ID, timestamps, image and mounts matched before and after; these Docker metadata checks do not replace a fresh read-only live filesystem and journal preflight.

Machine-local evidence: `~/.local/state/gascity/operator/suspended-checks-requalify.4WuhLBxJ/` (`result.json`, four phase results, `inputs.sha256`, manifests in `stage-snapshot/` and `snapshot-{B,C,final}/`, `observations.tsv`, `*.events*.jsonl`, `*.store.json`, `*.health.json`, and both `candidate-*.pair` receipts). These are staging records, not a live snapshot or live approval. Keep the private pairing backup and the one-off staging command sheets out of Git.
