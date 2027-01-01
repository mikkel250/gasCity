# Bead judge

`judge.py` decides whether one red (test) or green (implementation) commit is acceptable for a bead in an accepted plan for Catalog or `stockroom`, the [benchmark's program](../../benchmark/README.md). It runs in the factory, called by the batch gate, and on the host. It does no locking, retries or record keeping. The batch gate and `pilot-run verify` pass the run's own spec. Lineage passes none yet, so it can judge only Catalog plans.

```sh
python3 -I infra/bead_judge/judge.py --git-dir /factory/pilot/.git --plan plan.json \
  --spec spec.md --bead C2 --stage green --parent SHA --test-commit SHA --commit SHA
```

- `--git-dir` is the directory that holds `objects/`. A linked worktree doesn't have one.
- `--spec` is the plan's spec, by default the installed Catalog spec. It must be a regular file, not a link, of at most 64 KiB, the same limit as for a file in a commit. The largest dev spec has 3.3 KB. The judge reads it once, and `spec_sha256` in the plan must match those bytes.
- `--parent` is the accepted commit the bead starts from, at both stages: the plan base or the previous bead's green commit.
- `--test-commit` is the accepted red commit. Green requires it, and red refuses it.
- `--seed` repeats the command arguments of an earlier verdict.

It needs `infra/planner/` next to it, plus Python 3.11, Git and Go 1.27.3. Nothing is read from a bead, a worker report or a working tree.

## Verdict

The command prints one JSON object.

| Exit | `result` | Meaning |
|---:|---|---|
| 0 | `pass` | Every check passed |
| 10 | `quality` | The commit breaks a rule |
| 3 | `infrastructure` | A trusted input is wrong, a tool failed, or the cause is unclear |

**Treat every other exit status, and any run without a verdict, as infrastructure.** Python exits 1 when it crashes, so 1 never means a quality failure. The caller must check that `plan_sha256` in the verdict is the digest it accepted.

`check` is a stable identifier such as `red:scope`, `red:test-passes-early`, `green:test-modified` or `green:test:TestCatalogC2`. [Check identifiers](#check-identifiers) lists them all. `reason` is one line, and `detail` holds at most 4 KiB of tool output for a retry. If a test failed, the output of the tests that passed is left out first, except after a hang or a crash. `seed` is always recorded.

A verdict on a green commit also says what the [command comparison](#command-sets) covered:

```json
"commands": {"set": "stockroom-v1", "compared": 44, "complete": true}
```

`compared` counts the calls whose answers were compared, including one that differed. `complete` is true only when the comparison ran to its end, so a verdict that failed before it says 0 and false. `set` is null if the plan was not accepted either. A green pass always has `complete` true; the caller must refuse one that doesn't. Red verdicts, and refusals of the command line itself, have no `commands`.

## What it checks

**Inputs.** The plan goes through [preflight](../planner/README.md) again, in [run mode](../planner/README.md#run-mode), and the result is `input:plan` if it is refused. Run mode accepts two programs, Catalog and `stockroom`, by the spec and the base commit and never by what the plan says. A spec that can't be read as described above is `input:spec`. The judge has no rule of its own about which beads it can judge. `judge_refusal` in `preflight.py` lists them, for every bead of the plan and not only the one being judged, so a plan that preflight accepts is never refused later for its shape: at most one `cli_changes` list per bead; no `cli_changes` in a bead with `missing_symbols`; no missing symbol in a package that has no Go file before the bead or, in a `stockroom` plan, in another package than the bead's test file; no produced name that the base already declares; none of the shapes under [Accepted limits](#accepted-limits); and, in a `stockroom` plan, no `cli_changes` at all. One plan fault still appears only at red, because preflight does not compile: planned declarations that do not compile together at the parent. That is `input:plan` too, and nobody is charged. The parent must be a short linear chain from the plan base.

**Time.** One judgement has 110 seconds in all, and running out is infrastructure (`infra:deadline`). The caller's own limit must be longer. Preflight's Go parser runs under that limit too: the judge starts it the way it starts every other tool.

**Git.** Objects are read by hash through an empty scratch repository and hashed again, starting from the commit ID. The target repository's config, attributes, hooks, grafts and replace refs are never loaded. Each run uses a fresh export whose paths and blob hashes match the commit.

**Both stages** refuse what the publisher refuses: non-ASCII text in files, paths, authors or messages, with [one exception](#text-that-is-not-ascii); objects that are empty or over 64 KiB; anything but regular non-executable files; more than 1,000 files and directories; unformatted Go; and commits that fail `git fsck --strict`. The planner's protected-path rules also apply to the changed paths. The judge has size limits of its own. The trusted commits a judgement reads (the base, the parent and, at green, the test commit) may hold 8 MiB of objects in all (`object-size`), and the files of each may hold 8 MiB, where a file listed many times is counted each time (`tree-size`). Both are `input:parent` or the like, and nobody is charged. The objects that only the judged commit has may hold 8 MiB too, and more is that commit's `object-size`. The two counts are kept apart so that neither verdict depends on the other's objects: a large parent cannot use up a commit's room and have its author charged, and the author of a bad commit cannot add objects until the charge falls on nobody. Each limit is more than the publisher lets four commits hold, and together they bound the judge's memory and scratch space. The limit of 1,000 files and directories is counted as a tree's entries are read, so one tree cannot list more. A suite may write 512 KiB of test events, half of what the publisher allows for its two runs.

<a id="text-that-is-not-ascii"></a>**Text that is not ASCII.** `stockroom`'s README has dashes in it. In a `stockroom` run, a file may hold other text only if it is not a Go file, has the same path and content as in the plan base, and is UTF-8 without control or format characters, other than tab, LF and CR. Format characters are refused on purpose, because they can hide or reorder text: a byte order mark, a zero-width joiner and a direction override are some. A base that has one anywhere stops at `input:base`, and nobody is charged. So a worker who changes such a file must make all of it plain ASCII. A Catalog run has no exception, whatever its base holds.

**Red**

1. One commit on the parent adds only the bead's test file. That file has exactly the planned tests, and no `TestMain`, `init`, `Skip` or test that always fails. Unless it is in the external test package (`package x_test`), it may not declare a name the plan gives to any bead's `produces` in that package, nor the name of another bead's planned test (`red:produces-early`): Go would refuse the planned declaration beside it, and the author of that bead could not change an accepted test. If the parent already declares one of this bead's planned names that way, the result is `input:parent`.
2. The parent's suite is green, before the checks below and again after them. If not, the result is infrastructure (`red:parent-suite`, then `infra:control`). The parent must not already declare a name in `missing_symbols` (`input:parent`): an accepted commit added it too soon, and no test of it can fail first. Nor may a test file in the parent declare a name this bead produces (`input:parent`), for the reason in step 1.
3. The submission either fails to compile, only on names in `missing_symbols` and only in the test file, or runs and fails. At least one of those names must be reported. Other errors on the line of a missing name are allowed, because the compiler adds them there, as in `must(readRecords(input))`; step 4 refuses any that remain. A package without tests, which go test names beside the errors, is not one. A bead cannot have a missing symbol in a package that it creates itself: the test would have to import a package that does not exist yet, and Go reports that instead of the missing name. Preflight refuses such a plan. If an earlier bead was to create the package and the parent lacks it, the result is `input:parent`, so no author is charged. If the parent lacks a name in `missing_symbols`, a test that compiles without it is refused (`red:missing-symbol-unused`): it can only be reading source text or older code.
4. The tests run against zero-value stubs of the planned declarations. The stubs go in a file the bead creates in that package, if there is one, so a test that searches the source for a declaration finds it. The bead's other new files are created empty.
5. Each run in steps 3 and 4 happens twice with the same checkout, `TMPDIR` and `HOME`. Exactly the planned tests must fail both times, by assertion, and the same subtests each time. A crash, a kill or a timeout is not an assertion. The tests may not create, change or remove a file in the checkout.
6. If the bead has `cli_changes`, the judge makes the parent's command give three wrong answers to those arguments, one at a time: random text on stdout, random text on stderr, and a random exit status. Each time, a planned test must run the command with those arguments and fail. The changed command creates a file when it gets the declared arguments, at a path the judge picks outside the checkout. If the file is missing, the result is `red:command-not-run`, whatever failed: a test that only searches `main.go` for the flag, or runs the command with other arguments, fails the same way whatever the command answers. The file shows that the command ran, not that its answer was checked, so a test that runs the command and fails for another reason still passes red. The list after these steps says which good tests this refuses. A test that is stopped has not rejected the answer, and neither has one that crashes on it (`red:panic`). The three answers catch a test that only checks that the status changed, as long as the right status is 0. The two text answers come with status 0, so when the right status is something else, as for a C5 batch with an invalid line, a test that checks only the status fails on all three and passes red. The judge checks one changed argument list per bead and returns `input:plan` for a bead with more. At red the other lists are not implemented either, so the planned test fails whatever a single list answers, and a test that covers only one of them would pass. For the same reason it returns `input:plan` for a bead with both `cli_changes` and `red.missing_symbols`: the test fails on the stub of the missing symbol whatever the command answers, so a test that runs the command and ignores its answer would pass, and green does not compare a call the bead declares as changed. Preflight applies both rules, so such a plan is refused at acceptance and the planner must put the command change in its own bead. One case is still open: a bead that changes a command and also adds behavior behind a function the parent already has. Its test can fail at red on that behavior alone, and the bead then passes green with the command change missing. The general fix for these limits is to corrupt the candidate's own answers at green, one channel at a time, and require an accepted test to fail. It is not built; a follow-up PR adds it before the live batch.

**Good tests that step 6 refuses.** `red:command-not-run` refuses three shapes of test that can be correct. Each costs the author an attempt, and the verdict names the arguments.

- **A build from named files.** `go build -o bin main.go code.go batch.go` leaves out the file the judge adds to the package, so the build fails and the command never runs. A build of the package (`go build .`, `go run .`) works.
- **A function the judge cannot change.** The judge changes `main` and every function shaped like `run(args []string, out, errOut io.Writer) int`, with `io` imported under that name. A test that calls the command in process through any other function never reaches the changed code. Catalog's `run` has that shape.
- **A test that stops first.** A test that fails another check with `t.Fatal`, before it runs the command with the declared arguments, never runs it.

The first and third were reproduced, and the second is read from the code. No other shape is known, but the judge has not yet judged tests that workers wrote.

When the planned tests pass on the unchanged parent, the check is `red:test-passes-early`. For a bead with no `missing_symbols` and no `cli_changes` it is `red:already-satisfied`, because nothing at the parent shows whether the test is weak or an earlier bead already did the work.

**Green**

1. One commit on `--test-commit` changes only declared files and deletes none. The test commit is itself one commit on the parent that adds only the test file, checked again here.
2. Every declaration the plan says exists by now has the planned type, and is declared the way the plan declares it (`green:produces`): the bead's own, and every other bead's that the parent already declares. A C4 commit may not change what C3 produced, even when every accepted test still compiles. If such a declaration is already wrong at the parent, the result is `input:parent` and nobody is charged. For the types, one generated file makes the comparison at both commits, and it must compile in the package. [The other half](#declared-as-planned) follows the list. A function, method or variable must have exactly the planned type. Preflight refuses a plan with a typed constant, because this comparison cannot tell one from an untyped constant. A struct may have more fields than planned, and a literal must be able to set the planned ones. A type planned as a struct without fields, or with only blank ones (`_`), may be any struct, also through an alias or a named type of another package, but not a map, a slice or an array. No Go construct accepts only structs, so the judge also builds a file that ranges over the type, and refuses the commit if that compiles. Any other type must have the planned underlying type, so an interface has exactly the planned methods; an alias passes. The type of a generic type or function is not checked, and neither is an embedded field of a generic type. The list after these steps says what this refuses and what it lets through. A declaration the plan gives to another bead may not appear before that bead (`green:produces-early`): its test could then never fail first. The name of another bead's planned test is reserved the same way.
3. The suite passes with no skips. Every planned test and every test at the parent has exactly one run event and one pass event, as the publisher requires. The tests may not create, change or remove a file in the checkout.
4. A test that fails with a random message is added, and the suite must report exactly that failure.
5. The parent and the candidate give the same status, stdout and stderr for every call in the plan's [command set](#command-sets). For Catalog that is every generated argument list outside the bead's `cli_changes`. The lists cover near-misses of the plan's flags, common aliases, and random valid and invalid codes. The invalid codes follow a rule, applied to one random valid code: each of its six positions is replaced in turn by each of 14 characters, removed, and doubled. The 14 are the characters on each side of both ends of `0-9`, `A-Z` and `a-z` (``/09:@AZ[`az{``), a dash and a space. So a validator that judges each position alone differs from the parent on at least one call if it is wrong about one of those characters at one position, or about the length by one character. A validator can still pass with a fault that needs two changed positions at once, or that concerns one character or one code outside that set: one that also accepts `AB-12x`, or refuses `QQ-500`. A few whole-code changes (lower case, no dash, surrounding whitespace, non-ASCII digits and letters) are tried as well, with no claim of a class. Some calls leave stdin open, as a terminal does, so a program that newly waits for all of its input is refused. The candidate may take 30 seconds on these calls in all, or five times the parent's time if that is longer.

<a id="command-sets"></a>**Command sets.** `catalog-v1` is generated from the plan and `seed`, as step 5 says. `stockroom-v1` is 44 fixed calls, `STOCKROOM_CALLS` in `judge.py`. No plan, spec or seed changes them:

| Group | Calls | Standard input |
|---|---:|---|
| `help` | 1 | Empty, held open |
| Options that `stockroom` doesn't have, such as `--help` and `report --bogus` | 12 | Empty, held open |
| Usage errors: no command, an unknown one, extra arguments, and missing, bad or repeated values | 19 | Empty, held open |
| Ordinary use of `check`, `balance`, `history`, `find` and `report` | 12 | One clean log of nine lines |

- The calls come from `stockroom`'s README and its own tests. No oracle case was used, and none may be added because of an oracle result.
- If the reference solution of an admitted task changes a call, the call is dropped for every task. There are no exceptions for single tasks. The malformed `find` queries are left out for that reason: D4 changes their messages. A test builds every dev task's seed and reference and compares all 44.
- The parent must answer all 44. If it waits for input or doesn't finish, the result is `green:cli-parent`. In `catalog-v1`, a parent that waits for held input is skipped and not counted.
- Give the set a new name when its calls change.

The set is no proof of unchanged behavior. A change that shows only with another log, in CSV output or in a query error passes.

<a id="declared-as-planned"></a>**Declared as planned.** Each planned name must be declared with the same keyword (`func`, `type`, `var` or `const`), a method on the same type, in a non-test file of the planned package that workers build on both amd64 and arm64. The renderer of [context packs](../planner/README.md#packs-from-a-commit) stops the run if a later bead consumes a name that it can't find this way, and nobody could retry the accepted commit then. So the judge applies the same code (`GoPackages.declares` in `preflight.py`) while the author still can. The verdict's `detail` names the declaration. `go list` can succeed without having read every file, so if one of the package's Go files is in none of its lists, the result is `infra:gosource` and nobody is charged. This refuses code that has the planned type:

- `var readRecords = func(input io.Reader) ([]string, error) {...}` for a planned `func readRecords`;
- a planned method that is only promoted from an embedded struct, or declared on the type that an alias names;
- a declaration in a file that only some builds include, such as `count_arm64.go`.

A type alias passes, and so do names that are grouped in another way than in the plan. The rule also covers the forms whose types are not checked: a planned generic function must at least be there.

**Implementations that step 2 refuses for their type, and what it lets through.** The rule is that code written against the plan compiles. It refuses four things an implementer might do in good faith:

- A planned interface with one more method, exported or not. A type with only the planned methods would no longer implement it.
- A planned struct field reached through an embedded pointer. `T{Field: value}` doesn't compile. A field promoted from an embedded struct passes, because Go 1.27 lets a literal set it.
- A type that is assignable to the planned one but not identical, such as `chan string` for a planned `<-chan string`.
- A changed signature that every existing call still compiles with, such as one more variadic parameter.

It lets through three changes that can break a later bead's code. Extra struct fields break unkeyed literals, comparisons and conversions of the struct. A struct planned with an embedded field of a generic type, such as `Box[int]`, and no other field but blank ones may be a map, a slice or an array. A constant planned without a type may have any type.

**Whose fault a failure is.** What a tool or a test prints never decides it. A failed build or test run counts against the commit only if the same step on the parent, run afterwards, succeeds:

- **Tools.** One function (`run_tool`) says what the end of Git, the go command, the parser and the judge's source helper means. Exit 0 is success. A source or object is refused only when the tool exits with the status it uses for that (1 for `go build`, `go test -c` and `git fsck`) and says why. A signal, any other status, or a failure with no output shows nothing about the commit and is infrastructure. It is never a pass.
- **Builds.** When a go command refuses the source, the judge runs it on the parent and then on the commit again. If the parent fails too, the result is `infra:build`. If the commit then builds, it is `build-unstable`.
- **Test runs.** Before any charge that rests on a test run, the parent's suite must pass: go test succeeds, and a test binary starts and exits 0. If not, the result is `infra:control`. Red ends with the same run, because a red pass rests on failures and a machine fault can produce those.
- **Abnormal ends.** `record-status.py` runs each test binary and records `exit N`, `signal N` or `hung`, with the time taken. It kills a binary after 20 seconds, because go test waits 70. A signal, a hang, a test timeout, a missing record, a go test status other than 0 and 1, or a failure before any test binary starts must happen twice. Once, followed by a finished run, is `suite-unstable`. Twice, with a passing parent afterwards, is `test-timeout` for a hang or a timeout and `test-killed` for the rest.
- **Commands.** The parent's program runs beside the candidate's on every call. A candidate that is killed or does not finish, twice, while the parent answers the same both times, is `green:cli-changed`. A killed parent is `green:cli-parent`, and results that change between runs are `green:cli-unstable`.

An exit status the code chose, such as 255 or 137, is an ordinary exit. So is a test that reports its own killed child as `signal: killed`, or quotes an error such as "no space left on device".

Two costs remain. A machine fault that fails the commit's step, clears before the parent's and looks like an ordinary failure is charged to the worker. A fault that makes a planned test fail and clears before the last parent run can pass red.

**Processes.** Every command, the parser included, starts in one function (`run`) that bounds its time and output and stops it with its process group. A file that a test leaves in the checkout is never read whole: a new path is refused unread, and an expected one is read one byte past its expected length. On Linux the judge also adopts and stops processes that left the group, so none outlives the verdict. If Linux does not let it adopt them, it judges nothing (`infra:orphans`). Elsewhere a detached process can survive.

## What it can't prove

- **That a test runs the code.** A test that only searches the source text can pass red, and then a commit that adds the text as a comment passes green, with `complete` true. Only red step 6 finds such a test, and only for a bead with `cli_changes`, which a `stockroom` plan can't have. Both were reproduced:
  - *Neither list* (D1, and C4 in Catalog): nothing is implemented and both stages pass.
  - *`missing_symbols`* (D7's second bead, and C1 in Catalog): the test must name the symbols, and the commit must declare them with the planned types. Their bodies can be empty or wrong.

  The host's checks of authored tests and the oracle are what catch this. No small check closes it. At red such a test fails as an honest one does, and refusing every test that reads files would refuse honest tests with golden files. [Section 9 of the stockroom plan](../../docs/plans/frontier/stockroom-dispatch.md#9-postponed-until-after-e0) postpones a wrong-command probe for `stockroom`.
- **That a test is strong.** A test that fails on a stub can still accept a wrong implementation. For example, a C3, C4 or C5 test that checks only the exit status can pass red, and a `--batch` that prints nothing then passes green. The stubs reveal nothing about the right answer, so the host checks authored tests against correct and faulty implementations after the run (W8 in the [roadmap](../../docs/plans/frontier/roadmap-phase-1b.md)), and the held-out oracle checks the output.
- **That an earlier bead stopped where the plan says.** A C3 implementation that already handles failed writes passes green, and then even a correct C4 test passes on the parent. The judge can't tell that from a weak test, so the C4 author is charged (`red:already-satisfied`) until the attempts run out and the bead goes back to the planner. An early declaration is caught (`green:produces-early`), and so is an early command change. Early behavior behind an existing declaration is not.
- **That a test can ever pass.** Only direct unconditional failures are found, by reading the test file's statements. This is a best-effort check, not a proof: a test it lets through can still be impossible to pass, and that costs the implementer an attempt. It follows the statements that always run in a test function, in the functions of the same file that it calls by name, in `t.Run` bodies, in function literals called or deferred on the spot, in endless loops, in branches chosen by a constant, in an `if` whose two branches both fail, and in loops over a non-empty literal or over a table that the function sets once, to such a literal, outside any branch. It cannot see a wrong expected value, a condition that is always true without being a constant, a failure in a method or in another file, one behind `t.Cleanup`, a goroutine or a stored function, or one that follows a table filled inside a branch, a loop or a function literal. A deferred failure counts only when nothing before the `defer` can return. The search goes by method name: a call to `Error`, `Errorf`, `Fatal`, `Fatalf`, `Fail` or `FailNow` that always runs counts as a failure on any name except an imported package, so `slog.Error` is allowed, and a good test that always calls its own fake's `Fail()` is refused (`red:test-unconditional-failure`, with the position).
- **That a declared CLI change is right.** Only the accepted tests check it here. The held-out oracle checks it on the host. A test must run the command with the declared arguments (red step 6), but it may ignore the answer when it fails at red for another reason: it also searches the source text, or the bead also adds behavior behind an existing function.
- **That code is shared as the spec asks.** An unused `validCatalogCode` beside an old copy passes if behavior matches.
- **Anything against a hostile worker.** Commit code runs under the judge's user and could tamper with its scratch files. The charter accepts this until Phase 4.
- **That there are no secrets.** The publisher's secret scan isn't available in the factory image, so a secret is found only at publication.

The current publisher also refuses trees over 512 bytes and file names with digits. Those limits belong to its rehearsal target and would refuse the Catalog plan itself, so the judge doesn't copy them. W7 replaces them.

## Accepted limits

The judge handles a narrow kind of plan. Preflight refuses these shapes in a Catalog plan and, in run mode, in a `stockroom` plan, when the plan is accepted and nobody can be charged. Other plans keep them, and the judge doesn't read those.

- In a Catalog plan, a Go file outside the root package, and so any produced declaration outside it. In a `stockroom` plan, a Go file in a directory where the base has no Go code that every build includes. The directory needs at least one non-test file without a build constraint, cgo or a platform suffix, and every non-test Go file in it must parse and name the same package, those that some builds leave out included.
- In a `stockroom` plan, a missing symbol in another package than the bead's test file. A test can't name an unexported symbol of another package, and a good test of its own package need not name an exported one, so red would refuse it.
- More than 6 beads in a `stockroom` plan, or 8 in a Catalog plan.
- A bead with no test file or several, with one that the base has, or with one that another bead uses.
- A bead that names more than one test in `red.tests`. Every planned test must fail at red, so a second one that covers only existing behavior would refuse every commit. Its cases belong in subtests of the one test.
- A path, a test name or a produced name that is not printable ASCII without spaces.
- A produced `init`, and any produced name `_`. Go lets a package declare these any number of times, so nothing can check one.
- A produced constant, or a variable without a type, whose value is absent or computed: `const Size = 1 << 20`, a constant that follows `iota`, `var errStream = errors.New("x")`. The judge can't write its zero value. State the variable's type, and give the constant a literal value.
- `red.missing_symbols` that lists some of the bead's new produced symbols but not all of them.
- A produced constant with a stated type, alone or in a group: `const Width int = 4`. The judge compares types through a variable, where an untyped constant takes its default type, so it would accept `const Width = 4`; then `n := Width + 0.0` is a `float64` instead of an `int`, and code written to the plan, such as `var _ int = n`, does not compile. Plan the constant without a type: `const Width = 4` is accepted.
- A produced name that is the planned test name of any bead, the same bead included. The judge reserves the name for both, and one of the two beads could never pass.
- A Go file whose name begins with `_` or `.`. Go ignores it, and the judge may write its stubs in a Go file that the bead creates.

These findings of the final review stay open:

- A constant planned without a type may have any type.
- Test names are reserved in the package under test, even for a bead whose test will be in the external test package.
- A scratch or tool path that holds a double quote still breaks the command that runs each test binary. A space is fine.
- The trusted commits of one judgement may hold 8 MiB of objects, and so may the judged commit's own. The publisher has no such limit, but four commits it accepts hold less.
- A parent that already holds 999 or more files and directories may leave no room for the bead's required test, and then the worker is charged with `tree-size`. The Catalog base has 4 files.
- When a bead creates several Go files, the judge puts its stubs in the first by name. If Go ignores that file on Linux, as it does `a_windows.go`, the stubs are missing.
- `judge.py` and its test module are long single files.

## Running it on the host

Run it in the pinned Go image, not with host Git. The scratch directory must allow execution. Mount only the judge and the planner: the commit's code can read whatever is mounted, and `infra/tests` holds the reference solutions.

```sh
docker run --rm --pull never --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges --user 65534:65534 --pids-limit 512 --memory 2g --memory-swap 2g --cpus 2 \
  --tmpfs /scratch:rw,nosuid,nodev,exec,size=1g,mode=1777 --env TMPDIR=/scratch \
  --mount type=bind,src="$PWD/infra/bead_judge",dst=/judge/bead_judge,readonly \
  --mount type=bind,src="$PWD/infra/planner",dst=/judge/planner,readonly \
  --mount type=bind,src=/path/to/repo.git,dst=/repo.git,readonly \
  --mount type=bind,src=/path/to/plan.json,dst=/plan.json,readonly \
  --mount type=bind,src=/path/to/spec.md,dst=/spec.md,readonly \
  --entrypoint /usr/bin/python3 \
  golang:1.27.3-bookworm@sha256:dc0963f32053e4bc451d24d87e3892d42d01021b61f093e98eb95c0352bb84b0 \
  -I /judge/bead_judge/judge.py --git-dir /repo.git --plan /plan.json --spec /spec.md ...
```

## Tests

```sh
python3 -m unittest infra.tests.test_bead_judge
BEAD_JUDGE_DOCKER=1 python3 -m unittest infra.tests.test_bead_judge.PinnedImage
```

The first command uses real Git commits: a good pair for each bead in `catalog-batch-v2.json` and in the plans of D1 and D7, and refusals matched on `check`. It takes about 25 minutes and ends by printing the slowest judgement. The second runs the good pairs through the host command above and prints each judgement's time. It also checks that a process which leaves its session is stopped before the verdict, and that a commit whose test binary the kernel kills at the memory limit is a quality failure.

## Check identifiers

`STAGE` is `red` or `green`. A rule that the judged commit breaks is `STAGE:RULE`. The same rule broken by a trusted input is infrastructure, as `input:parent`, `input:base` or `input:test-commit`.

**Quality**

- Either stage, from the commit's objects and paths: `git-object`, `text`, `object-size`, `tree-size`, `file-mode`, `syntax`, `format`, `lineage`, `scope`.
- Either stage, from a test run: `vet`, `test-skipped`, `test-not-run`, `test-timeout`, `test-killed`, `test-output`, `modifies-checkout`.
- Red only: `red:test-setup`, `red:test-skip`, `red:test-unconditional-failure`, `red:test-names`, `red:produces-early`, `red:build`, `red:missing-symbol-unused`, `red:test-passes-early`, `red:already-satisfied`, `red:test-passes-on-stub`, `red:panic`, `red:regression`, `red:not-repeatable`, `red:command-not-run`, `red:test-accepts-wrong-output`.
- Green only: `green:test-modified`, `green:protected-path`, `green:build`, `green:produces`, `green:produces-early`, `green:test:NAME` (the first failing test), `green:suite`, `green:control`, `green:cli-changed`, `green:cli-slow`.

**Infrastructure**

- Inputs: `input:arguments`, `input:git`, `input:plan`, `input:spec`, `input:bead`, `input:base`, `input:parent`, `input:test-commit`.
- The parent or the machine: `red:parent-suite`, `infra:control`, `infra:build`, `STAGE:build-unstable`, `STAGE:suite-unstable`, `green:cli-parent`, `green:cli-unstable`.
- The judge and its tools: `infra:deadline`, `infra:timeout`, `infra:output-limit`, `infra:toolchain`, `infra:gosource`, `infra:export`, `infra:probe`, `infra:test-events`, `infra:orphans`, `infra:interrupted`, `infra:error`.
