# Gate canaries

[Part 2](#part-2-batch-gates), the batch gates, is at the end.

## Part 1

December 23, 2026. [`infra/tests/gate-canaries`](../../infra/tests/gate-canaries) checks today's gates against the [gate audit](../plans/frontier/gate-audit.md). It covers W5 part 1 in the [Phase 1b roadmap](../plans/frontier/roadmap-phase-1b.md). No gate was changed, and no model, factory volume or held-out suite was used.

Both runs below used the checkout at `c920dbe` plus the new canary files.

| Command | Result |
|---|---|
| `infra/tests/gate-canaries` on the factory image `sha256:fa60fe64f773243d44c02f219bf87d6c025f07d780c441a621a1e84c6e5d38e9` | Exit 0. 118 cases: 65 closed, 53 open, 0 failed (4m 45s) |
| `infra/tests/gate-canaries` on an image built from the checkout, `sha256:dd5ef229205bfdfce01985d2e24364c45f5dc085aee8621e62d594d6c12f4680` (since removed) | Exit 0. 112 cases: 64 closed, 48 open, 0 failed (4m 23s) |
| `GATE_CANARIES_IMAGE=<factory image ID> python3 -B infra/tests/test_gate_canaries.py -v` | 15 tests passed (3m 33s) |

An **open** case is a known false pass that still reproduces, so exit 0 does not mean the gates are sound. The self-test replaces each gate with one that always accepts, one that always refuses, and one that refuses for an unknown reason. The canaries caught all three for every gate.

The factory image's `check` has SHA-256 `20de1a30…` and has no `flat-test.go`. The checkout's has `fae9de9c…`. The checkout image has no completion check (`pilot-run review` against the launch snapshot), so the F10 cases run only on Option C images such as the factory's.

**Update, December 25:** [PR #58](https://github.com/mikkel250/gasCity/pull/58) closed the F5 and F11 preflight cases. It also added cases for the schema 2 planner preflight (`preflight-schema2`) and two completion cases (`forged-green-record`, `failed-workflow`). On the factory image this branch gives 126 cases: 96 closed, 30 open, 0 failed. On a disposable Option C image with the profile layer, built offline from this checkout and since removed, it gives 126 cases: 97 closed, 29 open, 0 failed. The stock checkout image was not rerun. The schema 2 cases need `infra/planner/requirements.txt` in the `python3` that runs the canaries.

**Live image gap:** the factory image `fa60fe64…` has no `verify_green_gate`, so `pilot-run review` accepts a forged `green.json` for a disallowed commit. A stub that removes only that recheck therefore changes nothing there. The case is open for that exact `verification.sh` (`42d11082…`); any other Option C image must refuse the forgery. It closes when W9 installs an image with the recheck, such as the batch image in [part 2](#part-2-batch-gates).

## Open cases

| Audit ID | Gate | Cases |
|---|---|---|
| F1, factory image only | installed check, `check-red` | `matches-checkout`, `baseline-skip-inserted`, `testmain-inserted` |
| F1, factory image only | completion | `forged-green-record` (closes with W9) |
| F2 | `check-green` | `skip-after-red`, `init-exit-zero`, `no-tests-in-export` |
| F3 | `check-red` | `unconditional-fail`, `status-only`, `panic-with-marker` |
| F3 | batch rehearsal | `stateful-golden`, `testmain-new-file` |
| F5 | batch rehearsal | `test-listed-in-files` |
| F6 | `check-green` | `forged-red-record` |
| F7 | `check-red` | `hook-not-run` |
| F7 | `check-green` | `info-attributes-export-ignore`, `replace-ref` |
| F8 | `check-green` | `undeclared-alias`, `hardcoded-codes` |
| F9 | publisher | `forged-test2json` |
| F10, Option C images without the batch profile | completion | `manifest-task-changed`, `manifest-base-changed` |
| F12 | secret scan | `opaque-token`, `bare-cursor-key`, `bare-40-hex`, `url-credentials`, `split-token` (the audit accepts the last as a risk for human review) |
| F13 | batch rehearsal | `newline-path` |
| F14 | `check-green` | `goflags-skip`, `unformatted-go` |

## Closed audit cases

- **F1, checkout image:** the three `check` and `check-red` cases above, and `forged-green-record` on an Option C image.
- **F3:** `stateful-golden` and `testmain-new-file` at `check-red`, which allows no new test file.
- **F4:** `noop-candidate`, `wrong-suite` (oracle and publisher) and the `flagged-refactor` control. [PR #55](https://github.com/mikkel250/gasCity/pull/55) fixed these.
- **F5, preflight:** `protected-path:` for the 15 paths the audit reproduced. W1 refuses them, some unless the plan has an approved risk flag.
- **F6:** `test-edited-in-green-commit`.
- **F11, preflight:** `risk:` for the 9 paths in the audit. W1 refuses three without an approved flag and rates the rest `difficult` or `complex`.

## No canary

| Gap | Why |
|---|---|
| F5: `.gitmodules`, `.gc/`, `CLAUDE.md`, `go.sum`, Compose files, Dockerfiles and case variants | In the audit's proposed rule but not among its reproductions. W1 added the rule; its own tests cover it |
| F6: `bead-commits-out-of-order` | Needs the host lineage verifier (A2), which isn't built |
| F10: a config change reverted before completion | The audit accepts this gap |
| F14: `flat-test.go` missing from Option C's `config_hash`, a single test run, `green.json` overwritten on review | Found by inspection; not reproduced here |
| Gas City's behavior when a gate hits its 2-minute timeout | Needs a running city; the canaries call the gates directly |

No gate bug turned up beyond the audit.

## Closing a case

A gate fix makes its open cases fail with "no longer reproduces". In the same PR, delete `today` from those cases and check `want`. For an open case, `want` is only a proposed reason: replace it with the exact one the fixed gate gives.

## Part 2: batch gates

December 28, 2026. The same command now covers the gates that a batch image adds. It recognizes such an image by its `check-batch` and runs the installed bead judge, prepare stage, batch gate and `pilot-batch verify` on real commits, with stand-ins only for Gas City and the guard's seat. The publisher's batch rules run from the checkout through their own tests. No model, factory volume or held-out suite was used.

The first run used `sha256:6c45c00c…`, built from `0a5ace5`: 183 closed, 20 open, 0 failed. [PR #96](https://github.com/mikkel250/gasCity/pull/96) then closed `batch-prepare/filter-not-run`. The results below are from its image, `sha256:bd9d770e8ff126c0b7bb819000d9b4fb790ed1e5c0888c4088ddbc90e4633b4a`, built by [`build-image.sh`](../../infra/pilot-profile/v2/build-image.sh) from `dcf47f1`.

| Command | Result |
|---|---|
| `infra/tests/gate-canaries` on the batch image | Exit 0. 203 cases: 184 closed, 19 open, 0 failed |
| `infra/tests/gate-canaries` on the factory image `sha256:fa60fe64…` | Exit 0. 137 cases: 112 closed, 25 open, 0 failed |
| `GATE_CANARIES_IMAGE=<batch image ID> python3 -B infra/tests/test_gate_canaries.py -v` | 36 tests passed |

| Gate | Closed | Open |
|---|---:|---:|
| `batch-red`, the judge on test commits | 12 | 0 |
| `batch-green`, the judge on implementation commits | 21 | 0 |
| `batch-gate`, the installed `check-batch` | 14 | 0 |
| `batch-prepare`, the installed prepare stage | 12 | 0 |
| `batch-verify`, `pilot-batch verify` | 6 | 0 |
| `publisher-batch` | 10 | 0 |

Every F2, F3, F6, F7, F8, F13 and F14 case against the judge, the batch gate and the prepare stage is closed. The self-test replaces each of the first five gates with one that always accepts, one that always refuses and one that refuses for an unknown reason; the canaries caught all three, and the same for `publisher-batch`. It also puts an unhardened checkout in front of the real gate and prepare stage, which the hook, fsmonitor and filter cases catch. The lineage verdicts in the `publisher-batch` cases are fixtures: the [lineage verifier](../../infra/lineage/README.md) that writes them is not run here. The refusal to repeat a launched plan and the checks on damaged run directories have no canary; [`test_pilot_batch.py`](../../infra/tests/test_pilot_batch.py) and [`pilot-run-v2-evidence.sh`](../../infra/tests/pilot-run-v2-evidence.sh) cover them.

[`gate_canary_ledger.py`](../../infra/tests/gate_canary_ledger.py) is the only canary code that knows the ledger's record format. A case that forges a record rebuilds the digest chain, so the refusal comes from the rule under test. A verdict or launch counts only if every ledger line is complete and the chain holds. The `altered-ledger-record` cases leave the chain broken, and the gate, prepare stage and `verify` each refuse it.

Each run writes a JSON receipt with the image ID, the gate hashes and every case's result. It names the commit checked out when the run started, and the run fails if the checkout changes before it ends.

### Cases still open on a batch image

The open cases of the single-bead gates, the batch rehearsal and the secret scan reproduce on the batch image too, except those that its newer gates close: the F1 cases, including `forged-green-record`, and F10, because the launch snapshot binds the manifest. The batch gates have no open case of their own.

An earlier batch image (`sha256:c2f8cfb9…`, from `0b69082`) had no green recheck and accepted the forged green record, and its prepare stage also ran `core.fsmonitor`. Slice 3 fixed both. Until PR #96, the prepare stage's Git also ran the clean and smudge filters that the shared repository's config and attributes name, and workers can write both.
