# Bead judge

`judge.py` decides whether one red (test) or green (implementation) commit is acceptable for a bead in an accepted Catalog plan. It runs in the factory, called by the batch gate, and on the host. It does no locking, retries or record keeping. It is not installed yet.

```sh
python3 -I infra/bead_judge/judge.py --git-dir /factory/pilot/.git --plan plan.json \
  --bead C2 --stage green --parent SHA --test-commit SHA --commit SHA
```

- `--git-dir` is the directory that holds `objects/`. A linked worktree doesn't have one.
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

`check` is a stable identifier such as `red:scope`, `red:test-passes-early`, `green:test-modified` or `green:test:TestCatalogC2`. `reason` is one line, and `detail` holds at most 4 KiB of tool output for a retry. `seed` is always recorded.

## What it checks

**Inputs.** The plan goes through [preflight](../planner/README.md) again. The parent must be a short linear chain from the plan base.

**Time.** One judgement has 110 seconds in all, and running out is infrastructure (`infra:deadline`). The caller's own limit must be longer.

**Git.** Objects are read by hash through an empty scratch repository and hashed again, starting from the commit ID. The target repository's config, attributes, hooks, grafts and replace refs are never loaded. Each run uses a fresh export whose paths and blob hashes match the commit.

**Both stages** refuse what the publisher refuses: non-ASCII text in files, paths, authors or messages; objects that are empty or over 8 KiB; anything but regular non-executable files; more than 1,000 files and directories; unformatted Go; and commits that fail `git fsck --strict`. The planner's protected-path rules also apply to the changed paths.

**Red**

1. One commit on the parent adds only the bead's test file. That file has exactly the planned tests, and no `TestMain`, `init`, `Skip` or test that always fails.
2. The parent's suite is green. If not, the result is infrastructure.
3. The submission either fails to compile, only on names in `missing_symbols` and only in the test file, or runs and fails. If the parent lacks a name in `missing_symbols`, a test that compiles without it is refused (`red:missing-symbol-unused`): it can only be reading source text or older code.
4. The tests run against zero-value stubs of the planned declarations. The stubs go in a file the bead creates in that package, if there is one, so a test that searches the source for a declaration finds it. The bead's other new files are created empty.
5. Each run in steps 3 and 4 happens twice with the same checkout, `TMPDIR` and `HOME`. Exactly the planned tests must fail both times, by assertion. A crash or a timeout is not an assertion. The tests may not create, change or remove a file in the checkout.
6. If the bead has `cli_changes`, a planned test must fail when the parent gives each of three wrong answers to those arguments: random text on stdout, random text on stderr, and a random exit status. This catches a test that only checks that the status changed. The judge checks one changed argument list per bead. Preflight refuses a plan whose bead declares more, and the judge's own check is the backstop, with the same `input:plan` result: at red the other lists are not implemented either, so the planned test fails whatever a single list answers, and a test that covers only one of them would pass. The general fix, which is not built, is to give each list a wrong answer at green and require an accepted test to fail.

**Green**

1. One commit on `--test-commit` changes only declared files and deletes none. The test commit is itself one commit on the parent that adds only the test file, checked again here.
2. Every declaration the bead produces exists with the planned type. A struct may have more fields than planned.
3. The suite passes with no skips. Every planned test and every test at the parent has exactly one run event and one pass event, as the publisher requires. The tests may not create, change or remove a file in the checkout.
4. A test that fails with a random message is added, and the suite must report exactly that failure.
5. The parent and the candidate give the same status, stdout and stderr for every argument list outside the bead's `cli_changes`. The lists cover near-misses of the plan's flags, common aliases, and random valid and invalid codes. Some calls leave stdin open, as a terminal does, so a program that newly waits for all of its input is refused. The candidate may take 30 seconds on these calls in all, or five times the parent's time if that is longer.

A test timeout counts against the commit only if it happens twice. One timeout followed by a finished run is infrastructure (`suite-unstable`), as is a command comparison whose results change between runs (`cli-unstable`). A command that a test stops itself, reported as `signal: killed`, is a failed test and not a failed tool.

**Processes.** Each command is stopped with its process group. On Linux the judge also adopts and stops processes that left the group, so none outlives the verdict. Elsewhere a detached process can survive.

## What it can't prove

- **That a test is strong.** A test that fails on a stub can still accept a wrong implementation. For example, a C3 or C4 test that checks only the exit status can pass red. The stubs reveal nothing about the right answer, so the host checks authored tests against correct and faulty implementations after the run (W8 in the [roadmap](../../docs/plans/frontier/roadmap-phase-1b.md)).
- **That a test can ever pass.** Only direct unconditional failures are found. A wrong expected value costs the implementer an attempt.
- **That a declared CLI change is right.** Only the accepted tests check it here. The held-out oracle checks it on the host.
- **That code is shared as the spec asks.** An unused `validCatalogCode` beside an old copy passes if behavior matches.
- **Anything against a hostile worker.** Commit code runs under the judge's user and could tamper with its scratch files. The charter accepts this until Phase 4.
- **That there are no secrets.** The publisher's secret scan isn't available in the factory image, so a secret is found only at publication.

The current publisher also refuses trees over 512 bytes and file names with digits. Those limits belong to its rehearsal target and would refuse the Catalog plan itself, so the judge doesn't copy them. W7 replaces them.

## Running it on the host

Run it in the pinned Go image, not with host Git. The scratch directory must allow execution.

```sh
docker run --rm --pull never --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges --user 65534:65534 --pids-limit 512 --memory 2g --cpus 2 \
  --tmpfs /scratch:rw,nosuid,nodev,exec,size=1g,mode=1777 --env TMPDIR=/scratch \
  --mount type=bind,src="$PWD/infra",dst=/judge,readonly \
  --mount type=bind,src=/path/to/repo.git,dst=/repo.git,readonly \
  --entrypoint /usr/bin/python3 \
  golang:1.27.3-bookworm@sha256:dc0963f32053e4bc451d24d87e3892d42d01021b61f093e98eb95c0352bb84b0 \
  -I /judge/bead_judge/judge.py --git-dir /repo.git ...
```

## Tests

```sh
python3 -m unittest infra.tests.test_bead_judge
BEAD_JUDGE_DOCKER=1 python3 -m unittest infra.tests.test_bead_judge.PinnedImage
```

The first command uses real Git commits: a good pair for each bead in `catalog-batch-v2.json`, and refusals matched on `check`. It takes several minutes. The second runs the good pairs through the host command above, prints each judgement's time, and checks that a process which leaves its session is stopped before the verdict.
