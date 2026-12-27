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

`implementations.py` assembles the known-good implementation by applying the C1 to C6 reference edits above to the seed, and derives a set of faulty ones from it, one named fault each. The host uses them to [qualify a held-out suite and to check the tests workers wrote](../../oracle/README.md#held-out-suite). They are answers: keep them, and any report that names them, out of the factory image, worker prompts, beads and retry packs.

## Earlier marker rehearsal evidence

Verified all four cases on 2026-12-18: `good` (`ff-9oe`) passed with 12/12 claims/accepted stages; `red` (`ff-ysw`), `green` (`ff-9uh`), and `timeout` (`ff-987`) failed as expected with 3/2, 4/3, and 3/2. Removing scope from the formula caused `good` (`ff-6ax`) to fail with a missing-scope error from the worker. These results do not qualify the live gate contracts or the external oracle.
