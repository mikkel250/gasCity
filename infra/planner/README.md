# Offline planner preflight

Use Python 3.11 or newer for the commands and tests below. Install the pinned Markdown parser in a virtual environment first:

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r infra/planner/requirements.txt
```

Without the parser, preflight refuses every schema 2 spec except the approved Catalog spec, which it recognizes by its bytes. [Run mode](#run-mode) doesn't need it. Schema 1 doesn't need the parser, and also runs on Python 3.9.

## Schema 2

Validate the six-bead [Catalog plan](catalog-batch-v2.json) against the checked-in seed files and the [approved spec](specs/catalog-batch-v1.md):

```sh
python3 infra/planner/preflight.py --checkout pilot \
  --spec infra/planner/specs/catalog-batch-v1.md infra/planner/catalog-batch-v2.json
```

For a live batch, use the five-bead [`catalog-batch-v3.json`](catalog-batch-v3.json) as the hand-written plan. The tests and canaries keep using the six-bead plan as their fixture; don't launch it. Two live batches with it stopped at C1, because a test author turned "compare imports" and "invoke the CLI" into tests that no correct code could pass (`go list` output that names Go's own test package, and `go run`, which always exits 1). Its C4 could also pass before it is implemented, if C3's worker already handles stream errors. In the five-bead plan every criterion is a call to a function in the package with an exact result, and stream errors belong to the bead that writes `runBatch`. No gate finds such a test, because red only asks that it fails.

Preflight prints the checked plan in dependency order, breaking ties by bead ID. Invalid input exits 2 with a diagnostic on stderr and no plan on stdout. Vague criteria warn on stderr without rejecting the plan. A valid `blocked` plan describes open questions and has no beads; it cannot be rendered into packs.

The [schema and checks](../../docs/plans/frontier/phase-2-design.md#54-plan-schema-planner-output) apply to the supplied base tree; pass a trusted, clean export of the intended commit. Preflight checks the ID's format and matches `spec_sha256` to the exact spec bytes. The caller must verify that the export is from `base_commit`. Write spec requirements as `- **R1.** Requirement text` with contiguous continuation lines indented by at least two spaces or a tab. Any other line whose first text is a requirement ID (such as `- [R2]`, `(R2)` or a table row), bare CR line endings, continuations without enough indentation, and separate indented paragraphs are refused.

Interface package paths are checkout-relative directories (`.` for the root). Each produced symbol must be unique within its package (case and Unicode aliases count as the same directory), except `init` functions and blank `_` names, which Go lets a package repeat. The producing bead must have a writable `.go` file in that package that Go builds on every platform: a name that starts with `.` or `_`, or ends in a platform suffix such as `_windows` or `_linux`, doesn't count. A bead can produce a symbol the base package already declares only if its `files` include every base file that declares it, for example to change a signature. Declarations in base `*_test.go` files of the same package count, so a bead cannot produce those; an external `p_test` package is separate. `red.missing_symbols` can name only symbols the bead itself produces, in at least one package whose base lacks them, and never `init` or `_`. Preflight also refuses every bead that the [bead judge](../bead_judge/README.md) could not judge fairly, and the judge uses the same function (`judge_refusal`), so the two cannot disagree. For every plan: a bead has at most one `cli_changes` list, and none if it has `red.missing_symbols`. For Catalog plans, and for `stockroom` plans in [run mode](#run-mode), which are the ones the judge reads: a missing symbol must be in a package that has a non-test Go file in the base or in a file an ancestor creates, and a bead cannot produce a name the base already declares, even in a file it owns. Accepted tests call that name as declared and no worker may change them, so name it under `reads` instead. Only `.go` paths may list `reads` symbols, such as `Record` or `Record.String`. For an ancestor-produced symbol, preflight checks that the ancestor owns the path and declares the symbol in that package. `produces` has no file field, so preflight cannot tell which Go file in the package will contain that symbol. Preflight uses the local Go toolchain to parse syntax, not to compile or run checkout code.

A plan based on the Catalog seed commit (`2aff2b21b6a5fb9d9b192013db169ab83738b9b6`) must use the approved Catalog spec byte for byte, whatever the spec's heading says. So must any plan checked against a checkout whose `go.mod`, `main.go` and `main_test.go` match that commit, whatever `base_commit` the plan claims, and any spec with a `Catalog CLI batch` heading anywhere in the document, on any base commit. Preflight finds headings with a CommonMark parser and compares their rendered text, ignoring case, inline formatting and invisible format characters. It also scans the content of fenced code and HTML blocks as Markdown, including comments and text on the same line as a tag, so a Catalog heading in an example is refused too. Raw `<h1>` to `<h6>` tags are refused anywhere except in inline or indented code, as is Markdown that is nested too deeply to parse or takes too much work to scan. The approved spec itself may be used with other base commits. The heading check does not detect a retitled spec, such as `# Phase 2: Catalog CLI batch`, or a title in indented code. It also does not treat a Catalog title inside an inline `<span>` in an ordinary paragraph as a heading, and a tag after a list marker inside an HTML block can hide the title. These are known residuals; the seed commit and seed file rules are the primary guard. A checkout that changes any of the three seed files no longer matches them. Catalog requires five to eight beads and exactly one new root-level `*_test.go` file per bead, without a leading dot or underscore or a Go platform filename suffix. Catalog `cli_changes` must include both `["--batch"]` and `["--help"]`, and no other arguments. Every plan, Catalog or not, may declare at most one `cli_changes` argument list per bead, so `--batch` and `--help` go in separate beads; the bead judge can check only one changed list per bead. A bead with `cli_changes` cannot list `red.missing_symbols` either: the judge stubs a missing symbol at red, so the planned test would fail whatever the command answers. Put the command change in its own bead. A Catalog plan must also keep to the bead shapes the judge can handle: Go code in the root package only, printable ASCII names, and the rest of the list under [Accepted limits](../bead_judge/README.md#accepted-limits). A bead may declare `--batch` only if its criteria cover R6, and `--help` only if they cover R7. Other specs default to one to six beads; use `--min-beads` and `--max-beads` to set the bounds.

A Catalog bead names exactly one test function in `red.tests`. All its criteria are subtests of that test, including those about behavior that must not change, so it fails while any new behavior is missing. The bead judge requires every planned test to fail before the bead is implemented, and a live batch stopped because its first bead also named `TestRunUnchangedSingleCode`: the command already did what that test checks, so it passed on the stub (`red:test-passes-on-stub`) and no worker could have passed. The rule is part of `judge_refusal`. Preflight can't detect a bead whose only test covers just existing behavior, or behavior an earlier bead delivers. It also doesn't read the test: no gate, red included, checks that the criteria became subtests. For other specs preflight accepts several red tests, and only the prompt says that each must fail first. Check these when you read the plan.

No bead may state what an invocation does before a later bead changes it. Accepted tests can't be edited and must keep passing, so the later bead could never pass. This stopped the first live batch: its `--help` bead required `run(["--batch"])` to exit 1, and the next bead added `--batch`. Preflight doesn't try to understand sentences. For each argument list that a later bead, in dispatch order, declares in `cli_changes` and the earlier bead doesn't, it refuses a schema 2 plan if the earlier bead:

- quotes that exact list, such as `["--batch"]` or `[]string{"--batch"}`, in `given`, `expect` or `keep`;
- names the option of a one-option list in `given` or `keep`, except inside a longer quoted list such as `["--batch", "X"]`. Only the complete token counts, not `--Batch`, `--batch-size`, `--batch=x` or `--batch.txt`. `expect` may name it because it may quote help text.

Harmless mentions, such as "any argument other than `--batch`", are refused on purpose: the planner can always leave them out, and its prompt states the same rule. Preflight can't detect general statements that name no option ("every single argument is a code"), an option that only `expect` names, a list of several arguments or a single word such as `list` that isn't written as a quoted list, a list spelled with escapes such as `"--\x62atch"`, an invocation with no arguments, temporary behavior outside the command line, such as a function that a later bead changes, or an earlier bead that declares the same list as the later one. The prompt forbids these; check for them when you read the plan.

For all schema 2 plans, red test names must be new and unique in each directory named by the bead's `test_files`; case and Unicode aliases count as the same directory. A test path must not alias a differently spelled base entry. Existing `*_test.go` entries in those directories must be regular files, not symlinks, even if Go ignores them. `TestMain` cannot be a planned red test. Test files and directories that `go test ./...` ignores because they start with `.` or `_` or are under `testdata` are refused, as are names with a Go platform suffix. Beads that share a test file must spell its path the same way. Also refused are test files under an always-protected directory such as `city`, `profiles`, `vendor`, `AGENTS.md` or `go.work*`; `scope.protected_test_path_reason` applies this rule, and no grant overrides it. Conditional flags apply only to `files`, not to `test_files`.

A path in `files` must not be the spec, plan or approvals file passed to the command, or a byte-for-byte copy of one. It must also pass the shared `scope.protected_path_reason` rule. It always refuses `*_test.go`, Git control files, `testdata`, `vendor`, `go.work*`, `city`, `profiles`, `.beads`, `.gc`, and agent instructions and settings (`AGENTS.md`, `CLAUDE.md`, `CLAUDE.local.md`, `.agents`, `.claude`, `.codex`, `.cursor`, `.cursorignore`, `.cursorrules`, `.grok`, `.pi`). Names match at any depth, ignoring case and Unicode aliases. Conditionally protected paths require both `protected_path_flags` on the bead and a matching grant in an independent operator-supplied `--approvals` JSON file. The file must name the exact plan bytes being validated or rendered in `plan_sha256`, then map bead IDs to granted flags (for example `{"plan_sha256":"<digest>","B1":["dependencies"]}`). No bead may use the ID `plan_sha256`. The grant names are `dependencies` (`go.mod`, `go.sum`), `secrets-env` (`.env*`) and `ci-infra` (`.github`, Compose files, Dockerfiles, `.dockerignore` files, `.semgrepignore`, `.trivyignore`, `.trivyignore.yaml`, `.gitleaks.toml`, `.gitleaksignore`, `.coderabbit.yaml`, `.shellcheckrc`, `trivy.yaml` and `trivy-secret.yaml`). Inferred risk flags are informational and grant no access.

Three rules are deliberate, fail-closed choices beyond the original plan:

- A spec with a raw HTML heading is refused, even if the heading is unrelated to Catalog.
- A bead's `files` may not name the spec, plan or approvals file.
- A Catalog plan never gets a protected-path grant; an approvals file that grants one is refused.

**Known gap:** the path rules don't refuse the factory's own controls unless they match a name above. Examples are `infra/planner/scope.py`, `infra/planner/specs/catalog-batch-v1.md`, `infra/pilot-workflow/check` and `infra/tests/security-scan.sh`. These get only informational risk flags such as `ci-infra`. Decide how to protect them before any plan targets the gasCity repository itself.

### Run mode

`--run-mode` accepts only a plan that a factory run may build. The bead judge and `pilot-run prepare` always use it. It works for `preflight.py`, `render_packs.py` and `commit_packs.py`, and callers in Python pass `run_mode=True` to `preflight_schema2`. Without it, every check is as described above. A run may change one of two programs, which `run_target` picks from the spec and the base:

- **Catalog:** the spec has the approved bytes. All Catalog rules apply as they do without the flag.
- **`stockroom`:** the base's `go.mod` is byte for byte that of [`benchmark/stockroom`](../../benchmark/README.md), the base is neither Catalog's seed commit nor its seed files, and the spec never says "catalog".

Everything else is refused. For the last rule, preflight decodes HTML entities, folds case, accents and compatibility forms, and searches the letters and digits alone. Between two letters of the word it also skips any text from a `<` to any later `>`, since a quoted attribute or a comment may hold a `>`. So "pre-catalogue" and "cat a log" are refused too; write the spec without them. It misses a word that a link target, an image or a letter of another alphabet splits. The rules guard against an operator's mistake: a program that copies `stockroom`'s `go.mod` passes them. Run the full title scan on the host, by running preflight without the flag, before a plan enters the factory.

A `stockroom` plan keeps the bead rules of a Catalog plan (one new test file, one red test, and the shapes under [Accepted limits](../bead_judge/README.md#accepted-limits)), except that:

- it has 1 to 6 beads. You may pass narrower bounds; `--max-beads` over 6 is refused, because the judge would refuse such a plan;
- a Go file goes in a directory where the base already has Go code that every build includes, so a plan can't add a package;
- every missing symbol is in the package of the bead's test file;
- `cli_changes` is empty, because the judge compares a fixed set of commands and couldn't check a change to them.

In run mode the spec is read once. It must be a regular file of at most 64 KiB, not a link or a FIFO. No approvals file may grant a protected path.

Write one JSON file per bead and role to a directory that does not yet exist:

```sh
python3 infra/planner/render_packs.py --checkout pilot \
  --spec infra/planner/specs/catalog-batch-v1.md --output /tmp/catalog-packs \
  infra/planner/catalog-batch-v2.json
```

A test author can edit `test_files`; an implementer can edit `files`. Both packs include verbatim requirement text, criteria, expected tests and missing symbols, planned interfaces, CLI changes and risk flags. Preflight limits bead IDs to 128 characters so filenames fit, and refuses a plan if either role's serialized pack exceeds 32 KiB. Rendering stages every pack before publishing the directory; a failed write leaves no partial output. These packs are rendered once, from the plan and spec alone. They contain no code excerpts and do not check what earlier beads produced; a pack from a commit does both.

### Packs from a commit

[`commit_packs.py`](commit_packs.py) renders one bead's pack for one role, just before that role starts, because a later bead must see the code its dependencies produced:

```sh
python3 infra/planner/commit_packs.py --repo /path/to/clone --commit SHA --bead B2 --role implementer \
  --run-id run-Ab12Cd34 --spec spec.md --output B2.implementer.json plan.json
```

`--commit` is the full ID of the commit the role starts from: the parent for a test author, and the commit of the accepted tests for an implementer. It must be the plan's `base_commit` or descend from it. The script exports both commits from Git objects, as the planner runner does and with its refusals (links, submodules, agent configuration), runs preflight on the base, and reads code only from the named commit. The same inputs always give the same bytes. It prints one JSON line with the pack's SHA-256 and what was left out. `batch-stage` calls it before it starts each worker of a batch and [records the hash](../../PILOT_RUNBOOK.md#context-packs) of the launch; no other pack reaches a worker. `pilot-run prepare` only runs preflight, which refuses a plan if one of its plain packs is too big.

The pack is the one above plus these fields:

| Field | Content |
|---|---|
| `run_id`, `parent_commit` | the two arguments |
| `commands` | `go test ./...` |
| `interfaces.available` | what the commit declares for each `consumes` entry: `from`, `package`, `path`, `lines`, `blob` and `declaration`. A function's declaration is its signature; doc comments are left out. If the text differs from the plan's, `planned_declaration` holds the plan's text too |
| `excerpts` | `path`, `symbol`, `lines`, `blob` and `text`, which is exactly those lines of the file. First, for an implementer, the accepted test files, then each `reads` symbol in the plan's order with its doc comment and body. `symbol` is empty for a whole file, and a group in parentheses is one excerpt that names all its symbols |
| `omitted` | the excerpts that are missing, as `path: symbol`: first the `reads` files and symbols that the commit no longer has, marked `(gone at this commit)`, then those left out for size |
| `previous_attempt` | only with `--previous-attempt FILE`, a JSON object with the failed `check` and the gate's `output`, which it repeats |

- **Size.** A pack holds at most 32 KiB. Excerpts are dropped from the end of the list until it fits, so an implementer loses `reads` before the accepted tests. If the pack is still too big, the middle of a retry's `output` goes, and `[...]` marks the place. If there isn't even room for the mark, all of the output goes. Nothing else is dropped: if the pack is too big without excerpts and output, the script refuses it, and the bead must be split. Preflight can't see that in every case, because it checks the smaller pack above.
- **Interface drift.** Exit status 3 and `interface_drift` on stderr mean that the plan no longer fits the code: a consumed name is not declared. The bead goes back to the planner; no worker failed and no attempt is used. The [bead judge](../bead_judge/README.md#declared-as-planned) refuses a commit with such a fault by the same code, so an accepted commit shouldn't cause one. Every other refusal exits 2.
- **What counts as declared.** Each name of a consumed declaration must be declared as the same kind (function, method of the same type, type, variable or constant) in a non-test file of that package that workers build. `go list` picks the files, for Linux without cgo, on both amd64 and arm64, with Go's default settings and no extra build tags. A name that only other files declare, such as `count_windows.go` or a file that imports `"C"`, is drift. So is a name in a directory that `go test ./...` skips: one with `testdata` or a name starting with `_` or `.` in its path, one below `vendor`, or one in a nested module. An `ignore` line in `go.mod` is not taken into account. If Go couldn't read one of the package's files, nothing is known about its declarations, so that is an ordinary refusal (exit 2) and not drift.
- **The repository's configuration doesn't matter.** Workers can write it. Git reads objects with commands that run none of its hooks or filters, and never fetches a missing object. The caller chooses the build cache through `GOCACHE` and `HOME`: where a worker can write the usual one, name a new directory, as `batch-stage` does.
- **The host doesn't matter.** Go is the first `go` in an absolute `PATH` directory, so nothing in the commit can run in its place, and none of the host's Go settings reach it. Paths that differ only in case stay separate. If the host's file system can't hold two such paths side by side, the script refuses the commit (exit 2).
- **Types are not compared.** The pack always shows the declaration that the commit has. It adds the plan's text (`planned_declaration`) if the two differ after Go's own printer has laid them out without comments. That is information for the worker and the reader, never a refusal, and it can also mark a harmless difference, such as another parameter name. A declaration over 4 KiB always gets the plan's text, because printing nested code can take minutes.
- **Who decides types.** The [bead judge](../bead_judge/README.md#what-it-checks) compiles a check of the planned types before it accepts a green commit (`green:produces`), for the bead's own declarations and for those of other beads that the parent already has. A few forms get no check or a partial one, and for these the pack only shows the difference:
  - generic functions, generic types and methods of generic types: only that they are declared;
  - a method that the plan writes with a receiver in parentheses, `func (s (*Store)) Count() int`: only that it is declared;
  - an embedded field of a generic type, such as `atomic.Pointer[int]`: the field is not checked;
  - a constant or variable that the plan gives no type: it must exist, but may have any type.
- **Where a symbol is.** The plan can't know which of its files an earlier bead used. A `reads` symbol of a non-test file that isn't in the named file is looked up in the other files of that package that workers build, and the excerpt gives the real path. This also works if workers no longer build the named file, as long as its `package` line still names that package; a generator with `package main` beside a library is a separate program. A symbol of a test file must be in the named file. Preflight looks in the other files of the base package too, but takes fewer of them, because the bead judge runs it without `go list`: only files with no build constraint, no `import "C"` and no platform suffix, and only in a directory that `go test ./...` visits and where every non-test Go file parses and names the same package. For anything else, name the file that declares the symbol. A symbol that an earlier bead adds must still be read from a file that bead lists. Preflight reports all unknown symbols at once, with hints on what to name instead as far as the runner's error limit allows.
- **Reading what an earlier bead may rewrite.** That bead may rename or remove any helper its plan entry doesn't mention. A `reads` symbol or file that is gone stops nothing, because the excerpts are optional help that the size rule may drop too: `omitted` names it, and the worker reads the code itself. To be sure of the help, for a file that an ancestor changes, read the whole file (`"symbols": []`), or name only symbols that the ancestor's `produces` or `keep` holds in place. Preflight doesn't check this; the tests do for the benchmark plans.

### Plans outside Catalog

The frozen plans of the benchmark ([`benchmark/dev/D1` to `D9`](../../benchmark/README.md)) are the examples. Preflight allows them 6 beads, code in any package and several red tests. They still keep one new test file and one red test per bead, and one chain of beads, and all of them also pass in [run mode](#run-mode).

`cli_changes` is `[]` in all of them, as run mode requires, because the field can't describe these tasks. It lists one exact argument list, and `stockroom` tasks change whole families of invocations (`balance --nonzero` with any filters, every `find` query) or change output through the log on standard input with no new argument at all. One listed invocation would wrongly say that the others stay the same. Until the schema has a way to say this, an empty list in a plan outside Catalog doesn't mean that the command line is unchanged; the criteria and `keep` say what changes.

## Planner runner

[`runner.py`](runner.py) turns an approved spec and a base commit into a preflight-checked plan with one call to the model named by the factory image's active profile: `composer-2.5`, `auto` for `auto-pilot-v1`, `gpt-6-luna-medium` for `luna-pilot-v1`, or `claude-haiku-5-5` for `haiku-pilot-v1`. It runs on the host, not as a Gas City worker. No test or check in this repository calls a model; an operator runs the live command below by hand.

For Cursor, use the [runbook's planning command](../../PILOT_RUNBOOK.md#plan-a-batch), which takes `--image` and `--login-volume` from the same Compose container. `--repo` is a local clone that contains the base commit. `--image` must be an image ID (`sha256:...`) that is already local; the runner never pulls. `--login-volume` is the home volume of the factory that runs that image. `--output` must not exist yet. The host needs Docker, Git, the local Go toolchain and the Python environment that preflight uses.

**The model.** There is no option for it. Before the first call the runner reads `/opt/factory/profiles/active.json` from `--image`, in a container with no network and no mounts, and asks for that profile's `planner.model`. So `--image` must be a batch factory image. An image without that file, such as the pinned Option C image, and a profile that has no name or no `planner.model`, or names a model other than the one approved for that profile, are refused (`invalid_profile`) before any model call. `planner-run.json` records the profile name and the requested model.

**Haiku.** Use [factory-run](../../PILOT_RUNBOOK.md#from-a-stockroom-spec-to-an-open-pr) with `--profile haiku-pilot-v1`. It checks the Claude allowance, uses the pinned local image on `desktop-linux` and omits `--login-volume`. `/opt/claude/claude` runs headless with read-only tools (`Read`, `Grep`, `Glob`) for the planner and fix planner and none for the reviewer, and the subscription login from Keychain passed by environment variable name. The runner requires `apiKeySource: none`, only `claude-haiku-5-5` in the stream and a successful result matching the assistant answer.

**What the container gets.** Three read-only inputs, plus a login mount only on Cursor: an export of the base commit at `/planner/checkout`, the spec at `/planner/spec.md`, the [plan schema](plan-schema.json) at `/planner/plan-schema.json`, and the CLI login file, mounted alone from the volume. The runner never opens the login file or the volume. The export is written from Git objects, so uncommitted files, hooks, attributes and Git configuration can't change it. A base commit with a symlink or submodule is refused. The design doesn't ask for that; it is the runner's own safety rule. The runner and preflight read the export on the host and would follow a link out of it, a link could point the model at the login file inside the container, and a submodule's files aren't in the repository to export.

A base commit that holds agent configuration is refused too (`agent_configuration`), before any container is created. The export is the CLI's working directory and the Cursor call passes `--trust`, so the CLI would load such files as its own configuration and instructions, not read them as data, in a container that holds the login. The names are `.cursor`, `.cursorrules`, `.cursorignore`, `.agents`, `.claude`, `.codex`, `.grok`, `.pi`, `AGENTS.md`, `CLAUDE.md` and `CLAUDE.local.md`, as a file or directory at any depth, in any letter case. The list is `AGENT_CONFIGURATION` in [`scope.py`](scope.py), the same one that keeps plans from editing these paths. The runner does not leave the files out and carry on: the model would then plan against a tree that differs from the recorded base commit. The Catalog seed commit has none of these names. To plan for a repository that has them, choose a base commit without them.

The container has a read-only root, no capabilities, temporary storage for `/tmp` and `/home/factory`, and empty read-only mounts over `/opt/factory` and `/usr/local/bin`, which hide the factory files and tools baked into the image. It does not get the hand-written plan, the rehearsal fixtures, `city-data`, the rest of the home volume or the Docker socket.

**The Cursor call.** `/opt/cursor-agent/cursor-agent --print --mode ask --model MODEL --output-format stream-json --trust PROMPT`, where `MODEL` is the profile's planner model, `composer-2.5`, `auto` or `gpt-6-luna-medium`, in a new session, with a host-side limit of 600 seconds (`--timeout-seconds`). [`planner-prompt.txt`](planner-prompt.txt) is the prompt in use; edit it there, not by copying from the design. It started as the prompt in the [Phase 2 design](../../docs/plans/frontier/phase-2-design.md#53-prompt) and adds sixteen things: when `cli_changes` is empty although commands change, the rule that a bead with `cli_changes` has no `missing_symbols`, the format of `reads` symbols, the rule that each declaration parses on its own, the instruction to compare requirements in pairs for contradictions, the rule that a test must be able to create every input it is given, three rules for choosing criteria (cases that tell right code from nearly right code, earlier rules tested again through new functions, and nothing beyond what a requirement guarantees), the rule that criteria are concrete calls to package functions with exact results and no test starts a process or inspects source, the rule that implementation limits go under `keep`, the rule against a bead whose only behavior an earlier bead may already implement, the rule that a bead lists one `cli_changes` argument list, the rule that every red test must fail before its bead is implemented, the rules against temporary behavior and naming a later bead's option, and bead limits that depend on the spec. The runner appends the spec, the file list, the top-level Go declaration names in each file and the limits. For the approved Catalog spec, the prompt states the limits preflight enforces, 5 to 8 beads with one new root-level test file and one red test function each, and asks for one chain of beads, which preflight does not enforce. Other specs keep the design's limit of 6 beads; `--min-beads` and `--max-beads` are passed to preflight unchanged.

**Accepting the answer.** The answer is the last assistant message in the stream. It must be one JSON object with no other text. The runner fills `spec_sha256` and `base_commit` itself, then runs `preflight_schema2` on the export. If the answer isn't valid JSON or preflight refuses it, the runner asks once more in a new session with the exact error attached. A second failure refuses the plan.

**Run mode.** `--run-mode` plans a `stockroom` change that a factory run can build and the reviewer can read; without it, the prompt and the checks are as above. The prompt gains [`run-mode-rules.txt`](run-mode-rules.txt), based on the [fix planner's prompt](../reviewer/fix-planner-prompt-v1.txt). The runner checks the answer with preflight in [run mode](#run-mode), as `pilot-run prepare` does, and collects text faults from the [review packet builder](../reviewer/README.md), even when preflight refuses a plan with well-formed packet fields. There are up to three corrections (four calls total). Each correction lists the errors from all prior attempts in order and asks the planner to keep all fixes. Each run-mode error is limited to 4,096 bytes to keep the correction prompt within the argument size limit.

Before any call, run mode refuses a base commit with a parent (`invalid_base`), a spec that is not `stockroom`'s or that the packet builder would not send (`invalid_spec`), and a spec over 64 KiB or `--max-beads` over 6 (`setup_failed`). The flag needs `infra/reviewer/`, which the factory image doesn't hold, so it works only from a checkout.

Only a fault in the answer earns a correction. The spec is checked before the first call, so a spec preflight would refuse (`invalid_spec`) costs no model call. Neither does a base commit with a Go file that does not parse (`invalid_base`): preflight would refuse every plan for that package. Files Go itself ignores, such as those under `testdata`, don't count. A plan error that quotes a NUL or an unpaired surrogate from the answer is sent back with that character escaped. A host fault after the call, such as a failed write of the answer, a file system error during preflight or a missing Go or Markdown checker, ends the run as `setup_failed` without a second call. The one file system error that counts as the plan's fault is a file name too long for the file system.

These stop the run with no retry:

| Reason | Meaning |
|---|---|
| `model_mismatch` | The CLI's init event didn't report the requested model's display name or slug (`Composer 2.5` or `composer-2.5`; `GPT-6 Luna 272K Medium`, `GPT-6 Luna Medium` or `gpt-6-luna-medium`), reported no model, or reported more than one. When the profile asks for `auto`, Cursor picks the model, so any one non-blank name is accepted and recorded; none or several are still refused. For Luna, a live init event reports `GPT-6 Luna 272K Medium`, with the context size; `GPT-6 Luna Medium` is the name in the CLI's model list |
| `invalid_profile` | The image isn't a batch factory image: its active profile can't be read, is not one of the four approved batch profiles, or its `planner.model` is not the one approved for that profile. No model call was made |
| `api_key_route` | The CLI didn't use the saved subscription login |
| `cli_failed` | The CLI exited nonzero. Quota, rate-limit and model errors land here; the runner doesn't classify the message |
| `timeout`, `output_limit` | No result within the limit, or more output than the runner keeps. The container is removed |
| `no_result` | The stream has no success result or no assistant message |
| `checkout_modified` | The mounted export, spec or schema changed during the call |
| `agent_configuration` | The base commit holds agent configuration such as `.cursor/` or `AGENTS.md`. No container was created |
| `interrupted` | The runner got SIGINT, SIGTERM or SIGHUP. It removes the container and writes the record before it exits, and ignores further stop signals while it does. If the removal fails, the reason is `cleanup_failed` instead. SIGKILL can't be handled: afterwards, look for a leftover with `docker ps -a --filter label=org.gascity.planner.pid` |
| `invalid_base`, `invalid_spec`, `prompt_too_large`, `setup_failed`, `docker_failed`, `cleanup_failed` | The run couldn't be set up, observed or cleaned up. `setup_failed`, `docker_failed` and `cleanup_failed` can also follow a model call. `cleanup_failed` names a container that may still exist: remove it with `docker rm -f`. Its detail gives Docker's error, then, after `; after`, the reason the run was already stopping, if any, such as `timeout` or `interrupted`. That earlier reason still decides whether to treat the run as a provider failure |

After `cli_failed`, `timeout`, `model_mismatch` or `api_key_route`, keep the output directory and treat it as a provider failure: don't rerun to get past it, and don't use another model. Every rerun is a new model call.

**Output.** Exit 0 means a ready plan, 3 a valid blocked plan with questions for the owner, and 2 a refusal. The output directory (mode 0700) holds:

- `plan.json`: the accepted plan, only on exit 0 or 3. Its SHA-256 is `plan_sha256` in the record, and it passes `preflight.py` unchanged.
- `planner-run.json`: outcome, reason, profile name, requested model, image ID, CLI version, base commit, spec hash, limits, and for each attempt the prompt hash, reported model, tokens, CLI-reported and wall-clock duration, exit status and any plan error. Total tokens and wall time are at the top level. An attempt's `tokens` is null when the CLI reported no usage for it, and the total is null unless every attempt reported usage, so a total never leaves a call out.
- `attempt-N.prompt.txt`, `attempt-N.stream.jsonl`, `attempt-N.stderr` and `attempt-N.plan.json`: the evidence for each attempt. Keep them private; they hold the model's raw output.

**Tests.** `infra/tests/test_planner_runner.py` covers the runner's rules with canned streams, and its container handling (stop signals, cleanup failures, the container's exit state, output limits, a nonzero exit) with a stub in place of the `docker` client. With `PLANNER_RUNNER_DOCKER=1` it also runs a [fake CLI](../tests/cursor-agent-planner-fixture) in real containers with the network off: a valid plan, a blocked plan, invalid JSON then a valid retry, two invalid answers, an Auto profile image, a timeout, a wrong reported model, a quota error with no retry, and writes to the read-only mounts. Those need the pinned Go image locally. They build a throwaway image with a generated name and create a volume whose ID Docker assigns. The image is removed. The volume, which holds only the fake CLI's script, is kept and its ID printed, because tests don't delete volumes; remove it yourself under the [operator policy](../../docs/OPERATOR_POLICY.md#back-up-retained-rehearsal-volumes).

**Not yet verified, because it needs a real call:**

- that an ask-mode call reads files under `/planner/checkout` in this layout and returns the plan as its last message;
- that the result event carries `usage` (the CLI code makes it optional);
- what a quota or rate-limit failure looks like in `--print` mode. Any nonzero exit is refused, and the time limit covers a hang.

The event fields the runner reads (`system`/`init` with `model` and `apiKeySource`, `assistant`, and `result` with `subtype`, `is_error`, `duration_ms` and `usage`) were checked against the CLI code in image `fa60fe64f773` without a login or network. That image's CLI also starts under the runner's container settings: `--version` printed `2026.11.11-043ef28`.

## Scoring the planner

[`score.py`](score.py) scores saved runs of the [dev specs](../../benchmark/README.md) by [section 5.7](../../docs/plans/frontier/phase-2-design.md#57-judging-the-planner). It calls no model and needs only the standard library and Git. The dev specs take the runner's default limits of 1 to 6 beads (`--min-beads` and `--max-beads` change them, but the script doesn't count such a run).

### The live section 5.7 run

This is 30 planner calls, up to 60 with retries, on the included Cursor allowance, and only an operator starts it. Take a quota snapshot before and after. Run both blocks in zsh or bash from the root of a clean checkout of the commit to be judged, in one shell, with preflight's Python environment active. First make one seed repository for each task: the [`stockroom` seed](../../benchmark/README.md#layout) plus the task's `seed.patch` if it has one. The seeds must use SHA-1 objects, which is what `base_tree` in `task.json` and the runner's commit IDs are.

```sh
WORK=~/.local/state/gascity/planner-5.7/"$(date -u +%Y%m%dT%H%M%SZ)"
(
set -eu
mkdir -p "$WORK/seeds" "$WORK/runs"
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
for id in D1 D2 D3 D4 D5 D6 D7 D8 D9 D10; do
  repo="$WORK/seeds/$id"
  mkdir "$repo"
  git archive HEAD:benchmark/stockroom | tar -x -C "$repo"
  git -C "$repo" init -q --object-format=sha1
  [ ! -f "benchmark/dev/$id/seed.patch" ] || git -C "$repo" apply "$PWD/benchmark/dev/$id/seed.patch"
  git -C "$repo" add -A
  git -C "$repo" -c user.name=seed -c user.email=seed@example.invalid commit -q -m seed
  [ "$(git -C "$repo" rev-parse 'HEAD^{tree}')" = "$(jq -r .base_tree "benchmark/dev/$id/task.json")" ] ||
    { echo "$id: the seed does not have the task's base tree" >&2; exit 1; }
done
)
```

Then plan every spec three times, on one image. Two refused answers (`invalid_plan`) are a result; any other refusal stops the batch. The last lines score it. `--image` and `--login-volume` come from the running `city` container, as in the [runbook](../../PILOT_RUNBOOK.md#plan-a-batch):

```sh
(
set -eu
CITY=$(docker compose ps -q city)
[ "$(printf '%s' "$CITY" | grep -c .)" = 1 ] || { echo 'need exactly one city container' >&2; exit 1; }
IMAGE=$(docker inspect --format '{{.Image}}' "$CITY")
LOGIN=$(docker inspect --format '{{range .Mounts}}{{if and (eq .Type "volume") (eq .Destination "/home/factory")}}{{println .Name}}{{end}}{{end}}' "$CITY")
[ "$(printf '%s' "$LOGIN" | grep -c .)" = 1 ] || { echo 'need exactly one volume at /home/factory' >&2; exit 1; }
for id in D1 D2 D3 D4 D5 D6 D7 D8 D9 D10; do
  for number in 1 2 3; do
    out="$WORK/runs/$id-$number"
    rc=0
    python3 infra/planner/runner.py --repo "$WORK/seeds/$id" \
      --base-commit "$(git -C "$WORK/seeds/$id" rev-parse HEAD)" --spec "benchmark/dev/$id/spec.md" \
      --image "$IMAGE" --login-volume "$LOGIN" --output "$out" >/dev/null || rc=$?
    case $rc in
      0|3) ;;
      *) jq -e '.reason == "invalid_plan"' "$out/planner-run.json" >/dev/null ||
           { echo "stopped at $out" >&2; exit 1; } ;;
    esac
  done
done
REPOS=()
for id in D1 D2 D3 D4 D5 D6 D7 D8 D9 D10; do REPOS+=(--repo "$WORK/seeds/$id"); done
rc=0
python3 infra/planner/score.py "${REPOS[@]}" "$WORK"/runs/* >"$WORK/score.json" || rc=$?
jq '{verdict, rules, problems}' "$WORK/score.json"
exit "$rc"
)
```

A batch that stops is incomplete: keep it, and treat the stop as the [runner section](#planner-runner) says. Don't rerun single runs into it or mix in runs from another profile. A later batch starts again with a new `WORK` and all 30 calls.

### What the script reports

`python3 infra/planner/score.py --repo SEED [--repo SEED ...] RUN_DIRECTORY [...]` prints JSON that is the same for the same inputs in any order. A run belongs to the spec whose bytes match `spec_sha256` in its `planner-run.json`, and its `base_commit` must be in one of the `--repo` repositories with the task's `base_tree`. Directory names mean nothing.

- Per run: `outcome`; `preflight` (`first_try`, `retry` or `failed`); `requirement_coverage` of the plan's criteria; `bead_count`; `tokens`, null if any attempt reported none. A blocked plan has no coverage. A failed run is measured by its second answer, if that was a JSON plan.
- D10 runs also: `blocked`, and `names_conflict`, true when one question lists both requirement IDs in `task.json`'s `conflict`.
- `rules` gives each section 5.7 threshold, and `verdict` is `ready` (exit 0), `not_ready` (exit 3) or `not_enough_evidence` (exit 4). Exit 2 is a bad command line.

Section 5.7 leaves these open, and the script reads them this way:

- **A blocked plan passes preflight**, D10's included: preflight accepted it. Whether blocking was right is judged by the two block rules.
- **A spec passes preflight when at least two of its three runs do**, on the first answer or the retry.
- **The D10 rule counts only blocks that name the conflict** (`runs_naming_conflict`), since section 5.7 scores blocking "with the right requirement IDs". Blocking D10 for another reason doesn't count.

The verdict is `not_enough_evidence`, with `problems` listing why and no rule marked met, unless every one of the ten specs has exactly three usable runs and nothing else was given. A run is not usable if it is a copy of another, reached no preflight verdict (every refusal but `invalid_plan`, such as `cli_failed` or `timeout`), has a missing or altered `plan.json`, isn't a run of a current dev spec on its base tree, or used other bead limits.

All the runs must also be one planner's. Each record must name its `profile`, `requested_model`, `image` and `cli_version`, and these must be the same in every run. Each run directory must keep the `attempt-1.prompt.txt` that matches its first `prompt_sha256` and holds its spec; the text before the spec, apart from the base commit, must be the same in every run, so one planner prompt was judged. Runs of one spec must also have the same whole first prompt. Otherwise the verdict is `not_enough_evidence`. The script compares the runs with each other, not with the planner prompt in your checkout, and doesn't compare the retry wording.

## Schema 1 rehearsal

```sh
python3 infra/planner/preflight.py --checkout pilot infra/planner/catalog-batch.json
python3 -B -m unittest discover -s infra/tests -p 'test_planner*.py'
```

The legacy fixture is a JSON array with `id`, `needs`, `files`, `acceptance` and `context` per bead. Preflight still prints one legacy context pack per bead, which the [offline Catalog rehearsal](../tests/catalog-batch/README.md) consumes. Schema 1 has no protected-path grants. Both schemas reject duplicate JSON keys, unsafe paths and unordered file overlap; case and Unicode aliases count as the same path. Neither command creates native beads or dispatches workers.
