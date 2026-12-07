# Gas City continuation — Phase 1 safety and experimental guard

## Resume here

Continue `/Users/mikkel250/coding/gasCity`, preserving the existing Compose city and `city-data` / `city-home` volumes. Read current global `~/.pi/agent/AGENTS.md`, project `AGENTS.md`, and the roadmap `gas_city_software_factory_setup_brief.md`. Keep `FACTORY_SETUP.md` concise and current; use `PILOT_RUNBOOK.md` for operational detail.

The owner asked for autonomous roadmap work, stopping for genuine problems, missing context, consequential decisions or extra spend, and requested a handoff at this checkpoint. No child agents or diagnostic containers remain running. The live city was not changed or restarted. No live factory model requests, commits, pushes, PRs or merges occurred.

## Completed slice — do not redo it

The next small Phase 1 evidence gap was explicit rejection of a **non-test** out-of-scope change, separate from the existing unauthorized-test-edit fixture, plus failed-run isolation.

- `infra/tests/rehearse-pilot.sh isolation` now checks both negative cases, then a successful successor at the same base/profile/config.
- Every prepared worktree is checked clean at the manifest base before dispatch.
- Failed commits and injected dirty/untracked residue are retained; neither failed commit is an ancestor of the successful result, residue does not leak into the new worktrees, and main stays unchanged.
- Red-before-green: the new assertion failed before adding the non-test file injection; the finished three-run suite passed.
- Existing five-case `gates` rehearsal passed.
- One independent Sol High read-only review found no defects. No large workflow was used.
- Evidence: `docs/evidence/2026-12-07-phase1-safety/`.

The earlier wait helper remains implemented and installed. Do not redo it or its entire review cycle. Host and installed `pilot-run` still match SHA-256 `261bd808e7bce9ac945c9c15f0e49cea7c4120a44d2e21bd1632087a386da3a1`.

## Current blocker — approved guard experiment, recovery not accepted

An isolated unguarded synthetic quota probe (`bash infra/tests/probe-provider-error.sh quota`) observed two CLI starts about 31 seconds apart after one workflow launch. Both requested Composer 2.5; the workflow stayed pending. It stopped after the second start, so this is not evidence of unlimited retries or actual account exhaustion. Native GC's provider-health reader is not an error classifier and missing/stale registry entries fail open. Formula gate `max_attempts = 1` is not a provider startup retry cap.

The owner explicitly chose **“Implement and verify the guard (recommended)”** in response to approval for a launch/stop change. Scope: prefer native GC controls, use a small deterministic adapter only if needed, test failure/recovery in isolation, review, then apply a narrow backed-up rollout **if verification passes**. Keep models, billing, concurrency, deterministic gates and no-merge policy unchanged. This approval still covers continuing the investigation; it does not authorize an upstream GC upgrade, provider switch, safety bypass, or additional frontier swarm. The later statement that OpenRouter has credits does not alter factory Cursor allowance or billing routes.

### Candidate and checks

- `infra/experimental/cursor-guard`: disabled candidate; not copied into the production image or referenced by production config.
- `infra/tests/cursor-guard-unit.sh`: **passed**, 18 exit assertions plus state/argv/TTY/locking checks. Runs in a disposable network-disabled container with a fake CLI and fake GC.
- `infra/tests/rehearse-cursor-guard.sh quota`: experimental integration; **not passing acceptance**. It bind-mounts the candidate and enables it only inside the disposable city.
- `infra/tests/cursor-agent-error-fixture`: synthetic quota/rate-limit/unavailable-model errors; recovery mode uses the existing no-model worker fixture.
- Guard semantics: preserve CLI args and terminal FDs; serialize the current single model seat; latch non-signal nonzero CLI exit before retry; invoke native `gc suspend`; held invocations do not reach Cursor. Explicit acknowledgement archives incident evidence and leaves the city suspended. Native `gc resume` is a separate action.
- Limitations: no semantic classification of error text; no coverage for an error that leaves the CLI alive or exits zero; abrupt wrapper kills and signal-style statuses 130/137/143 are excluded. This is not a hostile-worker security boundary.

### What actually failed

Two bounded quota/restart/recovery integrations established the initial hold and native suspension, restart persistence, denied resume-style invocation while held, and acknowledgement leaving the city suspended. After `gc resume`, each test author produced an accepted red commit but was subsequently started again against the **workflow root**, not its leaf. The fixture exited 1, raising a second hold. Green never ran; `pilot-run wait --timeout 180s` returned 2.

Durable evidence is in `docs/evidence/2026-12-07-cursor-guard/`, particularly `recovery-2/container.log`, `calls.jsonl`, `status.txt`, and `guard/`. IDs are from removed disposable containers, NOT the live city:

- First: `run-a0gP07f5`, root `ff-ot8`.
- Second: `run-gy0G5aWP`, root `ff-1ph`.

Between attempts the recovery fixture changed from `exec` to `source` to retain `cursor-agent` process identity. This did **not** resolve the problem. Do not call that hypothesis the root cause. Logs also show ~45-second wrapped-worker startup and repeated root assignment; compare these with native/builtin startup behavior.

After the second failure, production `city/city.toml`, `infra/Dockerfile`, and `infra/pilot-workflow/pilot-run` were restored byte-for-byte to pre-experiment snapshots. The candidate moved to `infra/experimental/`; tests now enable it via disposable-only mounts/config. This packaging was syntax-checked and unit-tested, but **the full integration was not rerun after relocation**. The preserved failures used the same guard logic with a temporary seed command override, command symlink and launcher hold check, now removed from production inputs. No guard acceptance review or live rollout was done.

## Recommended next bounded investigation

Diagnose startup/liveness and native workflow recovery before adding more Phase 1 machinery:

1. Inspect the preserved second failure and candidate/test sources; do not rerun broad discovery or the completed wait/isolation work.
2. Compare a normal positive workflow with/without the command wrapper in isolated fixture cities. Investigate whether retaining the builtin `cursor-agent` entrypoint identity avoids the wrapped-start behavior, without presuming it does.
3. Preserve exact session/bead snapshots before suspension, before restart, and after explicit resume; determine why the test author reacquires the workflow root. Prefer native controls and verified installed syntax. Do not weaken the gate or alter the fixture to pretend a wrong claim succeeded.
4. Keep retries bounded and specific. If a native defect requires a GC upgrade or a materially different recovery contract, raise that boundary rather than silently changing versions or policy.
5. Only after recovery works: test rate-limit/unavailable-model cases, successful normal dispatch, restart/resume behavior, get one focused independent review, then plan a scoped rollback-capable live rollout. No live model request is necessary for these fixture tests.

Larger unmet Phase 1 items remain planner/classifier/context packs, broader batch acceptance, per-role model attribution, and integration/PR delivery. The local pilot has no remote; local review is not successful PR delivery. Genuine planner/queue architecture choices still require discussion.

## Live state and preservation

Final checks: same live container ID, start time and volume mounts as session start; same asleep/drained `cursor-smoke` session `ff-wisp-bvk8`; no open city beads; HTTP 200; all four selected `gc doctor` checks passed (`config-valid,config-refs,config-semantics,controller`). `/usr/local/bin/cursor-agent` still points directly to `/opt/cursor-agent/cursor-agent`; no live `cursor-guard` executable or symlink is installed.

The source repo remains unborn `main`, all files untracked, no usable Git diff base. Preserve unrelated work. Use explicit snapshots for review. Historical accepted runs and the original helper backups are documented in the previous handoff `docs/handoffs/gc-pi-operator-2026-12-07.md` and runbook; never reset the volumes to reproduce a test.

For a focused host-side reviewer, the verified native model was `openrouter/~openai/gpt-sol-latest:high`. Verify current registry support before dispatch; keep the literal `~`. No pending delegates remain.
