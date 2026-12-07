## Review

Read-only inspection completed. I compared the two saved pre-change test scripts, current candidate sources, all four named temporary evidence directories, and the original durable evidence. I ran no tests or Docker commands.

### Correct

- **Once the hold exists, model starts fail closed.** The hold is checked before Cursor invocation; incomplete evidence does not clear it; failed native suspension does not bypass it. Recovery requires the matching incident ID, successfully re-suspends the city, archives the hold, and does not resume automatically (`infra/experimental/cursor-guard:38–58,71–79`).
- **The single-model seat is preserved.** The nonblocking lock covers the underlying CLI’s entire lifetime (`cursor-guard:29–32,63`). The workspace remains dispatcher-plus-one-model (`city/city.toml:1–8`), and both roles remain configured for `composer-2.5`. No fallback was added.
- **Native cook retains the launcher safeguards.** The patch changes graph construction, not preparation, configuration-drift checking, launch locking, earlier-workflow exclusion, event-cursor capture, authoritative waiting, or review. It creates `dispatch.json` before cooking and preserves that attempted-launch marker on failure, while retaining raw output separately (`infra/experimental/pilot-run-native-cook.patch:4–18`; `infra/pilot-workflow/pilot-run:106–157`).
- **The independent gates remain intact.** Formula dependencies, one-attempt checks, worktree separation and gate entrypoints are unchanged (`city/formulas/catalog-whitespace.formula.toml:12–59`). Compared with the saved original rehearsal, existing gate/main/cleanliness assertions are retained, and leaf-claim/drain assertions are added (`infra/tests/rehearse-cursor-guard.sh:159–187`). Fixture instrumentation records hook results without replacing claim or gate behavior (`infra/tests/cursor-agent-error-fixture:24–36`).

### What the offline evidence establishes

Paths below are relative to `$TMPDIR/gascity-cursor-guard.`:

| Evidence | Verified interpretation |
|---|---|
| `CChBLqLA` | **Diagnostic only.** With entrypoint guarding and sling, the root changes from `in_progress` to `open` across restart, before acknowledgement/resume (`suspended/beads.json:199–220`; `restarted/beads.json:223–244`). This is not a recovery pass. |
| `r9pgjt0T` | **Restart recovery still fails with sling.** After the valid test leaf, the drain call claims workflow root `ff-390`; the next invocation receives that root again (`probe/claims.ff-wisp-ms1.4680.jsonl:1–2`, `claims.ff-wisp-ms1.20553.jsonl:1`). A second hold follows. |
| `J2VD0fRK` | **Pause-only quota recovery passes** the original workflow and both gates (`wait.txt:1`, `status.txt:1–15`, `call-check.txt:1`). This does not establish restart recovery. |
| `tgfiTzxb` | **Entrypoint + native cook + quota + restart passes.** Root `ff-gj8` remains unrouted after restart, then closes with `gc.outcome=pass` (`restarted/beads.json:221–243`; `final/beads.json:267–290`). Each role claims its proper leaf and subsequently drains; red/green artifacts identify those leaves. The call check passes with one failed start plus two recovery starts, all requesting `composer-2.5`. |

This supports native cook as a successful narrow candidate, not proof of a particular GC-internal root cause.

### Finding: P1 — failure to create the hold permits another CLI start

**Location:** `infra/experimental/cursor-guard:28–32,54–79`.

The CLI runs before the persistent deny marker is created. If `mkdir "$state/hold"` fails, `set -e` exits before native suspension, leaving no hold. A subsequent invocation can therefore run Cursor again.

A concrete code-path example is an existing writable `lock` file inside a state directory that has lost directory-write permission: `mkdir -p`, opening the existing lock and `flock` can succeed, but creating `hold` fails. Directory/inode exhaustion has the same ordering problem. This condition is not among the documented exclusions.

**Smallest robust fix:** establish a persistent deny/in-flight marker successfully **before** invoking Cursor; remove it on the explicitly exempt successful/signal-return paths, and retain it on failure. Merely checking directory writability would leave a race.

**Minimal test:** extend the disposable unit test so marker creation is denied while the existing lock remains writable. Assert that the underlying CLI is never entered and remains uncalled on a second invocation. Also test failure while writing incident metadata. This finding is source-proven; I did not execute the fault injection.

### Limits and installation gates

- **Do not install the guard alone over the unchanged sling launcher** while claiming restart recovery. The preserved failures and `r9pgjt0T` contradict that claim.
- The native-cook success still contains startup churn: `tgfiTzxb/container.log:317–319` records a failed implementer startup before the successful invocation. It did not produce another underlying model call, so it is **not evidence of fallback or duplicate model spending**, but startup/liveness behavior is not fully resolved.
- Zero-exit semantic errors, a CLI that stays alive, abrupt wrapper termination, and statuses `130/137/143` are explicit documented limits—not newly discovered defects (`cursor-guard:64–68`; original evidence README, “Limits and next investigation”). Synthetic failures do not establish real account-exhaustion behavior or served-model identity.
- Before installation, the parent should complete the remaining modes on the **exact chosen entrypoint/cook layout**, retain final source identities, and test partial/malformed cook responses plus ambiguous cook failure to verify relaunch remains blocked. Preserve the original evidence as historical; add a new checkpoint rather than rewriting it.
- Installation also needs reproducible packaging, narrowly scoped rollback, and recovery instructions for incomplete holds. Current production inputs do not enable this candidate.

**Merge verdict: OK with notes for retaining the opt-in experiment; BLOCK installation pending the fail-closed marker fix and remaining acceptance evidence.**