# Offline planner preflight

## Schema 2

Validate the six-bead [Catalog plan](catalog-batch-v2.json) against the checked-in seed files and the [approved spec](specs/catalog-batch-v1.md):

```sh
python3 infra/planner/preflight.py --checkout pilot \
  --spec infra/planner/specs/catalog-batch-v1.md infra/planner/catalog-batch-v2.json
```

Preflight prints the checked plan in dependency order, breaking ties by bead ID. Invalid input exits 2 with a diagnostic on stderr and no plan on stdout. Vague criteria warn on stderr without rejecting the plan. A valid `blocked` plan describes open questions and has no beads; it cannot be rendered into packs.

The [schema and checks](../../docs/plans/frontier/phase-2-design.md#54-plan-schema-planner-output) apply to the supplied base tree; pass a trusted, clean export of the intended commit. Preflight checks the ID's format and matches `spec_sha256` to the exact spec bytes. The caller must verify that the export is from `base_commit`. Write spec requirements as `- **R1.** Requirement text` with contiguous continuation lines indented by at least two spaces or a tab. Requirement-like list items in other forms and separate indented paragraphs are refused.

Interface package paths are checkout-relative directories (`.` for the root). Only `.go` paths may list `reads` symbols, such as `Record` or `Record.String`. For an ancestor-produced symbol, preflight checks that the ancestor owns the path and declares the symbol in that package. `produces` has no file field, so preflight cannot tell which Go file in the package will contain that symbol. Preflight uses the local Go toolchain to parse syntax, not to compile or run checkout code.

A spec that starts with a `# Catalog CLI batch` heading must match the approved spec byte for byte. Catalog requires five to eight beads and exactly one new root-level `*_test.go` file per bead, without a leading dot or underscore or a Go platform filename suffix. Only `["--batch"]` and `["--help"]` may appear as Catalog `cli_changes` entries. `TestMain` cannot be a planned red test. Other specs default to one to six beads; use `--min-beads` and `--max-beads` to set the bounds.

A path in `files` must pass the shared `scope.protected_path_reason` rule. Conditionally protected paths require both `protected_path_flags` on the bead and a matching grant in an independent operator-supplied `--approvals` JSON file. The file must name the exact plan bytes being validated or rendered in `plan_sha256`, then map bead IDs to granted flags (for example `{"plan_sha256":"<digest>","B1":["dependencies"]}`). The grant names are `dependencies`, `secrets-env` and `ci-infra`. Catalog has no protected-path grants. Inferred risk flags are informational and grant no access.

Write one JSON file per bead and role to a directory that does not yet exist:

```sh
python3 infra/planner/render_packs.py --checkout pilot \
  --spec infra/planner/specs/catalog-batch-v1.md --output /tmp/catalog-packs \
  infra/planner/catalog-batch-v2.json
```

A test author can edit `test_files`; an implementer can edit `files`. Both packs include verbatim requirement text, criteria, expected tests and missing symbols, planned interfaces, CLI changes and risk flags. Preflight refuses a plan if either role's serialized pack exceeds 32 KiB. These offline packs contain no code excerpts and do not verify interface drift at a later dispatch commit.

## Schema 1 rehearsal

```sh
python3 infra/planner/preflight.py --checkout pilot infra/planner/catalog-batch.json
python3 -B -m unittest discover -s infra/tests -p 'test_planner*.py'
```

The legacy fixture is a JSON array with `id`, `needs`, `files`, `acceptance` and `context` per bead. Preflight still prints one legacy context pack per bead, which the [offline Catalog rehearsal](../tests/catalog-batch/README.md) consumes. Schema 1 has no protected-path grants. Both schemas reject duplicate JSON keys, unsafe paths and unordered file overlap; case and Unicode aliases count as the same path. Neither command creates native beads or dispatches workers.
