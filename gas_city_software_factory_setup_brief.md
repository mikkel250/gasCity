# Gas City Software Factory — Charter

**Version:** 0.6 · **Date:** December 7, 2026 · **Host setup:** Composer 2.5 session, GPT 6.2 Sol (High) default delegate, focused Astra escalation per `AGENTS.md` · **Status log:** `FACTORY_SETUP.md` · **Runbook:** `PILOT_RUNBOOK.md`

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
1. **Discover first.** Inspect `FACTORY_SETUP.md`, `PILOT_RUNBOOK.md`, installed CLI help, actual live config, and the pilot repo before writing code or configuration. Do not repeat broad discovery already verified in §2.
2. **Report what is real.** Separate verified facts, assumptions, unsupported features, and workarounds. Cite exact files, commands, or help output.
3. **Propose before committing.** Give a concise recommended design for the next slice, meaningful alternatives, and only the owner decisions genuinely needed. Prefer the simplest working option.
4. **Implement in small slices.** Run each slice, inspect artifacts and logs, and report what worked, what failed, and what remains unverified before expanding.
5. **Keep documents current.** When reality contradicts a proposed mechanism, update the charter: preserve the goal, record the verified choice, and log status in `FACTORY_SETUP.md`.

**Checkpoint report:** (a) what was inspected and verified, (b) recommended next step, (c) alternatives and trade-offs, (d) owner decisions or approvals needed, (e) evidence that will show the step is complete.

**Technical guidance & model guardrails for the Composer host session and its delegates**
- **Do not invent Gas City 1.5.1 features.** Check `--help` and §2 before designing. In particular, GC 1.5.1 has **no** native stage-N replay command, **no** separate Cursor `--effort` flag, **no** built-in per-call token telemetry for interactive `builtin:cursor` sessions, and `gc suspend` alone does **not** terminate an already-running pinned session.
- **Prefer native Gas City capabilities.** Use small deterministic scripts for mechanical gaps. Do not build parallel orchestration or bespoke experiment platforms.
- **Never weaken safeguards silently.** If a verified limitation conflicts with an invariant or desired outcome, stop and propose options rather than pretending an approximation is complete.
- **Protect live state.** Never reset `city-data` / `city-home` volumes, reinitialize the city, overwrite credentials, or point destructive tests at the live container.
- **Ask before:** adding a provider, API key, subscription, or paid dependency; changing billing; spending outside the included allowance; changing repository permissions, merge behavior, or any invariant in §4.1.
- **Spend rule:** Spend included quota productively when it speeds up the build or buys a real decision; avoid unnecessary or uncalibrated spend. Default to no-model rehearsals for mechanics. Every real model run must state the decision it informs, expected usage, and stay within included allowance.
- **Setup-assistant leverage split (host operator only — not factory workers):** Pin **Composer 2.5** as the Pi session model; delegate substantive work to **GPT 6.2 Sol (High)** by default with **rich handoffs** (full goal, boundaries, files, verification, and relevant thread context)—not minimal prompts to save session tokens, since included Composer usage is effectively unlimited for host planning. Reserve a focused **Astra** (`high` default; `medium` for lighter checks, `xhigh` for dense DAG/lifecycle edge cases—never `max`) pass for high-leverage factory contracts and 2-strike escalation (triggers, thinking bounds, and logging are authoritative in `AGENTS.md`). This never alters factory worker profiles or factory spend rules.

**Decision hierarchy:** (1) the owner's current instruction; (2) invariants (§4.1), Decisions, and Initial defaults, read in light of the owner's goals; (3) verified capabilities and limits of the installed environment (§2); (4) Proposed approaches, Experiments, and notes, which are not binding.

## 2. Current verified state and installed contracts

*Full verification history and commands: `FACTORY_SETUP.md` and `PILOT_RUNBOOK.md`.*

### 2.1 Verified environment & live city
- **Runtime:** `first-factory` in Docker Compose (`compose.yaml`, project `gascity-factory`) on Linux ARM64. Gas City **1.5.1**, Beads **1.3.2**, Dolt **2.6.0**, Go **1.27.3**, Cursor CLI **2026.11.11-043ef28**.
- **Pilot rig:** Dependency-free Go CLI (`pilot/`, rig `pilot`, prefix `plt`, branch `main`), local-only, no Git remote or publishing credentials.
- **Live config notes:** `city.toml` sets `max_active_sessions = 2` (1 deterministic Formula v2 control dispatcher + 1 sequential model seat), `base = "builtin:cursor"`, `option_defaults = { model = "composer-2.5" }`, and `orders.skip = ["mol-dog-stale-db"]`. Live `/factory/city/city.toml` also carries `ready_delay_ms = 0` and `[[rigs]]` (differs from image seed `city/city.toml`). Stock `dog` and `cursor` pack agents remain defined in resolved config. The prior `cursor-smoke` session (`composer-check` / `ff-wisp-bvk8`) was already closed by the package preflight; no active or sleeping sessions remained at the suspended install.
- **Billing (Dec 6, external dashboard — not inspectable in container):** on-demand usage off; pre-smoke snapshot 0% first-party, 7% third-party.
- **Repo-side CodeRabbit:** `.coderabbit.yaml` is committed and enabled (Free tier, `auto_review: true`) for reviewing this **setup repository** itself. This is separate from Phase 2 factory-worker review (§10).

### 2.2 Verified CLI, provider & telemetry contracts
- **Local CLI execution:** `builtin:cursor` uses the **local** CLI interactively (`cursor-agent -f --trust --model composer-2.5`), not Cursor Cloud Agents and not `--print --output-format stream-json`. The live provider now routes that invocation through `cursor-guard`; its other resolved fields were verified unchanged. (`pi` is also a built-in GC 1.5.1 provider, not enabled or authorized for factory workers.)
- **Model slugs & effort:** Cursor CLI encodes effort as **explicit model slugs** (`-low`, `-medium`, `-high`, `-xhigh`, `-max`), not a separate `--effort` flag. Verified live account roster includes `composer-2.5` (no effort variants; `composer-2.5-fast` is banned), `grok-4.7-{low,medium,high,xhigh}`, `gpt-5.6-sol-{high,xhigh}`, `claude-sonnet-5-thinking-{high,xhigh}`, and `claude-opus-5-5-{low,medium,high,xhigh,max}`.
- **Interactive vs. `--print` telemetry:**
  - `gc analyze reliability` reports `missing_model: 28/28` for interactive worker sessions, and interactive `.jsonl` transcripts omit token counts (`store.db` blobs are encrypted).
  - **Available for free on disk:** `/home/factory/.cursor/ai-tracking/ai-code-tracking.db` (`ai_code_hashes`) records CLI-side `model`, `conversationId`, `fileName`, and `timestamp` for edit-producing sessions—verified across all 6 worker sessions of the 3 live runs (`model = "composer-2.5"`). This is CLI-reported (not server billing) and does not cover read-only roles.
  - **One-shot `--print --output-format stream-json`** returns CLI-reported model and token usage (verified on the shadow review of `326331e`), **but timed out** (`15s`–`21s`) on an invalid model slug instead of failing fast. Every `--print` invocation must therefore run under an explicit timeout.
- **Pinned skills:** Two Superpowers skills (`test-driven-development`, `verification-before-completion`) are extracted from a checksum-verified commit into `/opt/factory/pilot-workflow/skills/` and read via worker prompt instructions (verified in live `gc session logs`).

### 2.3 Verified pilot runs & rehearsals
- **Live passing runs (3/3 passed on attempt 1, `main` unchanged):**
  - `run-Sf0oHzTS` / `ff-s9y` (`catalog-whitespace`, earlier base/gate revision).
  - `run-oF5PgGek` / `ff-7xb` (`catalog-cli` `help`, frozen seed `2aff2b21...`).
  - `run-F0EVhmfk` / `ff-w2y` (`catalog-cli` `quiet`, frozen seed `2aff2b21...`).
- **Operator wait helper:** `pilot-run wait RUN_ID --timeout DURATION` is implemented and installed in the running container (82 unit assertions passed; fresh event arrival and cursor continuity across event-store rotation remain unverified).
- **No-model rehearsals passed:** `gates` (5 cases), `isolation` (unauthorized test edit, non-test out-of-scope file, clean successor retaining failed residue, `main` unchanged), `catalog` (3 tasks + 2 oracle rejections), and `restart` (claimed-stage restart recovery).

### 2.4 Provider-error stopping: installed while suspended; dispatch not released
- **Observed bug:** Unguarded `probe-provider-error.sh quota` saw two automatic `composer-2.5` CLI starts ~31s apart from one workflow launch while pending. Formula `max_attempts = 1` does **not** cap provider startup retries.
- **Root cause of slung-root recovery failure:** `pilot-run launch` used `gc sling pilot-test-author <formula>`, which sets `gc.routed_to = "pilot-test-author"` on the **workflow root**. After restart, the controller reopened the unassigned root, and the test author's post-close drain call claimed it.
- **Mechanics verified offline before installation:**
  - Provider `[providers.cursor] command = "/opt/factory/pilot-workflow/cursor-guard"` (avoids global PATH shadowing; operator `cursor-agent status/login/models` stay untouched) + `gc formula cook` (`infra/experimental/pilot-run-native-cook.patch`, leaves keep explicit routes while root has no worker route).
  - **Passed offline suites:** `cursor-guard-unit.sh` (30 exit assertions), `native-cook-unit.sh`, `rehearse-cursor-guard.sh` (`quota`, `rate-limit`, `model-unavailable`, `fresh`, `help`, `quiet`), and `rehearse-worker-lifecycle.sh` (`lifecycle`, `settled`, `held-wake`, `rollback-only`).
  - **Verified stop semantics:** `gc suspend` inhibits new starts only and does **not** kill an already-running pinned session (`city-pause-only.log` negative control). Native `gc session suspend <id>` terminated the full 4-process tree (`wrapper`, `cli`, `child`, `grandchild`) within `1s–35s`.
  - **Real interactive CLI probe (0 quota):** `cursor-agent -f --trust --model nonexistent-model-xyz-probe` (with and without prompt arg) exited cleanly with code `1` in `1.77s–3.10s`, proving `cursor-guard`'s exit-code latch catches real interactive model-unavailable startup failures. *Remaining limit:* mid-session quota/429 behavior once a session is already running is unverified until encountered.
- **Release boundary:** [independent review](docs/evidence/2026-12-07-worker-guard/review.md) accepted the `command` + `formula cook` candidate for rollout preparation. The [exact-scope installation](docs/evidence/2026-12-08-worker-guard-package/suspended-installation.md) was approved and verified while suspended on December 8. It preserved the live gate, template, volumes and completed run; no model was invoked. The runbook covers `gc session suspend`, abandoned `inflight`, and rollback. Dispatch release still requires separate approval.

### 2.5 Not yet built or verified
- Planner, deterministic risk classifier, context packs, multi-bead batch, versioned profile file (currently hardcoded literals in `pilot-run`), stage-N replay, compare script, external held-out oracle runner, external PR publisher/integration queue, Phase 2 reviewer, and real mid-session quota-exhaustion behavior.

### 2.6 Proposed next action
1. Keep the installed city suspended until the owner separately approves dispatch release. Use the [exact image-pair procedure](docs/evidence/2026-12-08-worker-guard-package/exact-rollout.md) for authorized recreation or rollback; do not use the source-built image or the prior image alone.
2. Option C hardening (§4.1) and the [versioned Composer baseline profile](docs/evidence/2026-12-08-pilot-profile/README.md) are verified offline, not installed. Any installation requires a separate reviewed migration and approval. The [offline attribution report](PILOT_RUNBOOK.md#cursor-model-attribution-offline) keeps Cursor CLI edit evidence separate from the prepare-time manifest.
3. Begin Phase 1b (§13).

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
- **Inside the worker container (accident-resistant mechanical checks):** the pilot runs tests on clean Git exports and uses pinned skills. The installed city still uses `/opt/factory/pilot-workflow/skills/` and volume-backed gate wrappers. The [offline Option C candidate](docs/evidence/2026-12-08-option-c/README.md) moves skills to `/opt/factory/skills/`, invokes root-owned gate wrappers from a protected local pack, and verifies the pre-launch `main` and `config_sha256` at completion.
- **Hostile-code / multi-tenant OS sandboxing** (per-worker container/UID isolation, protecting Cursor `auth.json` from untrusted third-party inputs/issues) is **Future (Phase 4 / optional)** and only required if untrusted external repos or inputs are admitted.

**Invariants:**
1. **GC owns orchestration; mechanical gates are authoritative.** Queueing, dispatch, scope checks, test execution, and gate verdicts are deterministic. *(Phase 1a note: pilot workers currently run `git commit` and `gc bd update/close` via prompt; move mechanical commit/status bookkeeping into deterministic runner hooks as Phase 1b matures.)*
2. **Workers are disposable and isolated per bead.** One bead, fresh session (`wake_mode = "fresh"`), own worktree/branch, no conversational history. Failed beads' commits and dirty residue never reach a later bead.
3. **Tests are a separate artifact written before implementation.** Workers may read tests but must not edit tests, the approved spec, the plan file, or factory configuration. In-container gates enforce test/scope immutability on commits. Post-run verification that `config_sha256` and `main` are unchanged is an offline-verified Phase 1a exit gate (§13); it is not installed live.
4. **Deterministic gates are mandatory.** The runner's recorded gate artifacts are authoritative, never worker self-report.
5. **Changed files must stay within the plan's declared `Files`.** *(Phase 1a hardcodes `main_test.go`/`main.go`; Phase 1b generalizes this to plan-declared `Files`.)*
6. **Only the planner creates work beads.** Workers and reviewers propose; the planner decides and deduplicates.
7. **The factory stops at an open PR.** No merge or push to `main`, no auto-merge. PR publishing runs outside the worker container so workers never hold push credentials. Low-risk auto-merge is Future and requires explicit owner approval of a documented policy based on measured escape/revert rates.
8. **Human review before merge** for the never-low list (§10) and any change to the factory's own verification, permissions, or merge mechanisms.
9. **Hidden/held-out oracles live outside the worker container.** Workers must never have filesystem access to evaluation holdout tests.
10. **No unapproved spend, provider, key, or subscription.** No silent model, harness, or skill-pack substitution. No model tier-up or fallback on quota, rate-limit, or unavailable-model errors. No `*-fast` or floating aliases.
11. **Every run must record its profile name and config hash** read from versioned profile configuration (never hardcoded literals), with verification required at both launch and completion. Versioned profiles and completion verification are Phase 1a exit gates (§13).

### 4.2 Profile axes

A profile is a versioned configuration file (e.g., `profiles/composer-pilot-v1.json`). The profile digest covers its exact bytes; the run's aggregate `config_sha256` also covers the protected pilot inputs, including prompts/briefs, formulas, gates, and pinned skills. Profile axes:
- per-role `{harness, model}` (for Cursor, effort is expressed in the pinned model slug; add an explicit `effort` field only for harnesses that accept one separately)
- stage implementation / method pack
- review stages, count, personas, depth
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
- 1 worker seat (`max_active_sessions = 2` with dispatcher). Phase 1a pilot formulas use `max_attempts = 1`; confirm Phase 1b per-bead attempt cap (target: up to 3) and worker wall-time cap before unattended batches.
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
| Attempts / escalation | Up to 3 attempts, no escalation | More attempts, escalate to stronger explicit slug on repeated failure |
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
- **Context pack (the bead is the worker's world):** relevant files, interfaces, test locations, constraints, dependencies, expected behavior, and implementation notes.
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
| Integration queue / Publisher | Rebase/integrate, run integration checks, open/update PR **outside worker container** | Deterministic; never merges |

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
2. **Red check:** baseline suite is green without the new tests; with them, the new tests fail (compiled-language symbol errors defined per language) and nothing else regresses.
3. **Green check (in-container):** tests pass on a clean export of the implementation commit; no test file was modified (diff/hash check); no new `skip`/`xfail`/`only` markers; changed files stay strictly within declared `Files`. Post-run verification that `main` and `config_sha256` remain unchanged passed offline (§13) and is not installed live.
4. **Held-out oracle (external):** runs **outside the worker container** against the candidate commit SHA for benchmark/comparison evaluation (Invariant 9).

**Per-bead sequence**
1. Create fresh worktrees from the agreed base revision. Run test author → red check.
2. Fast-forward the implementation worktree to the accepted test commit. Start worker with only the bead and its context pack.
3. Commit the implementation in its worktree. Run the green gate (lint, typecheck, bead tests and full suite as applicable) on a clean export of that commit; verify scope and test immutability.
4. Only after all required gates pass, queue that exact commit for integration. On exhaustion of attempt cap, retain failed worktree for diagnosis (never merge/reuse) and mark the bead and dependents blocked.

**Integration conflicts.** Schedule beads with overlapping `Files` serially. If independently passing beads conflict at integration, the planner decides whether to create an integration bead.

## 9. Failure handling and limits

- **Quality failure:** retry within the profile's attempt cap using gate output and error class. Never mutate tests or expand scope. After the cap, mark blocked and state what decision or information is needed.
- **Quota, rate-limit, unavailable model:** never tier up or switch providers. Back off/hold via deterministic guard + native `gc suspend`, require explicit incident acknowledgement and separate `gc resume`. Real mid-session quota/429 behavior remains to be verified when encountered.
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

**Never-low list (human review required before merge):** auth/sessions; security-sensitive behavior/headers; rate limiting; secrets/env config; database schema/migrations; major dependency upgrades; deployment/CI/infra changes; multi-area large changes; any change to factory verification, permissions, or merge mechanisms.

**Findings format.** Severity P0–P3; confidence 50/75/100; verbatim evidence from diff/tests/plan; `fix_complexity`; `specific_fix`. Drop findings without evidence; raise Routine findings lacking a specific fix to Complex; request changes on any P0 regardless of confidence, or on a P1 with confidence ≥75%. Planner deduplicates and creates bounded fix beads.

**PRs & integration queue (deterministic, outside worker container).** Collect passing bead commits, integrate onto a branch, run integration checks, and push/open/update one PR per plan (preserving bead-to-commit traceability) using host-side or publisher-only credentials—never inside the worker container, never merging to `main`.

**CodeRabbit clarification.** `.coderabbit.yaml` is active (Free tier, `auto_review: true`) for reviewing this **setup repository** itself. Using CodeRabbit's free tier on **factory-produced PRs** remains an optional Phase 2 shadow arm: verify rate-limit/comment behavior first, poll deterministically, and never treat a green status check alone as a completed review.

## 11. Experimentation and measurement

### 11.1 Principles (Decision)
Comparison is a core requirement, kept lightweight. No bespoke dashboard, A/B service, or analytics platform in Phases 1–2. Design backward from the next concrete decision the owner wants to make, and record the experiment's intent and decision criterion before launching.

### 11.2 Substrate (five lightweight primitives)
1. **Versioned profile file + hash** (§4.2).
2. **Run manifest** (§11.3), reading profile/config dynamically rather than hardcoding literals.
3. **Lightweight stage lineage** (§5): GC bead IDs + Git SHAs + gate JSON (`run_id`, `config_sha256`, `parent_commit`, `commit`).
4. **Minimal replay (deterministic script, not native GC):** GC 1.5.1 has no native stage-N replay. Support worker replay via `pilot-run prepare --from-test-commit <sha>` with a single-step implement formula, and reviewer replay via static diff packets (`FACTORY_SETUP.md`).
5. **Compare script:** A small `jq`/Python script producing a paired per-task table across two profiles on the same tasks and base commit.

### 11.3 Run manifest & telemetry (Decision — Option B hybrid)
- **Identity/config:** `run_id`, `workflow_id`, plan/bead IDs, `profile`, `config_sha256`, tool/CLI/skill versions, base commit, task/spec version, external oracle version.
- **Per stage/call:** role, requested explicit model slug, attempt, timestamps/wall time, outcome, plus:
  - **Interactive editing workers:** the offline companion `model-attribution.json` records unambiguous CLI-reported `model` and `conversationId` from `ai-code-tracking.db` (`ai_code_hashes`) as `cli_tracked` for a worktree and time window, not as proof of a worker session or a server-billed model. Keep `manifest.json` unchanged. Mark token usage `unavailable_interactive` and record periodic account-level % pool snapshots for coarse quota sizing.
  - **One-shot `--print --output-format stream-json` stages (e.g., reviewer):** record CLI-reported model and token usage directly from the JSON stream.
- **Results:** gate outcomes & failure category, changed files & scope result, deterministic tier/flags, external oracle pass/fail, findings & triage, final outcome, human PR decision, and post-merge reverts/escapes traced to originating bead.

### 11.4 Evaluation & scorecard
Track **correctness** (gates, external oracle, seeded faults, escaped defects), **reliability** (first-pass success, attempts, blocked outcomes), **efficiency** (wall time, quota/usage), **review value** (severity-weighted unique real catches per unit cost/time), and **hygiene** (scope, test immutability, unchanged `main`). Never trade correctness or safety for speed or cost. Primary evaluation is always downstream end-to-end outcome against the external oracle; artifact scoring is diagnostic only.

### 11.5 Task set & external oracle
Build a small benchmark on a real/non-trivial workload (tasks hard enough to actually fail sometimes—avoid 100%-passing toy ceiling effects). Split into a **dev set** (used while tuning the factory) and a **held-out set** (used only for comparisons). Keep held-out oracles **outside the worker container** (Invariant 9); setup assistants see pass/fail only.

### 11.6 Statistics & quota-calibrated sizing (Decision)
- Change one major variable at a time (models with workflow fixed; workflow/pack with models fixed). Pin explicit model slugs; never use `auto` or `*-fast` in comparisons.
- **Calibrate size to quota before scaling:**
  1. Measure actual `% quota per bead` and first-pass failure variance on a small Phase 1b batch (5–10 real beads).
  2. Start controlled comparisons small (e.g., 5–10 paired non-trivial tasks × 1–2 reps, plus a small A/A sanity check to establish baseline noise).
  3. Add repetitions **only** when paired results are ambiguous and the decision justifies the extra quota. Report paired per-task wins, losses, and ties alongside coarse quota impact.
- **Observational path (free):** Weekly read-only digest summarizing manifests/logs by tier, stage, and profile. Reserve controlled experiments for questions observational logs cannot settle.

## 12. Migration from the existing workflow

Move orchestration into Gas City formulas and deterministic scripts; never nest CE's `/lfg` inside disposable workers. Preserve the worker brief's engineering discipline (minus test authoring for implementers), blocker format, findings schema, specificity guard, and verdict rules. Main additions over the existing workflow: separate test author with mechanical red check; per-bead worktrees; plan-driven `Files` scope enforcement; external held-out oracle; deterministic manifests; external PR prep without merging.

## 13. Phases and exit gates

**Phase 0 — Discovery: done** (§2). Remaining unknowns are tracked in §14.

**Phase 1a — Single-bead loop & safety (near done).**
- **Done:** offline `gates`, `isolation`, `catalog`, `restart` rehearsals; 3 live passing pilot runs (`whitespace`, `help`, `quiet`); `pilot-run wait`; reviewed `command`-layout `cursor-guard` + `gc formula cook` and lifecycle rehearsals; real interactive invalid-model exit probe; [backed-up live install while suspended](docs/evidence/2026-12-08-worker-guard-package/suspended-installation.md) with documented `gc session suspend` and abandoned-`inflight` recovery. Dispatch was not released.
- **Remaining exit gates:**
  1. Option C in-container hardening: [implemented and verified offline](docs/evidence/2026-12-08-option-c/README.md) on disposable volumes. A separate approved migration/install is still required; dispatch remains suspended.
  2. Versioned profile: [implemented and verified offline](docs/evidence/2026-12-08-pilot-profile/README.md). The derivative is not installed. The [host-side companion report](PILOT_RUNBOOK.md#cursor-model-attribution-offline) passed synthetic tests and a metadata-only snapshot of legacy run `run-F0EVhmfk` (`ff-w2y`): 6 edit records in `tests/` and 31 in `implementation/` reported `composer-2.5`. The legacy gate binding, worker session identity, server-served model, and billing attribution remain unverified by the report.

**Phase 1b — Planner, multi-bead batch, external PR queue.**
- **Build only:** planner (decomposing spec into ordered beads + context packs + `Files`); deterministic risk classifier (§7); generalized `Files` scope gate; per-bead attempt and worker wall-time caps; external held-out oracle runner (outside worker container); external integration queue & PR publisher (credentials outside worker container); minimal replay (`--from-test-commit`) + compare script. **Do not add:** second provider, paid service, reviewer swarm, dashboard, or auto-merge.
- **Exit gates:**
  1. Pilot batch of ~5–10 non-trivial beads on a chosen target workload, with tests authored before implementation, all gates enforced mechanically, and external oracle unreachable from the worker container.
  2. Factory stops at an open PR prepared outside the worker container and never merges to `main`.
  3. Measured `% quota per bead` and baseline failure variance recorded from the batch (plus small A/A check).
  4. Second profile (§4.4) written on paper and validated against the profile schema.

**Phase 2 — Reviewer & first controlled comparisons.**
- Add one read-only `composer-2.5` reviewer (`--print --output-format stream-json` + timeout, isolated container). Run quota-calibrated shadow/paired comparisons one variable at a time on the held-out set against the external oracle. Optionally evaluate CodeRabbit's free tier on factory PRs. Start weekly observational digest.
- **Exit gate:** Written comparison report separating artifact quality from downstream oracle outcomes + owner-reviewed decision on defaults.

**Phase 3 — Architecture comparisons & operating profiles.**
- Compare Superpowers vs. one defined CE capability variant (e.g., CE review) holding model, tasks, base commits, and gates constant. Add at least one alternate selectable profile without changing core orchestration.

**Phase 4 — Hardening & measured autonomy.**
- Circuit breaker, daily cap, daily digest, bounded recovery, optional per-worker OS sandboxing if untrusted repos/inputs are introduced. Re-evaluate low-risk auto-merge only with explicit owner approval of a documented policy.

## 14. Open verification checklist

*(Resolved items—local `builtin:cursor`, `pi` built-in preset, live model slugs/effort encoding, `ai-code-tracking.db`, interactive invalid-model exit, `--print` timeout quirk, and `gc` bead store fields—are now recorded in §2.)*

- [ ] What happens to explicit slugs (e.g., `composer-2.5`) when monthly pools reach 100%, and does interactive `cursor-agent -f --trust` exit non-zero or stay open on a **mid-session** quota/429 error?
- [ ] Which usage pool (first-party vs. third-party) does each comparison candidate (`grok-4.7-*`, `gpt-5.6-sol-*`, `claude-sonnet-5-*`) draw from?
- [ ] Does `gc` support dynamic per-bead `work_dir` (instead of shared `/factory/pilot-seats/*`) or worker wall-time caps natively in GC 1.5.1?
- [ ] Does `pilot-run wait` preserve fresh event delivery and cursor continuity across event-store rotation/restart?
- [ ] Which models do review sub-agents use in headless mode (when Phase 2/3 multi-persona review is tested)?
- [ ] CodeRabbit free-tier limits, rate-limit signals, and comment retrieval on **factory-produced PRs** (Phase 2).
- [ ] Which non-trivial repository / task type will be the Phase 1b multi-bead batch target?

## 15. Host setup rules: Composer 2.5 session, Sol (High) delegate, focused Astra escalation

Invariants live in §4.1. The Composer 2.5 session supervises the work, GPT 6.2 Sol (High) is the default delegate, and `AGENTS.md` governs focused Astra escalation. These are process rules:
- Do not add providers, API keys, subscriptions, or paid overages without owner approval.
- Keep `composer-2.5` as baseline across all factory LLM roles; never use `*-fast` or floating aliases; never silently substitute models on error.
- Start with Superpowers only; do not activate CE as a launch dependency or run `/lfg` inside workers.
- Keep model routing, caps, and concurrency in versioned profiles—never hardcoded into scripts or prompts.
- Do not create backlog automatically; workers/reviewers propose, planner decides.
- Inspect actual config and evidence before acting; propose before consequential mutations or live installs; keep `FACTORY_SETUP.md`, `PILOT_RUNBOOK.md`, and this charter synchronized.
- Give high-leverage factory contracts (Formula v2 DAGs, `[steps.check]` gates, stop/lifecycle guards, pinned Superpowers prompt contracts, and profile/planner schemas) a focused Astra (`high`/`xhigh`, never `max`) design or hardening review pass before treating them as settled (§1, `AGENTS.md`).
- Never read hidden oracle contents; pass/fail only.

## 16. References

- Gas City guides: `https://docs.gascity.com/guides`
- Compound Engineering plugin (Phase 3+ candidates only): `https://github.com/EveryInc/compound-engineering-plugin`
- Cursor usage limits: `https://cursor.com/help/models-and-usage/usage-limits`
- Repo records: `FACTORY_SETUP.md` (verified checkpoints), `PILOT_RUNBOOK.md` (operating procedures), `AGENTS.md` (operator policy)

## Suggested opening message for the Composer 2.5 host session

> Read `AGENTS.md`, `gas_city_software_factory_setup_brief.md`, `FACTORY_SETUP.md`, and `PILOT_RUNBOOK.md` before acting. Plan and supervise in the Composer 2.5 host session, delegate substantive work to GPT 6.2 Sol (High) by default, and use focused Astra escalation only as governed by `AGENTS.md`. Treat §2 as the verified baseline—do not re-run broad discovery or invent unsupported Gas City 1.5.1 features (no native stage-N replay, no Cursor `--effort` flag, no interactive token telemetry, and `gc suspend` does not stop active pinned sessions). Start with §2.6 (closing Phase 1a): propose the exact reviewed rollout/rollback plan for `command`-layout `cursor-guard` + `gc formula cook` (without installing live until I approve), plus Option C footgun hardening and versioned profile/manifest cleanup. Default to no-model rehearsals for mechanics; state expected usage before any live model call; never touch live volumes destructively or read hidden oracle contents.
