# Experimental Cursor guard — not accepted or installed

## Approval and intent

The owner approved implementing and verifying a deterministic failure guard around the existing Cursor route, preferring native Gas City controls, followed by review and a narrow backed-up rollout **if verification passed**. This did not authorize model/billing/concurrency changes, altered verification or merge gates, a new provider, or an upstream GC upgrade.

The candidate uses an atomic persistent hold on non-signal, nonzero CLI exit and native `gc suspend`. GC's runtime suspension file is separate from committed configuration. A held route never invokes the underlying CLI; it attempts native suspension again if necessary. Explicit acknowledgement archives the incident and leaves the city suspended; `gc resume` is a separate operator action. No output-text classification or automatic model fallback is used.

## Results

- **Unit checks passed:** 18 exit assertions plus state, argument forwarding, TTY preservation and lock checks. Includes native-suspend failure, partial hold, invalid acknowledgement, resume-style invocation while held, and clean/signal exit handling. `unit.log` is from the final opt-in source layout.
- **Stopping passed within the integration observation:** one synthetic quota CLI failure created the hold and native city suspension. The hold survived a disposable-container restart. Resume-style wrapper invocation was denied without another underlying CLI call. Acknowledgement left native suspension in place.
- **Recovery failed twice:** after native resume, the test author produced an accepted red commit but was subsequently restarted against the workflow root. The fixture exited 1, producing a second hold. Neither run reached the implementation/green stage; the bounded `pilot-run wait --timeout 180s` exited 2. `recovery-1/` and `recovery-2/` preserve logs, calls, incidents, state and gate artifacts.
- Between attempts the recovery fixture was changed from `exec` to `source` to retain its `cursor-agent` process identity. That did **not** resolve the recovery failure. Do not assert a root cause from this hypothesis.
- No `rate-limit` or `model-unavailable` integration run was attempted after the quota recovery blocker. No live model/account quota behavior or served-model identity was verified. The candidate has not received an acceptance review.

## Current source and deployment state

- Candidate: `infra/experimental/cursor-guard`.
- Unit reproduction: `bash infra/tests/cursor-guard-unit.sh`.
- Experimental integration: `bash infra/tests/rehearse-cursor-guard.sh quota`.
- Production `city/city.toml`, `infra/Dockerfile`, and `infra/pilot-workflow/pilot-run` were restored **byte-for-byte** to their pre-experiment snapshots. The guard is neither copied into the production image nor enabled by production config.
- Tests now bind-mount the candidate into disposable containers. The integration script enables its command only in that disposable city's config. This opt-in packaging was syntax-checked and unit-tested; the full recovery integration was **not rerun after relocation**. The preserved failures used the same guard logic with a temporary seed command override, command symlink and launcher hold check, which have all been removed from production inputs.
- The existing `probe-provider-error.sh quota` remains an explicitly unguarded control. Its disposable config edit removes a guard override if present; it never edits the live city.
- `current-candidate.sha256` identifies the final experimental sources; `restored-production.sha256` identifies the restored production inputs. Earlier safety evidence hashes are historical checkpoint identities, not promises that later test files stayed unchanged.

## Limits and next investigation

The candidate stops on CLI exit status, not semantic quota messages. A CLI that remains alive or exits zero on an error, abrupt wrapper termination, and exit statuses 130/137/143 are not covered. It serializes the current one-model-seat baseline; it is not a general multi-provider circuit breaker. It shares the factory user and is not a hostile-worker security boundary.

Before any rollout, investigate GC's startup/liveness and workflow-root assignment behavior with a command wrapper. Compare against the unchanged builtin entrypoint in a disposable control, inspect session/bead state before and after suspension, and verify fresh and resume launches. The observed 45-second startup and repeated root assignment are evidence to investigate, not proof that any specific native component is defective. Do not bypass gates, raise concurrency, automatically retry a real quota error, or upgrade GC to make the rehearsal pass.

The live city was never changed or restarted: same container ID/start time/mounts, unchanged asleep smoke session, no open beads, HTTP 200 health. All diagnostic containers were removed; original city volumes and login were preserved. No factory model calls, pushes, commits or merges occurred.
