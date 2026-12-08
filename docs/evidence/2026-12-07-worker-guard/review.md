## Review

### Finding: P2 — rollout checkpoint links are incomplete

**Locations:** `PILOT_RUNBOOK.md:83,94`.

Both links point to `docs/evidence/2026-12-07-worker-guard/README.md`, which is absent. Consequently, the proposed rollout’s instruction to obtain pinned hashes from that checkpoint cannot currently be followed. `sources.sha256:1–9` records inputs, but not the rendered cook-enabled helper’s hash.

Also, `verified-settled.log:1–7` records an **exit-1 run, `6GWo8wNH`**, not the successful settled checkpoint. This does **not** invalidate the separately inspected passing results.

**Smallest fix:** add the checkpoint index, identify successful settled run `2l00ZArk`, label the failed run historically, and record the rendered helper hash before requesting rollout approval.

### Correct: earlier account-namespace issue is addressed

The candidate uses a provider-specific command rather than globally replacing `cursor-agent`. The rehearsal verifies stock account `status/models/login`, denies mixed worker arguments while held, and preserves the incident (`infra/tests/rehearse-cursor-guard.sh:126–138`; `results/quota-help/accounts.txt:1`).

Resolved-route evidence retains native resume flags and process names while changing only the command (`results/settled/guarded-route.json:1`; `restored-route.json:1`). This addresses the prior P1 without introducing a broad account-command bypass inside the guard.

### Correct: stop evidence distinguishes termination from acknowledgements

The current harness checks PID **and start ticks** for wrapper, CLI, child and grandchild; it bounds termination and separately waits for session settlement (`infra/tests/rehearse-worker-lifecycle.sh:72–114,150–157`).

The controls are important:

- **Wrapper-only TERM is insufficient:** explicitly checked at lines 147–150.
- **City suspension is insufficient:** `results/city-pause-only/stop-city.json:1` reports success, while `stopped-3.json:1` shows all four processes still sleeping; `city-pause-only.log:9–10` records the timeout.
- **Session close alone can race:** `results/close-race/session-close.json:1` reports closed, but `calls.json:48–69` records a third CLI start. This is a negative control, despite the older control harness exiting successfully.

For the settled run, stops took **1s, 17s and 35s** (`results/settled/stop-times.txt:1–3`). The full `2l00ZArk/drift-observation.log:155–196` distinguishes first-use calibration drift from the tested session’s subsequent **user-hold** drains. The run also retained unchanged hook bytes and finished with no sessions (`2l00ZArk/final-sessions.json:1`).

### Correct: resume and original-workflow safeguards are evidenced

The held-wake test attempts native wake plus premature city resume, then requires another guarded denial/native suspension without another managed CLI entry (`infra/tests/rehearse-worker-lifecycle.sh:158–180`). Compact evidence records the wake/resume acknowledgements, passing denial check, one CLI call and stopped processes (`results/held-wake/{wake-held.json,premature-resume.json,held-wake-check.txt,final-count-check.txt,held-wake-processes.json}:1`).

The cook patch preserves launch locking, attempted-dispatch exclusion and the write-ahead marker, and validates one cook response against the formula/root mapping (`infra/experimental/pilot-run-native-cook.patch:4–28`).

Actual results support:

| Case | Observed calls | Outcome |
|---|---:|---|
| quota-help | One failure + two recovery calls | Original `ff-wl5` passed |
| rate-limit | One failure + two recovery calls | Original `ff-mzd` passed |
| model-unavailable | One failure + two recovery calls | Original `ff-2yb` passed |
| fresh-quiet | Two normal calls | `ff-9o8` passed |

Evidence is in each case’s `calls.json`, `dispatch.json`, `fixture-claims`, `red.json`, `green.json` and `wait.txt`. Requested model remains `composer-2.5`. **Fresh-quiet is not a restart test**: fresh skips `exercise_hold`, which contains the restart (`rehearse-cursor-guard.sh:140–141,191`).

### Correct: stale-marker and rollback policy remains fail-closed

The guard reserves before invoking Cursor, refuses abandoned reservations, retains partial holds and requires a matching incident plus successful native suspension before archival (`infra/experimental/cursor-guard:40–57,62–78,94–103`). Actual child HUP now has an explicit conservative hold test (`infra/tests/cursor-guard-unit.sh:124–131`).

The runbook appropriately requires process/work reconciliation, existing-lock acquisition, evidence-preserving archival, no implicit resume, and no rollback around unresolved incidents or pending workflows (`PILOT_RUNBOOK.md:85–97`). Settled before/after file identities match, and rollback doctor evidence records four passing checks (`results/settled/{before-files.txt,after-files.txt}:1–6`; `rollback-doctor.txt:1–6`).

### Operational limits and release gates

- These are **offline fixture results**, not proof of real mid-session quota/429 handling, zero-exit semantic errors, served-model identity or billing.
- Wrapper-only cancellation remains unsupported. Exceptional abandoned-marker repair remains manual and is not exercised by these harnesses.
- Before live installation: complete checkpoint packaging, prepare and verify the reproducible image/source path, obtain owner approval, then perform the exact-target/preimage/backup and suspended health checks in `PILOT_RUNBOOK.md:94–97`. Dispatch release is a separate decision.
- This does not close Phase 1a: hardening and versioned-profile/model-attribution gates remain (`gas_city_software_factory_setup_brief.md:292–295`).

### Merge verdict: **OK with notes for the offline experimental checkpoint**

**Yes—sufficiently evidenced to prepare an owner-approved rollout package**, subject to the evidence-index correction above. No P0/P1 implementation defect was established in this bounded review.

**Live installation and dispatch authorization: BLOCK pending the documented preparation gates and explicit owner approval.**

Read-only inspection only; no tests, Docker, network, probes or edits. This assessed the named current artifacts and supplied patch, not a verified committed-range diff from `f61347b`.