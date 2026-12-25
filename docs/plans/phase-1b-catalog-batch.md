# Phase 1b kickoff: Catalog CLI batch

Use the existing dependency-free Go Catalog CLI and the same frozen seed as the live help pilot (`2aff2b21b6a5fb9d9b192013db169ab83738b9b6`). Do not integrate the Phase 1a branches. This workload exercises both overlapping file ownership and independent work. The plans below are offline fixtures, not approved dispatch manifests.

## Workload spec

[Catalog CLI batch v1](../../infra/planner/specs/catalog-batch-v1.md) defines R1–R8, including exact output and exit statuses. The [schema 2 fixture](../../infra/planner/catalog-batch-v2.json) covers all eight requirements. The [schema 1 fixture](../../infra/planner/catalog-batch.json) remains the input to the offline queue rehearsal. See [planner preflight](../../infra/planner/README.md) for validation and pack-rendering commands.

## Expected decomposition

`Files` below are implementation paths. Test authors get a separate test-only scope; the implementation worker cannot edit accepted tests. The schema 2 plan expresses these dependencies and renders one pack per bead for each of the two roles.

| ID | Needs | Files | Acceptance and relevant context |
|---|---|---|---|
| C1 | — | `main.go`, `code.go` | Extract a reusable validator without changing the existing command's stdout, stderr, or exit codes. Context: `run` and existing table tests. |
| C2 | — | `batch.go` | Split an `io.Reader` into records without validating them; handle empty input, CRLF, and final unterminated lines. |
| C3 | C1, C2 | `batch.go` | Apply the shared validator from C1 to records from C2. Continue after invalid records, emitting valid codes in input order and numbered diagnostics for invalid records. |
| C4 | C3 | `batch.go` | Propagate reader and writer failures; exit nonzero without reporting subsequent records as handled. Context: inject failing `io.Reader` and `io.Writer` in public tests. |
| C5 | C4 | `main.go` | Wire exact `--batch` with stdin/stdout/stderr, reject extra arguments, preserve the legacy invocation. Context: existing entrypoint and batch function. |
| C6 | C5 | `main.go` | Add standalone `--help` listing both supported forms, with no stdin reads. Context: command dispatch and the Phase 1a help behavior. |

Run one bead at a time on the approved profile. The overlapping files require serialized integration even if dispatch parallelism is added later.

## First implementation slice

1. Use the table as a positive offline planner fixture. Add negative tests for dependency cycles, missing `Files`, a file outside the checkout, and unordered overlap. Check deterministic ordering, context packs, and §7 risk flags before writing any native beads. Keep flags informational.
2. Wire the proven plan into native queues with test-first red and green gates and attempt and wall-time caps. Consult and obtain independent review before changing gate contracts. Rehearse with fake Cursor before any live batch.
3. Add the external oracle and integration/publishing path before live batch acceptance. Pass only candidate SHAs across the boundary. Neither oracle contents nor GitHub publishing credentials belong in the worker container. Stop at an open PR, never merge.
4. Record per-bead outcomes and quota measurements, run the small A/A check, and check the [paper second profile](phase-1b-paper-profile.md) against the installed schema before calling Phase 1b complete.
