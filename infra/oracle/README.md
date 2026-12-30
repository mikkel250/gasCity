# External Catalog oracle

This is a host-side evaluator, not a factory gate installation. It takes a Git
bundle containing the candidate and its trusted base. It does not access any
factory volume, choose a candidate, run a model, or publish. The operator must
use the base SHA from the approved plan, not from the bundle or a worker
report. The separate exporter below can obtain the bundle. Neither tool
installs a gate or publishes.

```sh
python3 -I infra/oracle/catalog.py --suite-sha256 "$approved_suite_sha256" \
  "$bundle" "$suite" "$trusted_base_sha" "$candidate_sha"
```

Take `--suite-sha256` from the approved plan record, not by hashing the file you
are about to run. It is 64 lowercase hex digits. A suite with any other digest is
refused with `suite_mismatch` before its cases are parsed or the bundle is opened.

After the candidate passes, the runner builds the base commit and runs the same
suite on it. A suite the base also passes cannot tell the two apart, so the
verdict is `suite_not_discriminating`. For an approved behavior-preserving change
(a refactor), add `--expect-base-pass` to allow that. The flag drops the
requirement that the base fail: a base pass, wrong answer or timeout is then
accepted. The base must still build and
start in at least one case, and the flag never excuses a failing candidate. Every verdict
after argument parsing records it as `expect_base_pass`.

Use a local Docker daemon with the digest pinned in `catalog.py` available
locally. Both inputs must be regular files. Keep the suite outside the checkout,
owned by the operator and mode `0600`. Never put a held-out suite in a model
prompt, the factory container, a Docker build context, or Git. Use synthetic data
for setup and troubleshooting. The suite is a non-empty JSON array (at most 24
cases) of objects with exactly these keys:

```json
[{"args":["AA-123"],"stdin":"","exit":0,"stdout":"AA-123\n","stderr":""}]
```

The suite is at most 128 KiB. Each case accepts at most 16 UTF-8 arguments
(up to 1 KiB each, without NUL) and 64 KiB per UTF-8 stream. Comparison of exit
status (0, 1 or 2) and output is exact. Cases have finite stdin (closed on EOF),
so they do not test behavior with an open pipe. The existing public C6 gate
continues to cover that case.

The runner imports and verifies Git objects and compiles each checked tree in a
networkless, resource-limited, unprivileged container. It rejects an unchanged
tree, non-descendants, symlinks, submodules and any `.gitattributes` file. A fresh
container per case receives only the read-only executable and that case's
arguments and input over stdin. The compiled program and each case's input and output carry a SHA-256, so a stream
that Docker cut short or added to is `infra_error`, not an answer. Expected outputs stay in the host process. The
runner disables Docker logging, clears Docker client proxy variables, and
discards actual case output and diagnostics. No runner container is given the
suite file, credentials or factory state. Each case gets a three-second program
budget; a separate runner deadline covers Docker startup and attachment.

Except for `--help`, the runner returns one JSON verdict on stdout. Save it
outside the checkout if needed. It includes the image, fixed reason and counts
without case content, plus the base, candidate, tree and suite digest as those
values become available. `passed` appears only once every candidate case has
run; an infrastructure failure leaves it out. Every case runs even after a failure, so a count never
gives away which case failed. Evaluation exits 0 only if at least one case ran,
all passed and the base check succeeded, 1 for a candidate failure, and 3 for
invalid inputs, a failed base check or infrastructure failure.

The base is checked only after the candidate passes. `base_passed` is the number
of cases it passed, and `base_built` is `false` if it has no Go source in its
root directory (tests aside). Such a base passes no case, so any suite satisfies the check; it
says nothing about how strong the suite is.

| Reason | Exit | Meaning |
|---|---|---|
| `suite_mismatch` | 3 | The suite is not the approved one |
| `suite_not_discriminating` | 3 | The base passes every case and `--expect-base-pass` was not given |
| `base_build_failed` | 3 | The base has Go source that did not build into a program |
| `base_inconclusive` | 3 | The base failed cases, but none by finishing with a wrong answer. With `--expect-base-pass`: it started in no case. The base counts are omitted |
| `case_killed` | 1 | A signal ended the candidate's program, or it exited with a status above 128 |
| `case_not_started` | 1 | The candidate's program could not be started, or exited 125, 126 or 127 |

If cases fail in different ways, the verdict gives the first applicable reason in
this order: `case_mismatch`, `case_output_limit`, `case_timeout`,
`case_out_of_memory`, `case_killed`, `case_not_started`.

Only a wrong answer counts as the base failing the suite. Timeouts, kills, failed
starts and output overruns can depend on the host, so they don't count; neither
does a Docker failure. If the base really does
hang, the suite also needs a case the base finishes with a wrong answer.

A pass records behavior for the supplied cases in this environment;
it does not establish behavior outside the sandbox, prove worker gate provenance,
or authorize publishing.

## Export from an existing snapshot

After the run is terminal and you have confirmed its deterministic gate result,
use the exact checked candidate SHA and the base SHA from the approved plan.
Use a verified `city-data.tar.gz` snapshot of that project taken after the
run, and take `data_sha256` from `manifest.json` at `archive_sha256.data`.
Follow the [operator snapshot policy](../../docs/OPERATOR_POLICY.md); a data-only
snapshot is sufficient for export. Keep the archive private. Choose a new
bundle filename in a private (`0700`) output directory outside this checkout.
Use a directory whose ancestors other users cannot replace, such as one
created by `mktemp -d` in the system temporary directory:

```sh
python3 -I infra/oracle/export_candidate.py \
  --context desktop-linux --snapshot-sha256 "$data_sha256" \
  "$backup_dir/city-data.tar.gz" "$bundle" "$trusted_base_sha" "$candidate_sha"
```

The exporter never attaches to a factory container or volume. It checks the
archive digest against the supplied value and copies only regular Git object
files to a networkless, mount-free helper using the evaluator's pinned image.
It refuses linked object store paths and Git alternates. Compressed input,
expanded input, selected objects and bundle output are capped at 256 MiB,
1 GiB, 24 MiB and 16 MiB respectively. Hash verification uses a private
scratch file in the output directory, so allow room for the archive copy.
The helper imports the completed bundle into an empty Git repository and
checks its reachable objects before returning it. The bundle includes the
candidate's full reachable history; keep it private. The snapshot digest identifies the input bytes; it
is not proof of their origin or of the run's gate result.

Exit `0` emits a JSON receipt with `reason: exported`, the snapshot digest,
expected commit SHAs, bundle size and SHA-256. Exit `3` is a refusal or
infrastructure failure. A receipt with `staging_cleanup_failed: true` is still a successful
export; inspect the private output directory for a leftover `.gascity-export-*`
staging directory. If the process is killed without a receipt, inspect the
output before retrying with a fresh filename. A `cleanup_failed` receipt names
the exact `helper` and Docker `context` to check after Docker recovers. Without
such a receipt, list export helpers on the same context
(`docker --context "$context" ps -a --filter label=org.gascity.export.pid`). Inspect the candidate
helper's creation time and PID label. Remove it by container ID only after
confirming that it belongs to the failed invocation and is no longer in use.
The receipt is an export record,
not evidence of gate provenance, oracle acceptance, or authorization to
publish. Run the evaluator separately against the bundle and the same two SHAs.
Set `DOCKER_CONTEXT` to the export context if it differs from your default.

## Held-out suite

Nobody reads the held-out suite: not the operator, not a model, not a log.
Generate it once, outside the checkout, and keep only what the command prints:

```sh
mkdir -p -m 700 ~/.local/state/gascity/oracle
python3 -I infra/oracle/catalog_suite.py generate ~/.local/state/gascity/oracle/"$name".json
```

The generator draws 24 cases from system randomness. There is no seed to keep or
leak, so a suite can't be rebuilt. It works out the expected results from its own
model of the [Catalog spec](../planner/specs/catalog-batch-v1.md), which shares no
code with the fixture implementation. It creates the file with mode `0600`,
refuses an existing path or one inside the checkout, and prints one line: the case
count and the SHA-256. Record the digest in the approved plan record; that is the
value `--suite-sha256` expects.

Every suite has the same kinds of case with different values: legacy valid and
invalid codes, usage errors, near-miss spellings of `--batch` and `--help`, help,
and batch input that is empty, valid, CRLF, mixed, blank, unterminated, awkward to
quote, and long.

Qualify the suite before relying on it. This takes about five minutes:

```sh
python3 -I infra/oracle/catalog_suite.py qualify --suite-sha256 "$suite_sha256" "$suite"
```

Qualification never opens the suite. It commits the frozen seed, the known-good
fixture implementation and a set of faulty ones
(`infra/tests/catalog-batch/implementations.py`) to a temporary repository, then
runs the evaluator above on each. The report names fixture faults and gives
counts, never a case.

| Reason | Exit | Meaning |
|---|---|---|
| `qualified` | 0 | The known-good implementation passes, the unchanged seed gives a wrong answer (so the base check above will pass), and every faulty implementation fails with a wrong answer |
| `faults_uncaught` | 1 | `faults.uncaught` names the faulty implementations that passed |
| `seed_passes` | 1 | The seed passes every case |
| `reference_failed` | 1 | The known-good implementation gives a wrong answer. The generator's model and the fixture disagree; fix that before generating again |
| `oracle_refused` | 3 | The evaluator could not judge, or a run ended some other way than a pass or a wrong answer. `reference` or `oracle_reasons` carries its reason, such as `suite_mismatch` or `case_timeout`. A timeout or a kill can come from a busy host: run it again |

If a suite does not qualify, delete it and generate another; don't inspect it.
The faulty implementations cover only what a run with arguments and finite input
can show. A qualified suite is evidence against those faults, not proof of the
spec.

## Host diagnostics

Two checks cover what the suite can't. Both take the exported bundle and the same
two SHAs as the evaluator, run `go test` in a networkless, unprivileged container
from the pinned image, and print one JSON report:

```sh
python3 -I infra/oracle/catalog_diagnostics.py test-quality "$bundle" "$trusted_base_sha" "$candidate_sha"
python3 -I infra/oracle/catalog_diagnostics.py public-checks "$bundle" "$trusted_base_sha" "$candidate_sha"
```

**They are diagnostics, never gates.** Every report has `"gate": false`. Exit 0
means the check ran, whatever it found; exit 3 means it could not run. Don't feed
a report into acceptance, a retry or a publishing decision. Read it when judging
the run's evidence. Keep the reports out of the factory, its prompts and its
beads: they name faults the workers' tests missed, and the fixture implementations
behind them are answers.

The candidate's code and tests run in the same container that writes the results,
so a hostile candidate can forge a report. Treat a clean report as information
from an honest candidate, not as proof. Each `go test` run has its own temporary
directory, which keeps honest tests from meeting each other's files and nothing
more.

`test-quality` asks whether the tests the workers wrote mean anything (audit F3).
It takes the root-level `*_test.go` files the candidate added or changed since the
base and runs them against the known-good fixture implementation and each faulty
one, including faults only a failing stream or an open pipe can show. It reports:

- `reference.tests_rejecting_reference`: tests that fail on a correct
  implementation. Either the test is wrong or it demands more than the spec.
- `reference.tests_unfinished`: tests that started on the known-good
  implementation and never reported: they hung until the 60-second limit or
  ended the test process. `reference.tests_not_run` names declared tests that
  never started, such as those queued behind a hung one.
- `faults.uncaught`: faulty implementations no test caught. Only a test that
  passes on the known-good implementation counts, and each of those ran to an end.
- `faults.inconclusive`: runs that timed out or broke, and runs where no such
  test failed but one, or one of its subtests, hung or never started. It may have
  caught the fault.

A hanging test costs a minute per run it hangs in, so a report can take about
ten minutes instead of one.

Reason `tests_do_not_run_with_reference` means the tests don't compile or start
against the known-good implementation; `files_not_running_alone` names the files
responsible. `no_worker_tests` (exit 3) means the candidate changed no root-level
test file. `too_many_test_files` (exit 3) means it changed more than 16; an
8-bead plan needs eight or nine. `sandbox_output_limit` (exit 3) means the test
runs wrote more than 64 MiB in all.

**A nonempty `tests_rejecting_reference` makes the score a lower bound.** A test
that rejects the known-good implementation is left out of the count, so a fault
that only that test notices is listed as uncaught. It also means that the test,
or the criterion behind it, demands more than the spec promises, or something
wrong. Fix that before reading anything into `faults`.

`public-checks` covers reader and writer failures, which the evaluator can't see
because it only passes arguments and finite input. It removes every test file
from the candidate, adds the public C2 to C6 fixture tests, and reports
`tests.failed` and `tests.not_run`. Those tests inject a failing reader and
failing writers, and hold a pipe open for `--help`. Reason
`candidate_does_not_build_with_fixture_tests` means the candidate lacks the
functions the spec names, or doesn't compile. `fixture_tests_did_not_run` means
it built and then ended before any test started, as a panic in `init` does. A
fixture test that hung is listed under `tests.not_run`.

Both refuse the same bundle problems as the evaluator (`invalid_bundle`,
`sha_mismatch`, `not_descendant`, `no_change`, `unsupported_tree`).

## Mutant report

`mutants.py` shows which lines of accepted code no test constrains. It makes one
small change at a time to the lines each green commit changed, and runs
`go test ./...` as the suite stood at that commit. If everything still passes, the
mutant survived. It works on any Go module whose root is the root of the
repository and whose tests pass offline.

```sh
python3 -I infra/oracle/mutants.py "$bundle" "$approved_chain" > report.json
```

The bundle is the exported one. The chain is the approved chain that
`pilot-run verify` printed. Each green commit is compared with the commit before
it in that file. Take the file from the run's record, not from the bundle.

**It is a diagnostic, never a gate.** The report has `"gate": false`. It is not a
verdict and publishing does not depend on it. Exit 0 means every mutant was
tried, whatever came of it. Exit 3 means the report did not run, or is incomplete
and `beads` holds what was finished. As with the other diagnostics, keep it out of
the factory, its prompts and its beads.

**Survivors are leads, not findings.** Some are harmless: the change may make no
difference to what the program does, or only to something the specification leaves
open. For each one, write an input and the result the specification requires, and
run it on the unmodified candidate. Only a violation of the specification
reproduced there is a finding. Don't compare survivor counts or percentages with
a pass mark: in the first live batches a wrong bead scored better than some
correct ones.

| Operator | Change |
|---|---|
| `comparison` | `<` and `<=`, `>` and `>=`, `==` and `!=`, each to the other |
| `logical` | `&&` and `\|\|`, each to the other |
| `arithmetic` | binary `+` and `-`, each to the other |
| `condition` | an `if`, a `for` or a case of a `switch` without a value is always true, or always false |
| `integer` | an integer literal plus one |
| `delete statement` | a call, assignment, `++`, `--`, send, `return`, `break`, `continue`, `goto`, `fallthrough`, `defer` or `go` is left out |

A change is made if the operator, condition, literal or statement starts on a
changed line. Test files are never changed. `files` lists the changed files that
`go test ./...` compiles in the sandbox, as `go list` reports them. The other
changed Go files are in `files_not_mutated`: under `testdata`, `vendor` or another
module, excluded by a build constraint, or using cgo, which is off there.

Each mutant has one outcome:

| Field | Meaning |
|---|---|
| `not_built` | The changed code does not compile, so it says nothing about the tests |
| `caught` | A test failed, and every test binary ran to its end |
| `survived` | At least one test ran and none failed. `survivors` gives file, line, column, function, the change and the source line |
| `abnormal` | The run ended some other way, so no assertion is known to have noticed, even if one failed before. `abnormal_mutants` lists them |
| `infrastructure_failed` | Docker or the tool itself gave no answer. `infrastructure_failures` lists them: run the report again |
| `not_tried` | The run ended first, or the mutant is beyond the first 3000 |

`abnormal` counts these apart. The first that applies is the one reported:

| Outcome | Meaning |
|---|---|
| `out_of_memory` | 1 GiB, which includes the files it writes |
| `scratch_full` | A file system was full at the end: 256 MiB for the tests' temporary files, 768 MiB for the rest. A test that reports the error and removes its files counts as `caught` |
| `timeout` | 30 seconds for a package's test binary, from its start, or 120 for the build and all packages |
| `output_limit` | 2 MiB |
| `crash` | A panic, a signal or an exit from the code itself, in any package |
| `no_tests` | Everything passed, but no test ran |

**No survivors does not mean that the tests are strong.** Look at these first:

- `unmodified_suite` is `passed`, or says how the suite ended on the accepted
  commit itself: `failed`, `not_built`, an outcome from the table above,
  `infrastructure_failed`, or `not_run` if the report ended first. Unless it passed,
  the bead has no mutants and all its changed files are in `files_not_mutated`.
- `judged` is false if no mutant of the bead was caught or survived. The report then
  says nothing about the bead's tests.
- `functions_not_judged` lists the functions with a changed line of code of which
  the same is true. No operator changes a `:=`, a `*` or a string, for example, and
  a function's last `return` can't be left out, so `total := price * count; return
  total` has no mutant that compiles, tested or not. The name is empty for a function
  literal outside a function; `line` is that of the declaration.

| Reason | Exit | Meaning |
|---|---|---|
| `completed` | 0 | Every bead's suite passed unmodified and every mutant was tried |
| `incomplete` | 3 | A bead's suite did not pass, or a mutant has no answer. After the sixth infrastructure failure no more mutants are tried |
| `infra_error`, `cleanup_failed`, `interrupted` | 3 | The run ended early, or left something behind |
| `no_go_module` | 3 | An accepted commit has no `go.mod` in the root |
| `invalid_chain` | 3 | The file is not an approved chain |

The bundle problems keep the reasons of the other diagnostics. The suite runs once
unmodified, so a test that fails now and then can hide a survivor.

Nothing from the bundle is built or run on the host. The commits are checked and
unpacked as for the other diagnostics, and `mutate.go`, which only reads source,
runs in a container too. Each mutant gets its own networkless, unprivileged
container with a read-only root, two CPUs, 512 processes and 1 GiB of memory,
which includes the files it writes. Files keep the mode they have in the commit.
Four containers run at once. All they share is the compiled standard library, on a
volume they can only read, which is filled before any code from the bundle runs.
Hostile code can forge the result of every run it is part of: its own bead's
mutants and those of every later bead, whose tree still holds it.

Four containers may use 4 GiB between them. A run of the Catalog batch took one to
two minutes. A mutant that hangs costs 30 seconds. On a busy host a test close to a
limit can miss it, and that mutant counts as abnormal. A stop signal removes the
containers and the volume. After a `kill -9` or `cleanup_failed`, list what is left
and remove what belongs to no running process:

```sh
docker ps -a --filter label=org.gascity.diagnostic.pid --format '{{.Names}} {{.Label "org.gascity.diagnostic.pid"}}'
docker volume ls --filter label=org.gascity.diagnostic.pid --format '{{.Name}} {{.Label "org.gascity.diagnostic.pid"}}'
```

## Benchmark oracle

`bench.py` scores a candidate against a benchmark task's suite (Phase 2 design, section 2.6). `catalog.py` above is
unchanged and still scores the Catalog batch; `bench.py` reuses its bundle import, tree checks, build sandbox and
pinned image. The same rules apply to the base SHA, the suite digest and the Docker daemon.

```sh
python3 -I infra/oracle/bench.py score --suite-sha256 "$approved_suite_sha256" \
  "$bundle" "$suite" "$trusted_base_sha" "$candidate_sha"
python3 -I infra/oracle/bench.py score --reveal dev --suite-sha256 "$suite_sha256" \
  "$bundle" benchmark/dev/D2/suite.json "$trusted_base_sha" "$candidate_sha"
```

The suite format is in [`benchmark/README.md`](../../benchmark/README.md#suite-format): up to 200 cases and 16 MiB,
with large input from a generator and large output given as a hash. Each case names its requirements and may set
`memory_mib` (32 to 256) and `timeout_seconds` (at most 120, default 10). `benchmark/admit.py` reads a suite with the
same parser, so the two agree on which suites are valid.

### What a verdict holds

`score` prints one JSON object on stdout and nothing on stderr. It exits 0 for `pass`, 1 for `fail` and 3 for `infra`.

| Suite | Verdict |
|---|---|
| anywhere outside this checkout | `schema`, `result`, `image`, and the hashes known so far: `base`, `candidate`, `suite_sha256`, `tree`, `base_tree` |
| inside `benchmark/dev`, with `--reveal dev` | the same, plus `reason`, `total`, `passed`, `requirements` (passed and total for each), `cases` (the outcome of each) and, after a pass, `base_built` and `base_passed` |

Where the suite file is decides this, not the flag. `--reveal dev` with a suite outside `benchmark/dev` is refused,
and a suite elsewhere in the checkout is refused either way. A suite outside the checkout must be owned by the
operator with mode `0600`. For such a suite no path prints a case, a count, a requirement or a reason: not a bad
argument, a malformed suite, a failed build, a Docker failure, a Python error or a stop signal. A stopped run prints
an `infra` verdict and removes its container. `fail` means the candidate did not build or did not pass every case;
`infra` means there is no answer, and the run can be repeated.

Do not time a held-out run to learn about its suite: every case runs whatever the earlier ones did, but a run still
takes as long as its cases take. Keep the verdict and discard everything else.

A task passes only if every case passes. The counts for each requirement are diagnostic. A case's outcome is `pass`
or the first of these that applies:

| Outcome | Meaning | Reason for the run |
|---|---|---|
| `not_started` | the program could not be started | `case_not_started` |
| `timeout` | it ran past the case's `timeout_seconds`, or its container was still running when the case's time was up | `case_timeout` |
| `output_limit` | it wrote more than 256 MiB | `case_output_limit` |
| `killed`, `memory` | a signal ended it, or it ended its launcher. `memory` only if the case has `memory_mib` and its own container held more than that | `case_killed`, `case_memory_limit` |
| `open_pipes` | it exited, with any status, and left a process holding its output open | `case_open_pipes` |
| `exit`, `stdout`, `stderr` | it finished, and this is the first of the three that differs | `case_mismatch` |
| `memory` | it finished with the right answer, and its container held more than `memory_mib` | `case_memory_limit` |

When cases fail in different ways, `reason` is the first of `case_mismatch`, `case_memory_limit`,
`case_output_limit`, `case_timeout`, `case_killed`, `case_open_pipes`, `case_not_started` that applies, so it does not
depend on case order. Bundle and build problems keep the reasons `catalog.py` gives them.

After a candidate passes, the base is built and run against the same suite, as in `catalog.py`. A wrong answer or a
broken memory limit from the base shows that the suite tells the two apart. Otherwise the verdict is `infra`
(`suite_not_discriminating` or `base_inconclusive`). There is no `--expect-base-pass`: a refactor task's suite
separates the base by `memory_mib`.

Only `exit`, `stdout`, `stderr` and `memory` show that a tree fails a suite, here and in admission. A kill says
nothing about why it happened, and a timeout can depend on the host, so `killed`, `timeout`, `output_limit` and
`open_pipes` fail a candidate but never count as a suite rejecting a base, a seed or a wrong solution.

### How cases run

The host expands generated input and keeps every expected output, case name, requirement and memory limit. Each case
runs in a container of its own, which is removed when the case ends. The container gets the compiled program and
`benchrun` (built from `benchrun.go` in the build sandbox) on a read-only mount, and the case's arguments, timeout and
input as one frame on stdin. Both directions carry a SHA-256, so a stream that Docker cut short is `infra`, not an
answer.

Two users run in the container, and neither is root:

| Process | User | What it does |
|---|---|---|
| `benchrun`, the container's first process | 65533 | reads the frame, owns the program's pipes, hashes the output, reads the container's peak memory and writes the result |
| `benchrun launch`, started by `docker exec --user` | 65534 | takes the pipes from the first process over a socket, runs the program beside it and reports how it ended |
| the program and anything it starts | 65534 | runs with no environment and the case's arguments |

The program cannot signal, trace, limit or write to `benchrun`, because it is another user's process and the
container has no capabilities. It can end or stop its own launcher, which cannot be made to say anything it did not
see: the case is then `killed` or `timeout`, never a different answer. The result is read from the attached Docker
client and from `docker inspect`. Nothing is ever run in a case container to ask how it went, because a container at
its memory limit may not answer.

The attached client gets five lines, and the host reads them in this order. `benchrun` writes all but `accepted`:

| Line | When | What the host does with it |
|---|---|---|
| `ready` | it has read the frame's header and waits for the launcher | asks Docker to start `benchrun launch` |
| `starting` | the launcher has taken the pipes and the arguments and is ready to start the program | counts the case's time from here |
| `accepted` | the launcher has `benchrun`'s answer, in time, and starts the program next. It writes this line itself | from here on puts what happens down to the program |
| one JSON result | the case ended | checks it against the next line, and compares it with what the case expects |
| the SHA-256 of that result | | |

`ready`, `starting` and `accepted` are the same fixed lines for every case, and carry nothing of the case. Until
`accepted` no program exists. The launcher has 30 seconds of its own to get to `starting`, which are not the case's:
`benchrun` gives no result if it does not, and the host waits no longer than that for the line.

The launcher does not start the program when it says so. It waits for `benchrun` to answer, and `benchrun` answers
only after it has written `starting` and begun to count the case's time. So no program runs before its time is
counted. The answer has half a second to arrive, which is less than any case's timeout. If it is late or does not
come, the launcher starts nothing and ends, and the case has no result: it is `infra`, never a `timeout` or a
`killed`.

If the answer came in time, the launcher says so just before it starts the program: `accepted` to the host, and the
same to `benchrun`. Without it, neither puts a time that ran out, or a container that is gone, down to the program:
the case is `infra`. The launcher says it before the program exists and gives up the host's line at once, so a program
can't forge it, hold it back or delay it, and one that is out of time can't pass for one that never started.

One limit remains. A launcher that is held up or ended after it has said `accepted` and before the program starts
looks just like a program that runs too long or is killed, and the case is `timeout` or `killed`. Nothing goes
between the two but the start itself. In the same way, once a program runs, time in which the host holds up its
container or `benchrun` counts as the program's.

### What counts against the program

A case gets an outcome, and so counts for or against the tree, only if its launcher said `accepted`, and then only on
one of three kinds of evidence:

1. **A result.** `benchrun`'s own result, whole, with the hash it gave, from a client that then exited with status 0.
2. **Memory.** Nothing was said after `accepted`, and Docker says that the container exited, that its first process
   ended with status 137, that the kernel ended it for memory (`OOMKilled` is `true`), and reports no error of its
   own. The case then held all 512 MiB.
3. **Stuck.** The case's time ran out (`timeout_seconds` and 30 more), and Docker says the container is still
   running. That is a `timeout`, and the container is ended from outside. A program gains nothing by hanging its
   container.

Everything else is `infra`: a result that is cut short or fails its hash, a client that exits with another status, a
container that Docker says memory ended while its first process exited some other way, a launcher that never said
`starting` or never said `accepted`, a client that is still there after its container has exited, and a state Docker
would not give. That no answer came in time is not evidence by itself.

The case container has no network, no writable directory, no shared memory mount and no message queues, has every
capability dropped and `no-new-privileges` set, and has 512 MiB of memory, one CPU and 128 processes. Docker logging
is off, and neither case content nor limits appear in the container's configuration or in a command line. Because
the container goes with its case, nothing a case leaves reaches the next one: no process, no System V object and no
memory.

If Docker made a case container and fails to start it, or `benchrun` in it never says it is ready, the case is run
once more in a new container. No program existed in the first one, so nothing about the candidate was seen, and the
first container is known and removed. Once Docker has been asked to start `benchrun launch`, a program may have run
and nothing is run again, whatever Docker reports about that request: a second run could replace a wrong answer with
a right one. A second failure, or any failure after that request, ends the run as `infra`.

A `docker create` that fails, or that does not answer in 15 seconds, is not run again either, because Docker may still
make that container: the client can fail after Docker has taken its request. `docker rm -f` succeeds for a name that
does not exist yet just as for a container it removed, so success does not show that the container is gone. What
follows depends on the container:

| | A case's container | A build's container |
|---|---|---|
| The create did not answer in time | it gets 30 more seconds to answer, then one removal | one removal, at once |
| Time for the removal | 30 seconds | 15 seconds |
| `cleanup_failed` | the removal failed or did not end, or the create never answered and the removal did not name the container as one it removed | the removal failed, or, for a caller with a deadline, did not end |
| Any other failed or late create | `infra_error` or `docker_timeout` at `create` | `infra_error`, or a failed `docker create` in admission's report |

So a create that failed, followed by a removal that found nothing, is reported as the failed create and not as
`cleanup_failed`, and its container can still appear. That is a [known limit](#a-container-that-appears-late).

Before it first asks Docker for anything, every `score`, `repro` and Docker admission run removes the case and build
containers that earlier runs left, and the sandbox in which admission builds and tests a task's trees, which is named
as a case container is. Each such container is labelled with the process that made it (`org.gascity.oracle.pid`), and
one is removed only if no process has that number any more. A container whose process exists is never touched: it
belongs to a run that is going on, here or in another checkout. Any container can carry that label with any text in
it, so Docker lists it as JSON, a label that isn't a plain process number is passed over, and a container is removed
by its full ID. This takes 30 seconds at most and changes no verdict: when they are used up
no removal is started. What it could not list or remove, it names on stderr, if stderr can be written. It relies on
every oracle run that uses this Docker being a process of this host: do not run the oracle against one Docker from
two machines, or from inside a container with process numbers of its own.

When a cleanup does end as `cleanup_failed`, that is what the run reports: it replaces a deadline, a timeout and any
other failure of the same step, and admission prints it whatever time is left.

Such a failure carries the stage it came from: `create`, `start` (no `ready` within 30 seconds), `launch` (the
`docker exec`), `launcher` (no `starting` within 30 seconds, or no `accepted` by the end of the case's time),
`client` (the container exited and its attached client did not), `inspect`, `remove`, or `deadline` when the
caller's own time ran out. That is for the operator. Admission prints it, and lists what it ran again. No verdict
holds it: `score` and `repro` print what they printed before, and for a suite outside `benchmark/dev` that is no
reason at all.

Admission and [`repro`](#reviewer-reproductions) have a deadline, `score` has none. The deadline applies to every
step: making the frames, both kinds of build, and each create, start, launch and case. Each takes its limit from what
is left, none starts after it, and an answer that arrives after it does not count. Removing a container is not cut
short by it: whatever is left, a case's container has 30 seconds for it, and a build's has 15. The clock runs on
meanwhile, so a slow removal leaves less time for the steps that follow.

One container per case costs about 0.3 seconds a case on the development machine: 59 seconds for a suite of 200
trivial cases, against under a second when one container ran them all.

### What `memory_mib` measures

The peak of the case container's control group (`memory.peak`): every process in it and the kernel memory charged to
them, whether a process has it mapped or not. That includes an anonymous file, pipe buffers, a System V segment and
what a descendant holds, so a program cannot keep its input anywhere that is not counted. A program cannot keep it in
a file either, because the container has nowhere to write one.

The figure includes what the container holds before the program has allocated anything: `benchrun`, the launcher and
Docker's own start-up. That came to between 12 and 19 MiB over 200 trivial cases, which is why `memory_mib` may not be
less than 32. A limit should leave that much room. D7's limit is 64 MiB: its reference peaks at 41 MiB and its seed at
237 MiB.

A case is over its limit when the peak is above `memory_mib`, whatever else happened in it. If the kernel ends the
program, or `benchrun` itself, because the container reached 512 MiB, that is the same failure, since no limit is above
256 MiB. For `benchrun` itself that takes all of what [counts as memory](#what-counts-against-the-program): Docker's
`OOMKilled` alone is not enough, because it is also set when the kernel ended some other process in the container. A
kill in a case that stayed within its limit, or that has none, is `killed`.

### Reviewer reproductions

`repro` serves the sandbox interface of the reviewer runner (`infra/reviewer/repro.py`): it reads a request with the
cases a reviewer claims and prints `match` or `differ` for each. Those cases come from the reviewer, not from a suite.
A case whose program could not be started is not an answer about the candidate: the whole request then ends as
`infra` (`case_not_started`), which the reviewer's adapter reports as a sandbox failure.

```sh
python3 -I infra/oracle/bench.py repro "$bundle" "$trusted_base_sha" "$candidate_sha" < request.json
```

The adapter kills the command after 300 seconds, and a killed command removes nothing. So `repro` has a deadline of
210 seconds for the whole request, and ends by itself as `infra` when that has passed, usually with `docker_timeout`
or `build_timeout`. The other 90 seconds are:

| Seconds | For |
|---|---|
| 60 | the longest cleanup that can start at the deadline: 30 for a case's `docker create` to answer after all, and 30 for the removal |
| 30 | Python's own start and end, on a busy host |

Only one cleanup can run past the deadline, because nothing starts after it. The others are shorter: removing what
earlier runs left takes 30 seconds at most, and removing a build's container 15. A test fails if the adapter's limit
and `REPRO_CALLER_SECONDS` in `bench.py` differ. A request with many slow cases can run out of time: send fewer.

### Admission

`benchmark/admit.py` builds and tests each tree of a task package in its own sandbox and runs every case through
`bench.py`'s runner and comparison, as a library. Its `--timeout` covers all of it, Git included: each step takes its
limit from what is left of the task's time, the oracle starts no build and no case container after the deadline, ends
the one that is running, and does not count an answer that came after it. When the oracle gives no result, the problem
names the stage that failed, as in `the oracle gave no result (docker_timeout at start)`, and `retried` in a task's
report lists, for each tree, the failures after which a case was run again. A cleanup that ended as
`cleanup_failed` is reported as that even when the task's time has run out. A create that failed, followed by a
removal that found nothing, is reported as the failed create, and its container
[can still appear](#a-container-that-appears-late). It is an authoring tool: it reads the suite and prints which
cases each tree failed, for whichever package it is given. Run it on a held-out package only in the private session
that owns that package.

### Troubleshooting live runs

These are the rare cases the oracle does not resolve by itself, and one that was fixed and should stay fixed. Each
has a symptom, a command that confirms it, what to do and what to keep. None of the commands prints a suite: case
content travels on stdin and is in no container's configuration, command line or Docker event. Do not add commands
that print a suite, a frame or a task's trees to find a fault. A failure that needs the content to explain it is
reproduced with a synthetic suite.

Two commands serve most of them. The first lists every case, build and admission sandbox container on this Docker with
the process that made it. The second shows what Docker did for one run's containers, by that run's process number:

```sh
docker ps -a --filter label=org.gascity.oracle.pid \
  --format '{{.Names}}\t{{json (.Label "org.gascity.oracle.pid")}}\t{{.CreatedAt}}\t{{.Status}}'
docker events --since 30m --until 0s --filter type=container --filter "label=org.gascity.oracle.pid=$pid" \
  --format '{{.Time}} {{.Action}} {{.Actor.Attributes.name}} {{.Actor.Attributes.exitCode}}'
```

Docker keeps only its most recent events, so the second command is run at once, or left running beside a rerun
without `--since` and `--until`. A case container shows `create`, `attach`, `start`, then `exec_create`, `exec_start`
and `exec_die` (the launcher), `die` with the first process's exit status, and `destroy`. A build container shows no
`exec_…` events.

#### A container that appears late

- **Symptom.** A run ended as `cleanup_failed`, or admission printed `infra_error at create`, `docker_timeout at
  create`, `cleanup_failed at remove` or `sandbox timed out`. Some time later the first command lists a
  `gascity-bench-…` or `gascity-oracle-…` container, usually `Created`, that no run is using. Docker made it after
  the run had stopped waiting for it.
- **Confirm.** Take the process number from the listing and run `ps -o pid=,lstart=,command= -p "$pid"`. No output:
  the run has ended and the container is left over. A process that is not an oracle run, or that started after the
  container was created, has that number by chance, and the container is left over all the same.
- **Do.** Nothing, if another oracle run on this Docker is coming: it removes the container before it starts, unless
  a process has taken the number. Then, or to be rid of it now, `docker rm -f "$name"`. Never remove a container
  whose process is an oracle run. A run that says on stderr that it `left container … alone` found one older than an
  hour beside a process with its number: check it this way.
- **Keep.** The listing line, `docker inspect "$name"`, and the report or verdict of the run that ended.

#### An `infra` result that names no stage, or one that explains nothing

- **Symptom.** `score` or `repro` printed `infra`: they never print the stage, and for a suite outside
  `benchmark/dev` no reason either. Or admission printed `the oracle gave no result (infra_error)` with no `at …`,
  which is a container whose `benchrun` ended without a result after its launcher was to start the program.
- **Confirm.** Run the events command with the run's process number. The last container shows how far it got: no
  `start` is a create or start failure, `start` with no `exec_start` is the launch, and a `die` gives `benchrun`'s
  exit status (`2` is `benchrun` giving up, `137` a kill). An `exec_die` half a second after its `exec_start`,
  followed by a `die` with status `2`, is the launcher that was
  [not answered in time](#a-program-that-runs-before-its-time-is-counted).
- **Do.** Run it again, alone, with the events command running beside it. A failure that does not come back was the
  host or Docker under load. One that comes back with the same events is a fault in the oracle: report it.
- **Keep.** The verdict or report, the events for that run, `uptime`, and `docker version`.

#### Docker stalls

- **Symptom.** `docker_timeout` from `score`, or from admission with a stage: `create` and `inspect` have 15 seconds,
  `start`, `launch` and `launcher` have 30. A case whose launcher never said `accepted` is `launcher` too, after the
  case's own time and 30 seconds. In a task's report, `retried` lists the stalls at `start` that a second
  container got past. A build that stalls is `build_timeout`.
- **Confirm.** The events show a gap of that length where the other containers of the run take a fraction of a
  second. `time docker version` shows whether Docker answers now, and `uptime` what the host is doing. Other lanes
  share this Docker.
- **Do.** Wait for the load to end and run it again alone. One stall in a run is the host. Stalls in a run that has
  the machine to itself are worth reporting, with the stage.
- **Keep.** The report with its `retried`, the events, `uptime` before and after, and the time of the stall.

#### `admit.py` was killed and left a container

- **Symptom.** `admit.py` was ended from outside, by `timeout`, a closed terminal or `kill`: it has no handler for
  those signals, and nothing in it runs afterwards. The container of its last step is still there, and so are its
  directories `gascity-bench-…` and `gascity-bench-git-…` in the temporary directory. `bench.py` does handle those
  signals and removes its container. No run of either can do anything about `kill -9`.
- **Confirm.** The first command lists the container with that `admit.py`'s process number, and `ps -p "$pid"` finds
  no such process.
- **Do.** The next oracle run removes the container, or `docker rm -f "$name"` does. Nothing removes the
  directories. Find them with `ls -ld "${TMPDIR:-/tmp}"/gascity-bench-*`, and remove those older than every oracle
  run that is going on, with `rm -rf`. Do not read or copy them: they hold a task's trees.
- **Keep.** The listing line, the signal and what sent it, and the report if one was printed.

#### A program that runs before its time is counted

This was a fault and is fixed. The launcher used to start the program as soon as it had said `starting`. If
`benchrun`'s first process was kept off the CPU just then, the program could run for longer than its timeout, end,
and pass. The launcher now waits for that process to [answer](#how-cases-run).

- **Sign that it is back.** A case passes, or gets any outcome but `timeout`, and its container ran for longer than
  the case's `timeout_seconds`: in the events, more than that between `exec_start` and `die`, with two seconds to
  spare. It would show under heavy load and not otherwise.
- **Confirm.** `BENCH_ORACLE_DOCKER=1 python3 -B -m unittest
  infra.tests.test_bench_oracle.Runner.test_no_program_runs_before_its_time_is_counted` holds the first process up
  at both points and fails if a program gets an answer.
- **What the fix costs.** Under load the answer can be late. The case is then `infra` with no stage, as above, and
  the events show the launcher's `exec_die` half a second after its `exec_start`, then a `die` with status `2`. If the
  launcher itself was held up, the `die` comes when the case's time is up. Run it again alone.
- **Keep.** The events for the run, the case's `timeout_seconds`, the outcome, and `uptime`.

## Synthetic canaries

```sh
CATALOG_ORACLE_DOCKER=1 python3 -B -m unittest discover -s infra/tests -p test_catalog_oracle.py -v
CATALOG_ORACLE_DOCKER=1 python3 -B -m unittest discover -s infra/tests -p test_catalog_export.py -v
CATALOG_ORACLE_DOCKER=1 python3 -B -m unittest discover -s infra/tests -p test_catalog_suite.py -v
CATALOG_ORACLE_DOCKER=1 python3 -B -m unittest discover -s infra/tests -p test_catalog_diagnostics.py -v
CATALOG_ORACLE_DOCKER=1 python3 -B -m unittest discover -s infra/tests -p test_mutants.py -v
BENCH_ORACLE_DOCKER=1 python3 -B -m unittest discover -s infra/tests -p test_bench_oracle.py -v
```

The benchmark oracle's canaries take about fifteen minutes with Docker. Without it they still test the suite reader,
the generator, the comparison and the verdicts for refused input. `benchrun` is tested only in its container, since
what it reports depends on the two users and the control group it runs in.

The suite tests generate a suite for each test in a temporary directory and never
use the real one. With Docker they take about ten minutes; without it they still
compare the generator's model with the fixture implementation if Go is installed.

These use temporary Git repos, runner containers and synthetic archives;
they do not use factory volumes or hidden cases. They cover the control, a no-op
candidate, the wrong suite and a refactor with `--expect-base-pass`. The oracle cleanup canary
filters by the runner's process label, so another local run does not affect its
result.
