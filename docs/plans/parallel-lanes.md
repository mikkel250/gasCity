# Parallel work lanes

**Date:** December 20, 2026 · **Applies to:** the rest of Phase 1b and offline Phase 2 preparation (charter §13). Phase 1b closed on December 30, 2026; the sharing rules below still apply

Some roadmap items depend on each other or on the live factory and must run one at a time. Others are offline, touch separate files and can run at the same time without getting in each other's way on this Mac. At the start of each goal, check this table. If two or more parallel lanes are open, launch them yourself as worktree-isolated subagents, within [`AGENTS.md`](../../AGENTS.md) routing and the rules below. This is the owner's standing preference and needs no further approval. Recommend separate owner-started sessions only when subagents can't do the work, for example when a lane needs the owner's own login. Update the table when a lane lands or the roadmap changes.

## Serial spine

These steps need the live factory, the Cursor pool or an owner decision. Run them one at a time, in this order:

1. Done: the owner merged [PR #39](https://github.com/mikkel250/gasCity/pull/39), the candidate exporter.
2. Done: the [disposable publisher rehearsal](../evidence/2026-12-20-publisher-rehearsal.md) used synthetic bundles, and the owner merged [PR #46](https://github.com/mikkel250/gasCity/pull/46). This does not qualify publishing to the live target.
3. Done: the owner authorized seeding `mikkel250/gascity-catalog-pilot`. GitHub accepted the initial `main` at the [exact seed](../evidence/2026-12-21-catalog-seed-and-worker-cap.md#public-seed) with protection unchanged.
4. Done, on `gascity-factory-luna-v2` instead: install the qualified native batch wiring (lane B) on `gascity-factory-clean-v1`.
5. Done ([evidence](../evidence/2026-12-29-phase-1b-live-batches.md)): run the live batch, record `% quota per bead` and failure variance, and run the small A/A check.
6. Done: record Phase 1b acceptance in the charter and `FACTORY_SETUP.md`.

## Lanes that can run in parallel now

All of these work offline: they need no model quota, don't touch live volumes and don't depend on each other's output.

| Lane | Work | Main files | Merge | Notes |
|---|---|---|---|---|
| A (done) | Publisher: exact-commit check, fail-closed secret scan with synthetic canaries, push to the fork, stop at an open PR | host-side publisher under `infra/`, its tests | Owner merged #46 | Disposable target only. Only lane that uses the publisher's GitHub identity. |
| B | Native C1–C6 dispatch with per-bead attempt caps, worker wall-time caps and the same-contract stop (§9), rehearsed with fake Cursor | `city/formulas/`, batch launcher, `infra/tests/catalog-batch/` | Owner-merge, `--full` review (gate contract) | C1–C6 behavioral rehearsal landed. The [native probe](../evidence/2026-12-21-catalog-seed-and-worker-cap.md#native-worker-cap) confirmed retries can reuse the work directory and `max_session_age` does not bound claimed work. Qualify clean retries and a hard cap before changing live contracts. |
| C | Gate canaries for `check-red`, `check-green`, the `Files` scope gate, the oracle runner and the secret scan: one control, critical bad inputs with the expected reason, fail-closed on empty input (§8, exit gate 5) | new files under `infra/tests/` only | Ordinary, if it adds tests only | Don't edit a gate here. If a canary exposes a gate bug, record it and fix it in lane B or a follow-up PR. |
| D | Compare script: paired per-task table across two profiles from run manifests (§11.2 item 5) | new script under `infra/pilot-telemetry/`, fixture manifests | Ordinary | Fully independent. Use fixture manifests; don't read live volumes. |
| E | Minimal replay, `pilot-run prepare --from-test-commit` (§11.2 item 4) | `infra/pilot-workflow/pilot-run`, its unit tests | Ordinary unless it changes a gate | Start after lane B lands if B also edits `pilot-run`; otherwise run it alongside B. |
| F | Phase 2 preparation (lower priority): scheduled CI job that builds the image and runs the no-model rehearsals and canaries; Gremlins mutation harness; weekly digest script over fixture manifests | `.github/workflows/`, new scripts | Ordinary | Runs on GitHub, so it adds no local load. Don't let it delay Phase 1b. |

Run at most three writer lanes at once. The limits are the owner's attention for owner-merge PRs, CodeRabbit's hourly review limit and the Docker VM's 8 GB of memory.

## What must never overlap

- **Live factory work.** Only one session operates the [current factory](../../FACTORY_SETUP.md#current-factory) at a time: installs, reloads, restarts, dispatch and live runs.
- **Cursor use during a live batch or quota measurement.** The quota figures are account-level pool snapshots, so any other Cursor use corrupts them. While steps 4–5 run, pass `--skip grok` to `review-pr` and start no host `cursor` provider sessions.
- **The publisher identity.** Only lane A uses it.

## Rules for sharing this Mac

1. **One worktree per lane.** Create it from current `origin/main` (for example `git worktree add ../gasCity-<lane> -b <branch> origin/main`). Never switch branches or commit in another session's checkout; run `git worktree list` first. One writer per worktree.
2. **Docker.** Pass a unique `-p gascity-<lane>-<suffix>` project name on every Compose command and use unique image tags. Rehearse with `--network none` where the existing scripts allow it. Never touch the live project or its volumes from a lane. Clean up only your own containers, volumes and images by name. Don't run `docker system prune` or `docker volume prune`. Keep at most two rehearsal containers running at once.
3. **Temporary files.** Use `mktemp -d`, never fixed paths under `/tmp`.
4. **GitHub identity.** Never change the global active `gh` account (`gh auth switch` affects every session on the Mac). Scope the publisher identity to lane A's own process environment, and check the acting account before every push.
5. **Shared documents.** Lanes write their evidence to their own files under `docs/evidence/`. The coordinating session updates the charter, `FACTORY_SETUP.md`, `PILOT_RUNBOOK.md` and `docs/evidence/host-review-log.md`, so parallel PRs don't conflict over them.
6. **Merges.** The `main` ruleset requires an up-to-date branch, so merges happen one at a time. After each merge, rebase the other open lanes and rerun their affected checks before merging them.
7. **Reviews.** Stagger `review-pr` runs to stay inside CodeRabbit's limit of three reviews per hour; prefer the PR app review when it's available.

## Delegating a lane

The host session owns scope, merges and shared documents. Give each subagent one lane: the goal, the files it may change, its worktree, the checks that prove it is done and a stop condition (a hard stop in `AGENTS.md`, a failed check it cannot fix after two attempts, or a need to edit files outside its lane). The subagent opens its PR and reports back; the host session runs the review and readiness checks in `AGENTS.md` and merges or hands owner-merge PRs to the owner. Subagents don't start further agents or touch the live factory.
