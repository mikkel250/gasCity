# Roadmap to Phase 1b acceptance

**Date:** December 22, 2026 · **Based on:** `main` at `99bbc89`, plus the uncommitted Lane B worktree · **Companions in this directory:** `lane-b-design.md` (retries, wall cap, worktrees, live wiring), `phase-2-design.md` (plan schema and planner prompt, reused here) and `gate-audit.md` (gate false passes F1 to F14). Each wins over this file on its own subject. `README.md` has the one ordered work queue and wins on order, dependencies and merge class.

**Reconciled** with the gate audit on December 22. The audit's work items are folded into the items below; its own prompts are superseded except S3 and A2.

Merge this directory to `main` before starting the work items. The prompts refer to it.

## Where Phase 1b stands

The host-side half is mostly built: bundle export, oracle runner, secret scan and publisher. The offline dispatch rehearsal works. The live half isn't built: the factory can still run only the three single-bead pilots (`whitespace`, `help`, `quiet`). Nothing connects a plan to live beads, and nothing connects accepted live commits to the publisher.

### Exit gates (charter §13)

| Gate | State | Evidence | Missing |
|---|---|---|---|
| 1. Batch of 5-10 beads, tests first, gates mechanical, oracle unreachable | Offline only | `infra/tests/catalog-batch/` passes C1-C6 with fake workers. `infra/oracle/` runs on the host. | Live gate, bead formula, runner, caps, profile, install, run |
| 2. Stops at an open PR prepared outside the container | Disposable target only | `infra/publisher/catalog.py` hard-pins the rehearsal repo, its README seed and four files | Catalog target, fork, plan-derived file list, live approval path |
| 3. Quota per bead, failure variance, small A/A | Not started | None | Batch manifest, quota snapshots, two runs |
| 4. Second profile on paper, checked against the schema | Done | `docs/plans/phase-1b-paper-profile.md` | Recheck one table once the batch profile lands |
| 5. Canaries for every gate | Partial | Publisher (41 tests) and oracle (17), both including Docker canaries; `infra/tests/red-contract.sh` | Maintained canaries for green, `Files` and empty input; all canaries for the new batch gate; one command that runs everything |

### Build-only items

| Item | State | Evidence |
|---|---|---|
| Planner | Validator only. `infra/planner/catalog-batch.json` is hand-written. There is no planner agent, prompt or formula in `city/`. | `infra/planner/README.md` |
| Risk classifier | Built (`risk()` in `infra/planner/preflight.py`). Flags reach no PR. | Publisher PR body is fixed text |
| Generalized `Files` gate | Rehearsal only. The live gate hardcodes `main.go` and `main_test.go`. | `infra/pilot-workflow/check` |
| Attempt cap, wall cap, same-contract stop | Designed; probes ran offline; nothing committed | `lane-b-design.md`, `../gasCity-lane-b` |
| Escalation policy | Mostly written | `PILOT_RUNBOOK.md`, "Phase 1b batch dispatch". Text to finish it is below. |
| Gate canaries | Partial | Exit gate 5 |
| External oracle runner | Built. No held-out suite exists. | `infra/oracle/README.md` |
| Integration queue, publisher, secret scan | Built for synthetic input | `infra/publisher/README.md` |
| Replay (`--from-test-commit`) and compare script | Not built | `pilot-run` has no such option |

## Gaps that no lane covers

**Would block or invalidate the live batch**

1. **The spec leaves out text the oracle checks exactly.** `docs/plans/phase-1b-catalog-batch.md` says only "diagnostics go to stderr with line numbers" and doesn't fix the help text. The oracle compares output byte for byte, so a correct candidate could fail. The spec below fixes this (W1).
2. **The rehearsal checkers contain the answers.** `infra/tests/catalog-c1` and `catalog-batch/c2` to `c6` hold reference implementations. Installed as live gates, they would be readable by workers and would ruin the failure measurement. They also expect fixture-specific test names. Live gates need generic rules (W2); the fixtures stay on the host.
3. **The bead gate is looser than the publisher.** The publisher refuses non-ASCII text (including commit messages), objects over 8 KiB, unformatted Go, `TestMain` and skipped tests. The live gate checks none of these, so a finished batch could be unpublishable with no bead left to retry. The bead gate must refuse everything the publisher refuses (W2).
4. **The installed gate is older than the reviewed one** (audit F1). In live image `fa60fe64f773`, `check` has SHA-256 `20de1a30…`; the checkout has `fae9de9c…`. The live copy lacks the byte-prefix and flat-test checks. The live `pilot-run` is also a patched variant of the source file. Changing the source doesn't change the factory (W9).
5. **A plan has no route to native beads.** The rehearsal renders a formula from the plan, but live formulas sit in a root-owned pack and the plan arrives at run time. Beads run one at a time, so the shape depends only on their number. Fix: ship one protected formula per bead count, 5 to 8, and pass the bead IDs and plan hash as variables. Cooking the formula creates the native beads (W3, slice 3).
6. **Retries get no feedback.** Charter §9 says a retry uses the gate output. A native retry gets the same bead text again, and `lane-b-design.md` doesn't add the failure. The clean-worktree step should also write the failed check and a short excerpt into the pack (W3, slice 2).
7. **Profile v1 rejects a batch.** `validate-profile.py` pins two formulas, a null wall time and two roles. `config_hash` covers a fixed file list, so new gate files would drift unnoticed (W3, slice 3).
8. **Worker prompts are written for the whitespace pilot.** The test author is told to append one flat test to `main_test.go` (W3, slice 3).

**Would weaken the evidence**

9. **Quota can be measured, but host work shares the pool.** Host `cursor-agent usage --json` returns a fractional `usedPercent`, finer than the whole points `phase-2-design.md` assumes. On December 22 it read 64.77%, resetting January 6 at 20:26 UTC. That leaves about 35% for two batches. The default host session model (`cursor/gpt-6.2-sol`), Grok reviews and the testing-review trial may all draw on it. It is one combined figure, its delay is unknown, and I haven't confirmed that the container uses the same account.
10. **The compare script (Lane D) isn't independent.** It needs a batch manifest format, which doesn't exist (W6).
11. **The oracle can't see stream failures.** It tests arguments and finite stdin only, so C4 would have no outside check. Running the existing fixture tests against the candidate on the host covers it (W8).
12. **The setup repo is public and workers have network access.** A worker could find the fixture solutions on GitHub. This is unlikely and doesn't expose the held-out cases. Search the transcripts for it after each run (W10).
13. **The exporter caps the compressed snapshot at 256 MiB.** The retired factory's data archive was already 178 MB. Fresh volumes avoid the problem (W9).

### Where each audit finding is fixed

| Finding | Item |
|---|---|
| F1 old live check | W9, proven by W5 against the installed image |
| F2 tests that never ran, F3 meaningless tests, F6 lineage (in container), F7 Git state, F8 undeclared behavior, F13 newline paths | W2 |
| F4 oracle accepts any suite or a no-op | S3, used by W7 and W8 |
| F5 protected files in scope, F11 risk flags | W1, enforced at run time by W2 |
| F6 lineage (host) | A2 |
| F9 forged test events, F12 secret scan | W7 |
| F10 launch snapshot, F14 `config_sha256` coverage | W3 slice 3 |

**The old single-bead gate is not hardened further.** The audit's A1 would have rebuilt `check` beside W2's module, which replaces it for batches. W9 installs the reviewed copy of `check`, which closes F1. Its other gaps stay listed as `open` canaries. After this, `whitespace`, `help` and `quiet` are installation smoke tests only and count as no evidence about quality.

**Weak tests (F3) are caught in two places.** The audit wants each test tried against a reference and several wrong solutions. Those answers can't be installed where workers can read them (gap 2). So W2 uses stubs and structural checks in the container, and W8 tries the authored tests against the fixture solutions on the host after the run.

## Design choices

These are technical calls, made here so the lanes can run in parallel.

- **Gas City owns retries and order**, as `lane-b-design.md` decides: one workflow per batch, `max_attempts = 2` per step, and a clean worktree from the last accepted commit at every launch. A second failure always ends the bead, which also satisfies the same-contract stop.
- **Use the Phase 2 plan schema now** (`phase-2-design.md` §5.4), so the format changes once. Phase 1b needs the plan checks and a plain pack. Copied code excerpts can wait, because workers have the whole checkout.
- **The planner is a one-shot host-launched call** (`phase-2-design.md` §5.2), not a Gas City worker. It needs no seat and reports its token use.
- **One new test file per bead.** Red may add only that file; green may not touch it.
- **The chain is linear.** Integration then needs no rebase, and the publisher checks the exact tested commits.
- **The planner only decomposes.** Fix beads and replanning wait for Phase 2. A bead that fails twice stops the batch for the owner.

<details><summary>Rejected: one attached workflow per plan bead</summary>

I tested this on December 22 in a disposable container (`gascity-pilot-rehearsal-city:latest`, network off, city suspended, removed afterwards). `gc bd create --graph` created three beads with their dependencies, and `gc formula cook --attach` hung a workflow off one. Two results argue against it:

- Repeating the same attach created a second live workflow (`ff-b3p`, `ff-x9o`), although the help text says it is idempotent.
- After both workflows were abandoned (closed, outcome `skipped`), the plan bead was listed as ready again. A failed bead would look like available work unless a script marked it blocked.

It would also move retry state out of Gas City. Worker claims and gate failures under an attached workflow were not tested.
</details>

### Shared contracts

Change these only by editing this section in the same PR.

| Contract | Content | Owner |
|---|---|---|
| Plan | Schema 2 from `phase-2-design.md` §5.4. For Catalog: 5 to 8 beads, exactly one new root-level test file each. Adds `cli_changes` per bead. | W1 |
| Judging rules | [`infra/bead_judge/judge.py`](../../../infra/bead_judge/README.md). Given plan, bead, stage, parent and commit, plus the accepted test commit for green: pass (exit 0), quality failure (exit 10) or infrastructure failure (exit 3 or anything else), with a stable check identifier. `parent` is the commit the bead starts from at both stages. Runs in the factory and, for A2, on the host | W2 |
| Protected paths | Importable rules for files no implementer may own and directories no test author may write in | W1 |
| Oracle call | The expected suite SHA-256 is required; the base must fail the suite | S3 |
| Lineage verdict | Host-side JSON for one candidate and plan hash, with the bead-to-commit map | A2 |
| Ledger record | As in `lane-b-design.md`, plus `plan_sha256`, `bead`, start and end time | W3, slice 2 |
| Approved chain | Ordered commits with bead and stage, plan hash, base, profile and config hash | W3, slice 3 |
| Batch manifest | Run identity, hashes, tool versions, ledger records, quota snapshots, oracle verdict, PR | W6 |

### Proposed workload spec (owner decision 1)

The wording follows the behavior already rehearsed in the C1-C6 fixtures.

- **R1.** One argument other than `--batch` or `--help` behaves as today: a valid code is printed with exit 0; otherwise stderr gets `invalid catalog code: expected AA-123` and exit 1. Any other argument count, including extra arguments after `--batch` or `--help`, prints `usage: catalog-check CODE` to stderr and exits 2.
- **R2.** One validator, `validCatalogCode(code string) bool` in `code.go`, serves both the single-code command and batch mode.
- **R3.** `readRecords(input io.Reader) ([]string, error)` in `batch.go` splits on LF and removes one CR directly before it. A final line without LF is a record. Blank lines are records. Empty input has none. It does not validate.
- **R4.** `runBatch(input io.Reader, stdout, stderr io.Writer) int` in `batch.go` writes each valid code and a newline to stdout, in input order. For each invalid record it writes `line N: invalid catalog code Q` and a newline to stderr, where N counts from 1 and Q is Go `%q` formatting, then continues. It returns 1 if any record was invalid, otherwise 0.
- **R5.** A read error other than EOF returns 1, and the unfinished record isn't handled. The first failed write to either stream returns 1 and stops, with no later records reported. A stream-error message on stderr is allowed.
- **R6.** `--batch` as the only argument runs `runBatch` on the process streams and exits with its status. No other spelling is accepted.
- **R7.** `--help` as the only argument prints `usage: catalog-check CODE` and then `       catalog-check --batch` (seven leading spaces) to stdout, each followed by a newline. Stderr is empty, the exit status is 0 and stdin is never read.
- **R8.** Standard library only. `go.mod` is unchanged.

### Escalation policy text

This completes the runbook's existing section. Slice 3 adds it.

> **Workers decide** how to do the work inside their bead's `Files` or test file. They never edit accepted tests, the spec, the plan, gates or factory config, and never create beads.
> **The planner decides** how to split an approved spec into beads, their order and their `Files`. It can't add scope.
> **The factory retries** a quality failure once per step, and infrastructure failures within the gate's own limit. It never changes a model or a limit to get a pass.
> **The batch stops for the operator** on a provider or quota error, a wall-time overrun, a gate that can't reach a verdict, or a change to `main` or the config hash.
> **The batch stops for the owner** when a bead fails a step twice, and for any change to the spec, accepted tests, gates or profile. The `AGENTS.md` hard stops always apply.

## Sequence

The ordered queue, with dependencies and merge class for every item, is in [README.md](README.md). It replaces the diagram that was here.

**Critical path:** W1, W2, slices 2 and 3, W9, W10, W12. Slices 0 and 1 run beside W1 and W2.

**Can start now:** W3 slices 0 and 1, S3, W6, W5 part 1. W1 can start on the plan checks while the spec waits for approval. Keep to three writer lanes. W9, W10 and W12 are serial and belong to the coordinating session.

**First, redirect the active Lane B session.** On December 22 at 23:46 it was still running tests of a second watchdog process ("keeper"). `lane-b-design.md` drops the keeper and says to stop those experiments.

| Author | Items | Why |
|---|---|---|
| **Astra** | W2, W3 slices 1 and 2, W7, A2 | Gate contracts, containment, crash recovery and the publishing boundary. A subtle false pass is costly and hard to test for. |
| Sol | S3, W1, W3 slices 0 and 3, W4, W5, W6, W8, W11 | Clear tests, and contracts already fixed |
| Sol session, not delegated | W9, W10, W12 | Live operations are serial and need the parent's judgment |

Astra matches the current setup: the reviewer is Claude, so the extension's `critical` profile uses the OpenAI family and the review stays independent. Lane B's critical launches were rejected twice. Create a clean worktree first, then launch one scoped native task without overrides.

## What can wait

None of these affects a §4.1 invariant or an exit gate:

- Lane F (scheduled CI rehearsals, mutation testing, weekly digest), already Phase 2 or optional.
- Parallel seats, or running the second profile.
- Replanning, fix beads, integration beads and copied code excerpts in packs.
- Moving `git commit` and bead closing out of worker prompts. The charter allows this to follow.
- Updating an existing PR. One new PR per accepted batch is enough.
- Rebuilding the image from one clean source. Layer whole files on the pinned live image for now.
- Replay (W11). The charter lists it as a build item, so it must land before acceptance, but the batch doesn't need it.

**Fallbacks if something slips**

- If the live planner fails twice, run the batch from the hand-written plan converted to schema 2. Exit gates 1 to 3 can still pass, but the planner build item stays open.
- If quota runs short, wait for the January 6 reset before the A/A run.

**Can't be cut:** tests before implementation, `Files` enforcement, wall and attempt caps, fail-closed canaries, the held-out suite outside the container, the secret scan, publishing from the host only, and profile and config hashes checked at launch and completion.

## Owner decisions to batch now

`README.md` has the short, current list. This section gives the reasoning.

1. **Approve the workload spec above** (merging W1 records it), and accept Catalog as the Phase 1b target. This closes the open question in charter §14 and settles whether it counts as non-trivial. `phase-2-design.md` argues that Catalog is too small for comparing models, so treat its failure figures as provisional.
2. **Approve the batch limits from `lane-b-design.md`:** 2 attempts per step instead of the charter's target of 3, 30 minutes per worker session, and a pause for acknowledgement after an overrun. The planner is a new `composer-2.5` role. Provider and billing don't change.
3. **Authorize the Catalog fork and one PR.** `mikkel250-alt` would fork `gascity-catalog-pilot` (I found no existing fork), add a ruleset that blocks updates and deletion of published branches, and open one PR for the first accepted batch. It stays open for you.
4. **Protect the Cursor allowance until the batch is done.** Host sessions use an `openai-codex*` account, and `review-pr` runs with `--skip grok`. Please don't use Cursor yourself during the measured runs.
5. **Expect eleven PRs to merge, in about three sittings.** They are listed in `README.md`. The audit added S3 and A2. W1 moved here because its path rule becomes part of the live gate. W9 needs you because the new project name changes `infra/tests/compose-rendered.json`.
6. **Possible Cursor login.** If the saved container login has expired, W9 will need you for one browser sign-in.

## Prompts

Paste one per session. S3 and A2 are in `gate-audit.md`; the W3 slices are in `lane-b-design.md`. For Astra items, the Sol session sets up the worktree, hands the prompt over as one task, then runs the checks, review and PR itself.

### W1: Freeze the spec and check schema 2 plans (Sol)

```text
Repo: /Users/mikkel250/coding/gasCity. Work in a new worktree from origin/main.

Outcome: the Catalog spec is a versioned file, and the offline preflight validates the plan format that live beads will use.

Read: AGENTS.md; docs/plans/frontier/roadmap-phase-1b.md ("Shared contracts", "Proposed workload spec"); docs/plans/frontier/phase-2-design.md sections 5.4 and 5.5; docs/plans/frontier/gate-audit.md F5 and F11; charter 4.1 items 3 and 5, 7 and 10 (never-low list); infra/planner/; docs/plans/phase-1b-catalog-batch.md.

Acceptance:
- infra/planner/specs/catalog-batch-v1.md holds R1-R8 exactly as the owner approved them.
- Preflight accepts schema 2 plans with the section 5.5 checks. For Catalog it also requires 5 to 8 beads and exactly one new root-level *_test.go file per bead, never shared. Bead limits are parameters, since Phase 2 uses different ones. Plans on the Catalog seed commit or a checkout with its files, and specs with a Catalog heading, must use the approved spec bytes.
- A small command writes one pack per bead and role: requirement text copied from the spec, criteria, editable paths, expected tests and missing symbols, interfaces and risk flags. No code excerpts.
- Audit F5: the "always refused" paths are refused in `files` with "protected path", the bead and the path. The "explicit flag" paths are refused unless the bead carries that flag, which appears in the pack. Matching is case-folded and Unicode-normalized like the existing alias check. `test_files` has its own rule: only *_test.go, and never under an "always refused" directory. Each rule is one importable function in `infra/planner/scope.py` (`protected_path_reason` and `protected_test_path_reason`), because W2 and A2 use them too.
- Audit F11: camelCase names are split, and every path listed there gets a flag, with a table test.
- infra/planner/catalog-batch.json is also available as a schema 2 plan that passes. Schema 1 and the catalog-batch rehearsal keep working (run good and c6).
- One addition to schema 2: each bead has `cli_changes`, the exact argument list whose behavior it may change, written as a list holding at most one argument list and empty by default. A bead may declare only one because the bead judge cannot show at red that each of several lists has its own test. For Catalog, C5 has `["--batch"]` and C6 has `["--help"]`. W2 requires every other invocation to match the parent. Update section 5.4 of the Phase 2 design in the same PR.
- Each refusal has a passing control and a failing test that checks the reason.

Scope: infra/planner/, its tests and docs/plans/phase-1b-catalog-batch.md. No gates, city/ or native beads.
Hard stops: don't merge the spec text before the owner approves it, and don't change its meaning. Don't weaken an existing check. No live factory, no model calls.
Done: owner-merge PR open and marked ready after --full review. Its description quotes R1-R8, so merging it approves the spec.
```

### W2: Judging rules for any Catalog bead (Astra)

```text
Repo: /Users/mikkel250/coding/gasCity. Work in the clean worktree you are given. Needs W1's plan format.

Outcome: one root-owned module that decides whether a red or green commit is acceptable for any bead in an accepted plan. Lane B's gate program will call it; you build the rules, not the locking, retries or ledger.

Read: docs/plans/frontier/roadmap-phase-1b.md (gaps 2 and 3, "Shared contracts"); docs/plans/frontier/gate-audit.md F2, F3, F6, F7, F8 and F13, whose reproductions must all be refused here; the gate section of docs/plans/frontier/lane-b-design.md for the calling side; charter 4.1 and 8; infra/pilot-workflow/check and flat-test.go; infra/tests/catalog-batch/fixture; infra/publisher/catalog.py for its refusal rules.

Acceptance:
- Inputs are the accepted plan, bead ID, stage, expected parent and commit. Nothing comes from the worker's bead, report or working tree.
- Red: the parent suite is green; exactly one commit adds only the bead's test file; exactly the planned tests fail and nothing else regresses. A build failure counts only if every error is an undefined name listed in missing_symbols and located in that test file. The tests must also fail by assertion against zero-value stubs of the planned declarations, so a test that asserts nothing is refused. If a simpler check has the same effect, use it and say why. Red runs twice with the same private TMPDIR and HOME and must fail the same way both times. A panic is not a failed assertion.
- Green: exactly one commit on the accepted test commit, changing only declared files; accepted tests unchanged; the full suite passes on a clean export with no skips. Every planned test, and every test that existed at the parent, has a run and a pass event. An added test that fails with a random nonce is reported as failing, which proves the suite can still report failure.
- Green also builds the parent and the candidate and compares status and both streams on arguments outside the bead's declared change, including near-misses of new flags and random valid and invalid codes. The seed is recorded. The plan's `cli_changes` field says what may change; the module holds no such list.
- Green confirms for itself that the accepted test commit is one commit on the expected parent and adds only the test file. It doesn't trust a stored red result.
- The inspected files match the commit's paths and blob hashes exactly. Git attributes, replace refs, hooks and user or repo config can't change what is inspected. Paths are compared whole, from NUL-delimited output. W1's protected-path rule applies even if a plan lists the path.
- Both stages refuse anything the publisher would refuse: non-ASCII text in files or commit messages, oversized objects, unformatted Go, TestMain, non-regular files. Test files also may not define init or call Skip.
- Each result is pass, quality failure or infrastructure failure, with a stable check identifier and a short reason. Empty or missing input never passes. When the cause is unclear, it is infrastructure.
- Tests use real Git commits: a good pair for each bead shape in the fixture plan, and one failing case per rule that checks the identifier.
- The module and its data contain no reference solution from infra/tests/. What these checks can't prove about test quality is stated in its README; W8 covers it on the host.
- The same module runs on the host in the pinned networkless Go image, because A2 reuses it.
- Each judgement finishes well under two minutes on the factory image. Report the measured time.

Scope: the module and its tests. Don't change installed gates, formulas, prompts, profiles or the publisher.
Hard stops: no weakening of charter 4.1; no live factory; no model calls.
Done: checks pass, and you return the diff summary, check results and any contract you had to change. The parent opens an owner-merge PR with --full review.
```

### W3: Lane B, four slices

Use the slice 0 to 3 prompts in `lane-b-design.md` as written. They already include the requirements from this roadmap and the audit. Before slice 0, stop the keeper experiments and leave the uncommitted Lane B files in place.

### W4: Planner runner (Sol)

```text
Repo: /Users/mikkel250/coding/gasCity. Work in a new worktree from origin/main. Needs W1.

Outcome: the approved spec and base commit go in; a preflight-approved plan or a clear refusal comes out, with model, tokens and duration recorded.

Read: docs/plans/frontier/phase-2-design.md sections 5.1 to 5.4; docs/plans/frontier/roadmap-phase-1b.md ("Design choices", "Shared contracts"); the shadow-review section of FACTORY_SETUP.md for the container pattern; charter 2.2 on --print timeouts.

Acceptance:
- Follows sections 5.2 and 5.3, with the Catalog bead limits (5 to 8, one test file each) in place of the Phase 2 ones.
- The container gets a read-only export of the base commit, the spec, the plan schema and the CLI login file, and nothing else. It doesn't get the hand-written C1-C6 plan or any fixture solution.
- The model is pinned to composer-2.5. A mismatch in the reported model is a failure.
- Tests with a fake CLI cover: valid plan; blocked plan; invalid JSON, then a valid retry; two invalid outputs; timeout; wrong reported model; quota error with no retry; and an attempted write to the read-only checkout.
- The live command is documented but not run.

Scope: infra/planner/, tests and a runbook entry.
Hard stops: no real model call in this item; no other model or provider; never print or copy the login file.
Done: owner-merge PR open and marked ready after --full review.
```

### W5: Gate canaries (Sol)

This replaces S1 in `gate-audit.md`. It lands as two PRs.

```text
Repo: /Users/mikkel250/coding/gasCity. Work in a new worktree from origin/main. Part 1 can start now. Part 2 needs W2 and W3 slice 2.

Outcome: one command proves, without a model, that every gate accepts a good input and refuses each critical bad input for the right reason.

Read: charter section 8 ("Gate canaries") and exit gate 5; docs/plans/frontier/gate-audit.md (all findings and "Canary suite"); infra/tests/red-contract.sh, test_catalog_oracle.py, test_catalog_publisher.py, test_planner_preflight.py; for part 2, the W2 and Lane B tests.

Acceptance, part 1 (current gates):
- infra/tests/gate-canaries takes an image ID and runs check-red and check-green cases on real commits in a disposable --network none container. Oracle, publisher, secret scan and preflight cases run from the host tests, which it reuses instead of copying.
- Each gate has one control, its critical bad inputs matched on exact reason or check identifier, and an empty or missing input that fails closed.
- Today's false passes are listed as "open" with their audit ID and must still reproduce. Once a fix rejects one, the suite fails until the case is moved to "closed". A gate fix PR (W1, S3, W7) moves its own cases.
- It runs against sha256:fa60fe64f773243d44c02f219bf87d6c025f07d780c441a621a1e84c6e5d38e9 and against an image built from the checkout. The two differ on baseline-skip-inserted and testmain-inserted (F1).
- It fails if a gate is missing, a case is skipped, or a gate refuses for the wrong reason. A self-test shows that a gate that always fails, and one that always passes, are both caught.
- Secret-like values are generated at run time; infra/tests/security-scan.sh stays clean.

Acceptance, part 2 (batch gates):
- The same command covers batch-stage gate with W2's rules, including every F2, F3, F6, F7, F8 and F13 case as "closed".
- It writes one JSON receipt with the image ID, gate hashes and per-case results. W9 and W10 use it.
- Cases that stay open for the old single-bead check are marked as smoke-test-only.

Scope: new files under infra/tests/, an evidence note and a short runbook entry. Don't edit a gate; report a gate bug to the coordinating session.
Hard stops: synthetic inputs only, never a held-out suite; no live factory, volume or model calls; no change to scan thresholds or exceptions.
Done: PR reviewed and merged per AGENTS.md.
```

### W6: Manifest, quota and comparison (Sol)

```text
Repo: /Users/mikkel250/coding/gasCity. Work in a new worktree from origin/main.

Outcome: a batch can be recorded, its quota use estimated and two runs compared, all from files.

Read: docs/plans/frontier/roadmap-phase-1b.md (gaps 9 and 10, "Shared contracts"); the ledger description in docs/plans/frontier/lane-b-design.md; charter 11.2 to 11.6; infra/pilot-telemetry/model-attribution.py; docs/HOST_CURSOR_CLI.md.

Acceptance:
- A documented batch manifest format with a validator and fixture manifests: a clean run, a run with retries and a blocked run.
- quota-snapshot, a host script around cursor-agent usage --json. It saves time, usedPercent, resetsAt and pay-as-you-go mode, stores no account details, and refuses if pay-as-you-go isn't disabled.
- compare takes two manifests on the same plan and base and prints a paired per-bead table: first-pass result, attempts, failed checks, wall time, oracle result, and wins, losses and ties. It refuses mismatched plans or bases. It reports quota per run and the average per bead, labeled as an account-level estimate.
- model-attribution.py supports the batch layout, or a short note explains why that waits. Its current tests still pass.
- Offline tests cover the refusals.

Scope: infra/pilot-telemetry/, tests and a short runbook section.
Hard stops: no live volumes and no model calls. Reading usage is allowed.
Done: PR reviewed and merged per AGENTS.md.
```

### W7: Publisher for the Catalog target (Astra)

```text
Repo: /Users/mikkel250/coding/gasCity. Work in the clean worktree you are given. Needs S3; if S3 is still waiting for the owner, start from its branch.

Outcome: the host-side publisher can check a real Catalog batch and open exactly one PR on mikkel250/gascity-catalog-pilot, with the disposable rehearsal target still supported.

Read: infra/publisher/README.md and catalog.py; infra/oracle/README.md; docs/evidence/2026-12-20-publisher-preflight.md and 2026-12-20-publisher-rehearsal.md; docs/evidence/2026-12-21-catalog-seed-and-worker-cap.md; docs/plans/frontier/roadmap-phase-1b.md ("Shared contracts"); docs/plans/frontier/gate-audit.md F9, F12 and prompt A2; charter 4.1 and 10.

Acceptance:
- Targets are fixed entries in the code: the rehearsal repo and the Catalog pilot at seed 2aff2b21b6a5fb9d9b192013db169ab83738b9b6 (go.mod, main.go, main_test.go, no README). No target, credential or identity can be passed in.
- For Catalog, the allowed files come from the accepted plan, checked against its expected SHA-256. It requires a passing lineage verdict (A2) for the same candidate and plan hash, and refuses without one. Don't build a second commit-by-commit check; agree on the verdict format with A2 and test with fixture verdicts. Size limits fit an 8-bead, 16-commit plan.
- The approved commit list comes from the operator, in the approved-chain format. The publisher checks it and never infers it from the bundle.
- Every test file is formatted, listed and shown to run, not only main_test.go.
- Audit F9: a test that fails with a random nonce is added in the same sandbox and must be reported as failing, so a candidate can't print its own passes.
- Audit F12: the secret scan also refuses URL credentials, the real Cursor key format (confirmed from its documentation, never from a credential) and unlabeled high-entropy strings of 32 or more characters, except the approved commit SHAs. This only adds rules.
- It accepts a held-out suite by path, passes S3's expected digest, and never prints, copies or logs its contents.
- The PR body lists run ID, profile, config and plan hashes, bead-to-commit mapping, risk flags, items needing human review, and the oracle pass count. It contains no local paths or factory logs.
- Before pushing and again before opening the PR, it verifies the fork's branch ruleset (creation allowed; updates and deletion blocked; no bypass) and refuses if it can't.
- All existing refusals and the no-retry receipt behavior remain. Tests cover each new refusal without contacting GitHub.
- A short owner-run or owner-approved procedure for creating the fork and its ruleset is documented.

Scope: infra/publisher/, its tests and docs.
Hard stops: don't create the fork, change GitHub settings, read a credential, push or open a PR. Never merge. Never read a held-out suite.
Done: return the diff summary, test results with Docker canaries and any remaining risk. The parent opens an owner-merge PR with --full review.
```

### W8: Held-out suite and outside checks (Sol)

```text
Repo: /Users/mikkel250/coding/gasCity. Work in a new worktree from origin/main. Needs W1 and S3 merged.

Outcome: a private held-out suite nobody has read, plus a host-side check of stream failures, which the oracle can't observe.

Read: infra/oracle/README.md and catalog.py; infra/planner/specs/catalog-batch-v1.md; infra/tests/catalog-batch/ fixtures; docs/plans/frontier/roadmap-phase-1b.md (gaps 11 and 12); charter invariant 9.

Acceptance:
- A generator builds a suite from its own Python model of the spec and fresh system randomness. It writes a new 0600 file outside the checkout and prints only the case count and SHA-256. It never prints or saves the seed.
- Every suite covers legacy valid and invalid codes, usage errors, near-miss flags, help, and batch input with mixed, blank, CRLF, unterminated and empty records, within the oracle's 24-case limit.
- Without revealing cases, a qualification command shows that the suite passes the known-good fixture implementation and fails a set of faulty ones.
- The qualified suite also fails the unchanged seed, so S3's base check passes.
- test-quality runs the tests the factory's workers wrote against the known-good fixture implementation and the faulty ones, in a network-off sandbox. It reports tests that reject a correct implementation and faults that no test caught. It is a diagnostic for W10, never a gate, and its output stays out of the factory (audit F3).
- public-checks runs the existing C2-C6 fixture tests against an exported candidate in a network-off sandbox, replacing the candidate's own test files. This covers reader and writer failures. It is a diagnostic and says so.
- Tests use suites generated for the test, never the real one.

Scope: new files under infra/oracle/ and infra/tests/, plus docs. Don't change the evaluator's behavior.
Hard stops: never open, print or copy the real suite into Git, a prompt, a log or the factory. No live factory. No model calls.
Done: PR reviewed with --full and merged per AGENTS.md. Then generate and qualify the real suite once under ~/.local/state/gascity/oracle/ and report only its path, count and digest.
```

### W9: Build, qualify and install (Sol session, serial)

```text
Repo: /Users/mikkel250/coding/gasCity, up-to-date main. Needs W1, W2, W3 slices 0-3, W4 and W5 part 2 merged. You are the only session allowed to touch the live factory.

Outcome: the current factory runs a qualified image with the batch gates, guard, formulas and profile, and is ready for a live batch.

Read: AGENTS.md; docs/OPERATOR_POLICY.md; FACTORY_SETUP.md; PILOT_RUNBOOK.md ("Option C and Composer profile: fresh volumes" and the guard section); docs/plans/frontier/roadmap-phase-1b.md (gaps 4, 7 and 13); docs/plans/frontier/gate-audit.md F1.

Acceptance:
- The new image is built on pinned image sha256:fa60fe64f773243d44c02f219bf87d6c025f07d780c441a621a1e84c6e5d38e9 by adding whole reviewed files, not patches. Hashes in the image match main. No fixture solution or oracle file is in it.
- On that exact image ID: gate-canaries passes; the full batch and single-bead rehearsals pass.
- A verified snapshot of gascity-factory-clean-v1 exists before anything destructive. Several exited helper containers from that project are still present and may need the snapshot helper's --allow-exited-helper option.
- The replacement uses fresh volumes and a new project name, with the Cursor login copied volume to volume. Profile validation, guard status, the four gc doctor checks and cursor-agent status pass.
- One live help pilot passes wait and review. Record quota before and after it.
- FACTORY_SETUP.md records the image ID and the SHA-256 of `check`, the judging module and batch-stage, each equal to main.
- FACTORY_SETUP.md and compose.yaml name the new factory. The old one is kept until the batch is accepted.

Hard stops: no model or provider change. If the Cursor login has expired, finish everything else, then ask the owner once. On a provider error, stop dispatch and keep the evidence.
Done: install PR open and marked ready after --full review. It is owner-merge, because the new project name and image change infra/tests/compose-rendered.json. Installing doesn't wait for that merge, and neither does W10. Finish with the image ID, run ID and canary receipt recorded.
```

### W10: Live batch, PR and A/A run (Sol session, serial)

```text
Repo: /Users/mikkel250/coding/gasCity. Needs S3, A2, W6, W7, W8 and the W9 install, and the owner's authorization for the Catalog fork and PR. Run this session on an openai-codex account, not a cursor route.

Outcome: one accepted live batch ending at an open Catalog PR, a second identical run for comparison, and measured quota and failure figures.

Read: AGENTS.md; docs/plans/frontier/roadmap-phase-1b.md (gaps 9, 12 and 13); the batch, export, publisher and quota sections of PILOT_RUNBOOK.md, infra/oracle/README.md and infra/publisher/README.md.

Before dispatch: gate-canaries passes on the installed image; the kill switch steps are at hand; pay-as-you-go is disabled; nothing else is using Cursor. Take two quota snapshots 10 minutes apart to measure idle drift.

Acceptance:
- Run A: the live planner produces an accepted plan, and the batch runs it. After the first bead, wait for the quota figure to settle, then estimate the cost of the full batch. If the figure doesn't move, check whether the container uses another account before continuing. If the estimate exceeds the remaining allowance less 5 points, suspend dispatch once the current bead finishes, and report.
- The batch verify command passes. A verified snapshot is exported on the host, and the lineage verifier, oracle, secret scan, public checks and test-quality diagnostic run on the exact candidate commit. The expected suite and plan digests come from the operator's own record, not from the factory.
- The publisher opens one PR on the Catalog target. It stays open, and main is unchanged.
- Run B: same accepted plan, profile and config, prepared as an explicit trial, checked by the publisher but not published. Run it only if 1.5 times run A's cost fits the remaining allowance less 5 points; otherwise wait for the reset.
- compare output for A and B, quota per bead, first-pass failure rate per stage and attempts per bead are recorded under docs/evidence/ with run IDs. Call them provisional: one dependent chain run twice is a small sample.
- Worker transcripts are searched for access to the setup repo. Report any hit.

If the planner fails twice, use the converted hand-written plan and record that the planner item stays open. A failed bead is a result: record it, don't edit tests, gates or the spec to pass it. Fix a factory defect through a normal PR, then start a new run.

Hard stops: no on-demand usage; no model change; never read the held-out suite; never merge the Catalog PR; don't retry a publisher receipt marked unconfirmed until you have reconciled it on GitHub.
Done: evidence PR merged and the Catalog PR link reported to the owner.
```

### W11: Replay from an accepted test commit (Sol)

```text
Repo: /Users/mikkel250/coding/gasCity. Work in a new worktree from origin/main, after Lane B slice 3 lands.

Outcome: an operator can rerun only the implementation step from an accepted test commit.

Read: charter 11.2 item 4; docs/plans/frontier/lane-b-design.md; infra/pilot-workflow/pilot-run.

Acceptance:
- pilot-run prepare --from-test-commit SHA works with a one-step implement formula and the existing green gate.
- It refuses a commit without a passing red record for the same plan and bead. The manifest names the source run.
- An offline rehearsal shows one pass and one refusal, and existing pilot-run tests still pass.

Scope: pilot-run, one formula, tests and a runbook entry. If a gate must change, stop and report it.
Hard stops: no live factory, no model calls.
Done: owner-merge PR open and marked ready after --full review, because the new formula carries gate fields. It doesn't need installing before the live batch.
```

### W12: Record acceptance (Sol session)

```text
Repo: /Users/mikkel250/coding/gasCity, up-to-date main, after W10 and W11.

Outcome: the project records say accurately whether Phase 1b passed.

Read: charter section 13; docs/plans/frontier/roadmap-phase-1b.md; the W9 and W10 evidence.

Acceptance:
- Each exit gate and build-only item is marked met or not met, with a link to its evidence. An unmet item is stated plainly.
- The paper-profile comparison is rechecked against the new batch profile.
- Charter status sections, FACTORY_SETUP.md, PILOT_RUNBOOK.md and docs/plans/parallel-lanes.md agree with each other. Charter 4.3 and 9 reflect the approved attempt limit. Charter 14 is updated for the workload choice and any quota behavior observed.
- The retired factory is removed only after a verified snapshot.

Hard stops: don't change an invariant or an exit gate to fit the result.
Done: docs PR merged, then a short report to the owner covering the result, quota per bead, failure rate, the open Catalog PR and the recommended Phase 2 start.
```
