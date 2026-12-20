# Phase 1b: speed-first profile on paper

The speed-first client in [charter §4.4](../../gas_city_software_factory_setup_brief.md#44-second-profile-as-a-schema-test) values time to an accepted PR over accepted beads per unit of quota. This is a schema exercise, not a dispatch manifest. It does not select a provider, approve spending, or change the live Composer profile.

For this paper design, assume independent beads can use two worker seats while overlapping `Files` still serialize. Use explicit model slugs per role, up to four attempts per bead, and a separately pinned model for an eligible retry. Run two advisory reviews asynchronously after the deterministic gates. Open one small PR per independently verifiable change; leave a dependent chain together when splitting it would make the PRs hard to verify. Keep human merge and record elapsed time from dispatch to human acceptance. Keep test-first work, deterministic gates and external oracle and publisher boundaries unchanged.

## Comparison with the installed profile contract

The comparison uses [the v1 profile](../../profiles/composer-pilot-v1.json) and its [validator](../../infra/pilot-profile/validate-profile.py), not what a JSON document can represent in principle.

| Axis | What v1 accepts | What the paper profile needs |
|---|---|---|
| Role routing | One provider; the test author and implementer must use the same explicit Cursor model and fresh wake mode. | Per-role provider and model bindings with the same guard and quota policy enforced on every path. Allow a different harness in the schema without activating one. |
| Concurrency | One worker seat, one open pilot workflow, and a provider lock over the invocation. | Seat-aware launch and recovery, a shared provider hold, and scheduling that respects dependencies and file conflicts. A session-cap change alone is insufficient. |
| Attempts and escalation | `max_attempts_per_step` must match the installed formula; `escalation` and `worker_wall_time` must be null. `gate_timeout` is not a worker timeout. | Explicit per-stage attempts and worker deadlines, plus deterministic retry routing. A same-contract failure still stops the line; a provider/quota failure never triggers escalation. |
| Review | `review_stages` and `optional_verification` must be empty. | Timeout and identity for each read-only review stage, with advisory findings kept separate from gate verdicts. |
| PR grouping | `pr_grouping_policy` must be `one-per-plan`. | Grouping by dependency with per-group provenance and serial integration for overlapping changes. A merge train is not needed for this proposal: publishing stops at open PRs. |
| Stage implementation | Fixed formula IDs, exact two-step routing and a pinned Superpowers revision. | Versioned stage choices that preserve the same test handoff, scope and oracle contracts. |
| Objective | `objective` must be `accepted-beads-per-unit-of-included-quota`. | A metric ID for elapsed time and consistent dispatch and human-decision timestamps. |

**Result:** v1 is a strict baseline contract, not a selectable multi-profile schema. Several numeric values have fields, but changing the numbers would not enable the behavior. Keep v1 as-is for Phase 1b. Before any second profile is activated, design and review the new guard, route and gate contracts and get approval for any model, provider or billing changes. No second-profile run is needed to establish this result.
