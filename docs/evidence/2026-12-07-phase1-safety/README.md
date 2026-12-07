# Phase 1 safety evidence — December 7, 2026

All workflow IDs here belong to disposable, network-disabled fixture containers, **not the live city**. Containers were removed after testing. No model calls, live volume mounts, login, production helper/config changes, live restarts, publishing or merges occurred.

## Scope and failed-run isolation: passed

- Reproduce: `bash infra/tests/rehearse-pilot.sh isolation`.
- Three sequential cases: unauthorized test edit rejected; separate committed non-test out-of-scope file rejected; clean successor passed at the same base/profile/config, without inheriting failed commits or deliberately retained dirty/untracked residue. Main remained clean and unchanged.
- `isolation.log`: complete successful command output, exit 0.
- `expected-red-summary.txt`: selected original output, exit 1 before the new fixture injection was implemented. The second case incorrectly passed, which the new harness rejected.
- `gates.log`: existing positive path and four negative paths, exit 0.
- `isolation-change.patch`: before/after test-source snapshots (host repository has no Git commit base).
- `isolation-review.md`: independent Sol High read-only review; no defects. This review covers the isolation change, not the later provider diagnostic.
- `unchanged-helpers.sha256`: production helper hashes matched the pre-edit snapshot. The wait implementation and gate code were untouched.
- `test-sources.sha256`: source identities at verification. All four shell files passed `bash -n` on macOS Bash 3.2; fixtures ran under Linux Bash. ShellCheck was unavailable.

## Synthetic quota startup error: automatic retry observed

- Reproduce: `bash infra/tests/probe-provider-error.sh quota`.
- Diagnostic exited **1** after observing two Cursor-fixture starts, at 09:20:22Z and 09:20:53Z, from one `pilot-run launch`. The workflow remained pending; no gate artifacts or worker changes existed.
- Both invocations explicitly requested `composer-2.5`. This establishes no model switch in those captured calls, not served-model identity or billing behavior.
- `quota-probe/calls.jsonl` records the exact synthetic CLI invocations. The fixture exits 1 before claiming work and prints `Error: usage limit reached for this billing period.`
- `quota-probe/container.log` records the first startup as `outcome=provider_error` and the provider-health registry for Cursor as unavailable/treated green. `workflow-status.txt`, `sessions.txt`, manifest and dispatch preserve the observed state. `isolation.txt` records the disabled network and sole read-only fixture mount.
- The diagnostic stops after the second invocation or 120 seconds and removes only its disposable container. It does **not** establish unlimited retries, real Cursor error formats, actual pool-exhaustion behavior, or a successful quota stop guard. Exit 2 indicates an inconclusive observation or diagnostic/precondition problem, not acceptance.
- `rate-limit` and `model-unavailable` modes are implemented but were not exercised in this checkpoint; investigation stopped on the quota issue.

Relevant native behavior: the [Gas City v1.5.1 provider health reader](https://github.com/gastownhall/gascity/blob/v1.5.1/cmd/gc/provider_health_gate.go) is a consumer of a separate health registry, not an error classifier, and missing/stale entries fail open. A launch failure guard or an appropriate native writer/hold mechanism must be assessed before claiming unattended provider-error handling. No such guard has been installed.

## Live-city preservation

Read-only before/after checks showed the same live container ID/start time and volume mounts, unchanged session listing, no open beads, and HTTP 200 health. Both disposable test containers were removed. `city-data` and `city-home` were not modified by these rehearsals.
