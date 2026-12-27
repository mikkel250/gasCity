# Benchmark

The dev set of the Phase 2 benchmark: a small Go program, `stockroom`, and ten tasks against it. The design is in
[`docs/plans/frontier/phase-2-design.md`](../docs/plans/frontier/phase-2-design.md), sections 2.1 to 2.3.

A factory worker may receive only the seeded repository, `spec.md` and (later) the approved plan. `suite.json`,
`reference.patch`, `seed.patch`, `wrong/` and `task.json` stay on the host.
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
  sandbox/caserun.go builds and tests a tree inside the admission sandbox
  admit.py           the admission script
  test_admit.py      tests of the script and static checks of the packages
```

`plan.json` is not written yet.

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
(cd benchmark/stockroom && go test ./...)
```

The default sandbox is a networkless, read-only container from the Go image the oracle pins. The image must already be
present, because the script never pulls. It builds each tree and runs the seed's tests. The cases then run through the
benchmark oracle ([`infra/oracle/bench.py`](../infra/oracle/README.md#benchmark-oracle)), which judges them as it
would for a scored run. `--sandbox host` builds, tests and runs the cases on the machine itself, with `caserun.go` in
place of the oracle's containers; use it only while authoring, and never as proof of admission. The script prints one
JSON report and exits 0 only if every named task is admitted.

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

A suite has 1 to 200 cases. Each has a unique `id`, its `requirements`, the `args`, an exit status from 0 to 125 and:

- exactly one of `stdin` (text) and `stdin_gen`;
- for each of `stdout` and `stderr`, the text itself or `NAME_sha256` with `NAME_bytes`;
- optionally `memory_mib`, a limit on peak resident memory (at most 256), and `timeout_seconds` (at most 120,
  default 10).

Expected output is written from the specification, not copied from the reference. It never enters the sandbox. In a
`preserves_output` task, large expected output comes from the unchanged seed.

The oracle judges `memory_mib` by the peak resident size the kernel reports for the process. Case stdin is a pipe and
cannot be rewound, and the oracle's case container has nowhere to write a file, so a program cannot spool its input.

### `stdin_gen`

A deterministic generator, expanded on the host to at most 64 MiB: `header`, then `block` (a list of lines) repeated
`repeat` times, then `footer`. A block line may use:

| Placeholder | Value |
|---|---|
| `{t}` | `start` plus the repetition number times `step_seconds`, as a log timestamp |
| `{i}` | the repetition number, from 0 |
| `{r}` | advance `state = (state * 6364136223846793005 + 1442695040888963407) mod 2^64`, starting at `seed`, then use `state >> 33` |

`{i}` and `{r}` also take a modulus, an addend and zero padding, in that order: `{i%200+1:03}`.
