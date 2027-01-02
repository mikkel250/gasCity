# Offline Catalog queue rehearsal

From the checkout root, run `infra/tests/catalog-batch/run`. It uses the local `gascity-pilot-rehearsal-city:latest` image built by `infra/tests/rehearse-pilot.sh catalog`. No pulls, host credentials, factory volumes, or live dispatch are needed. Each case gets a fresh container with networking disabled and read-only fixture mounts.

The launcher turns the planner's context packs into a native formula, cooks it, and checks the exact claim and accepted-commit order. Each worker's post-close hook must acknowledge drain without claiming another bead. Each bead's test runs first and must fail with the expected assertion. The implementer gets a separate worktree and may change only that bead's implementation files. Workers read scope from their claimed bead's `catalog.files` metadata, while the checker uses the mounted context pack as the trusted copy. The next bead starts from the accepted green commit. The fixture tests those mechanics with source markers; it does not implement or verify the Catalog feature.

| Case | Expected workflow result | Claims | Accepted stages |
| --- | --- | ---: | ---: |
| `good` | Pass | 12 | 12 |
| `red` | Stop at C2 red: test passes too early | 3 | 2 |
| `green` | Stop at C2 green: implementer changes the test | 4 | 3 |
| `timeout` | Stop at C2 red: fake edit exits 124 | 3 | 2 |

Pass a case name to run just that case. The timeout test bounds the fake edit after claim, not Cursor startup, retries, or session lifetime. The 360-second host wait is separate. The formula uses a city-relative check path: Gas City 1.5.1 can compile an out-of-root path but refuse it at execution time (see [Option C evidence](/docs/evidence/2026-12-08-option-c/README.md)).

## Native C1 behavior

Run `infra/tests/catalog-batch/run c1` to cook just C1 from the same planner fixture. The checker applies the [C1 behavioral replay](../catalog-c1/README.md) to accepted commit candidates instead of using marker assertions. It retains the separate worktrees, scope checks, and drain checks.

| Case | Expected result | Claims | Accepted stages |
| --- | --- | ---: | ---: |
| `c1-good` | Accept the reference test and validator extraction | 2 | 2 |
| `c1-red` | Reject a test that calls the missing validator but does not assert its result | 1 | 0 |
| `c1-green` | Reject a passing suite whose CLI still uses its original regex | 2 | 1 |

Verified on December 18: `ff-0on` passed; `ff-cjy` and `ff-n4r` stopped at the expected gates.

The controls check the specific gate error, not just that the scope closed in failure. This is an offline fake-worker rehearsal, not a live gate or a held-out oracle.

## Native C2 behavior

Run `infra/tests/catalog-batch/run c2` to cook C2 alone from the frozen seed. Its public tests cover empty input, LF, CRLF, a final unterminated record, blank records, and invalid codes passed through unchanged. Each case runs with ordinary EOF and with one-byte reads that can return data and EOF together.

Red requires the missing reader diagnostic, then runs the authored test against a reference reader, a reader that drops the final record, and a reader that changes record contents without changing the count for nonempty inputs. Passing subtests and checking counts alone don't prove that the test checks the results. Green runs the unchanged accepted suite on a candidate limited to `batch.go`.

| Case | Verified result | Run | Claims | Accepted stages |
| --- | --- | --- | ---: | ---: |
| `c2-good` | Accepted the test and reference reader | `ff-cv7` | 2 | 2 |
| `c2-red` | Rejected a test that checks only record counts | `ff-7v4` | 1 | 0 |
| `c2-green` | Rejected a reader that drops the final record | `ff-k0l` | 2 | 1 |

This rehearsal does not exercise C3–C6 or the held-out oracle.

## Native C3 behavior

Run `infra/tests/catalog-batch/run c3` to cook C1 through C3. C3 starts from the accepted C2 commit, which includes the accepted C1 validator. C3 green changes only `batch.go`; the accepted C1, C2, and C3 tests all run on the candidate.

The C3 test checks exact output and diagnostic text, original line numbers, status, and continued processing after invalid records. Red checks the missing `runBatch` diagnostic and requires the test to pass against the reference and reject faults in continuation, output contents and order, numbering, status, blank records, and newline handling. Green also substitutes the C1 validator in a scratch copy and checks that `runBatch` follows the substituted rule, rather than a duplicate matcher.

| Case | Verified result | Run | Claims | Accepted stages |
| --- | --- | --- | ---: | ---: |
| `c3-good` | Accepted C1, C2, and C3 reference changes | `ff-4fa` | 6 | 6 |
| `c3-red` | Rejected a test that counted lines without checking their contents | `ff-dqq` | 5 | 4 |
| `c3-green` | Rejected a processor that stopped at the first invalid record | `ff-x7u` | 6 | 5 |

This rehearsal does not exercise C4–C6, live dispatch, or the held-out oracle.

## Native C4 behavior

Run `infra/tests/catalog-batch/run c4` to cook C1 through C4. C4 starts from the accepted C3 commit. The reference keeps C2's buffered reader: a non-EOF read failure returns status 1 without treating an incomplete record as a final line. The first write failure on either output stream returns status 1 and stops record processing. The tests allow a stream-error diagnostic on stderr but reject later record output or record diagnostics.

Red requires the test to catch both writer failures in the C3 baseline. It then checks faults on each stream separately, including after a complete input line or a successful write. Green runs the accepted C1–C4 suite and repeats C3's shared-validator probe. C4 green may change only `batch.go`.

| Case | Verified result | Run | Claims | Accepted stages |
| --- | --- | --- | ---: | ---: |
| `c4-good` | Accepted the stream-error test and reference | `ff-30k` | 8 | 8 |
| `c4-red` | Rejected a test that misses continued processing after stderr fails | `ff-j3z` | 7 | 6 |
| `c4-green` | Rejected a processor that ignores stderr write errors | `ff-x5b` | 8 | 7 |

This mode does not exercise C5–C6, live dispatch, or the held-out oracle.

## Native C5 behavior

Run `infra/tests/catalog-batch/run c5` to cook C1 through C5. Each case starts C5 from its accepted C4 commit. The reference changes only `main.go`: standalone `--batch` forwards all three standard streams to `runBatch` and exits with its status. Other argument lists go through the unchanged legacy command, which rejects extra arguments with status 2.

The CLI tests build and run the binary with explicit stdin, checking stdout, stderr, and exit status for valid, mixed, and empty batches, extra arguments, and legacy invocations. Red checks that the test fails on C4 and catches faulty dispatch, including a legacy invocation whose only change is to stderr. Green compares non-batch invocations, including near-matches for `--batch`, against the accepted C4 binary. It then runs the C1–C5 suite and substitutes probe functions in a scratch copy to verify that the CLI calls the shared validator, passes `os.Stdin`, `os.Stdout`, and `os.Stderr` directly to `runBatch`, and exits with its status.

The `c5` run includes two controls for these checks: `c5-red-stderr` drops the diagnostic assertion, and `c5-green-streams` wraps stdout without changing ordinary CLI output. The latter must pass the legacy comparison and C1–C5 suite before the wiring probe rejects it.

Original native queue runs (before the stderr and stream controls):

| Run | Result | Accepted stages |
| --- | --- | --- |
| `ff-cm3` | Reference passed | 10/10 |
| `ff-z4h` | Rejected a red test that ignored mixed-batch exit status | 8/9 |
| `ff-e6r` | Rejected a green candidate that processed batch input despite exiting 2 on extra arguments | 9/10 |

Follow-up native queue runs: `ff-p4i` passed (10/10); `ff-9sm` and `ff-lg6` rejected the status and stderr test controls (8/9 each); `ff-nek` and `ff-w2v` rejected the extra-argument and wrapped-stdout implementation controls (9/10 each). Each rejection matched the runner's expected checker output.

Follow-up host replay from the frozen seed: all ten C1–C5 reference stages passed, including with a C1 implementation that does not import `fmt` in `main.go`. The checker rejected both original controls, both new controls, candidates that accepted `--BATCH`, `--Batch`, `--batch=true`, or `--batch=false`, and separate stdin and stderr wrappers. This replay ran the behavioral checkers directly, not the native queue.

The `c5` mode does not exercise C6, live dispatch, or the held-out oracle.

## Native C6 behavior

Run `infra/tests/catalog-batch/run c6` to cook C1 through C6. The reference changes only `main.go`: standalone `--help` lists `catalog-check CODE` and `catalog-check --batch` on stdout, leaves stderr empty, and exits 0. Green compares other invocations against accepted C5, runs the C1–C6 suite, and reuses the C5 shared-dispatch probe.

The help test passes a real pipe as stdin and keeps its writer open until the child exits. An empty pipe catches a blocking read by deadline. A pipe prefilled with a record catches a read that returns before the deadline by checking that every byte remains. The red check requires the test to fail on accepted C5, reject either missing form, unexpected stderr, wrong exit status, and stdin reads, and pass on the reference. Negative queue cases drop the byte assertion, introduce a stdin read, or accept `--help` with extra arguments.

Native queue results:

| Run | Result | Accepted stages |
| --- | --- | --- |
| `ff-5qp`, `ff-dqu` | Reference passed; `ff-dqu` includes both single-form faults and the stderr-only fault in the red check | 12/12 each |
| `ff-73j` | Rejected a red test that did not fail when help consumed stdin | 10/11 |
| `ff-4eb` | Rejected a green candidate that read stdin | 11/12 |
| `ff-dte` | Rejected a green candidate that accepted help with extra arguments | 11/12 |

This mode does not use live dispatch or the held-out oracle.

## Fixture implementations for host checks

`implementations.py` assembles the known-good implementation by applying the C1 to C4 reference edits above to the seed and adding the C5 and C6 `--batch` and `--help` dispatch inside `run`, so tests that call `run` see it. It derives a set of faulty ones from it, one named fault each. The host uses them to [qualify a held-out suite and to check the tests workers wrote](../../oracle/README.md#held-out-suite). They are answers: keep them, and any report that names them, out of the factory image, worker prompts, beads and retry packs.

## Earlier marker rehearsal evidence

Verified all four cases on 2026-12-18: `good` (`ff-9oe`) passed with 12/12 claims/accepted stages; `red` (`ff-ysw`), `green` (`ff-9uh`), and `timeout` (`ff-987`) failed as expected with 3/2, 4/3, and 3/2. Removing scope from the formula caused `good` (`ff-6ax`) to fail with a missing-scope error from the worker. These results do not qualify the live gate contracts or the external oracle.

## Lane B batch rehearsal: prepare and gate

`lane-b-batch` runs the real `cursor-guard`, `batch-stage` and [bead judge](../../bead_judge/README.md) on local Gas City 1.5.1 with `max_attempts = 2`. `lane-b-worker` is a scripted fake Cursor: it claims, commits a reference or faulty change, closes its bead and lingers like the real CLI. Each case gets a fresh container with no network, no capabilities and read-only mounts of a private copy of the programs under test. Nothing is installed in the image, and no factory volume, credential or model is used.

```sh
docker compose -p gascity-pilot-rehearsal -f compose.yaml -f infra/compose-bootstrap.yaml build city
python3 -m pip install --target /tmp/lane-b-deps -r infra/planner/requirements.txt
python3 infra/tests/catalog-batch/lane-b-batch --evidence /tmp/lane-b-evidence \
    --python-dependencies /tmp/lane-b-deps [CASE ...]
```

The judge needs `markdown-it-py`, which the image doesn't have yet, so the driver mounts it. Each case prints `CASE: pass` or `CASE: fail` and saves the ledger (also as `ledger.away` if the case had moved it), the gate's log, the guard's markers, the beads and the worker's record under the evidence directory. The exit status is 0 only if every case passed. Cases are independent and can run in parallel as separate commands. A case takes 5 to 12 minutes, and `full` about 30.

The numbers are the qualification tests in [`lane-b-design.md`](../../../docs/plans/frontier/lane-b-design.md#offline-qualification).

| Case | Test | What must happen |
| --- | --- | --- |
| `good` | Canary | One launch and one passing verdict per stage. Green starts from the accepted red commit |
| `retry` | 9 | `red:scope`, then a pass from a second process. The second tree starts at the accepted parent with no residue, the first tree is kept, the pack names the failed check, and green runs |
| `two-different-failures` | 10 | An empty commit (`red:scope`), then a test file with no tests (`red:test-names`). The workflow fails after two launches and green is never claimed |
| `two-same-failures` | 10 | An out-of-scope file twice (`red:scope`). Same stop |
| `launch-beside-skip` | 10 | The same in six beads, with a session launched for C2 red just before Gas City skips it: `prepare` declines the launch, nothing holds, and the workflow still fails. `lane-b-bd` stands in front of Gas City's `bd` and holds back the close of that step until `prepare` reads its bead again |
| `gate-faults` | 11, 12 | A missing manifest for one try (`infra:manifest`): no hold, one attempt, one launch. A missing ledger (`infra:ledger`): hold and suspension, no attempt spent. After clear and resume, the commit already submitted passes with no new worker |
| `restarts` | 13 | The container is killed under a worker with a gate at the barrier: the reservation survives and denies the next launch, the submitted commit is still judged, and `clear` accepts the new incarnation. An orderly restart under a gate hold keeps the hold and the suspension |
| `overrun` | 14 | A worker that never finishes: wall-time hold with `reaped_all`, one launch, and no new claim for 75 s before and after a restart. After clear and resume, the same attempt gets a clean tree |
| `crash-relaunch` | 15 | A session that dies after claiming: the second launch is clean and the third is refused as `relaunch_limit`. After clear and resume the same attempt launches again |
| `lingering-worker` | 16 | A worker that stays after closing, writes to the tree and asks for more work: the gate waits at the barrier, the old session gets nothing, the write is in no judged commit and no later tree, and attempt 2 goes to a new process |
| `worker-reports` | 17 | `gc.outcome=fail` against instructions (`worker:self-failed`, recorded by the next gate) and `factory.blocked` (`worker:blocked`): two attempts at most, each from a clean tree |
| `dispatcher-stops` | 19 | `gc session kill` on the dispatcher at the barrier, during judging and during a hold poll: the gate outlives the dispatcher and then leaves, no judge survives, the rerun judges the same commit with the same seed, and each attempt has one verdict. The stop during judging waits until the real judge is running a command in another session (`lane-b-git`, a `git` that waits and records both processes in `judge.jsonl`); both must be gone before the rerun's judge is allowed to start. Under the hold, Gas City's own stop after the gate's suspension may come first; the case accepts either and prints which |
| `guard-killed` | 20 | A descendant kills the guard between its hold and its cleanup: the barrier refuses three times, the gate judges nothing beside the survivor, and `clear` is refused until the container restarts |
| `two-holds` | 21 | The guard's deadline arrives while a gate is failing: one hold, the worker tree is dead, the overrun and the gate's failure are both on record, nothing is judged or launched, and after clearing the same commit passes |
| `full` | 18, 22 | C1 to C6 with an undeclared file at C3 green and a missing manifest at C1 red: prepare picks the one unblocked bead of twelve, and 12 stages are accepted from 13 launches |

### The built image

The cases above mount the programs under test into a rehearsal image. Four more take the batch factory image built by [`infra/pilot-profile/v2/build-image.sh`](../../pilot-profile/v2/build-image.sh) and drive it only through `pilot-run`, as the operator would. Nothing under test is mounted: only the fake Cursor and, for the batch and the replay, its reference changes. They run only when named, and apart from the other cases. Before a case starts or replaces anything, it prints the image's ID and the commit it was built from, and refuses an image whose active profile is not the one named:

```sh
IMAGE=$(bash infra/pilot-profile/v2/build-image.sh gascity-factory-batch:composer-pilot-v2)
python3 infra/tests/catalog-batch/lane-b-batch --evidence /tmp/lane-b-evidence --image "$IMAGE" \
    --python-dependencies /tmp/lane-b-deps installed-full
```

| Case | Test | What must happen |
| --- | --- | --- |
| `installed-full` | 18, 22 | `prepare --plan` refuses a plan that fails preflight and one on another base, leaving nothing behind, then stores the approved plan read-only with its hash. That plan lists its beads backwards; the run follows preflight's order. `launch` refuses a missing or changed plan or spec, a FIFO in its place and a changed configuration before it records a dispatch, then prints a snapshot binding base, plan hash, bead order and the manifest's hash. `wait` reports an overdue reservation while the guard is frozen, and not before. C1 to C6 pass with an undeclared file at C3 green and a missing manifest at C1 red: 12 stages from 13 launches. `report` counts them. `verify` rejudges the twelve commits into a separate file and prints the approved chain. With a changed record, or a moved record or forged pass in a recomputed chain, `wait`, `verify`, `report` and `status` all exit 3 and call the ledger damaged; an unfinished last record changes nothing but a line in the report. With a ledger rewritten as a whole to name an unchanged commit as C6 green, `wait` passes and `verify` prints no chain. `launch` refuses a dangling link in place of the hold. A changed base, bead order, plan hash, manifest, plan, configuration or `main` is refused with exit 3, and accepted again once restored. `launch` then refuses a run of the plan that was prepared before the first launch, also when the launched run has lost its manifest or the prepared one has a trial that is not a reason. `prepare --trial REASON` refuses beside a run that lost its manifest, too. In a run prepared with `--trial REASON` the first attempt fails its gate and the worker of the last one fails itself: `report` and `status` show the last attempt without a verdict, `wait` reports the failure within 45 s and exits 1, or 3 with a damaged ledger. `prepare` refuses the plan again without `--trial REASON`. With it the run launches, but not while the failed run's launch record names the first run's workflow. In that trial the first worker fails itself, and attempt 2 must launch within 5 minutes |
| `installed-single` | – | The single-bead `help` pilot through the same guard and profile: prepare, launch, wait and review pass. A `green.json` naming a commit the green gate refuses is rejected by `review` and `wait` and left as it was, and a changed task in the manifest is refused. A changed configuration is refused at launch and at completion. `status` shows on one line, cut to 400 characters, why a second run's worker reported itself blocked. That run must add its own launch record |
| `installed-replay` | – | A batch accepts C1 and, at the second try, the tests of C2, then fails C2 green twice. `prepare --from-test-commit` refuses an implementation commit, tests that failed the red check, the base, an abbreviated ID, a ref, a request without `--trial REASON` or with a blank one, and tests that a ledger rewritten as a whole replaces with a commit without any, which the judging rules refuse again; each leaves nothing behind. Beside a run that lost its manifest it refuses too. With the accepted C2 test commit it prepares a `catalog-replay` run whose manifest names the source run, bead, test commit and start, and whose ledger starts with the launch, judging and verdict record of the three accepted stages, each naming the source run. While it is prepared, `prepare --plan --trial` still works. `launch` refuses the replay with one more launch in its ledger, or without its trial, and accepts it restored. `launch` binds the replay in its snapshot. Attempt 1 edits the accepted test (`green:test-modified`) and attempt 2 passes, each from a tree at the test commit, with no other step and the retry pack naming only the replay's own failure. The accepted commit is one commit on the unchanged tests, and the source run's ledger is untouched. `report` counts 1 of 1 stages from 2 launches. `verify` rejudges that commit and prints a replay result, not an approved chain. A changed test commit in the manifest, and a ledger whose first records name other tests, are refused with exit 3 and accepted again once restored |
| `installed-planted` | – | A disposable Compose factory on its own two volumes. Stand-ins for `sh`, `pilot-run`, `python3`, `bd`, `gc`, `dolt`, `jq`, `git` and `tar`, each of which records that it ran, are put in `/go/bin`, `~/go/bin`, `~/bin` and `~/.local/bin`, where workers can write. None may run when an operator uses those names, at a container restart, or during a `help` pilot after it, except in the session hook of a Claude worker, where Gas City itself looks in `~/go/bin` and `~/.local/bin`. The scripted Claude worker runs only its session-start hook, so the prompt and compaction hooks, which look there too, are not rehearsed. Every directory on the PATH of any process, and those above it, must belong to root, and the workers' user may own or be able to write neither them nor a program in them. That is checked on the untouched image and again after the pilot. The PATH that Gas City gives each gate is recorded in `gates.json` in the evidence and may hold none of the four; each gate must run once. The volumes are snapshotted and removed as in the stockroom cases below |
| `installed-login` | – | On the Codex image, a loopback stub checks the real interactive CLI’s fake bearer, model, speed, effort and tools, even with settings planted in its home, its `.env` file, its seat, the folders above and the pilot repository that name another provider, endpoint, proxy, model and MCP server. One connection to that endpoint fails the case. On the Haiku image: The operator's `claude-factory-up`, traced and with a stand-in for the Keychain, starts a disposable Compose factory with a fake token and no network. A `help` pilot passes, and both workers have `CLAUDE_CODE_OAUTH_TOKEN` and no other credential. Then the real CLI, started by Gas City, reaches its prompt and holds the same value. Neither half of the token may be in any file the workers' user can read, any Git object, either bead store, Gas City's configuration, sessions or provider, the container's log, this case's evidence or a volume snapshot. The same search must first find a planted copy, and it fails on a directory it can't list, except four that only root may open. After a stop and start the city answers again, with the login and the CLI's settings, and the whole search is repeated; it must then also find a copy planted in the container's log. After `docker compose down` the script starts the same factory again on its kept volumes, and the search is repeated once more. The evidence is searched again after its last save. Every Docker command goes to `desktop-linux`, as the script's do |

### A stockroom task, from its approval to the oracle

Six more cases take a public task of the [benchmark](../../../benchmark/README.md) through every real part in the order an operator uses them: `benchmark-run approve`, `pilot-run prepare --spec --seed`, `benchmark-run approve --run`, launch, Gas City, the guard and the gates, `wait`, `benchmark-run collect` and, for a pass, `score`. Only the worker is scripted. Four take [D1](../../../benchmark/dev/D1/spec.md), which has one bead; the others take [D7](../../../benchmark/dev/D7/spec.md) and [D8](../../../benchmark/dev/D8/spec.md). Each starts a disposable Compose factory on fresh volumes without a network, copies the scripted worker and the task's solutions into that container alone, and removes the factory afterwards, also when the case fails or is interrupted. A `benchmark-run` that is under way is then sent TERM and given 5 minutes to end its snapshot job and start the factory again. Evidence that can't be saved fails the case without stopping the removal, and so does a container or volume that is still there: the case names it and prints the command that removes it. Before a case's volumes go (`installed-login` too), its containers are stopped and `volume-snapshot.sh` archives both volumes into `volumes-snapshot/` in the case's evidence directory, not in `~/.local/state/gascity/backups`, and their hashes are checked against `manifest.json`. If that fails, the volumes and the stopped container stay, and the case fails and prints their names and the commands for the snapshot and the removal. `benchmark-run` keeps its files and snapshots in a scratch directory; all but the snapshots are copied to the evidence.

```sh
IMAGE=$(bash infra/pilot-profile/v2/build-image.sh --auto gascity-stockroom-test:auto)
python3 infra/tests/catalog-batch/lane-b-batch --evidence /tmp/lane-b-evidence --image "$IMAGE" \
    --python-dependencies /tmp/lane-b-deps --profile auto-pilot-v1 installed-stockroom-d8
```

Run them with a Python that has [`infra/planner/requirements.txt`](../../planner/requirements.txt) installed, because `benchmark-run` ignores `PYTHONPATH`. They use the Docker context `desktop-linux`. The image's profile must be the checkout's, so build it from the checkout you run from. The times are of whole cases on a busy shared host (December 31 and January 1).

| Case | Time | What must happen |
| --- | --- | --- |
| `installed-stockroom-pass` | 6 min | The worker commits [a real test](../stockroom/nonzero_test.go.fixture) and D1's reference solution. Both gates pass, with all 44 `stockroom-v1` commands compared. `collect --end gates_passed` snapshots the factory, starts it again, exports one candidate and judges it with the real lineage. The oracle passes all 16 cases. The prompt, bead and context pack that each worker received name its bead's files and the package of their directory, and never Catalog or `package main` |
| `installed-stockroom-d7` | 13 min | As `installed-stockroom-pass`, with D7's three beads, which change three packages. The last one uses what the other two declare. The plan gives one of those types no fields (`type Totals struct{}`), so the pack must show the type as the first bead really declared it, beside the planned form. The oracle passes all 23 cases |
| `installed-stockroom-d8` | 17 min | As `installed-stockroom-pass`, with D8's four beads in a chain. The first implementation of B3 passes B3's own test but loses a diagnostic of B2, whose accepted test fails: `green:test:TestCommitBlock`. The second attempt repairs it, B4 goes on from there, and the oracle passes all 37 cases |
| `installed-stockroom-red` | 6 min | The first test never uses the new flag, so it passes on the seed: `red:already-satisfied`. The attempt is charged and the second worker's pack names that check. Its correct test passes, and the run is collected as `gates_passed` |
| `installed-stockroom-green` | 4 min | The first implementation drops empty positions in `internal/ledger`, whose own test that breaks: `green:scope`, before any test runs. The second is in the right files and passes every test, but turns `balance --help` into a command: `green:cli-changed`, after 9 of the 44 commands. `collect` takes the run as `capped` |
| `installed-stockroom-blocked` | 2 min | Both workers report that they are blocked. `collect --end blocked` records their reason. Nothing is snapshotted or exported, the factory is not stopped, and `score` refuses the run |

**The solutions** come from [`reference_beads.py`](../stockroom/reference_beads.py), which splits each task's public reference by bead. `test_bead_judge.py` checks that the beads add up to the reference byte for byte. One file differs: D7's reference deletes `internal/cli/load.go`, and since no bead may delete a file, the rehearsal leaves its package clause. The tests are written from the plan's criteria and the spec.

**Every case checks the context pack of every launch, retries included.** The host works out from the last accepted commit what the pack must hold, and the two must be equal:

- **Commit and bytes:** the pack and the launch record name that commit as the parent. The scripted worker records the SHA-256 of the bytes it read, which must be the one in the launch record.
- **Code:** exactly the files and declarations that the bead's `reads` name, each in full, and for an implementer the whole accepted test. Nothing may be omitted: no pack of these tasks is near the size limit.
- **Interfaces:** each declaration the bead consumes, complete, as the earlier bead's accepted commit has it, with the planned form beside it where the two differ. D7's `Totals` is also written out in the case.

[`declarations.go`](../stockroom/declarations.go) finds the declarations, apart from the planner's own parser. The case prints the time of the slowest `prepare` and fails at 15 s, half of the guard's limit. That is the whole `prepare`, so a wait for a dead session's claim would count too.

In every case `collect` first refuses an end that the evidence doesn't show. A pass here says nothing about how a model would do: the tests and solutions were written on the host.

**What `green:scope` hides.** D1's plan allows changes only in `internal/cli`, and no other package but the one-line `main` imports that one. So a D1 change that breaks another package's tests is always refused for its files first, and these cases never see the suite of another package fail.

The `installed-*` cases for Catalog also take the Haiku image (`build-image.sh --haiku`) with `--profile haiku-pilot-v1`. The fake worker is then mounted as `/opt/claude/claude` and starts the way Claude Code does, by running the session-start hooks Gas City passes in `--settings`; without that argument or a `SessionStart` hook for a new session it fails. On top of the checks above, every launch must be the process `claude` with exactly `--disallowedTools=Agent,Task,Workflow,Skill --dangerously-skip-permissions --effort low --model claude-haiku-5-5`, `--settings`, `--session-id` and a prompt (the values of the last three are not recorded; `--session-id` may be missing, because Gas City repeats a start that died without it, such as one the guard refused while the last worker still held the seat), `CLAUDE_CODE_EFFORT_LEVEL=low` and no credential variable (except in `installed-login`), and the manifest, snapshot and approved chain must name `haiku-pilot-v1` and `claude`. Under the default `--profile composer-pilot-v2`, they all require every launch to be `cursor-agent` with exactly `-f --trust --model composer-2.5`, a prompt, no effort setting and no credential variable. The Auto image (`build-image.sh --auto`) takes `--profile auto-pilot-v1`, which requires the same with `--model auto`. The Luna image (`build-image.sh --luna`) takes `--profile luna-pilot-v1` and requires `--model gpt-6-luna-medium`.

Eight smaller checks run against the same image: [`pilot-run-v2-wait.sh`](../pilot-run-v2-wait.sh) closes a workflow without the event `wait` subscribes to, then repeats one that closes while `wait` is looking at the guard, [`pilot-run-v2-green-recheck.sh`](../pilot-run-v2-green-recheck.sh) forges the green record of a finished single-bead run, replaces its red record, and gives it programs that never end or leave detached children, [`pilot-run-v2-gc-limits.sh`](../pilot-run-v2-gc-limits.sh) hangs and slows each Gas City call that has a 15-second limit, [`pilot-run-v2-evidence.sh`](../pilot-run-v2-evidence.sh) replaces the records of a run with links, FIFOs, directories and half files, loses an earlier run's files, points its launch record at another run's workflow, changes a run while it is being launched, and repeats a launched plan without a trial or with one that gives no reason, [`start-city-v2.sh`](../start-city-v2.sh) runs the image's start script on rigs that ignore `.beads/config.yaml`, [`pilot-run-v2-config-hash.sh`](../pilot-run-v2-config-hash.sh) changes each file `config_sha256` must cover, [`pilot-run-v2-replay.sh`](../pilot-run-v2-replay.sh) gives `prepare --from-test-commit` malformed requests, `launch` manifests whose formula and replay record disagree, and a prepared replay whose ledger holds more or less than its seeds, and [`pilot-run-v2-seed.sh`](../pilot-run-v2-seed.sh) prepares and launches two `stockroom` tasks from a seed bundle, checks that every refused seed, spec and plan leaves the pilot repository without a new object, and has the installed gate and `verify` judge one reference solution.

[`test_pilot_batch.py`](../test_pilot_batch.py) needs no image. It checks that `pilot-batch` refuses every ledger that `batch-stage` refuses, and every seed bundle that a `stockroom` run may not start from.

### What only the offline suites cover

`infra/tests/batch-stage/run` drives `batch-stage` alone, with real Git and stand-ins for Gas City and the judge. Four things can't be forced through a real city, so they are checked only there or in `infra/tests/cursor-guard/run`:

- **Test 18, second half.** A launch with no ready bead is declined, and `prepare` killed after each of its steps still leaves the next launch a clean tree.
- **A claim that stays held.** A real city reopens a dead session's claim within seconds, so the wait that ends in a launch, the declines, the hold on the fourth and the fresh count after a launch or a clear are forced only in the offline suite. These waits take about two minutes of the suite's run.
- **Test 21, gate first.** A gate hold that is already in place when the deadline arrives, so the guard keeps its reservation beside it. The gate needs 25 s of retries before it holds, and `two-holds` releases its worker 24 s before the deadline, so the guard's hold arrives first here; the case would accept either order. Its suspension then stops the dispatcher 3 to 19 s later, often before the gate's third try, so the gate either finds the guard's hold in place and logs its own reason, or is stopped with its failures logged. The case prints which happened. The other order is `deadline(gate=True)` in the guard suite.
- **Judge output the gate must refuse.** A verdict for another request, a pass with a failure's identifier, a different plan digest, no output and a timeout all become infrastructure failures.

### What the rehearsal showed about Gas City 1.5.1

- A retry's attempt bead has `gc.kind=task`. A first attempt has no `gc.kind`.
- Gas City retires a worker's session once its bead has closed, whether or not it asked to drain, and the gate waits at the barrier until then. How long that takes depends on the session and the host. On a quiet host the controller saw the close after 2.5 s, drained the session (`config drift detected`, then `drain-ack-stop-pending` with no acknowledgement from the worker) and killed it 6.5 s after the close (December 27). A session that closes its bead in its first seconds stays until Gas City has finished resolving its start, which takes about 17 s, so those went 15 to 40 s after the close. With four cases running at once it took 3 minutes, which ended a passing stage in a wall-time hold under a 3-minute limit. A live wall time has to cover this wait as well as the work.
- **A drain acknowledged too early is lost.** When Gas City finishes starting a session, about 14 to 20 s after the fake worker's launch, it deletes any drain acknowledgement already on it, the worker's own included (`cmd/gc/session_lifecycle_parallel.go`, line 1980 in v1.5.1). `session.woke` in the event log marks that moment, and `creation_complete_at` on the session bead. The acknowledgement counts only if a controller pass sees it first.
  - A session that lost it stops when its role has no more work: about 135 s after `session.woke` without `sleep_after_idle`, and about 175 s after the drain with `sleep_after_idle = "2m"`.
  - If the role does have work, as after a worker sets `gc.outcome=fail` and Gas City creates attempt 2 at once, the session keeps the seat until its wall time. Gas City only nudges it to run its claim hook again, up to three times. In one run the first nudge came 221 s after the drain. A worker that obeyed it claimed attempt 2 in its old session, which has no launch record, so a gate would hold with `infra:ledger`.
  - Two containers with about 15 sessions each showed this on December 28. Every worker that failed itself after `session.woke` freed the seat, and attempt 2 launched 9 to 12 s after its drain, however old the container and with or without `sleep_after_idle`. Both that drained 14 s after launch, just before `session.woke`, kept it.
  - The eight guarded Composer sessions on record (December 7 and 17) drained 6 to 20 s after `session.woke` and were stopped 5 to 15 s later. A real worker that is quicker can lose the race.
  - The fake batch worker therefore waits for `creation_complete_at` before it submits, except in cases that set `hold-seat`: those need the old session to stay, and once the start is recorded Gas City stops a session within seconds of its bead closing (`lingering-worker` failed that way). `installed-full` ends with a worker that fails itself in a container that has run more than a dozen sessions.
- Gas City also stops a silent worker. A session that holds a claim and prints nothing for 90 s is watched, and with no `nudge` configured it is drained as `execution-stalled`, about 3 minutes after its last output (`execution.step_stalled` in the event log). The same attempt then launches again on a clean tree, which counts toward the relaunch limit. The fake worker had a child busy for 6 minutes. Whether the real CLI is ever silent for that long has not been measured (December 28).
- A workflow that fails gets no `bead.closed` event (seen in two runs on December 28; a passing one in the same container had it). `pilot-run wait` therefore also reads the workflow every 10 seconds. The `installed-*` cases fail if it reports a failed run more than 45 s after the workflow closed.
- So a worker meets its deadline beside a running gate only when the controller is slow. The gate starts a few seconds after the close, and no submission time puts the deadline between that and the kill on both a quiet and a busy host. `guard-killed` and `two-holds` therefore pause the controller (`SIGSTOP` to `gc supervisor run`) from just before the submission until the guard has acted on its deadline. The dispatcher is a separate process and still starts the gate. Both cases fail unless they saw the gate running before the guard acted, so the submission has to leave the gate time to start: 1 to 6 s on a quiet host, 13 s under a host load of 238 (December 27). `guard-killed` submits 45 s before the deadline, since its gate only waits at the barrier. `two-holds` submits 24 s before it, the most that still puts the guard's hold ahead of the gate's.
- `guard-killed` keeps the controller paused for 25 s more, until the gate has given up on the barrier. The guard publishes its hold at the deadline, before the survivor kills it. A controller that runs again then relaunches the dead session about 6 s later, that launch is refused under the hold and suspends the city, and the controller's next pass, about 24 s after it resumed, stops the dispatcher and the gate with it. The gate's third try is due 25 s after the deadline, so it lost that race in two runs of three (December 27). With the controller paused the gate gives up, finds the guard's hold and suspends the city itself; `gc suspend` does not need the controller.
- The gate starts within a second or two of the bead's close and reads the manifest and the ledger at once, before the barrier. A file moved away after the submission was seen can therefore be read first: on December 27 `full` failed that way, when its gate started within a second, read the manifest and passed red. `full` and `gate-faults` now hold the worker before it submits (`hold-submit`) until the file is gone. `restarts` and `dispatcher-stops` still move the ledger after the submission, which is safe: the gate waits at the barrier (`hold-seat`) and then fails when it writes to the ledger, which it never creates.
- An orderly `docker restart` ends the session first, so the guard releases its seat. Only a killed container leaves a reservation behind.
- After a refused launch, clear and resume, the same attempt launched again 261 s later. Slice 0 had watched for 180 s.
- After a worker dies or is killed, Gas City can start the replacement session before it reopens the dead session's claim. A worker launched then finds no work. Gas City neither stopped nor replaced it for 10 minutes, so the launch ended in a wall-time hold. Seen twice on December 25, in about ten relaunches, with a host load of 50 to 127: `crash-relaunch` launched at 19:12:04 and the claim was reopened at 19:12:17; `overrun` launched at 18:22:23 and the claim was reopened at 18:22:31. Both evidence directories were lost in a reboot the same day.
- `prepare` therefore waits up to 15 s for the reopen (`REOPEN_WAIT`, half of the guard's 30-second `PREPARE_LIMIT`) and otherwise declines: Cursor never starts, the ledger gets a `refused` record with class `claim_held` instead of a launch, and nothing counts toward `RELAUNCH_LIMIT`. `HELD_CLAIM_LIMIT` is what ends a claim that is never reopened: after three declines in a row for one attempt, the fourth launch fails and the guard holds with `prepare_failed`, so it stops for a person. A launch or a cleared incident starts the count again. `overrun` and `crash-relaunch` meet the race as it comes, with a fake worker that asks for its claim once and never waits for it: they require that no worker found its claim empty and print how many launches were declined.
- After a failed step Gas City closes the later steps as `gc.outcome=skipped` one group at a time, over about 16 s for six beads. Each but the first is ready for a moment once the one before it has closed, and a session can launch for it. (The first waits for a `scope-check` bead that closes last.) On December 29 that ended a failed batch in a `prepare_failed` hold instead of a failed workflow (`installed-full`, C6 red). `prepare` now waits up to 10 s (`SKIP_WAIT`) for the skip and declines. `launch-beside-skip` forces the overlap.
- After a gate holds and suspends the city, Gas City stops the dispatcher about 4 s later (two runs on December 25 and 26). After the guard's suspension it took 12 to 19 s on a busy host, and 3 s when the controller had just been resumed (December 27).
- Five declined or failed session starts in a row make Gas City quarantine the pool for a few minutes.
