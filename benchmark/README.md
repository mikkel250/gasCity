# Benchmark

The dev set of the Phase 2 benchmark: a small Go program, `stockroom`, and ten tasks against it. The design is in
[`docs/plans/frontier/phase-2-design.md`](../docs/plans/frontier/phase-2-design.md), sections 2.1 to 2.3.

A factory worker may receive only the seeded repository, `spec.md` and the approved plan. `suite.json`,
`reference.patch`, `seed.patch`, `wrong/` and `task.json` stay on the host, and so does a review package's `answer-key/`.
`infra/tests/test_benchmark_isolation.py` checks Dockerfiles, Compose contexts and ignore files in the checkout,
including untracked build files. It does not inspect scripts that assemble build contexts.

## Layout

```text
benchmark/
  stockroom/         the seed program; its README.md is the behavior contract
  dev/<ID>/
    spec.md          numbered requirements R1..Rn, the only task text the factory sees
    task.json        identity, hashes and budgets
    seed.patch       optional change to the seed (D5, D6)
    suite.json       public oracle cases
    reference.patch  a known-correct solution
    wrong/*.patch    at least three plausible wrong solutions
    plan.json        the frozen, preflight-approved plan (not for D10, whose right answer is a blocked plan)
  review-dev/        changes with and without a planted defect, for developing the reviewer; see its README.md
  sandbox/caserun.go builds and tests a tree inside the admission sandbox
  admit.py           the admission script
  test_admit.py      tests of the script and static checks of the packages
```

## Plans

Every arm of an experiment runs the same `plan.json`, so don't edit one during an experiment. Each is a
[schema 2 plan](../infra/planner/README.md#plans-outside-catalog). `infra/tests/test_planner_commit_packs.py` runs
preflight on all nine and renders the packs of every bead.

`base_commit` names a commit that can be made again anywhere, because no repository holds these trees as commits. It has
no parent, the task's `base_tree`, the message `seed`, and the author, committer and dates in `COMMIT_ENV` of
`admit.py`. The repository of a run must start from that commit. For a directory that holds the seeded tree:

```sh
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export GIT_AUTHOR_NAME=admit GIT_AUTHOR_EMAIL=admit@example.invalid GIT_AUTHOR_DATE=2026-01-01T00:00:00Z
export GIT_COMMITTER_NAME=admit GIT_COMMITTER_EMAIL=admit@example.invalid GIT_COMMITTER_DATE=2026-01-01T00:00:00Z
git init --object-format=sha1 . && git add --all --force && git commit -m seed && git rev-parse HEAD
```

`beads` in `task.json` is the design's estimate. D6 has 2 there and one bead in its plan: its requirements describe one
output format, and the tests of a second bead could already pass when the first is done.

| ID | Class | Task | Scored |
|---|---|---|---|
| D1 | easy control | `balance --nonzero` | no |
| D2 | cross-package feature | pack quantities | yes |
| D3 | stateful invariant | holds that expire | yes |
| D4 | grammar | a query grammar for `find` | yes |
| D5 | seeded fault | `history` and `balance` disagree | yes |
| D6 | seeded fault | some CSV reports do not load | yes |
| D7 | refactor under a limit | constant memory for long logs | yes |
| D8 | long chain | blocks that apply together or not at all | yes |
| D9 | calendar arithmetic | weekly reports and time zone offsets | yes |
| D10 | spec conflict | two requirements contradict each other | separately |

## Running

```sh
python3 -I -B benchmark/admit.py benchmark/dev/D2                 # one task, in a container
python3 -I -B benchmark/admit.py benchmark/dev/D*                 # all ten
python3 -I -B benchmark/admit.py --sandbox host benchmark/dev/D2  # local Go toolchain
python3 -B -m unittest benchmark/test_admit.py infra/tests/test_benchmark_isolation.py
python3 -B -m unittest infra/tests/test_benchmark_run.py          # BENCHMARK_RUN_DOCKER=1 adds a run with Docker
(cd benchmark/stockroom && go test ./...)
```

The default sandbox is a networkless, read-only container from the Go image the oracle pins. The image must already be
present, because the script never pulls. It builds each tree and runs the seed's tests. The cases then run through the
benchmark oracle ([`infra/oracle/bench.py`](../infra/oracle/README.md#benchmark-oracle)), which judges them as it
would for a scored run. `--sandbox host` builds, tests and runs the cases on the machine itself, with `caserun.go` in
place of the oracle's containers; use it only while authoring, and never as proof of admission. There `memory_mib` is
judged by the peak resident size of the program's process alone, which is less than the oracle counts. The script
prints one JSON report and exits 0 only if every named task is admitted.

`--timeout` (default 1200 seconds) is for all of a task: preparing its trees with Git, building and testing them, and
then the oracle's frames, builds and cases. Each step takes its limit from what is left. Past the deadline the task is
refused as timed out, no further Git command, build or case container is started, and an answer that came after it
does not count. With `--sandbox host` the same holds for compiling `caserun` and for running it, and a compile that is
cut off is ended with every process it started. Go's scratch files go in the task's own temporary directory.

Removing a container has a time limit of its own, which the deadline does not cut short. The task's clock runs on
meanwhile, so a slow removal can make the task run out of time. A container that the oracle could not remove is
reported as `cleanup_failed` whether or not the time has run out.

## Factory runs

[`infra/operator/benchmark-run`](../infra/operator/benchmark-run) prepares a task for the factory, records how a run
ended and scores its candidate. It decides whether a run counts as verified. **What a run is compared with is written
on the host before the launch**, because workers can write every record inside the container. If evidence is missing or
contradicts the approval, the command refuses.

**Run live once, on D1 ([evidence](../docs/evidence/2026-12-31-first-live-stockroom-run.md)).** Use a new Compose project on fresh volumes, and run
no other pilot there first, not even `help`. The seed goes into a directory named `.seed-*`, which `prepare` removes; see
[Run a stockroom task](../PILOT_RUNBOOK.md#run-a-stockroom-task) for the rules and for cleaning up a failed upload.

It needs a Python with [`infra/planner/requirements.txt`](../infra/planner/requirements.txt), Git, Go and Docker. Its
files are in `~/.local/state/gascity/benchmark` (`--state` picks another private directory outside the checkout).

```sh
run() { python3 -I infra/operator/benchmark-run "$@"; }
city() { docker --context desktop-linux exec -i "$PROJECT-city-1" "$@"; }

directory=$(run approve benchmark/dev/D1 | jq -r .directory)   # seed.bundle, spec.md, plan.json and approval.json
upload=$(city sh -c 'mkdir -p /factory/pilot-runs && mktemp -d /factory/pilot-runs/.seed-XXXXXXXX')
for file in seed.bundle spec.md plan.json; do city sh -c 'cat > "$1"' _ "$upload/$file" < "$directory/$file"; done
RUN=$(city pilot-run prepare --plan "$upload/plan.json" --spec "$upload/spec.md" --seed "$upload/seed.bundle")

run approve benchmark/dev/D1 --project "$PROJECT" --run "$RUN" --wall-limit 3300   # before the launch
city pilot-run launch "$RUN" | tee ~/.local/state/gascity/benchmark/runs/"$RUN"/launch.txt
city pilot-run wait "$RUN" --timeout 55m

run collect "$RUN" --end gates_passed
run score "$RUN"   # straight after collect
```

**`approve TASK_DIR`** makes the seed commit described above, checks it against `task.json` and the plan, runs the
planner's whole preflight and writes the approval. Nothing private to the task is in the bundle.

**`approve` with `--run`** ties a prepared run to its task. Do it after `prepare` and before `launch`; a launched run
is refused. **A data volume serves one run of a task.** Another run of the same task there is refused, even if the first
was never launched, and so is any run once an unapproved one was launched there. The first time on a data volume it also
records `config_sha256`, the profile, the tool versions and `main`. It does that only if no workflow has ever run there,
single-bead runs included, and later runs on that volume are held to the same values.

`--wall-limit` is the most seconds the workflow may take. `--experiment ID` names the
[registration](../docs/experiments/README.md) the run belongs to. **A task outside `benchmark/dev` needs one**, so that a
held-out task isn't spent by accident.

An approval names contents, not places, so any checkout with the same files can go on with it. If a private package
moves, approve it again from its new place; `score` looks for the suite there.

**`collect RUN --end END`** checks the evidence and writes `receipt.json` in the run's directory: the end, its reason,
the times, every attempt, and the hash of each file kept, the whole ledger among them. Every try reads everything again
into a directory of its own (`collect.1`, `collect.2` and so on), and only a whole one becomes the receipt.

| END | What it needs |
|---|---|
| `gates_passed` | A workflow that passed within the wall-time limit. `verify` passes, and its chain matches the approval, the ledger and `main`. Then the snapshot, the export and lineage agree on one candidate and one bundle, with all 44 `stockroom-v1` commands compared for every bead |
| `blocked` | A workflow that failed within the limit, whose last step used all its attempts. The last one was reported blocked by its worker |
| `capped` | The same, and the last attempt failed a check, or its worker skipped the gate by setting `gc.outcome=fail` |
| `timeout` | A closed workflow that ran for longer than the limit, whether it was cancelled (`gc convoy delete WORKFLOW --force`) or finished late |
| `infra`, `contaminated` | `--reason TEXT`. What else is missing or doesn't match is listed under `problems` |

- **All but the last two need a ledger that fits the approval:** the steps in their order, each on the commit accepted
  before it, no more attempts than the profile allows, and the same attempts in the report. `main` must be the approved
  commit every time it is read.
- **A gate that was lost is `infra`, not `capped`.** If the last attempt has no verdict, its bead in Gas City decides. If
  the worker skipped the gate, `infra` is refused, because it would earn another run. If that bead is not of the bead,
  stage and attempt number in the ledger, or doesn't tell, both are.
- **`gates_passed` stops the factory** for the [snapshot](../docs/OPERATOR_POLICY.md) and starts it again. It refuses
  while any other workflow is open or a launch is in progress, or if it loses the launch lock before the stop. No other
  end stops or exports anything.
- **A stop is on record before it happens.** The record goes only when Docker shows that the container was started again
  after it. Until then every later command says so, and `gates_passed` is refused for that factory. A container that still
  runs settles nothing, because Docker may be about to stop it. Start the factory if it is stopped. If it runs or is gone,
  check it and use `benchmark-run clear-stop PROJECT`.
- **A refusal by the snapshot, the export or lineage stands** from the moment it is on record (`snapshot.json`,
  `export.json`, `lineage.json`). `--retry TEXT` records the outstanding collection numbers, tools and explanation
  in `retry.json` before the next attempt. The receipt keeps each refusal and its explanation. After interruption,
  repeat the command. A later refusal needs a fresh explanation, never the text of an earlier permission.
  Never retry a lineage rejection of the candidate. A retry takes a new snapshot; the earlier ones stay in the backups directory.
- `receipt_sha256` in the output is the hash that [`experiment.py`](../infra/pilot-telemetry/README.md#phase-2-experiments)
  asks for.
- `--check-end` checks the same end and retry prerequisites without a collection attempt, snapshot, export or receipt. It checks for a restart without clearing the stop marker. It does not certify the candidate or run lineage.
- `inputs_sha256` identifies the host code and task inputs at collection and at each oracle try. With `approve … --experiment ID --units FILE`, the approval keeps the selected dev units and their digest. The benchmark measures the registration's task, plan, oracle, analyzer and unit fields itself. Without those units the hash covers the standalone task and host code and cannot stand in for registered provenance.
- A receipt is final. A repeat prints it again, and refuses if a kept file changed. Older receipts without input provenance are refused explicitly; do not edit them.

**`score RUN`** runs the [benchmark oracle](../infra/oracle/README.md#benchmark-oracle) on a `gates_passed` candidate.

- A dev task outside an experiment: it prints the whole verdict.
- **In an experiment: it prints that the oracle ran and the non-secret input hash, not the verdict.** The verdict goes to `sealed/`; don't open it. Once the
  round's runs and quota are recorded, `score RUN --ledger LEDGER` shows whether it is a pass or a fail, if
  `experiment.py` asks for that very run's verdict next.
- Each try records its starting measurement before invoking the oracle. The benchmark remeasures before saving a result, including when recovering interrupted output. A Git, I/O or permission failure leaves the start intact: fix the error and repeat. A confirmed mismatch invalidates the try even if you restore the original files. A missing file counts only if its directory can be read. Use `--reconcile` for a new try after a mismatch. A cached answer carries the producing try's hash, never a new measurement.
- `score RUN --cached` reads only the latest complete, unreconciled try. It cannot reveal a sealed verdict, run the oracle or change state. An unfinished, unreadable or reconciled latest try is a refusal, not permission to use an older one.
- `infra` is reported at once, with the hash of its receipt. **A pass or a fail is never run again**, even if the command
  was killed right after the oracle answered.
- **After anything else, `infra` included, the oracle runs again only with `--reconcile TEXT`**, which records why there
  was no pass or fail. An oracle that never started is the one exception: repeat the command.

For a task outside `benchmark/dev` and for every run of an experiment, **the commands print only sentences from a fixed
list in the program**, and the few fields they make themselves: the run, task, end, paths and hashes. Everything that came
from the container or a tool goes to `details.jsonl` in the state directory. Don't paste from it.

It exits 0 when done, 1 if the verdict it shows is `fail`, and 3 if it refused or the oracle gave no answer.

## Admission rules

For each scored task, and for D1:

1. The seeded tree builds and passes its own tests.
2. The suite rejects the seeded tree.
3. The suite accepts the reference.
4. The suite rejects each of at least three wrong solutions, all of them build, and at least two pass the seed's tests.
5. Every requirement in `spec.md` has a case, and every case names requirements the spec states.

The script also checks that the reference passes the seed's tests and stays inside `file_budget`, that no patch changes
a `_test.go` file, and that `base_tree` and `suite_sha256` match. A `spec-conflict` task (D10) has no suite or
solutions; `task.json` names the two requirements in `conflict`.

## `task.json`

| Field | Meaning |
|---|---|
| `schema`, `id`, `version`, `class`, `scored`, `beads` | identity; `id` is the directory name |
| `base_tree` | Git tree SHA-1 of the seed after `seed.patch` |
| `file_budget` | most files the reference may change |
| `suite_sha256` | SHA-256 of `suite.json` |
| `preserves_output` | optional: the task changes no output, so the seed may fail only the memory limit |
| `conflict`, `conflict_note` | `spec-conflict` only |

## Suite format

`infra/oracle/bench.py` reads the same files and decides whether a suite is valid.

```json
{"schema": 1, "cases": [
  {"id": "empty-log", "requirements": ["R1"], "args": ["balance"], "stdin": "", "exit": 0, "stdout": "", "stderr": ""}
]}
```

A suite file is at most 16 MiB and has 1 to 200 cases. Each has a unique `id`, its `requirements`, the `args` (at
most 64, of at most 4096 bytes each, and at most 1 MiB together once written as JSON), an exit status from 0 to 125
and:

- exactly one of `stdin` (text) and `stdin_gen`;
- for each of `stdout` and `stderr`, the text itself or `NAME_sha256` with `NAME_bytes`;
- optionally `memory_mib`, a limit on the memory the case holds (32 to 256), and `timeout_seconds` (at most 120,
  default 10).

Expected output is written from the specification, not copied from the reference. It never enters the sandbox. In a
`preserves_output` task, large expected output comes from the unchanged seed.

The oracle runs each case in a container of its own and judges `memory_mib` by the most memory that container held:
the program, anything it started, and memory the kernel holds for them, such as an anonymous file or pipe buffers.
About 12 to 19 MiB of that is there before the program allocates anything, so a limit below 32 is refused; see
[What `memory_mib` measures](../infra/oracle/README.md#what-memory_mib-measures). Case stdin is a pipe and cannot be
rewound, and the container has nowhere to write a file, so a program cannot spool its input.

### `stdin_gen`

A deterministic generator, expanded on the host to at most 64 MiB: `header`, then `block` (a list of lines) repeated
`repeat` times, then `footer`. A block line may use:

| Placeholder | Value |
|---|---|
| `{t}` | `start` plus the repetition number times `step_seconds`, as a log timestamp |
| `{i}` | the repetition number, from 0 |
| `{r}` | advance `state = (state * 6364136223846793005 + 1442695040888963407) mod 2^64`, starting at `seed`, then use `state >> 33` |

`{i}` and `{r}` also take a modulus, an addend and zero padding, in that order: `{i%200+1:03}`.
