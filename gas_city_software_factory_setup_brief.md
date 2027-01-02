# Gas City Software Factory — Charter

**Version:** 0.8 · **Date:** December 19, 2026 (operating mode: greenfield and autonomous; see `AGENTS.md`; v0.8 folds in [host-side lessons](docs/handoffs/2026-12-19-host-lessons-for-gas-city.md)) · **Host setup:** cheap owner-selected session model; frontier author and reviewer roles per `AGENTS.md` · **Status log:** `FACTORY_SETUP.md` · **Runbook:** `PILOT_RUNBOOK.md`

**Purpose:** A stable charter for designing, setting up, and continuously comparing a configurable, measurable Gas City software factory. Composer 2.5 is the initial baseline, not a permanent commitment. This document records the owner's goals, constraints, settled decisions, verified environment contracts, and hypotheses. It supersedes the archived [v0.4 charter](docs/archive/gas_city_software_factory_setup_brief_v0_4.md) and [v0.5 charter](docs/archive/gas_city_software_factory_setup_brief_v0_5.md).

## 1. How to use this charter

This charter changes rarely. Live operational history lives in `FACTORY_SETUP.md`, and day-to-day commands live in `PILOT_RUNBOOK.md`. Translate the owner's intent into the smallest reliable implementation the real installed tools support, and revise proposed mechanisms when real tooling suggests something simpler.

**Labels**
- **Decision:** the owner's settled direction. Never change silently. Raise concerns and discuss.
- **Initial default:** the intended starting configuration. Verify that it exists and is sensible.
- **Proposed approach:** a candidate mechanism. Evaluate against real tooling and recommend simpler alternatives.
- **Experiment:** a candidate to test, not a default to enable.
- **Verify:** an assumption to check against current software, docs, or a real test.
- **Future:** out of scope for the first working version.

**Working approach**
1. **Discover enough.** Inspect `FACTORY_SETUP.md`, `PILOT_RUNBOOK.md`, installed CLI help, actual config, and the pilot repo as needed before writing code or configuration. Do not repeat broad discovery already verified in §2.
2. **Decide and build.** Choose the simplest design that meets the goal and implement it. Don't wait for owner sign-off on the design unless it hits a hard stop in `AGENTS.md`. Record significant choices in the commit or PR.
3. **Verify in small slices, without pausing.** Build in small slices and verify each one with real checks before moving on, but keep going through the slices until the goal is met. Fix failures as you find them.
4. **Report what is real.** In the final report, separate verified facts from assumptions and cite the commands or files that prove them.
5. **Keep documents current.** When reality contradicts a proposed mechanism, update the charter: preserve the goal, record the verified choice, and log status in `FACTORY_SETUP.md`.

**Final report** (at completion or a hard stop only): what changed, how it was verified, what's next, and any owner decision needed.

**Technical guidance and model guardrails for the owner-selected host session and its delegates**
- **Do not invent Gas City 1.5.1 features.** Check `--help` and §2 before designing. In particular, GC 1.5.1 has **no** native stage-N replay command, **no** separate Cursor `--effort` flag, **no** built-in per-call token telemetry for interactive `builtin:cursor` sessions, and `gc suspend` alone does **not** terminate an already-running pinned session.
- **Prefer native Gas City capabilities.** Use small deterministic scripts for mechanical gaps. Do not build parallel orchestration or bespoke experiment platforms.
- **Be honest about gaps.** If a verified limitation means an invariant (§4.1) can't be met, say so plainly and pick the best available approach. Don't present an approximation as complete. Changing an invariant itself needs the owner.
- **Factory state is disposable.** Snapshot before destructive changes (`docs/OPERATOR_POLICY.md`), then proceed. Never overwrite or expose credentials.
- **Ask before:** adding a provider, API key, subscription, or paid dependency; changing billing; spending outside the included allowance; changing repository access or merge settings, pushing directly to `main`, merging owner-merge PRs, publishing beyond branches and PRs, or changing any invariant in §4.1. See [AGENTS.md](AGENTS.md#hard-stops-ask-the-owner-first) for the full approval list.
- **Spend rule:** Spend included quota productively when it speeds up the build or buys a real decision; avoid unnecessary or uncalibrated spend. Default to no-model rehearsals for mechanics. Every real model run should serve a milestone or decision, stay within included allowance, and be recorded by run ID.
- **Host operator and delegates (not factory workers):** The owner selects the supervising Pi session model. `AGENTS.md` governs when that session works directly, when it delegates, and when it hands code to the frontier author role, and when it consults the frontier reviewer. Give delegates the goal, boundaries, relevant history, files and verification. Host model choices do not change factory worker profiles or spending rules.

**Decision hierarchy:** (1) the owner's current instruction; (2) invariants (§4.1), Decisions, and Initial defaults, read in light of the owner's goals; (3) verified capabilities and limits of the installed environment (§2); (4) Proposed approaches, Experiments, and notes, which are not binding.

## 2. Current verified state and installed contracts

*Full verification history and commands: `FACTORY_SETUP.md` and `PILOT_RUNBOOK.md`.*

### 2.1 Verified environment & live city
- **Runtime:** `first-factory` in Docker Compose (`compose.yaml`, project `gascity-factory-auto-v5`) on Linux ARM64. Gas City **1.5.1**, Beads **1.3.2**, Dolt **2.6.0**, Go **1.27.3**, Cursor CLI **2026.11.11-043ef28**.
- **Pilot rig:** Dependency-free Go CLI (`pilot/`, rig `pilot`, prefix `plt`, branch `main`), local-only, no Git remote or publishing credentials.
- **Live config notes:** `city.toml` sets `max_active_sessions = 2` (1 deterministic Formula v2 control dispatcher + 1 sequential model seat), `base = "builtin:cursor"`, `command = "/opt/factory/pilot-workflow/cursor-guard"`, `option_defaults = { model = "auto" }` (the current factory's image seed is the [Auto city](infra/pilot-profile/v2/auto/city.toml)), and `orders.skip = ["mol-dog-stale-db"]`. Observed on the earlier Composer install, not rechecked on the current factory: its live `city.toml` also carried `ready_delay_ms = 0` and `[[rigs]]`, stock `dog` and `cursor` pack agents remained in resolved config, and no active or sleeping sessions remained at the suspended install.
- **Billing (Dec 6, external dashboard — not inspectable in container):** on-demand usage off; pre-smoke snapshot 0% first-party, 7% third-party.
- **Repo-side CodeRabbit:** `.coderabbit.yaml` is committed and enabled (Free tier, `auto_review: true`) for reviewing this **setup repository** itself. This is separate from Phase 2 factory-worker review (§10).

### 2.2 Verified CLI, provider & telemetry contracts
- **Local CLI execution:** `builtin:cursor` uses the **local** CLI interactively (`cursor-agent -f --trust --model MODEL`, where the active profile sets `MODEL`: `auto` on the current factory, `gpt-6-luna-medium` or `composer-2.5` on other installs), not Cursor Cloud Agents and not `--print --output-format stream-json`. The live provider routes that invocation through `cursor-guard`. (`pi` is also a built-in GC 1.5.1 provider, not enabled or authorized for factory workers.)
- **Model slugs & effort:** Cursor CLI encodes effort as **explicit model slugs** (`-low`, `-medium`, `-high`, `-xhigh`, `-max`), not a separate `--effort` flag. Verified live account roster includes `composer-2.5` (no effort variants; `composer-2.5-fast` is banned), `grok-4.7-{low,medium,high,xhigh}`, `gpt-5.6-sol-{high,xhigh}`, `claude-sonnet-5-thinking-{high,xhigh}`, and `claude-opus-5-5-{low,medium,high,xhigh,max}`.
- **Host and worker effort labels are not interchangeable.** Pi’s Cursor provider can map `xhigh` to `max`. That observation does not establish what a factory `cursor-agent` slug requests. Before proposing a new worker profile, [verify the exact CLI slug and effort](PILOT_RUNBOOK.md#cursor-effort-before-a-profile-change). The Composer 2.5 baseline has no effort selector.
- **Interactive vs. `--print` telemetry:**
  - `gc analyze reliability` reports `missing_model: 28/28` for interactive worker sessions, and interactive `.jsonl` transcripts omit token counts (`store.db` blobs are encrypted).
  - **Available for free on disk:** `/home/factory/.cursor/ai-tracking/ai-code-tracking.db` (`ai_code_hashes`) records CLI-side `model`, `conversationId`, `fileName`, and `timestamp` for edit-producing sessions—verified across all 6 worker sessions of the 3 live runs (`model = "composer-2.5"`). This is CLI-reported (not server billing) and does not cover read-only roles.
  - **One-shot `--print --output-format stream-json`** returns CLI-reported model and token usage (verified on the shadow review of `326331e`), **but timed out** (`15s`–`21s`) on an invalid model slug instead of failing fast. Every `--print` invocation must therefore run under an explicit timeout.
- **Pinned skills:** Two Superpowers skills (`test-driven-development`, `verification-before-completion`) are extracted from a checksum-verified commit and read via worker prompt instructions. The current Option C image installs them under `/opt/factory/skills/`.

### 2.3 Verified pilot runs & rehearsals
- **Live passing runs (3/3 passed on attempt 1, `main` unchanged):**
  - `run-Sf0oHzTS` / `ff-s9y` (`catalog-whitespace`, earlier base/gate revision).
  - `run-oF5PgGek` / `ff-7xb` (`catalog-cli` `help`, frozen seed `2aff2b21...`).
  - `run-F0EVhmfk` / `ff-w2y` (`catalog-cli` `quiet`, frozen seed `2aff2b21...`).
- **Operator wait helper:** `pilot-run wait RUN_ID --timeout DURATION` is implemented and installed in the running container (82 unit assertions passed; fresh event arrival and cursor continuity across event-store rotation remain unverified).
- **No-model rehearsals passed:** `gates` (5 cases), `isolation` (unauthorized test edit, non-test out-of-scope file, clean successor retaining failed residue, `main` unchanged), `catalog` (3 tasks + 2 oracle rejections), and `restart` (claimed-stage restart recovery).

### 2.4 Provider-error stopping: verified while suspended before Phase 1a cutover
- **Observed bug:** Unguarded `probe-provider-error.sh quota` saw two automatic `composer-2.5` CLI starts ~31s apart from one workflow launch while pending. Formula `max_attempts = 1` does **not** cap provider startup retries.
- **Root cause of slung-root recovery failure:** `pilot-run launch` used `gc sling pilot-test-author <formula>`, which sets `gc.routed_to = "pilot-test-author"` on the **workflow root**. After restart, the controller reopened the unassigned root, and the test author's post-close drain call claimed it.
- **Mechanics verified offline before installation:**
  - Provider `[providers.cursor] command = "/opt/factory/pilot-workflow/cursor-guard"` (avoids global PATH shadowing; operator `cursor-agent status/login/models` stay untouched) + `gc formula cook` (`infra/experimental/pilot-run-native-cook.patch`, leaves keep explicit routes while root has no worker route).
  - **Passed offline suites:** `cursor-guard-unit.sh` (30 exit assertions), `native-cook-unit.sh`, `rehearse-cursor-guard.sh` (`quota`, `rate-limit`, `model-unavailable`, `fresh`, `help`, `quiet`), and `rehearse-worker-lifecycle.sh` (`lifecycle`, `settled`, `held-wake`, `rollback-only`).
  - **Verified stop semantics:** `gc suspend` inhibits new starts only and does **not** kill an already-running pinned session (`city-pause-only.log` negative control). Native `gc session suspend <id>` terminated the full 4-process tree (`wrapper`, `cli`, `child`, `grandchild`) within `1s–35s`.
  - **Real interactive CLI probe (0 quota):** `cursor-agent -f --trust --model nonexistent-model-xyz-probe` (with and without prompt arg) exited cleanly with code `1` in `1.77s–3.10s`, proving `cursor-guard`'s exit-code latch catches real interactive model-unavailable startup failures. *Remaining limit:* mid-session quota/429 behavior once a session is already running is unverified until encountered.
- **Installed:** [independent review](docs/evidence/2026-12-07-worker-guard/review.md) accepted the `command` + `formula cook` candidate. The [installation](docs/evidence/2026-12-08-worker-guard-package/suspended-installation.md) was verified while suspended on December 8. The runbook covers `gc session suspend`, abandoned `inflight`, and rollback. Agents may release dispatch within included allowance (`AGENTS.md`).

### 2.5 Not yet built or verified
- The Phase 2 reviewer has an offline runner and has never run on a real model. Replay of one step works offline and has not run live. Behavior when quota runs out mid-session is unobserved. The Phase 1b items are built ([results](#13-phases-and-exit-gates)).

### 2.6 Next action
Phase 1a closed on `gascity-factory-clean-v1` after the verified live `help` run `run-w91FG31z` (`ff-cq3`). The [current factory](FACTORY_SETUP.md) runs the batch image with `auto-pilot-v1`, installed on January 1, 2027. Phase 1b [closed](#13-phases-and-exit-gates) on December 30, 2026: a live batch passed every gate and the held-out oracle and ended at an open Catalog PR ([evidence](docs/evidence/2026-12-29-phase-1b-live-batches.md)). Phase 2 is next (§13). [Parallel work lanes](docs/plans/parallel-lanes.md) lists which ones can run at the same time and which must stay serial.

## 3. Goal, constraints, launch scope

**Goal (Decision).** Build a software factory in Gas City that is as autonomous ("dark") as practical while preserving reliable verification and owner control. Humans provide or approve the spec. The factory decomposes it, writes tests, implements bounded tasks, verifies, and prepares changes for review. The point of Gas City is not just parallelism but a reproducible, measurable workflow, so each stage is kept, changed, or removed on evidence. The factory must also be reconfigurable for different operating conditions (cost-constrained solo work vs. speed-first client work) without redesign.

**Budget (Decision).**
- The legacy $20/month Cursor Pro plan is the budget reference (soft target, not a ceiling on value). Ask before adding any subscription, API key, or paid overage.
- Use included monthly quota productively when it accelerates the build or informs a real decision; avoid unnecessary or uncalibrated spend.
- **Verify:** current pool definitions, model-to-pool mapping, limits, and behavior at 100%.

**Launch scope (Phase 1b).** Deliberately thin: one pilot repo; one bounded, machine-verifiable work type; a planner that decomposes an approved task into beads with context packs; a separate test-author step; disposable workers (one bead, own worktree); deterministic gates and an integration/PR queue (publishing outside the worker container); versioned baseline profile and run manifest. Out of scope at launch: multi-provider orchestration, reviewer swarms, auto-merge, dashboards.

## 4. Invariants, trust boundary, profiles, and baseline

### 4.1 Invariants and trust boundary (Decisions)

No profile may change these. Only the owner can, by explicit instruction.

**Trust model (Decision — Option C):** For Phases 1–3, the factory runs in a single Docker container (`city`) for trusted owner repositories, combining **hard physical isolation for secrets and holdout tests** with **mechanical tamper checks inside the container**:
- **Physically outside the worker container (hard boundary):** (1) hidden/held-out evaluation oracles, and (2) future GitHub/publishing credentials and PR push operations. Workers physically cannot read holdout tests or push to remotes.
- **Inside the worker container (accident-resistant mechanical checks):** the live Option C pilot runs tests on clean Git exports, uses pinned skills under `/opt/factory/skills/`, and invokes root-owned gate wrappers from a protected local pack. At completion it verifies `main` and `config_sha256` against the pre-launch record. The qualified image includes the versioned [`composer-pilot-v1` profile](profiles/composer-pilot-v1.json).
- **Hostile-code / multi-tenant OS sandboxing** (per-worker container/UID isolation, protecting Cursor `auth.json` from untrusted third-party inputs/issues) is **Future (Phase 4 / optional)** and only required if untrusted external repos or inputs are admitted.

**Invariants:**
1. **GC owns orchestration; mechanical gates are authoritative.** Queueing, dispatch, scope checks, test execution, and gate verdicts are deterministic. *(Phase 1a note: pilot workers currently run `git commit` and `gc bd update/close` via prompt; move mechanical commit/status bookkeeping into deterministic runner hooks as Phase 1b matures.)*
2. **Workers are disposable and isolated per bead.** One bead, fresh session (`wake_mode = "fresh"`), own worktree/branch, no conversational history. Failed beads' commits and dirty residue never reach a later bead.
3. **Tests are a separate artifact written before implementation.** Workers may read tests but must not edit tests, the approved spec, the plan file, or factory configuration. In-container gates enforce test/scope immutability on commits. The live Option C factory verifies that `config_sha256` and `main` are unchanged before accepting a completed run (§13).
4. **Deterministic gates are mandatory.** The runner's recorded gate artifacts are authoritative, never worker self-report.
5. **Changed files must stay within the plan's declared `Files`.** *(Phase 1a hardcodes `main_test.go`/`main.go`; Phase 1b generalizes this to plan-declared `Files`.)*
6. **Only the planner creates work beads.** Workers and reviewers propose; the planner decides and deduplicates.
7. **The factory merges its own PRs only in approved project repositories** (owner, January 2, 2027; before that it stopped at an open PR). The host merges after every gate passes, the review is clean or its one fix is verified, the publisher passes, and `main` is still the commit the run started from. It merges the exact commit that was checked, with a merge commit, so one revert undoes it. Approved now: `mikkel250/gascity-stockroom-pilot`. The owner approves each new repository, and only one whose ordinary work is outside the never-low list (§10). For a spec that does touch that list, use `--publish`, and a person merges. That choice is made with the spec; the code doesn't detect it. The factory never merges into `gasCity`. Publishing and merging run outside the worker container, so workers never hold those credentials, and GitHub's own auto-merge stays off.
8. **Human review before merge** for the never-low list (§10) and any change to the factory's own verification, permissions, or merge mechanisms. In a repository approved under item 7, a large change across several areas doesn't need it. *Temporary exception (owner, December 25, 2026; ended with Phase 1b acceptance on December 30, 2026): until Phase 1b acceptance, the host may merge gate, planner-check, guard, restart-script and factory-profile PRs under the conditions in `AGENTS.md`. Credentials, worker isolation, oracle access, the publisher and security scans are not covered.* *Standing exception (owner, December 28, 2026): the host may merge oracle runner and benchmark admission PRs under the oracle rule in `AGENTS.md`.*
9. **Hidden/held-out oracles live outside the worker container.** Workers must never have filesystem access to evaluation holdout tests.
10. **No unapproved spend, provider, key, or subscription.** No silent model, harness, or skill-pack substitution. No model tier-up or fallback on quota, rate-limit, or unavailable-model errors. No `*-fast` or floating aliases. *Approved second profile (owner, December 25, 2026): `haiku-pilot-v1`, `claude-haiku-5-5` on the Claude subscription. The host may select it for new runs or batches under its [switching rules](docs/plans/2026-12-25-haiku-contingency.md#switching-rules). Nothing switches inside a run, and nothing switches without a recorded profile name.* *Approved Codex profile (owner, January 2, 2027): `codex-pilot-v1`, GPT-6 Luna at Standard speed through the Codex CLI, on the owner's two ChatGPT Plus accounts. After a limit that the provider itself reported on the failed call, the host may wait for the reset and resume as often as needed, or continue the same run on the owner's other account for the same profile. Two limits in a row without progress go to the owner. Every step records its account, profile and model. Model, profile and provider never change inside a run, and credits, paid overage and API keys stay off.*
11. **Every run must record its profile name and config hash** read from versioned profile configuration (never hardcoded literals), with verification required at both launch and completion. Versioned profiles and completion verification are Phase 1a exit gates (§13).

### 4.2 Profile axes

A profile is a versioned configuration file (e.g., `profiles/composer-pilot-v1.json`). The profile digest covers its exact bytes; the run's aggregate `config_sha256` also covers the protected pilot inputs, including prompts/briefs, formulas, gates, and pinned skills. Profile axes:
- per-role `{harness, model}` (for Cursor, effort is expressed in the pinned model slug; add an explicit `effort` field only for harnesses that accept one separately)
- stage implementation / method pack
- review stages, count, personas, depth (a Phase 2 schema extension may add an opt-in `reviewer_family_differs` rule with a defined slug-to-family map; absent for the Composer baseline, and today's validator rejects it as an unknown field)
- concurrency and WIP
- attempt and wall-time limits
- escalation policy (schema may express it; build mechanism only when a profile needs it)
- optional verification (e.g., mutation checks)
- PR grouping
- objective and primary metric

**Platform/runtime limits vs. profile settings:** Record which limits are external plan limits versus local runtime choices. Note that `max_active_sessions = 2` in `city.toml` is a **local config choice** (dispatcher + 1 model seat), and `cursor-guard`'s current `flock` enforces single-seat concurrency; higher concurrency (§4.4) requires updating both.

### 4.3 Baseline profile (Initial defaults)

- `composer-2.5` for every LLM-driven role.
- Superpowers pinned skills (`test-driven-development`, `verification-before-completion`; add planning skill in Phase 1b as needed).
- 1 worker seat (`max_active_sessions = 2` with dispatcher). Single-bead formulas use `max_attempts = 1`. Batch formulas allow 2 attempts per stage, with a worker wall time of 30 minutes.
- No escalation.
- No factory reviewer until Phase 2, then one read-only Composer reviewer via `--print --output-format stream-json` (with explicit timeout).
- One PR per plan.
- **Objective:** maximize accepted beads per unit of included quota (cost and reliable throughput, not elapsed time).

### 4.4 Second profile, as a schema test

Write this profile on paper during Phase 1b (do not run it) to confirm the schema can express it without core orchestration rewrites:

| Axis | Baseline | Speed-first client |
|---|---|---|
| Harness/model per role | `composer-2.5` everywhere | Strongest explicit slugs per role, other harnesses allowed |
| Concurrency | 1 worker seat | Multi-worker up to conflict/rate limits (requires multi-seat guard) |
| Attempts / escalation | 2 attempts per batch stage, no escalation | More attempts, escalate to stronger explicit slug on repeated failure |
| Review | One Composer reviewer (Phase 2) | Multi-persona/adversarial, async |
| PRs | One per plan | Smaller, for faster human turnaround |
| Stage implementations | Superpowers | Whatever wins comparisons |
| Primary metric | Accepted beads per unit of quota | Time to accepted PR |

Invariants are identical in both columns. Surface any axis requiring new mechanics (multi-seat guard, dynamic per-attempt template routing, merge train) during Phase 1b schema review.

## 5. Stage contract

The artifact chain is: `spec → plan + beads + context packs → test commit → implementation commit → gate results → findings → PR`.
- **Keep lineage lightweight on GC 1.5.1:** Do not build a parallel artifact database. Use GC bead IDs/edges (`gc.root_bead_id`, `blocks`, `tracks`), Git commit SHAs (which already provide content hashes and parent commits), and compact JSON gate/manifest records carrying `run_id`, `profile`, `config_sha256`, `bead_id`, `parent_commit`, `commit`, `stage`, `result`, and `reason`.
- Deterministic gates sit on every stage boundary.
- A method pack or stage implementation may change **how** a stage produces its artifact, never the contract or the gates.
- **Context pack (the bead is the worker's world):** relevant files, interfaces, test locations, constraints, dependencies, expected behavior, and implementation notes. The planner names the files and symbols; a deterministic renderer copies their text at dispatch from the accepted parent commit, so a later bead sees what its dependencies really produced. If a consumed name is not declared at that commit, rendering stops with `interface_drift` and the work returns to the planner; no worker attempt is spent.
- **Superpowers** is the baseline stage implementation. **Do not run CE's `/lfg` inside workers.**
- **CE** (Compound Engineering) enters only in Phase 3 as selected, named stage implementations that prove value on evidence.

## 6. Roles and models

Roles describe responsibilities, not necessarily separate agents or models.

| Role | Responsibility | Baseline policy |
|---|---|---|
| Planner | Ordered beads with context packs and `Files` scopes | `composer-2.5` (Phase 1b) |
| Classifier | Assigns risk tier & flags | Deterministic pre-pass (§7) |
| Test author | Failing tests first, committed separately | `composer-2.5`; tests immutable to workers |
| Worker | One bead in its own worktree | `composer-2.5`, all tiers |
| Reviewer | Independent read-only evidence-based findings | Phase 2: `composer-2.5` via `--print --output-format stream-json` + timeout |
| Adversarial reviewer | Ways a change or verification could pass while wrong | Experiment only |
| Fixer | Implements validated findings as bounded fix beads | `composer-2.5` |
| Curator | Reusable learnings | Future (Phase 3+) |
| Integration queue / Publisher | Rebase/integrate, run integration checks, open/update PR **outside worker container** | Deterministic; merges only under §4.1 item 7 |

**Comparison candidates (verified in live CLI roster; pool/cost behavior still to verify):** `grok-4.7-{low,medium,high,xhigh}` as inexpensive/effort alternatives; `gpt-5.6-sol-{high,xhigh}`, `claude-sonnet-5-thinking-{high,xhigh}`, `claude-opus-5-5-*` as higher-capability alternatives.

**Routing principles**
- Never use `*-fast` slugs, `*-latest`, or floating aliases. If a pinned slug is unavailable, stop that route and report to the owner.
- Risk tier changes verification and review depth, **not** model routing.
- `auto` is never used in controlled comparisons and only considered as a fallback if its served model and quota-limit behavior are explicitly verified.
- Keep model, attempt limits, review enablement, and concurrency in versioned profile config, not prompts.
- Any one-shot `--print` role must enforce an explicit timeout (CLI `2026.11.11-043ef28` hung on an invalid model slug under `--print`).

## 7. Classification and risk flags

| Tier | Criteria |
|---|---|
| Routine | All: one file or isolated module; clear spec; no API, auth, billing, or data-model change; failure is obvious and cheap to detect |
| Complex | Any: coordinated multi-file change; new abstraction or pattern; touches a public interface, shared state, or data model |
| Difficult | Any: architecture decision with long-term implications; auth, billing, or security; cross-cutting concern; plan flags material uncertainty |

Classify at the higher tier when a bead sits between two.

**Decision.** Classification is deterministic first: file count from plan `Files`; path/glob rules for auth, billing, migrations, security-sensitive areas, and CI/infra; files shared across plan units. Phase 1b implements deterministic flags only (logged and surfaced in the PR human-review list). LLM ambiguity resolution and historical failure-rate adjustments wait until reliable run history exists. Classification never authorizes a model tier-up.

## 8. Test-first workflow and per-bead gates

**Decision.** The test author commits failing tests before any worker starts. Mechanical gates enforce:
1. Tests exist as a separate commit before implementation begins.
2. **Red check:** baseline suite is green without the new tests; with them, exactly the tests the plan names for the bead fail, any compile error names only the plan's `missing_symbols`, and nothing else regresses (owner, January 1, 2027; this replaces the fixed per-task marker).
3. **Green check (in-container):** tests pass on a clean export of the implementation commit; no test file was modified (diff/hash check); no new `skip`/`xfail`/`only` markers; changed files stay strictly within declared `Files`. Option C's post-run verification checks that `main` and `config_sha256` remain unchanged; it is installed live (§13).
4. **Held-out oracle (external):** runs **outside the worker container** against the candidate commit SHA for benchmark/comparison evaluation (Invariant 9).

**Per-bead sequence**
1. Create fresh worktrees from the agreed base revision. Run test author → red check.
2. Fast-forward the implementation worktree to the accepted test commit. Start worker with only the bead and its context pack.
3. Commit the implementation in its worktree. Run the green gate (lint, typecheck, bead tests and full suite as applicable) on a clean export of that commit; verify scope and test immutability.
4. Only after all required gates pass, queue that exact commit for integration. On exhaustion of attempt cap, retain failed worktree for diagnosis (never merge/reuse) and mark the bead and dependents blocked.

**Gate canaries (Decision).** Every deterministic gate (`check-red`, `check-green`, the `Files` scope gate, the external oracle runner, and the publish-time secret scan) ships with canaries: one known-good control that must pass, and known-bad inputs that must fail with the expected failure reason. Phase 1b covers each gate's critical contracts; Phase 2 makes coverage exhaustive per check. Matching the reason matters, because a gate that always exits nonzero would otherwise pass every negative canary. A gate that inspected nothing (no tests found, empty diff, missing artifact) fails closed. The suites run without a model, before each pilot batch, and extend the `gates` rehearsal. Oracle canaries use synthetic fixtures outside the worker container. Reason: host reviews from December 8 to 15 repeatedly found checks that passed on failure (ignored exit codes, malformed hashes accepted, stale health), and the host security-scan self-test caught a masked ShellCheck failure on its first run.

**Integration conflicts.** Schedule beads with overlapping `Files` serially. If independently passing beads conflict at integration, the planner decides whether to create an integration bead.

## 9. Failure handling and limits

- **Quality failure:** retry within the profile's attempt cap using gate output and error class. Never mutate tests or expand scope. After the cap, mark blocked and state what decision or information is needed.
- **Repeated failure stop (Proposed approach):** gate records carry a stable check identifier (for example `check-green:test:TestListQuiet`, not only the gate name). A bead stops at the earlier of the profile's attempt cap or two consecutive quality failures with the same check identifier, then is marked blocked with its dependents (§8) for the planner to redesign or escalate. Infrastructure failures don't count. A replacement bead inherits its predecessor's lineage and count, so re-creating a bead can't reset the budget. This is an early stop inside the §4.3 cap, never a larger cap or a model escalation.
- **Escalation policy (Phase 1b, written before unattended batches):** list what a worker may decide (implementation choices inside its bead's `Files`, always subject to invariants 3 and 6: never edit accepted tests, the spec, the plan or factory config, and never create beads), what the planner may decide (bead splits, integration beads, fix beads, deduplication), and what blocks for the owner (the `AGENTS.md` hard stops, scope changes to an approved spec, edits to accepted tests, and changes to gates or profiles). New tests from the test-author step are normal work, not an escalation. Keep it as short and explicit as the `AGENTS.md` hard-stop list.
- **Quota, rate-limit, unavailable model:** never tier up, and never switch providers inside a run or batch. Hold via the deterministic guard + native `gc suspend`. When the provider's quota data confirms a rate limit, a deterministic host script may clear the hold and run `gc resume` after the reset, at most twice per task ([rules](docs/plans/2026-12-25-haiku-contingency.md#part-4-automatic-restart-after-a-rate-limit)). Any other hold requires explicit incident acknowledgement and a separate `gc resume`. Real mid-session quota/429 behavior remains to be verified when encountered.
- **Infrastructure failure (Proposed approach):** bounded retry with backoff, logged, not counted against the quality attempt cap.
- **Controls required before any unattended batch:**
  - **Working kill switch:** `gc suspend` (blocks new starts) **plus** `gc session suspend <id>` or `gc stop` / `docker compose stop` (terminates active pinned sessions—verified that `gc suspend` alone does not stop an active CLI).
  - Per-bead attempt cap, worker wall-time cap, and WIP limit.
  - Documented recovery for abandoned `cursor-guard/inflight` reservations.
- **Phase 4 controls (Future):** circuit breaker, daily cap on scarce allowance, daily digest.

## 10. Review, PRs, integration

**Review layer (Phase 2).** Prove planner → tests → worker → gates → PR first. Then:
- Baseline reviewer: read-only `composer-2.5` via `--print --output-format stream-json` (with explicit timeout) in an isolated disposable container (same pattern as the shadow reviewer in `FACTORY_SETUP.md`), given only the task, tests, and diff—never gate results, oracle cases, or worker reasoning.
- Deterministic risk signals raise review depth (out-of-scope attempts, large diffs, multi-area changes, never-low paths).
- CE personas, adversarial frontier review, and CodeRabbit on factory PRs are optional comparison arms.
- **Cross-family reviewer (Experiment, Phase 2).** On the host, reviewers from different model families found largely different issues (PR #20), and a second family found three P1s the author missed (PR #26). Compare the baseline Composer reviewer with one reviewer from a different family on the same Cursor allowance on the same seeded diffs. The alternative is `gpt-6-luna-medium` through Cursor, on the third-party pool (owner, January 1, 2027). The paired comparison is Composer versus that one pinned alternative, nothing else changed (§11.6). Adopt `reviewer_family_differs` (§4.2) as a default only if it shows more unique real catches per unit of quota. Evaluate CodeRabbit separately, after verifying its limits.
- **Bounded review rechecks (Phase 2).** Every validated finding gets a recorded disposition (fixed, or declined with a reason). After fixes to P0/P1 findings, allow at most one focused recheck. If the recheck finds new gaps in the same contract, the planner redesigns the work rather than creating another round of fix beads.

**Never-low list (human review required before merge):** auth/sessions; security-sensitive behavior/headers; rate limiting; secrets/env config; database schema/migrations; major dependency upgrades; deployment/CI/infra changes; multi-area large changes; any change to factory verification, permissions, or merge mechanisms.

**Findings format.** Severity P0–P3; confidence 50/75/100; verbatim evidence from diff/tests/plan; `fix_complexity`; `specific_fix`. Drop findings without evidence; raise Routine findings lacking a specific fix to Complex; request changes on any P0 regardless of confidence, or on a P1 with confidence ≥75%. Planner deduplicates and creates bounded fix beads.

**Reviewer input and verdict (owner, January 1, 2027).** Besides the task, tests and diff, the reviewer gets the plan's `Files` and the full text of the changed files. It still never gets gate results, oracle cases or worker reasoning. A script, not the model, computes the verdict: it checks each quote as an exact substring of the packet, requires every requirement to be covered once, and runs any `repro` the finding gives. A failed review (timeout, invalid output, missing coverage, wrong model) is never a clean review.

**First controlled comparison (owner, January 1, 2027).** Review plus one fix round, applied to the same candidates before and after, so no second worker run is needed. The cross-family reviewer comparison on seeded diffs follows it.

**PRs & integration queue (deterministic, outside worker container).** Collect passing bead commits, integrate onto a branch, run integration checks, and push/open/update one PR per plan (preserving bead-to-commit traceability) using host-side or publisher-only credentials—never inside the worker container, and merging only under §4.1 item 7.

**Secret scan before publishing (Decision).** In Phase 1b the integration queue runs a fail-closed secret scan (for example Gitleaks) over every commit it is about to publish and refuses to publish on a finding. Once publishing credentials exist, secrets in worker output are the main leak path. It uses no model quota and gets canaries like every other gate (§8). **Broader scans (Proposed approach, Phase 2):** add the static-analysis and dependency scanners that apply to the target repository. The host's `infra/tests/security-scan.sh` policy (shell, workflow and Compose checks) is a starting point, not something to copy, since it doesn't fit a dependency-free Go CLI.

**CodeRabbit clarification.** `.coderabbit.yaml` is active (Free tier, `auto_review: true`) for reviewing this **setup repository** itself. Using CodeRabbit's free tier on **factory-produced PRs** remains an optional Phase 2 shadow arm: verify rate-limit/comment behavior first, poll deterministically, and never treat a green status check alone as a completed review.

## 11. Experimentation and measurement

### 11.1 Principles (Decision)
Comparison is a core requirement, kept lightweight. No bespoke dashboard, A/B service, or analytics platform in Phases 1–2. Design backward from the next concrete decision the owner wants to make, and record the experiment's intent and decision criterion before launching. Before any held-out run, commit a registration file that pins the arms, task set, rule and frozen inputs by hash (`docs/experiments/`).

### 11.2 Substrate (five lightweight primitives)
1. **Versioned profile file + hash** (§4.2).
2. **Run manifest** (§11.3), reading profile/config dynamically rather than hardcoding literals.
3. **Lightweight stage lineage** (§5): GC bead IDs + Git SHAs + gate JSON (`run_id`, `config_sha256`, `parent_commit`, `commit`).
4. **Minimal replay (deterministic script, not native GC):** GC 1.5.1 has no native stage-N replay. Support worker replay via `pilot-run prepare --from-test-commit <sha>` with a single-step implement formula, and reviewer replay via static diff packets (`FACTORY_SETUP.md`).
5. **Compare script:** A small `jq`/Python script producing a paired per-task table across two profiles on the same tasks and base commit.

### 11.3 Run manifest & telemetry (Decision — Option B hybrid)
- **Identity/config:** `run_id`, `workflow_id`, plan/bead IDs, `profile`, `config_sha256`, tool/CLI/skill versions, base commit, task/spec version, external oracle version.
- **Per stage/call:** role, requested explicit model slug, attempt, timestamps/wall time, outcome, plus:
  - **Interactive editing workers:** the offline companion `model-attribution.json` records unambiguous CLI-reported `model` and `conversationId` from `ai-code-tracking.db` (`ai_code_hashes`) as `cli_tracked` for a worktree and time window, not as proof of a worker session or a server-billed model. Keep `manifest.json` unchanged. Mark token usage `unavailable_interactive` and record periodic account-level % pool snapshots for coarse quota sizing. Quota is measured per block of tasks, not per bead, with snapshots at the block edges; a block should use about 10 points.
  - **One-shot `--print --output-format stream-json` stages (e.g., reviewer):** record CLI-reported model and token usage directly from the JSON stream.
- **Results:** gate outcomes & failure category, changed files & scope result, deterministic tier/flags, external oracle pass/fail, findings & triage, final outcome, human PR decision, and post-merge reverts/escapes traced to originating bead. Each escape also names the gate or reviewer that should have caught it; that attribution is what tunes the gates and decides whether review is worth its cost. The host review log's "Missed" column is the model.

### 11.4 Evaluation & scorecard
Track **correctness** (gates, external oracle, seeded faults, escaped defects), **reliability** (first-pass success, attempts, blocked outcomes), **efficiency** (wall time, quota/usage), **review value** (severity-weighted unique real catches per unit cost/time), and **hygiene** (scope, test immutability, unchanged `main`). Never trade correctness or safety for speed or cost. Primary evaluation is always downstream end-to-end outcome against the external oracle: a task succeeds when the gates and the oracle both pass within the attempt cap. Artifact scoring is diagnostic only. Also track the **false accept rate** (gates passed, oracle failed) and the **false reject rate** (a wrong or over-constrained authored test blocked a correct implementation).

**Mutation score (Experiment, diagnostic).** Mutation testing checks that test-author tests actually constrain behavior: mutate the accepted implementation and require the bead's tests to fail. For Go, [Gremlins](https://github.com/go-gremlins/gremlins) with `--diff` mutates only changed code. It runs outside the worker container, like the oracle, and uses no model quota. First measure how many mutants survive the accepted Catalog beads. Only if survivors are common, add a minimum kill rate as an optional verification gate in a profile (§4.2).

### 11.5 Task set & external oracle
Build a small benchmark on a real/non-trivial workload (tasks hard enough to actually fail sometimes—avoid 100%-passing toy ceiling effects). Split into a **dev set** (used while tuning the factory) and a **held-out set** (used only for comparisons). Keep held-out oracles **outside the worker container** (Invariant 9); setup assistants see one result per held-out task (`pass`, `fail` or `infra`), with no case counts or names (owner, January 1, 2027). Include **seeded-fault tasks**: tasks with a planted bug and a known correct fix, so the score does not depend on judging open-ended output.

The Phase 2 workload is `stockroom` (`benchmark/`); Catalog is a test of mechanics only. A task is admitted by script: the oracle rejects the seed, accepts the reference and rejects each plausible wrong solution. Held-out tasks are written by a benchmark author who builds nothing else, never copy a dev task's combination of command, event kind and trap, and are rotated from a sealed reserve after a comparison changes prompts or defaults. **Isolation (owner, January 1, 2027):** each benchmark run starts without earlier worktrees, answers or Cursor session state.

### 11.6 Statistics & quota-calibrated sizing (Decision)
- Change one major variable at a time (models with workflow fixed; workflow/pack with models fixed). Pin explicit model slugs; never use `auto` or `*-fast` in comparisons.
- **Calibrate size to quota before scaling:**
  1. Measure actual `% quota per bead` and first-pass failure variance on a small Phase 1b batch (5–10 real beads).
  2. A two-arm comparison uses at least 12 scored held-out tasks × 2 runs, after an A/A check on the same set. Sets of 5–10 tasks are for calibration and pipeline checks only: five pairs cannot separate two profiles even at 5–0 (owner, January 1, 2027).
  3. Allow at most one extension, with its trigger and final threshold registered before launch. Report paired per-task wins, losses, and ties alongside coarse quota impact.
  4. A tie does not show equivalence. "Cheaper and no worse" needs an owner decision or a much larger sample.
  5. **Quota cap per experiment (owner, January 1, 2027):** 40 points of Cursor's own monthly pool and 10 points of the third-party pool. Revisit after the calibration run measures cost per task.
- **Observational path (free):** Weekly read-only digest summarizing manifests/logs by tier, stage, and profile. Reserve controlled experiments for questions observational logs cannot settle.

## 12. Migration from the existing workflow

Move orchestration into Gas City formulas and deterministic scripts; never nest CE's `/lfg` inside disposable workers. Preserve the worker brief's engineering discipline (minus test authoring for implementers), blocker format, findings schema, specificity guard, and verdict rules. Main additions over the existing workflow: separate test author with mechanical red check; per-bead worktrees; plan-driven `Files` scope enforcement; external held-out oracle; deterministic manifests; external PR prep without merging.

## 13. Phases and exit gates

**Phase 0 — Discovery: done** (§2). Remaining unknowns are tracked in §14.

**Phase 1a — Single-bead loop & safety (done).**
- Offline `gates`, `isolation`, `catalog`, `restart` rehearsals; 3 legacy live passing pilot runs (`whitespace`, `help`, `quiet`); `pilot-run wait`; reviewed `command`-layout `cursor-guard` + `gc formula cook` and lifecycle rehearsals; real interactive invalid-model exit probe; documented `gc session suspend` and abandoned-`inflight` recovery.
- [Option C](docs/evidence/2026-12-08-option-c/README.md) and the [versioned profile](docs/evidence/2026-12-08-pilot-profile/README.md) passed the live `help` pilot `run-w91FG31z` (`ff-cq3`) on fresh volumes. Both deterministic gates passed and `pilot-run wait` and `review` accepted the result. This establishes the configured profile and accepted artifacts, not independent server model or billing attribution.

**Phase 1b — Planner, multi-bead batch, external PR queue (done, December 30, 2026).**
- **Build only:** planner (decomposing spec into ordered beads + context packs + `Files`); deterministic risk classifier (§7); generalized `Files` scope gate; per-bead attempt and worker wall-time caps with the same-contract stop (§9); written escalation policy (§9); gate canaries for critical contracts (§8); external held-out oracle runner (outside worker container); external integration queue & PR publisher (credentials outside worker container) with the secret scan (§10); minimal replay (`--from-test-commit`) + compare script. The approved Haiku profile may be built alongside, without delaying this list. **Do not add:** any other provider, paid service, reviewer swarm, dashboard, or auto-merge.
- **Exit gates:**
  1. Pilot batch of ~5–10 non-trivial beads on a chosen target workload, with tests authored before implementation, all gates enforced mechanically, and external oracle unreachable from the worker container.
  2. Factory stops at an open PR prepared outside the worker container and never merges to `main`.
  3. Measured `% quota per bead` and baseline failure variance recorded from the batch (plus small A/A check). One complete batch on either approved profile satisfies this, in that provider's own quota units. Never pool results from two profiles. The Catalog failure variance is provisional, since it comes from one dependent chain.
  4. Second profile (§4.4) written on paper and validated against the profile schema.
  5. Each gate passes its control, fails each critical-contract canary with the expected reason, and fails closed when it inspects nothing (§8).

- **Result:** the exit gates are met for the batch path. The old single-bead gate, which a batch does not use, still has known holes (gate 5).

  | Gate | Result | Evidence |
  | --- | --- | --- |
  | 1. Pilot batch | Met. `run-cUl6bVFV`: five beads, tests first, 24 of 24 oracle cases. The oracle suite never enters the container | [Live batches](docs/evidence/2026-12-29-phase-1b-live-batches.md) |
  | 2. Stops at an open PR | Met. [gascity-catalog-pilot #1](https://github.com/mikkel250/gascity-catalog-pilot/pull/1), opened by the host publisher; `main` unchanged | [Live batches](docs/evidence/2026-12-29-phase-1b-live-batches.md) |
  | 3. Quota and variance | Met, provisionally. About 0.03% of Cursor's third-party pool per bead on `luna-pilot-v1`. A repeat of the same plan passed every gate but failed 1 of 24 oracle cases | [Quota](docs/evidence/2026-12-29-phase-1b-live-batches.md#quota) |
  | 4. Second profile on paper | Met. Rechecked against schema 2 | [Paper profile](docs/plans/phase-1b-paper-profile.md) |
  | 5. Gate canaries | Met for the gates a batch uses, which have no open case. **Not met for the single-bead `check-red` and `check-green`:** 14 known false passes stay open there, including a test that skips after red and a run that executes no test, so a single-bead pilot is only a smoke test of an installation. Five more open cases are in the batch rehearsal (4) and the secret scan (1) | [Installed image](docs/evidence/2026-12-29-phase-1b-live-batches.md#factory), [open cases](docs/evidence/2026-12-23-gate-canaries.md) |

  Every build-only item is built, and the live planner's own plan passed a batch (`run-vG1TiUCz`). Two weaknesses go into Phase 2: worker tests can miss a requirement that every gate then misses too, as the repeat run showed, and no gate can tell an impossible test from a good one.

**Phase 2 — Reviewer & first controlled comparisons.**
- **Scope limit (owner, December 25, 2026), Phases 2 and 3:** run only comparisons that can change a default. The five-task start was replaced on January 1, 2027 by the sizing in §11.6, after a bead on Luna measured about 0.03 points.
- Add one read-only `composer-2.5` reviewer (`--print --output-format stream-json` + timeout, isolated container). Run quota-calibrated shadow/paired comparisons one variable at a time on the held-out set against the external oracle. Optionally evaluate CodeRabbit's free tier on factory PRs. Run the cross-family reviewer comparison and bounded rechecks (§10), extend canaries to every check and add the broader security scans, and measure mutation survival on accepted beads (§11.4). Add a scheduled CI job that builds the factory image and runs the no-model rehearsals (`gates`, `isolation`, `catalog`) and canary suites. Start weekly observational digest.
- **Exit gate:** Written comparison report separating artifact quality from downstream oracle outcomes + owner-reviewed decision on defaults.

**Phase 3 — Architecture comparisons & operating profiles.**
- Compare Superpowers vs. one defined CE capability variant (e.g., CE review) holding model, tasks, base commits, and gates constant. Add at least one alternate selectable profile without changing core orchestration.

**Phase 4 — Hardening & measured autonomy.**
- Circuit breaker, daily cap, daily digest, bounded recovery. Per-worker OS sandboxing and a per-bead attempt-budget classifier are out of scope unless untrusted repos or inputs are admitted. Merging is covered by §4.1 item 7.

## 14. Open verification checklist

*(Resolved items—local `builtin:cursor`, `pi` built-in preset, live model slugs/effort encoding, `ai-code-tracking.db`, interactive invalid-model exit, `--print` timeout quirk, and `gc` bead store fields—are now recorded in §2.)*

- [ ] What happens to explicit slugs (e.g., `composer-2.5`) when monthly pools reach 100% (`gpt-6-luna-medium` kept working with Cursor's own pool at 100% and the third-party pool at 99.8%), and does interactive `cursor-agent -f --trust` exit non-zero or stay open on a **mid-session** quota/429 error?
- [ ] Which usage pool (first-party vs. third-party) does each comparison candidate (`grok-4.7-*`, `gpt-5.6-sol-*`, `claude-sonnet-5-*`) draw from?
- [ ] Does `gc` support dynamic per-bead `work_dir` (instead of shared `/factory/pilot-seats/*`) or worker wall-time caps natively in GC 1.5.1?
- [ ] Does `pilot-run wait` preserve fresh event delivery and cursor continuity across event-store rotation/restart?
- [ ] Which models do review sub-agents use in headless mode (when Phase 2/3 multi-persona review is tested)?
- [ ] CodeRabbit free-tier limits, rate-limit signals, and comment retrieval on **factory-produced PRs** (Phase 2).
- [ ] How precise and how delayed the usage snapshots are.
- [ ] Whether workers can use web lookup.
- [ ] Which Cursor files must be cleared to remove session history while keeping the login.
- [ ] Whether `--print` sessions share the interactive pool.
- [x] Phase 1b multi-bead batch target: the Catalog CLI ([spec](infra/planner/specs/catalog-batch-v1.md)), on `mikkel250/gascity-catalog-pilot`.

## 15. Host setup rules

Invariants live in §4.1. The owner-selected host session supervises the work. `AGENTS.md` governs host models, delegation and frontier consults. These are process rules:
- Do not add providers, API keys, subscriptions, or paid overages without owner approval.
- Keep `composer-2.5` as baseline across all factory LLM roles, with `haiku-pilot-v1` as the approved second profile; never use `*-fast` or floating aliases; never silently substitute models on error.
- Start with Superpowers only; do not activate CE as a launch dependency or run `/lfg` inside workers.
- Keep model routing, caps, and concurrency in versioned profiles—never hardcoded into scripts or prompts.
- Do not create backlog automatically; workers/reviewers propose, planner decides.
- Inspect actual config and evidence before acting; keep `FACTORY_SETUP.md`, `PILOT_RUNBOOK.md`, and this charter synchronized.
- Consult the frontier reviewer (`AGENTS.md`) on design forks for high-leverage factory contracts (Formula v2 DAGs, `[steps.check]` gates, pinned Superpowers prompt contracts, profile/planner schemas). PRs that change gate contracts get one independent review per `AGENTS.md`.
- Never read hidden oracle contents; pass/fail only.
- At the start of each goal, check [parallel work lanes](docs/plans/parallel-lanes.md). When two or more lanes are open, launch them as worktree-isolated subagents under that document's rules without asking; the owner prefers subagents to separate sessions. Keep live factory work, quota measurement and the publisher identity serial.

## 16. References

- Gas City guides: `https://docs.gascity.com/guides`
- Compound Engineering plugin (Phase 3+ candidates only): `https://github.com/EveryInc/compound-engineering-plugin`
- Cursor usage limits: `https://cursor.com/help/models-and-usage/usage-limits`
- Repo records: `FACTORY_SETUP.md` (verified checkpoints), `PILOT_RUNBOOK.md` (operating procedures), `AGENTS.md` (operator policy)

## Suggested opening message for the host session

> Read `AGENTS.md` and this charter. Treat §2 as the verified baseline; don't re-run broad discovery or invent unsupported Gas City 1.5.1 features. Work through §2.6 and then Phase 1b on your own until the goal is met or you hit a hard stop in `AGENTS.md`. Snapshot before destructive volume changes, stay within included allowance, open a PR for each change, follow the procedure in [AGENTS.md](AGENTS.md#git-and-pull-requests) for ordinary PRs, ask the owner before merging any owner-merge PR, and report once at the end.
