# Experiment registrations

Commit `<id>.json` here **before** the first run. See the [experiment protocol](../plans/frontier/phase-2-design.md#3-experiment-protocol) and [offline commands](../../infra/pilot-telemetry/README.md#phase-2-experiments). Do not commit the unit metadata, ledgers, candidates, held-out materials, or raw receipts. A held-out task set is identified here only by its version name, digest and scored count.

Use the §3.3 fields and these additional pins:

| Registration field | What to record |
|---|---|
| `freeze.image_sha256` | Image digest, without the `sha256:` prefix. |
| `freeze.cursor_agent_version` | Exact installed version; use `not-used` for a run that doesn't invoke it. |
| `freeze.prompts_sha256`, `freeze.gates_sha256`, `freeze.oracle_sha256` | Digests of the frozen input or its manifest of digests. Include the same attempt and wall-time caps for both arms in the gate receipt. Pin even unused inputs with the digest of an empty manifest. |
| `freeze.analyzer_sha256`, `freeze.units_sha256` | Output of `experiment.py analyzer-sha256` and `experiment.py units-sha256 <approved-unit-metadata>`. |
| `pools` | Per-arm quota window: `cursor:own`, `cursor:third_party`, `claude:five_hour`, or `claude:weekly`. Use the same window for both arms of A/A. It is the pool that calibration, attribution and sizing measure. |
| `quota_caps` | A cap in percentage points for every pool of every provider in `pools`, and no other: a Cursor experiment names both, e.g. `{"cursor:own": 40, "cursor:third_party": 10}`. Reaching any cap stops further runs, whichever pool the arm names. |
| `baseline_quota` | E3 only: `pool` (same as arm B), `points`, `task_runs`, and `evidence_sha256` from the measured E1 baseline. |
| `retry_of` | Only for a registered A/A bias rerun or E2 qualification retry: SHA-256 of the previous report. Check that the previous report has no `retry_of`; the runner reports ancestry but does not open the referenced report. |
| `replacement` | Only for an A/A range failure: `prior_id`, `registration_sha256` (earlier committed registration), `ledger_sha256` (earlier ledger as written by the runner), and `tasks` (old opaque scored IDs mapped to new reserve IDs). |

Use these rule IDs and design fields. Entry names under `arms` are physical half-block labels. Their values are digests of the exact profile or review configuration, not model names. For worker manifests, hash the committed `profiles/<profile>.json` named by W6; this is not W6's aggregate `config_sha256`.

Use `variable: "planner"` only for a planner comparison under `ab-v1`. In that comparison, freeze the plan and bead list per task and arm; the base, spec and oracle still match across arms. Other comparisons use the same plan and beads for both arms.

| Rule | Arms | `runs_per_arm` | `primary` | `extension` | `task_set.tasks` |
|---|---|---:|---|---|---|
| `e0-v1` | A | 2 | `task_success` | `none` | Three or at least five scored dev tasks, not the easy control |
| `aa-v1` | A, B | 1 | `task_success` | `none` | 12 scored tasks, not the easy control |
| `e2-v1` | A | 2 | `defects_caught` | `none` | 36 packets |
| `e3-v1` | B (review/fix only) | 1 | `oracle_transition` | `none` | Gate-passing scored E1 candidates, up to 24 |
| `e4-v1` | A (Composer), B (alternative) | 1 | `defects_caught` | `none` | 36 packets |
| `ab-v1` | A, B | 2 | `task_success` | `ab-v1` | 12 scored tasks |

A/A uses `variable: "none"` and the same profile digest twice. Use `exclusions: "infra-v1"`. For a different committed registration use a new ledger. Do not edit the initial registration to accommodate a run or the results.

For an A/A reserve swap, commit a new registration under a new ID, leave the prior registration intact, and update the task-set, plan and units digests for the revised set. Preserve the other frozen inputs, run parameters, and retained unit metadata. Use opaque IDs only. The swap keeps prior quota spend and only reruns replaced pairs; a slot may be swapped once.
