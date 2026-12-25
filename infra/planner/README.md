# Offline planner preflight

Use Python 3.11 or newer for the commands and tests below. Install the pinned Markdown parser in a virtual environment first:

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r infra/planner/requirements.txt
```

Without the parser, preflight refuses every schema 2 spec except the approved Catalog spec, which it recognizes by its bytes. Schema 1 doesn't need the parser, and also runs on Python 3.9.

## Schema 2

Validate the six-bead [Catalog plan](catalog-batch-v2.json) against the checked-in seed files and the [approved spec](specs/catalog-batch-v1.md):

```sh
python3 infra/planner/preflight.py --checkout pilot \
  --spec infra/planner/specs/catalog-batch-v1.md infra/planner/catalog-batch-v2.json
```

Preflight prints the checked plan in dependency order, breaking ties by bead ID. Invalid input exits 2 with a diagnostic on stderr and no plan on stdout. Vague criteria warn on stderr without rejecting the plan. A valid `blocked` plan describes open questions and has no beads; it cannot be rendered into packs.

The [schema and checks](../../docs/plans/frontier/phase-2-design.md#54-plan-schema-planner-output) apply to the supplied base tree; pass a trusted, clean export of the intended commit. Preflight checks the ID's format and matches `spec_sha256` to the exact spec bytes. The caller must verify that the export is from `base_commit`. Write spec requirements as `- **R1.** Requirement text` with contiguous continuation lines indented by at least two spaces or a tab. Any other line whose first text is a requirement ID (such as `- [R2]`, `(R2)` or a table row), bare CR line endings, continuations without enough indentation, and separate indented paragraphs are refused.

Interface package paths are checkout-relative directories (`.` for the root). Each produced symbol must be unique within its package (case and Unicode aliases count as the same directory), except `init` functions and blank `_` names, which Go lets a package repeat. The producing bead must have a writable `.go` file in that package that Go builds on every platform: a name that starts with `.` or `_`, or ends in a platform suffix such as `_windows` or `_linux`, doesn't count. A bead can produce a symbol the base package already declares only if its `files` include every base file that declares it, for example to change a signature. Declarations in base `*_test.go` files of the same package count, so a bead cannot produce those; an external `p_test` package is separate. `red.missing_symbols` can name only symbols the bead itself produces, in at least one package whose base lacks them, and never `init` or `_`. Only `.go` paths may list `reads` symbols, such as `Record` or `Record.String`. For an ancestor-produced symbol, preflight checks that the ancestor owns the path and declares the symbol in that package. `produces` has no file field, so preflight cannot tell which Go file in the package will contain that symbol. Preflight uses the local Go toolchain to parse syntax, not to compile or run checkout code.

A plan based on the Catalog seed commit (`2aff2b21b6a5fb9d9b192013db169ab83738b9b6`) must use the approved Catalog spec byte for byte, whatever the spec's heading says. So must any plan checked against a checkout whose `go.mod`, `main.go` and `main_test.go` match that commit, whatever `base_commit` the plan claims, and any spec with a `Catalog CLI batch` heading anywhere in the document, on any base commit. Preflight finds headings with a CommonMark parser and compares their rendered text, ignoring case, inline formatting and invisible format characters. It also scans the content of fenced code and HTML blocks as Markdown, including comments and text on the same line as a tag, so a Catalog heading in an example is refused too. Raw `<h1>` to `<h6>` tags are refused anywhere except in inline or indented code, as is Markdown that is nested too deeply to parse or takes too much work to scan. The approved spec itself may be used with other base commits. The heading check does not detect a retitled spec, such as `# Phase 2: Catalog CLI batch`, or a title in indented code. It also does not treat a Catalog title inside an inline `<span>` in an ordinary paragraph as a heading, and a tag after a list marker inside an HTML block can hide the title. These are known residuals; the seed commit and seed file rules are the primary guard. A checkout that changes any of the three seed files no longer matches them. Catalog requires five to eight beads and exactly one new root-level `*_test.go` file per bead, without a leading dot or underscore or a Go platform filename suffix. Catalog `cli_changes` must include both `["--batch"]` and `["--help"]`, and no other arguments. A bead may declare `--batch` only if its criteria cover R6, and `--help` only if they cover R7. Other specs default to one to six beads; use `--min-beads` and `--max-beads` to set the bounds.

For all schema 2 plans, red test names must be new and unique in each directory named by the bead's `test_files`; case and Unicode aliases count as the same directory. A test path must not alias a differently spelled base entry. Existing `*_test.go` entries in those directories must be regular files, not symlinks, even if Go ignores them. `TestMain` cannot be a planned red test. Test files and directories that `go test ./...` ignores because they start with `.` or `_` or are under `testdata` are refused, as are names with a Go platform suffix. Beads that share a test file must spell its path the same way. Also refused are test files under an always-protected directory such as `city`, `profiles`, `vendor`, `AGENTS.md` or `go.work*`; `scope.protected_test_path_reason` applies this rule, and no grant overrides it. Conditional flags apply only to `files`, not to `test_files`.

A path in `files` must not be the spec, plan or approvals file passed to the command, or a byte-for-byte copy of one. It must also pass the shared `scope.protected_path_reason` rule. It always refuses `*_test.go`, Git control files, `testdata`, `vendor`, `go.work*`, `city`, `profiles`, `.beads`, `.gc`, and agent instructions and settings (`AGENTS.md`, `CLAUDE.md`, `CLAUDE.local.md`, `.agents`, `.claude`, `.codex`, `.cursor`, `.cursorignore`, `.cursorrules`, `.grok`, `.pi`). Names match at any depth, ignoring case and Unicode aliases. Conditionally protected paths require both `protected_path_flags` on the bead and a matching grant in an independent operator-supplied `--approvals` JSON file. The file must name the exact plan bytes being validated or rendered in `plan_sha256`, then map bead IDs to granted flags (for example `{"plan_sha256":"<digest>","B1":["dependencies"]}`). No bead may use the ID `plan_sha256`. The grant names are `dependencies` (`go.mod`, `go.sum`), `secrets-env` (`.env*`) and `ci-infra` (`.github`, Compose files, Dockerfiles, `.dockerignore` files, `.semgrepignore`, `.trivyignore`, `.trivyignore.yaml`, `.gitleaks.toml`, `.gitleaksignore`, `.coderabbit.yaml`, `.shellcheckrc`, `trivy.yaml` and `trivy-secret.yaml`). Inferred risk flags are informational and grant no access.

Three rules are deliberate, fail-closed choices beyond the original plan:

- A spec with a raw HTML heading is refused, even if the heading is unrelated to Catalog.
- A bead's `files` may not name the spec, plan or approvals file.
- A Catalog plan never gets a protected-path grant; an approvals file that grants one is refused.

**Known gap:** the path rules don't refuse the factory's own controls unless they match a name above. Examples are `infra/planner/scope.py`, `infra/planner/specs/catalog-batch-v1.md`, `infra/pilot-workflow/check` and `infra/tests/security-scan.sh`. These get only informational risk flags such as `ci-infra`. Decide how to protect them before any plan targets the gasCity repository itself.

Write one JSON file per bead and role to a directory that does not yet exist:

```sh
python3 infra/planner/render_packs.py --checkout pilot \
  --spec infra/planner/specs/catalog-batch-v1.md --output /tmp/catalog-packs \
  infra/planner/catalog-batch-v2.json
```

A test author can edit `test_files`; an implementer can edit `files`. Both packs include verbatim requirement text, criteria, expected tests and missing symbols, planned interfaces, CLI changes and risk flags. Preflight limits bead IDs to 128 characters so filenames fit, and refuses a plan if either role's serialized pack exceeds 32 KiB. Rendering stages every pack before publishing the directory; a failed write leaves no partial output. These offline packs contain no code excerpts and do not verify interface drift at a later dispatch commit.

## Schema 1 rehearsal

```sh
python3 infra/planner/preflight.py --checkout pilot infra/planner/catalog-batch.json
python3 -B -m unittest discover -s infra/tests -p 'test_planner*.py'
```

The legacy fixture is a JSON array with `id`, `needs`, `files`, `acceptance` and `context` per bead. Preflight still prints one legacy context pack per bead, which the [offline Catalog rehearsal](../tests/catalog-batch/README.md) consumes. Schema 1 has no protected-path grants. Both schemas reject duplicate JSON keys, unsafe paths and unordered file overlap; case and Unicode aliases count as the same path. Neither command creates native beads or dispatches workers.
