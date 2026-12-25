# Gate canaries, part 1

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

**Live image gap:** the factory image `fa60fe64…` has no `verify_green_gate`, so `pilot-run review` accepts a forged `green.json` for a disallowed commit. A stub that removes only that recheck therefore changes nothing there. The case is open for that exact `verification.sh` (`42d11082…`); any other Option C image must refuse the forgery. It closes when W9 installs an image built from the checkout.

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
| F10, Option C images only | completion | `manifest-task-changed`, `manifest-base-changed` |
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
