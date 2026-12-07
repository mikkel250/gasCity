## Review

Read-only follow-up completed. No tests, city commands, edits, or credential access performed.

### Fixed: previous P1 is resolved

The guard now creates `inflight` **before invoking Cursor**, converts it to `hold` on failure, and preserves a deny marker if metadata creation fails (`infra/experimental/cursor-guard:69–103`).

The evidence directly addresses the original finding:
- `unit-red.log:68–69` reproduces the old permission-denied failure.
- `cursor-guard-unit.sh:98–110` now checks two denied starts with an existing writable lock and unwritable state directory, verifies no CLI calls, and checks metadata failure remains latched.
- `unit-final.log:68` records all **27 exit assertions passing**.

I withdraw the original P1 against the current implementation.

### Correct: native-cook safeguards and final offline recovery

- The cook patch preserves launch locking, attempted-launch exclusion, event-cursor handling, and the write-ahead dispatch marker. It additionally rejects fresh launches while held/inflight and validates the returned root against `id_mapping` (`infra/experimental/pilot-run-native-cook.patch:4–29`).
- Ambiguous command failure, partial JSON, wrong-root mapping, and multiple records are now covered; each remains blocked against another dispatch (`infra/tests/native-cook-unit.sh:23–64`; `cook-unit.log:57`).
- Final evidence supports the following **entrypoint + cook** results:

| Evidence suffix | Result |
|---|---|
| `ex1Vc2W5` | Quota failure, restart, explicit recovery: pass |
| `yQS8afmp` | Rate-limit failure, restart, explicit recovery: pass |
| `IFqdZ5MU` | Model-unavailable failure, restart, explicit recovery: pass |
| `Wws2ScR7` | Fresh startup/workflow control: pass |

All four have passing workflow/red/green status, correct leaf claims followed by acknowledged drain, and passing model-argument checks. Failure runs contain one injected failure plus two recovery CLI calls; fresh contains two calls. All request `composer-2.5`.

Importantly, the rehearsal now waits for the final reservation to disappear and checks neither hold nor inflight remains (`rehearse-cursor-guard.sh:175–204`). Final lifecycle records contain `returned 0`, including runs receiving wrapper TERM/HUP.

**Scope clarification:** “fresh cycle=restart” does not actually restart the container: restart occurs inside `exercise_hold`, which fresh skips (`rehearse-cursor-guard.sh:120–121,171`). It is a fresh-start control, not another restart test.

### Finding: P1 — entrypoint shadowing breaks Cursor account operations

**Location:** `infra/experimental/cursor-guard:13–26,34–66`; entrypoint mount at `infra/tests/rehearse-cursor-guard.sh:64–65`.

The globally shadowed `cursor-agent status` returns **guard state**, never Cursor authentication status. That contradicts the existing documented account-check command (`README.md:25–28`) and can misleadingly return success with `{"guard":"clear"}` without checking authentication.

Other account operations such as the documented `login` and `models` commands enter the model-route lock/hold machinery. They are denied while held; an account-command failure can itself latch and suspend the model route.

**Smallest fix:** separate guard administration from the Cursor command namespace, and provide an explicitly scoped operator path for account operations. If harmless account commands bypass the guard, validate their complete argument grammar—do not introduce a broad prefix bypass that permits prompts/model invocation.

**Tests:** distinguish Cursor auth status from guard status; verify account inspection/recovery while held; verify mixed account/model/prompt arguments cannot bypass the model latch. Fixtures suffice—no credentials are required.

### Finding: P2 — child SIGHUP termination is not covered by the signal exemption

**Location:** `infra/experimental/cursor-guard:80–94`; `infra/tests/cursor-guard-unit.sh:26–27,128–135`.

A CLI terminated by SIGHUP returns `129`, which currently follows the provider-failure path, creating a hold and suspending the city. Only `130/137/143` are exempt.

The new HUP tests do something different: signal the **wrapper**, then explicitly exit the child with `0` or `1`. They correctly prove that wrapper HUP does not hide a genuine child failure, but do not exercise child SIGHUP termination.

**Minimal correction/test:** add an actual child-SIGHUP fixture and handle `129` consistently with the intended operator-termination policy. Preserve the existing important property that wrapper HUP plus child exit `1` still latches. I have not established how the real Cursor CLI exits on terminal hangup, so this is not a claim that the final rehearsals encountered this case.

### Remaining production gates—not additional demonstrated recovery failures

- **PID-only cancellation remains unsupported.** Traps only log; Bash waits for the foreground CLI and does not forward wrapper-only TERM/INT/HUP (`cursor-guard:74–83`). The source documents this honestly, but a wrapper-only signal can leave the CLI active indefinitely. Before rollout, prove the supported native stop paths terminate the complete relevant process group within bounds, or implement TTY-preserving forwarding/reaping. Test a long-running child, wrapper-only and group signals, and descendant lifetime; the immediate-exit HUP fixtures do not establish this.
- **Abandoned-reservation recovery needs an operator procedure.** The current refusal is appropriately fail-closed, including for `clear` (`cursor-guard:40–48`). Recovery documentation must require suspension, confirmation that no guarded child remains, and evidence-preserving archival—not blind deletion.
- `Sg1iq1pq` and `9FZBcpK6` genuinely timed out with abandoned reservations. Their logs show that condition explicitly. The final runs demonstrate improved cleanup for the tested fixture lifecycle; the intermediate failures should remain historical evidence, not be presented as current final-run failures.
- Synthetic exit-status tests still do not establish real quota-message behavior, zero-exit semantic-error detection, or served-model identity. Those remain stated scope limits, not evidence of fallback or gate bypass.

**Merge verdict: OK with notes for the opt-in experimental candidate. Production installation: BLOCK pending the account-command collision fix and bounded stop/recovery operability verification.**