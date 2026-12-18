# Offline planner preflight

```sh
python3 infra/planner/preflight.py --checkout pilot infra/planner/catalog-batch.json
python3 -B -m unittest discover -s infra/tests -p test_planner_preflight.py
```

The [Catalog batch draft](../../docs/plans/phase-1b-catalog-batch.md) is a six-bead fixture, not a dispatch manifest. The preflight reads a JSON array of drafted beads. Each bead has an `id`, a `needs` array of bead IDs (empty for roots), a nonempty `files` array of literal checkout-relative file paths, and nonblank `acceptance` and `context` strings. Duplicate JSON keys are rejected. New files are allowed; absolute paths, traversal, symlinks and Git metadata paths are not.

On success, stdout contains one JSON context pack per bead, in dependency order with the lowest available ID first. Shared implementation paths require a dependency path in either direction, not just a shared prerequisite or dependent. Case and Unicode spelling aliases count as the same path. Invalid drafts exit 2 with a diagnostic on stderr and no packs on stdout.

Each pack includes informational risk flags from file count, shared file ownership, and path words for auth, billing, security, migrations and CI/infra. The tier is `difficult` for auth, billing or security, `complex` for other flags, and `routine` otherwise. This path-based heuristic does not infer risk from prose, authorize a model change, or enforce scope during implementation. The preflight makes no native bead writes and does not dispatch Cursor.
