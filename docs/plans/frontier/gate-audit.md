# Verification gate audit: false passes

Audited December 22, 2026 at `99bbc89`. Author: Claude Opus 5.6 (read-only on the repo). No live volume, hidden oracle case, gate file or Git state was touched.

**Reconciled the same day with the other designs.** The findings stand. The work items changed: S1, S2, S4 and A1 are folded into the roadmap, and only the S3 and A2 prompts below are still run from this file. [README.md](README.md) has the ordered queue.

## Verdict

The in-container gates check **which files changed** well and check **whether the tests mean anything** poorly. `check-green` trusts `go test`'s exit code, so it passes when tests are skipped, removed from the export or never run. `check-red` accepts any failure that prints the marker, including a test that can never pass. The external oracle accepts a change that does nothing if the operator hands it a weak suite.

There is no P0. Nothing publishes or merges on a gate pass alone, and the CLI probes in `check-green`, the external oracle and the owner's PR review still stand behind these gates. The P1s should be closed before the Phase 1b live batch, because generalized beads will not have the hard-coded CLI probes that currently catch most bad implementations.

| ID | Sev | Gate | False pass | Evidence |
|---|---|---|---|---|
| F1 | P1 | live `check-red` | The live image has an older check than the repo; baseline tests can be neutered | Reproduced on live image |
| F2 | P1 | `check-green` | Accepted test skips, or no test runs at all | Reproduced |
| F3 | P1 | `check-red` | Test that proves nothing is accepted | Reproduced |
| F4 | P1 | external oracle | No-op candidate gets `reason: pass`; suite is not bound to the task | Reproduced |
| F5 | P1 | planner `Files` | Test files, `go.mod`, agent rules and factory config are valid implementation scope | Reproduced |
| F6 | P1 | red→green lineage | Tests edited after red pass, because green trusts a writable `red.json` | Reproduced in container; host half by inspection |
| F7 | P2 | clean export | Git attributes, replace refs and hooks change what the gate sees | Reproduced |
| F8 | P2 | `check-green` probes | Wrong behavior outside the fixed probe list passes; workers can read the list | Reproduced |
| F9 | P2 | publisher integration | Candidate can print its own test-pass events | Reproduced |
| F10 | P2 | `main`/`config_sha256` | Snapshot omits `base`, `task` and the red commit; only endpoints are compared | By inspection |
| F11 | P2 | planner risk flags | `.env`, `token.go`, `userAuth.go`, `compose.yaml`, `go.mod` rate `routine` | Reproduced |
| F12 | P2 | secret scan | Bare opaque tokens, URL credentials and line-split tokens are missed | Reproduced |
| F13 | P3 | batch rehearsal scope check | Filename containing a newline passes the allowlist | Reproduced |
| F14 | P3 | various | See [P3 list](#f14-p3-smaller-gaps) | By inspection |

**How it was tested.** The real `check` script ran on real commits in disposable containers (`--network none`, no mounts except the scripts), from image `gascity-factory-option-c:composer-pilot-v1`. Each case ran twice: with the image's own check ("live") and with the repo's `infra/pilot-workflow` ("source"). Correct `help` and `quiet` submissions passed both, so the harness is not failing everything or passing everything. "Reproduced" means both versions gave the false pass unless noted.

**Trust model.** Charter §4.1 makes the in-container checks accident-resistant, not hostile-proof: workers and gates share UID 10001. Findings that need deliberate tampering are rated lower for that reason. F2, F3, F4, F5 and F8 need only a lazy or careless worker or operator.

## P1 findings

### F1 (P1) The live factory runs an older, weaker red check

- Live `/opt/factory/pilot-workflow/check` has SHA-256 `20de1a30…`; the repo has `fae9de9c…`. The live image has no `flat-test.go`. It uses only `git diff --numstat … removed == 0` (line 86), so insertions anywhere are allowed.
- Reproduced on live only (source rejects both):
  - Insert `t.Skip("flaky")` as the first line of the baseline `TestRun`, then append a valid `TestHelp`. Red passes with events `skip TestRun`, `fail TestHelp`.
  - Insert `import "os"` and a `TestMain` that calls `os.Exit(0)` once behavior changes. Red passes, and green then passes without running a test.
- `FACTORY_SETUP.md` does say "Source-only review fixes (not installed)", but `red-contract.sh` and `rehearse-pilot.sh` build from the checkout, so a green rehearsal says nothing about the installed gate.
- **Fix:** install the reviewed check, together with the new batch gates, in one newly qualified image (W9). Make the canary runner take an image ID and run against the ID in `FACTORY_SETUP.md` before each batch.
- **Canary:** `baseline-skip-inserted` and `testmain-inserted`; expect `append the new test after the unchanged baseline main_test.go`. Also assert that the image's `check` hash matches the reviewed one.

### F2 (P1) Green passes when the accepted test did not run

`check` lines 116–117 look only at the exit status. Nothing reads `green-test.jsonl`. Charter §8 also requires no skips, which is not checked at either stage.

| Repro | Result |
|---|---|
| `TestHelp` fails with the marker while status is 1, otherwise `t.Skip("TODO: assert output")` | red pass, green pass; events show `skip TestHelp` |
| `main.go` has an `init()` that calls `os.Exit(0)` when `os.Args[1]` starts with `-test.`; `--quiet AB-123` is broken | green pass with **zero** test events. Without the `init()`, `TestQuiet` fails. The built binary really rejects `--quiet AB-123` |
| Test file dropped from the export (F7) | green pass; output is `[no test files]` |

The CLI probes don't cover the second case, because the `quiet` list never tries `--quiet AB-123`.

- **Fix:** three mechanical conditions after the suite:
  1. The named test and every baseline top-level test have a `run` and a `pass` event.
  2. No event has action `skip`, at red or green.
  3. **Control run:** copy the export, add a test file that fails with a random nonce, run it, and require exit 1 with that nonce. This proves the harness can still report failure. It also catches printed fake events (F9).
- **Prototype result:** a scratch copy of `check` with these conditions rejected all three repros and passed both controls. The nonce run returned exit 0 on a hijacked suite, so it detects the hijack.
- **Canary:** `skip-after-red`, `init-exit-zero`, `no-tests-in-export`; expect a reason naming the missing or skipped test, or the control failure.

### F3 (P1) Red accepts tests that prove nothing

Red requires one named failure whose output contains the marker (lines 96–102). It never asks whether the test could pass on a correct implementation or fail on a wrong one. All of these passed red:

| Submitted test | Why it is useless |
|---|---|
| `func TestHelp(t *testing.T) { t.Fatal("PILOT_HELP_FAILED") }` | Can never pass; burns the implementer attempt |
| Checks only that status is no longer 1 | Ignores stdout, stderr and the actual status |
| `t.Log("checking PILOT_HELP_FAILED")`, then a nil-pointer panic | Fails by crashing, not asserting |

New test files (the Phase 1b shape, `catalog_cN_test.go`) are worse because they can import anything. Two local Go repros:

- A "golden file" test writes its file and fails on the first run. The second run passes with **nothing implemented**. This is a common pattern, not an attack.
- A `TestMain` that calls `os.Exit(0)` once `batch.go` exists fails at red and passes at green with an empty `batch.go`.

**Fix**
- Give each task a small set of scratch-only variants: one reference the test must pass, and three to five wrong ones it must reject (wrong stream, wrong text, wrong status, extra output). The C1–C6 rehearsal already does this in `c3/native.py` and `c5/native.py`; the live tasks do not.
- Run red twice with the same private `TMPDIR` and `HOME`; both runs must fail the same way. This catches the golden-file case.
- Reject panics, `TestMain`, `init` and `Skip*` in submitted test code.
- Where a bead has no reference implementation, the planner must supply the variants before the test author starts. If it can't, mark the bead as needing human test review rather than silently using the weaker check.

**Where this lands:** reference solutions can't be installed in the container, because workers could read them. The in-container gate (W2) uses zero-value stubs, two runs and the structural rejections. The host tries the authored tests against correct and faulty implementations after the run (W8).

**Prototype result:** with variants added for `help`, the unconditional, status-only, panic and skip tests were all rejected with distinct reasons, and the correct test still passed.

**Canary:** `unconditional-fail`, `status-only`, `panic-with-marker`, `stateful-golden`, `testmain-new-file`, each with its own expected reason.

### F4 (P1) The oracle passes a no-op candidate and accepts any suite

- Reproduced: the candidate added one comment to `main.go`; the suite was the single synthetic example from `infra/oracle/README.md`. Verdict: `"passed": 1, "total": 1, "reason": "pass"`, exit 0.
- `suite_sha256` is reported but never compared with anything. The publisher (`catalog.py` lines 360–367) checks only that it looks like a hash. Running the wrong bead's suite, or a leftover synthetic one, looks identical to a real pass.
- **Fix:**
  1. Require `--suite-sha256` from the operator's approved plan record, and refuse a mismatch before opening the bundle.
  2. Run the **base** commit against the same suite and require at least one mismatch. Otherwise refuse with `suite_not_discriminating`. Report only counts, never which case.
  3. Have the publisher require the same expected digest.
- For behavior-preserving beads such as C1 (a refactor), allow an explicit `--expect-base-pass` that is recorded in the verdict.
- **Canary** (synthetic suites only): `noop-candidate` → `suite_not_discriminating`; `wrong-suite` → `suite_mismatch`; the control passes.

### F5 (P1) Planner scope accepts files no implementer should own

`preflight.py` rejects traversal, symlinks and `.git`, but nothing else. Each of these was accepted as a bead's `files`:

`main_test.go`, `.gitattributes`, `.gitignore`, `go.mod`, `go.work`, `vendor/x/x.go`, `testdata/golden.txt`, `AGENTS.md`, `.cursor/rules/x.mdc`, `.cursor/hooks.json`, `.beads/config.yaml`, `.env`, `city/city.toml`, `profiles/p.json`, `.github/workflows/x.yml`

The batch checker (`infra/tests/catalog-batch/fixture` lines 89–94) accepts any changed path in that list and has no separate test-immutability rule. A plan that lists a test file therefore lets the implementer rewrite accepted tests. `formula.py`'s `[a-z]+\.go` pattern hides this in the rehearsal only.

- **Fix:** one shared deny rule used by both the preflight and the runtime scope gate, matched on the case-folded path:
  - **Always refused:** `*_test.go`, `testdata/`, `.gitattributes`, `.gitmodules`, `.gitignore`, `go.work*`, `vendor/`, `.cursor/`, `.cursorrules`, `.cursorignore`, `.agents/`, `.claude/`, `.codex/`, `.grok/`, `.pi/`, `.beads/`, `.gc/`, `AGENTS.md`, `CLAUDE.md`, `CLAUDE.local.md`, `city/`, `profiles/`.
  - **Test files:** the planner allows `*_test.go` in `test_files`, but refuses it under any always-refused directory. Flags don't override this.
  - **Refused unless the plan has an explicit, owner-approved flag:** `go.mod`, `go.sum`, `.github/`, `.env*`, Compose files, Dockerfiles, `.dockerignore` files and scanner configuration (`.semgrepignore`, `.trivyignore`, `.trivyignore.yaml`, `.gitleaks.toml`, `.gitleaksignore`, `.coderabbit.yaml`, `.shellcheckrc`, `trivy.yaml`, `trivy-secret.yaml`).
  - The runtime gate also compares every pre-existing test blob with the red commit, whatever `Files` says.
- **Canary:** one per class at the preflight, plus `test-listed-in-files` at the runtime gate. Expect `protected path`.

### F6 (P1) Tests can change after red if `red.json` changes

- Green reads the red commit from `artifacts/red.json` (line 112), which is writable by the worker user, and never checks that commit against `manifest.base`. `base` is read at line 71 but unused in the green path.
- Reproduced: after a valid red, the implementer deleted `TestQuiet` in its own commit, pointed `red.json` at that commit, then committed a broken `main.go`. Green passed. Option C's `verify_green_gate` reruns the same script, so it would accept it too.
- By inspection, nothing outside the container catches it. `export_candidate.py` proves ancestry only. The publisher checks that each approved commit's tree uses allowed filenames (lines 151–158), not which commit changed which file. The operator's approved SHAs come from the same writable artifacts.
- **Fix, in container:** green revalidates that red is exactly one commit on `base`, changes only the test file and is append-only. The prototype rejected the repro this way.
- **Fix, on the host (the real boundary):** a verifier that takes the exported bundle plus operator-held plan data (base, ordered beads, `Files`, test filenames), then recomputes red and green for each commit pair in the pinned networkless Go image. It must not read any factory artifact.
- **Canary:** `forged-red-record`; `test-edited-in-green-commit`; `bead-commits-out-of-order` for the host verifier.

## P2 findings

### F7 (P2) Shared Git state changes what the gate inspects

The gate runs Git with the worker's `HOME` and the shared `/factory/pilot/.git`. Reproduced:

- `.git/info/attributes` containing `main_test.go export-ignore`: `git archive` drops the test file and green passes with `[no test files]`. A `~/.config/git/attributes` file does the same.
- `git replace BAD GOOD`: green passes and records `BAD`, whose real tree has no implementation. The exporter sets `GIT_NO_REPLACE_OBJECTS=1`, so it would ship a tree the gate never tested.
- A `post-merge` hook in the shared repo runs inside the red gate during `merge --ff-only`.

**Fix:** in `check`, set `GIT_NO_REPLACE_OBJECTS=1`, `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_CONFIG_NOSYSTEM=1` and `GIT_ATTR_NOSYSTEM=1`. Override `core.hooksPath`, `core.attributesFile` and `core.fsmonitor`. After extraction, require that every path and blob hash equals `git ls-tree -r`. The hash comparison is the important part, since `info/attributes` cannot be switched off by config. The prototype blocked all four cases.

**Canary:** `info-attributes-export-ignore`, `replace-ref`, `hook-not-run`.

### F8 (P2) CLI probes miss wrong behavior and are readable by workers

- `help`: accepting `help`, `-help` and `/?` as aliases passes green, although the brief says "No other argument is a help alias". Only `-h` and `' --help'` are probed.
- `quiet`: `args[1] == "AB-123" || args[1] == "ZZ-000"` passes green. Every other valid code is rejected.
- The probe list is world-readable at `/opt/factory/pilot-workflow/check`.

**Fix:** compare the candidate with the base binary. For every argument list outside the declared new form, status and both streams must match the base exactly. For `--quiet X`, status and stderr must match the base's result for `X`. Generate codes from a per-run random seed and record the seed. `c5/native.py` (`check_legacy`, `NEAR_BATCH`) is a working model.

**Canary:** `undeclared-alias`, `hardcoded-codes`.

### F9 (P2) Publisher integration trusts events the candidate can print

`integrate()` lists test names safely with a separate parser, then requires `run` and `pass` events. A `main.go` `init()` that prints test2json frames (`\x16=== RUN`, `\x16--- PASS:`) and exits 0 satisfied it, while `TestQuiet` was a bare `t.Fatal`. This takes deliberate effort, and the oracle runs afterward.

**Fix:** add the nonce control run from F2 in the same sandbox. **Canary:** `forged-test2json` → `integration_failed`.

### F10 (P2) The launch snapshot leaves out what green depends on

`verify_completion` compares `run`, `main`, `config_sha256` and the profile. It omits `base` and `task`, which select the parent commit and the probe set and live in the writable `manifest.json`. It also compares only at launch and completion, so a config change that is reverted mid-run is invisible.

**Fix:** record `base`, `task` and the manifest's hash in `pre_launch`, compare them at completion, and print them so the operator can keep a copy outside the container. Accept the change-and-revert gap, but document it; protected inputs are root-owned in the image. **Canary:** `manifest-task-changed`, `manifest-base-changed` → exit 3.

### F11 (P2) Risk flags miss obvious paths

`.env`, `compose.yaml`, `Makefile`, `go.mod`, `token.go`, `password.go`, `oauth.go`, `userAuth.go` and `ratelimit.go` all rate `routine` with no flags. The matcher needs whole words, so `userAuth` does not match `auth`. The charter's never-low list names secrets/env config, rate limiting and dependency upgrades.

**Fix:** split camelCase, add the missing terms and map the never-low list one to one. Unknown top-level dotfiles should rate `complex`. **Canary:** a table test over the paths above.

### F12 (P2) The secret scan misses unlabelled tokens

The scanner wrapper is solid: it checks byte counts, scans commit messages and filenames, ignores inline suppressions and refuses unreachable objects. The gap is detection. With synthetic values:

- **Caught:** GitHub PAT (plain, concatenated, base64, hex), JWT-like, labelled `key_…`, password literal, private key.
- **Missed:** bare 64-character opaque token, bare `key_<64 hex>` in a comment, bare 40-hex string, `https://user:pass@host`, PAT split across two slice elements.

**Fix:** add publisher-owned rules for URL credentials and `key_[0-9a-f]{64}`, after confirming the real Cursor key format from its documentation, not from a credential. Refuse unlabelled high-entropy strings of 32 or more characters, allowing the approved commit SHAs. The Catalog CLI has no reason to contain one. Leave the split-token case as accepted risk covered by human review. **Canary:** one synthetic value per rule, generated at runtime so the repo's own scan stays clean.

## P3 findings

### F13 (P3) Newline filename passes the rehearsal allowlist

`grep -Fxq -- "$file"` treats a newline in `$file` as two patterns. `$'evil_test.go\nbatch.go'` matches `batch.go`. Rehearsal code only, but it is the model for the general gate. **Fix:** compare array elements as whole strings, or do it in Python with NUL-delimited input. **Canary:** `newline-path`.

### F14 (P3) Smaller gaps

- Option C's `config_hash` list omits `flat-test.go`, which the repo version hashes. Add it when the new check is installed.
- `check` does not clear `GOFLAGS`; the oracle and publisher do. A supervisor environment with `-run` or `-skip` would silently narrow the suite.
- Charter §8 lists lint. Green doesn't run `gofmt`, so formatting failures first appear at the publisher.
- Green runs the suite once. Use `-count=3 -shuffle=on` to catch flaky tests before they pollute the variance figures.
- `verify_green_gate` overwrites the original `green.json` and test log. Write reruns to a separate file. (The batch image does: each rerun gets its own `green-recheck-*` directory.)

## What held up

These attempts were rejected or are already covered: extra files, deletion, renames, symlinks and mode changes in the single-file gate (exact name plus `100644 blob`); multiple commits; dirty tracked files; `.Run` subtests and extra tests (source only); the byte-prefix rule, which also stops the test author adding imports. In the oracle: symlinks, submodules, `.gitattributes`, non-descendants and Docker failures. In the publisher: `TestMain`, skips, unreachable objects and truncated scans.

## Canary suite (lane C)

New files under `infra/tests/` only. Requirements beyond the per-finding cases above:

1. Take an image ID. Run the same cases against the live image ID and the candidate image.
2. Each case names its gate, setup, expected result and **expected reason**. A wrong reason is a failure.
3. Fail closed: zero cases run, a missing control or a missing artifact is an error.
4. Mark today's false passes `open` with the finding ID. An `open` case must still reproduce. Once a gate fix rejects it, the suite fails until the case is changed to `closed`, so a fix can't land without its canary.
5. Empty-input cases: empty commit, no tests, empty suite, empty bundle, empty plan.

## Order of work

| Original item | Now |
|---|---|
| S1 canary suite | W5 in `roadmap-phase-1b.md`, in two parts |
| S2 planner scope and risk rules | W1, because both rewrite `preflight.py` |
| A1 check hardening | W2, one judging module for batches. The old single-bead `check` gets no further hardening |
| S3 oracle binding | Unchanged, below. Goes first, because W7 and W8 build on it |
| A2 host lineage verifier | Below, narrowed: it runs W2's module on the host |
| S4 qualify and install | W9, so there is one new image, not two |

**Review independence:** this document is Claude-written. Implementers should write their own code from the described behavior. Astra and Sol are both OpenAI models, so the final reviewer must be from another family.

---

## Prompts: GPT-6.2 Sol (session)

S1 and S2 were replaced by W5 and W1 in `roadmap-phase-1b.md`.

### S3. Bind the oracle to its suite

```text
Outcome: an oracle pass proves the approved suite ran and that the suite can tell the candidate from the base.

Context: docs/plans/frontier/gate-audit.md F4; infra/oracle/catalog.py; infra/publisher/catalog.py oracle_verdict() and check(); both test files and READMEs.

Acceptance:
- The expected suite SHA-256 is a required argument; a mismatch returns suite_mismatch before the bundle is opened.
- The base commit is built and run against the same suite. If it passes every case, return suite_not_discriminating, unless --expect-base-pass was given; the verdict records that flag.
- Verdicts reveal counts and fixed reasons only, never case content, indexes or which cases the base failed.
- The publisher requires the same expected digest and rejects a verdict made with --expect-base-pass unless the operator passed it too.
- Synthetic canaries cover: control, no-op candidate, wrong suite, behavior-preserving refactor with the flag.

- If infra/tests/gate-canaries exists, move the F4 cases from "open" to "closed".

Scope: infra/oracle/catalog.py, infra/publisher/catalog.py, their tests and READMEs. In the publisher, change only the oracle call and the digest check: W7 reworks the rest and starts from this PR.

Hard stops: never read, print or request the held-out suite; use synthetic cases only. No publishing, no GitHub calls. Keep the sandbox flags unchanged.

Done: both suites pass with CATALOG_ORACLE_DOCKER=1, PR open, reviewed with --full, marked owner-merge. Do not merge it.
```

S4 was replaced by W9.

## Prompts: GPT-6.3 Astra (hard fixes)

A1 was replaced by W2.

### A2. Host-side lineage verifier

```text
Outcome: before publishing, the host independently confirms that each bead's tests came first, stayed unchanged and pass, using nothing written inside the factory. Needs W1 and W2 merged.

Why: docs/plans/frontier/gate-audit.md F5, F6 and F13. The exporter proves ancestry and the publisher checks filenames; neither proves which commit changed which file, and the approved SHAs come from factory-writable artifacts.

Acceptance:
- Input is an exported bundle plus an operator-held plan: base SHA, ordered beads, each bead's Files and test files. No factory artifact is read or trusted.
- For each bead it requires exactly one test commit, then one implementation commit, in order. The test commit touches only that bead's declared test files; the implementation commit touches only its Files; every earlier test blob is unchanged at the tip.
- It reruns red and green for each pair by running W2's judging module in the pinned networkless Go image. Don't write a second set of rules.
- Paths are compared as exact byte strings from NUL-delimited output. Protected paths (W1's shared rule) are refused even if listed.
- Output is one JSON verdict with fixed reasons, the bead-to-commit map and the plan digest. The publisher (W7) requires that verdict for the same candidate and digest; agree on the format with it.
- Canaries: control; forged red record; test edited in the implementation commit; tests and code in one commit; beads out of order; extra file; protected path listed in Files; newline filename; empty plan; a bead with no tests.

Scope: a new host-side module next to infra/oracle and infra/publisher, and its tests. Don't edit infra/publisher/ or the W2 module; report a gap in either.

Constraints: reuse the existing sandbox, bundle import and signal cleanup code instead of copying it. Never let host Git parse an untrusted bundle directly; keep the publisher's current import path.

Hard stops: no publishing or GitHub calls, no live factory, no held-out suite, no loosened sandbox flags, no new dependency.

Done: new and existing oracle, exporter and publisher tests pass with Docker enabled; return the diff summary and residual gaps. The parent handles the PR; it is owner-merge with --full review.
```

## Limits of this audit

- The formula engine was read, not exercised. What Gas City does when a gate hits its 2m timeout was not tested; add a canary for it.
- F10, the host half of F6 and all of F14 are by inspection.
- `infra/tests/catalog-batch` is rehearsal code. Findings against it matter because lane B will generalize it, not because it is live.
- No held-out suite was opened, so F4 says nothing about how strong the real suite is.
