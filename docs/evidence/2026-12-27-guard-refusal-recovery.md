# Recovery after a guard hold (Lane B P6)

Initial runs on December 27, 2026 at `1c3c794`, with the guard merged in PR #60 and Gas City 1.5.1.

**Result:** Gas City claims ready work again after a guard hold is cleared and the city resumed. With `gc resume` alone it can take up to about six minutes. With `gc reload` straight after `gc resume`, the first ten reload runs claimed within 29 s. The design's P6 fallback and a guard change are not needed.

## Operator steps

In `/factory/city`, after reconciling the stopped work as the [runbook](../../PILOT_RUNBOOK.md#worker-only-guard-stop-recover-or-roll-back-candidate-not-installed) describes:

1. `/opt/factory/pilot-workflow/cursor-guard status` to get the incident ID. If it lacks `reaped_all: true` and is not a gate hold, restart the container first.
2. `/opt/factory/pilot-workflow/cursor-guard clear INCIDENT_ID --reason 'specific reason'`, once per marker. Check that `status` reports `clear`.
3. `gc resume --json`
4. `gc reload --json`

The order of 3 and 4 matters: a reload while the city is suspended caches the empty result again.

## Cause

1. On a tick while the city is suspended, the controller builds an empty demand result and caches it (`cmd/gc/build_desired_state.go`, `cmd/gc/city_runtime.go`, v1.5.1).
2. `gc resume` finds a live controller and no `[api]` port in `city.toml`, so it writes `suspension-state.json` itself. That path does not wake the controller.
3. Each 30 s patrol reuses the cached result unless a session or a ready bead has changed. Suspension is not part of that check.
4. The cache expires after five minutes, and the next patrol sees the work.

`gc reload` runs a controller tick that always rebuilds demand, even when the config has not changed.

Slice 0 stopped watching too early. In `lane-b-p6-refuse-549c1292` the last forced rebuild was at 11:58:14 and the city resumed at 11:59:00, so the cache could not expire before 12:03:14. The probe gave up after 180 s, at about 12:02.

It was not session backoff, quarantine or claim ownership. The refused launch counted as one start-up failure, no session was quarantined, and the bead stayed open and unassigned.

## Runs

```sh
python3 infra/tests/rehearse-guard-recovery.py --image PROJECT-city --stop refusal --recover reload \
    --hold-seconds 0 35 65 125 330 --output runs.jsonl
```

Each run uses one disposable, network-none city with a fake CLI. A pass needs one launch after recovery, the original bead claimed and closed with `gc.outcome=pass`, no quarantine and no new suspension. "Held" is the wait between the stop and the recovery. Claim times have one-second resolution.

| Stop | Recovery | Held (s) | Resume to claim (s) |
|---|---|---|---|
| Launch refused by a gate hold | clear, resume, reload | 0, 35, 65, 125, 330 | 29, 12, 10, 10, 13 |
| CLI exits 1 | clear, resume, reload | 0, 35, 65, 125, 330 | 29, 9, 12, 13, 11 |
| Launch refused by a gate hold | clear, resume (control) | 35, 95, 180 | 321, 263, 174 |
| CLI exits 1 | the restart script | 35, 95, 240 | 321, 263, 117 |

In the three control runs, demand reappeared 326 to 330 s after the last forced rebuild, whatever the hold time. The control fails if work is claimed within 60 s, so it shows that the reload is what shortens the wait.

### Review reruns with refusal counting

The earlier 16 runs used an earlier build from the same branch and did not count refusals: the CLI call log only shows launches that reach the CLI. The rehearsal now counts one to four pre-recovery guard starts from the incident's `native-suspend.log` and checks for quarantine during the hold and after recovery. In the CLI-exit case, the first guard start is the exit that caused the hold, not a refusal.

The original local image was no longer present. The reruns used `gascity-p6rec-city` rebuilt from the same worktree, image ID `sha256:e64f16519a4010f1fbc55df96617e1cb6f88678c7a9b596b1c16a4c024e96efd`.

| Stop | Recovery | Held (s) | Guard starts | Refusals | Resume to claim (s) |
|---|---|---:|---:|---:|---:|
| Gate hold refusal | clear, resume, reload | 35 | 1 | 1 | 9 |
| Gate hold refusal | clear, resume, reload | 125 | 1 | 1 | 10 |
| CLI exits 1 | clear, resume, reload | 35 | 1 | 0 | 8 |
| Gate hold refusal | clear, resume (control) | 35 | 1 | 1 | 323 |

All four passed with one pre-recovery guard start and no quarantine. The counted runs support the same P6 conclusion: reloading after resume avoids the cache delay without a guard change.

### One-off runs

Three one-off runs used a local script that is not in the repository:

| Case | Recovery | Resume to claim |
|---|---|---|
| Container restarted under the hold | clear, resume, reload | 9 s |
| Container restarted under the hold | clear, resume | 300 s |
| CLI exits 1 after claiming the bead | clear, resume, reload | bead closed within 11 s |

In the last case Gas City had returned the claimed bead to open while the city was suspended.

## The restart script

`restart-after-rate-limit.py` runs `clear`, then `gc resume`, and no reload. The rehearsal ran the real script against the real guard, with fake quota readings and a clock moved past the reset. It recovered in all three runs, after up to 321 s. Running `gc reload` after its resume would remove the wait. That change did not alter the script, because Part 4 of the Haiku plan then limited it to the guard's commands and `gc resume`.

**Update, same day (PR #85):** the script now runs `gc reload` once after a successful resume, and the rehearsal holds it to the reload's 60 s limit. Three more runs passed with holds of 35, 65 and 95 s. Work was claimed 9, 16 and 11 s after the resume, with no refused starts.

## Not covered

- A real provider limit, a real CLI or the live factory.
- Leftover edits from a worker that had already changed its worktree. Clean trees are slice 2's job.
- The slice 0 probe `p6-refuse` still resumes without a reload and waits 180 s, so it will time out again. Use this rehearsal instead.
