# Gas City Software Factory — Charter

**Version:** 0.5 · **Date:** December 7, 2026 · **Setup assistant:** GPT 6.2 Astra · **Status log:** FACTORY_SETUP.md

**Purpose:** A stable charter for designing, setting up, and continuously comparing a configurable, measurable Gas City software factory. Composer 2.5 is the initial baseline, not a permanent commitment. This document records the owner's goals, constraints, decisions, and hypotheses. It is not a verified technical specification.

## 1. How to use this charter

This charter changes rarely. Current state and history live in §2 and FACTORY_SETUP.md. Translate the owner's intent into the smallest reliable implementation the real tools support, and be willing to revise proposals when the tooling suggests something simpler.

**Labels**
- **Decision:** the owner's settled direction. Never change silently. Raise concerns and discuss.
- **Initial default:** the intended starting configuration. Verify that it exists and is sensible.
- **Proposed approach:** a candidate mechanism. Evaluate it against real tooling and recommend simpler alternatives.
- **Experiment:** a candidate to test, not a default to enable.
- **Verify:** an assumption to check against current software, docs, or a real test.
- **Future:** out of scope for the first working version.

**Working approach**
1. **Discover first.** Inspect the installed Gas City version, CLI help, harness options, docs, method/skill packs, and the pilot repo before writing configuration.
2. **Report what is real.** Separate verified facts, assumptions, unsupported features, and workarounds. Cite help output or the exact command used.
3. **Propose before committing.** Give a concise recommended design for the next slice, meaningful alternatives, and the owner decisions needed. Prefer the simplest working option.
4. **Ask focused questions** only where owner priorities, trade-offs, budget approval, or irreversible actions are involved. Inspect before asking.
5. **Implement in small slices.** Run each slice, inspect artifacts and logs, and report what worked, what failed, and what is uncertain before expanding.
6. **Keep documents current.** When reality contradicts a proposed mechanism, update the charter: preserve the goal, record the verified choice, note the deviation. Log status in FACTORY_SETUP.md.

**Checkpoint report:** (a) what was inspected and verified, (b) recommended next step, (c) alternatives and trade-offs, (d) owner decisions or approvals needed, (e) the evidence that will show the step is complete.

**Technical guidance**
- Do not invent Gas City syntax. Check current docs and `--help`.
- Prefer native Gas City capabilities. Use deterministic scripts for mechanical gaps. Don't build infrastructure that imitates a native feature.
- If an outcome is unsupported, say so and offer the smallest safe alternative. Never present an approximation as implemented. If a verified limitation conflicts with a desired outcome, discuss options rather than silently weakening the outcome.
- **Ask before:** adding a provider, API key, subscription, or paid dependency; changing billing; spending outside the included allowance; changing repository permissions, merge behavior, or any invariant in §4.
- **Spend rule:** default to no-model rehearsals for mechanics. A real model run needs a stated purpose (the decision it informs) and expected usage, and stays within the included allowance.

**Decision hierarchy:** (1) the owner's current instruction; (2) invariants, Decisions, and Initial defaults, read in light of the owner's goals; (3) verified capabilities and limits of the installed environment; (4) Proposed approaches, Experiments, and notes, which are not binding.

## 2. Current state and next action

*Details and evidence: FACTORY_SETUP.md.*

- **Environment:** `first-factory` in Docker Compose on Linux ARM64. Gas City 1.5.1, Beads 1.3.2, Dolt 2.6.0. A dependency-free Go pilot as a local-only rig. No publishing configured.
- **Model route (verified, direct probe only):** a read-only Cursor CLI probe requested `composer-2.5`, reported login authentication and "Composer 2.5" in its init event, and returned usage metadata. This is not a Gas City-dispatched role and not a server-side model identifier.
- **Billing (Dec 6):** on-demand usage is off. Account-level usage before the smoke test was 0% first-party and 7% third-party.
- **Pilot (Dec 6):** the catalog-whitespace pilot passed its first live run (`run-Sf0oHzTS` / `ff-s9y`).
  - One Formula v2 scope routes separate test-author and implementer roles, both configured for Composer 2.5, with pinned Superpowers skills.
  - The controller checks the test-only commit, then verifies a production-only commit against the suite and an independent CLI oracle.
  - An offline rehearsal rejected a test that passed too early, a worker edit to tests, and an implementation that fooled the supplied tests.
  - The workspace cap is two because the deterministic dispatcher consumes a session. One pilot workflow is admitted at a time.
- **Isolation (Dec 7):** the no-model `isolation` rehearsal rejects an unauthorized test edit and a committed non-test out-of-scope file. A subsequent run starts clean in both worktrees, inherits nothing, and leaves `main` unchanged.
- **Blocker (Dec 7, unresolved): provider-error stopping.**
  - A synthetic quota startup-error probe saw two automatic Cursor CLI starts from one workflow launch, both requesting `composer-2.5`, with the workflow still pending. There was no model fallback in the captured calls, but quota-specific stopping and backoff is not established.
  - The owner approved a deterministic guard using native Gas City controls with unchanged routing and safeguards.
  - The first slung-root experiment failed after red. The revised offline candidate uses native formula cook (worker routes on leaves) and passed synthetic quota, rate-limit, and unavailable-model restart recovery plus normal dispatch.
  - It is **not installed**, and production inputs are unchanged. It does not repair slung runs or establish real account behavior.
  - Read the FACTORY_SETUP.md blocker section before changing the launcher or broadening unattended dispatch.
- **Not yet verified or built:** planner integration, multi-bead batch, production quota/model-error handling, per-role served-model identity, PR delivery.
- **Proposed next action (owner to confirm):** close the provider-error blocker (decide whether and how to install the candidate guard; owner go-ahead required), then Phase 1b (§13).

## 3. Goal, constraints, launch scope

**Goal (Decision).** Build a software factory in Gas City that is as autonomous ("dark") as practical while preserving reliable verification and owner control. Humans provide or approve the spec. The factory decomposes it, writes tests, implements bounded tasks, verifies, and prepares changes for review. The point of Gas City is not just parallelism but a reproducible, measurable workflow, so each stage is kept, changed, or removed on evidence. The factory must also be reconfigurable for different operating conditions (a cost-constrained solo project versus a well-funded client who values speed) without redesign.

**Budget (Decision).**
- The legacy $20/month Cursor Pro plan is the budget reference. It is a soft target, not a ceiling on value. Ask before adding any subscription.
- Use the included monthly quota productively rather than artificially conserving it. This never authorizes unapproved overages, subscriptions, or keys.
- **Verify:** current pool definitions, model-to-pool mapping, limits, and behavior at 100%. The account shows first-party and third-party usage. An earlier note that Auto kept working after other pools hit 100% is historical.

**Launch scope.** Deliberately thin: one pilot repo; one bounded, machine-verifiable work type; a planner that decomposes an approved task into beads; a separate test-author step; disposable workers, each on one bead in its own worktree; deterministic gates and an integration/PR queue; basic event logging and usage measurement. Not in scope at launch: multi-provider orchestration, reviewer swarms, auto-merge, dashboards.

## 4. Invariants, profiles, and the baseline

### 4.1 Invariants (Decisions)

No profile may change these. Only the owner can, by explicit instruction.

1. Gas City owns orchestration. Mechanical work (queueing, dispatch, status writes, lint/typecheck/test execution, scope checks, blocker logging, event recording, fix-bead bookkeeping) is deterministic, not LLM prompting.
2. Workers are disposable and isolated: one bead, a fresh session, its own worktree, no shared tree, no conversational history. A failed bead's changes never reach a later bead.
3. Tests are a separate artifact written before implementation. Workers may read tests but not edit them, the approved spec, the plan file, or factory configuration.
4. Deterministic gates are mandatory. The runner's recorded results are authoritative, not worker self-report.
5. Changed files must stay within the plan's declared `Files`.
6. Only the planner creates beads. Workers and reviewers propose.
7. The factory stops at an open PR. No merge or push to `main`, no auto-merge. Low-risk auto-merge is Future and needs the owner's explicit approval of a documented policy based on path/risk rules and measured escape/revert rates.
8. Human review before merge for the never-low list (§10) and any change to the factory's own verification, permissions, or merge mechanisms.
9. Hidden oracles live outside worker mounts.
10. No unapproved spend, provider, key, or subscription. No silent model, harness, or skill-pack substitution. No model tier-up because of quota, rate-limit, or unavailable-model errors.
11. Every run records its profile name and config hash.

### 4.2 Profile axes

A profile is versioned configuration. Its hash covers settings **and** prompts/briefs and skill-pack versions, because a prompt edit is a profile change.
- per-role `{harness, model, effort}`
- stage implementation / method pack
- review stages, count, personas, depth
- concurrency and WIP
- attempt and wall-time limits
- escalation policy: the schema can express routing on a condition, but the mechanism is built only when a profile needs it
- optional verification (e.g. mutation checks)
- PR grouping
- objective and primary metric

Distinguish **platform/plan limits** (e.g. the workspace cap of two) from profile settings, and record which is which. Profiles can change only the latter.

### 4.3 Baseline profile (Initial defaults)

- Composer 2.5 for every LLM-driven role, wherever the harness supports it and Phase 0 verification confirms it.
- Superpowers method pack.
- 1–2 workers. 3 attempts per bead plus a wall-time cap (provisional; confirm before unattended runs).
- No escalation.
- No review until Phase 2, then one Composer reviewer in a fresh read-only session.
- One PR per plan.
- **Objective:** maximize accepted beads per unit of included quota. This optimizes cost and reliable throughput, not elapsed time.

Other models, packs, and settings enter as named profiles or approved experiments, never as silent fallbacks.

### 4.4 Second profile, as a schema test

Write this profile on paper during Phase 1 (don't run it) to confirm the schema can express it.

| Axis | Baseline | Speed-first client |
|---|---|---|
| Harness/model/effort per role | Composer 2.5 everywhere | Strongest available per role, other harnesses allowed |
| Concurrency | 1–2 workers | As high as merge conflicts and rate limits allow |
| Attempts / escalation | 3 attempts, no escalation | More attempts, escalate to a stronger model on repeated failure |
| Review | One Composer reviewer (Phase 2) | Multi-persona/adversarial, async |
| PRs | One per plan | Smaller, for faster human turnaround |
| Stage implementations | Superpowers | Whatever wins comparisons |
| Primary metric | Accepted beads per unit of quota | Time to accepted PR |

Invariants are identical in both columns. If the right column needs something that isn't a config value (racing two workers on one bead, a merge train), surface it now while the schema is cheap to change.

## 5. Stage contract

The artifact chain is: spec → plan + beads + context packs → test commit → implementation commit → gate results → findings → PR.
- Every artifact carries an ID, parent link, run ID, profile hash, and content hash.
- Deterministic gates sit on stage boundaries.
- A method pack or stage implementation may change **how** a stage produces its artifact, never the contract or the gates.
- **Context pack (the bead is the worker's world):** relevant files, interfaces, test locations, constraints, dependencies, expected behavior, and implementation notes.
- **Superpowers** is the baseline stage implementation. **Do not run CE's `/lfg` inside workers.** It would put a second orchestrator in a disposable session.
- **CE** (Compound Engineering) enters later only as selected, named stage implementations (e.g. review, compounding) that demonstrate value. Reusing a worker brief or findings schema doesn't mean the CE workflow is active.
- An architecture comparison must state exactly which stages differ.

## 6. Roles and models

Roles describe responsibilities, not necessarily separate agents or models.

| Role | Responsibility | Baseline policy |
|---|---|---|
| Planner | Ordered beads with context packs and file scopes | Composer 2.5 (after Phase 0 verification) |
| Classifier | Assigns tier | Deterministic pre-pass (§7) |
| Test author | Failing tests first, committed separately | Composer 2.5; tests immutable to workers; quality evaluated independently |
| Worker | One bead in its own worktree | Composer 2.5, all tiers |
| Reviewer | Independent read-only evidence-based findings | Phase 2: Composer 2.5, fresh session |
| Adversarial reviewer | Ways a change or its verification could pass while wrong | Experiment only |
| Fixer | Implements validated findings as bounded fix beads | Composer 2.5; alternatives need a profile or experiment |
| Curator | Reusable learnings | Future; only via a selected CE capability that proves useful |
| Integration queue | Integration checks; prepares or updates PRs | Deterministic; never merges |

**Comparison candidates (from prior research; unverified, not a guaranteed roster):** Haiku and Grok 4.7 as inexpensive alternatives; Sonnet, Sol, and other frontier-class models as higher-capability alternatives.

**Verify before configuring:** which model IDs the installed CLI exposes (discover the listing command; don't assume an old one); whether Gas City's harness can invoke them; which usage pool each draws on; whether effort settings are honored; how usage and served model can be observed.

**Routing principles**
- Do not use `*-fast` slugs, `sonnet-latest`, or other floating aliases. They change what is served or how it's metered, which breaks attribution. If a slug is unavailable, record it, stop that route, and ask the owner.
- Risk tier changes verification and review requirements, not model routing. A difficult bead may need better decomposition, a smaller bead, a clearer spec, or a human decision, not a pricier model.
- Auto is a fallback candidate only after verifying what it serves and how it behaves at quota limits. Log runs as "model unknown" when the served model can't be established. Auto is never part of a controlled comparison.
- Keep model, effort, bead size, attempt limits, review enablement, and concurrency in profile configuration, not prompts.
- Reviewer and sub-agent models in headless mode must be verified so a multi-persona review can't silently spend frontier allowance.

## 7. Classification and risk flags

| Tier | Criteria |
|---|---|
| Routine | All: one file or isolated module; clear spec; no API, auth, billing, or data-model change; failure is obvious and cheap to detect |
| Complex | Any: coordinated multi-file change; new abstraction or pattern; touches a public interface, shared state, or data model |
| Difficult | Any: architecture decision with long-term implications; auth, billing, or security; cross-cutting concern; plan flags material uncertainty |

Classify at the higher tier when a bead sits between two.

**Decision.** Classification is deterministic first: file count from the plan's `Files`; path/glob rules for auth, billing, migrations, security-sensitive areas, and CI/infra; files shared across plan units.

**Phase 1:** deterministic flags only. They feed the human-review list and are logged for later analysis. The LLM step for residual ambiguity and bead history (attempts and outcomes by area) are deferred until review exists and enough reliable history does. Never invent history.

**Experiment:** log tier against outcome and tune thresholds from real results. Classification never authorizes a model tier-up.

## 8. Test-first workflow and per-bead gates

**Decision.** The test author commits failing tests before any worker starts. The runner enforces the contract mechanically:
1. The tests exist before implementation begins.
2. **Red check.** The baseline suite is green without the new tests. With them, the new tests fail (in compiled languages a compile error on the new tests' symbols counts, defined per language) and nothing else regresses.
3. The tests pass after implementation, unless the bead is correctly rejected.
4. No test file was modified (path or content-hash check).
5. No new `skip`, `xfail`, or `only` markers.
6. Changed files are within the plan's `Files`.

**Worker brief** (existing, minus test authoring): red/green discipline, establish type signatures first, predict pass/fail per test, lint, internal critic, coupling tags, one self-fix pass. Keep the blocker format, findings format, specificity guard, and verdict rules.

**Per-bead sequence (deterministic runner)**
1. Fresh worktree from the agreed base revision. Apply the test author's commit.
2. Verify the red check. Start the worker with only the bead and its context pack.
3. Run lint, typecheck, and the bead's tests, then the full suite. Attribute any new failure to this bead.
4. Check scope and that test and protected plan/config files are untouched. Run mutation checks if enabled (Experiment).
5. If every gate passes, commit in the worktree and send to the integration queue.
6. If a gate fails after the allowed attempts, discard the worktree and mark the bead and its dependents blocked.

**Integration conflicts.** Schedule beads with overlapping `Files` serially. If independently passing beads conflict at integration, the planner decides whether to create an integration bead.

## 9. Failure handling and limits

- **Quality failure:** retry within the cap using gate output and error class. Never mutate tests or expand scope. After the cap, mark blocked and state what decision or information is needed.
- **Quota, rate-limit, unavailable model:** never move up a tier. Use Auto only after its behavior is verified. Otherwise back off and queue. Test explicit-slug behavior after pool exhaustion rather than assuming Auto's behavior transfers. Log 429s and repeated latency spikes. Real behavior is still unverified (see §2 blocker).
- **Infrastructure failure (Proposed approach):** bounded retry with backoff, logged, not counted against the quality attempt cap.
- **Controls required before any unattended run:** a kill switch that stops dispatch cleanly, per-bead attempt and wall-time caps, and a WIP limit.
- **Phase 4 controls:** circuit breaker (pause when the failure rate over the last N beads crosses a threshold), daily cap on any scarce allowance, daily digest.
- The planner deduplicates proposals and caps fix beads per review cycle.

## 10. Review, PRs, integration

**Review layer.** Prove planner → tests → worker → gates first. Then:
- The baseline reviewer is a Composer 2.5 reviewer in a fresh read-only session, given the plan units, tests, and diff. It does not get the worker's private reasoning.
- Same-family review is the cheap baseline but may share the author's blind spots. Measure it.
- Personas and passes are configurable. Deterministic risk signals raise depth: out-of-scope attempts, unusually large diffs, thin coverage on changed lines, multi-area changes.
- CE personas, adversarial frontier review, and CodeRabbit are optional comparison arms.

**Never-low list (human attention before merge; a minimum, not exhaustive):** authentication or sessions; security-sensitive behavior including headers; rate limiting; secrets or environment configuration; database schema or migrations; major dependency upgrades; deployment changes; CI or infrastructure configuration; large changes spanning several areas; any change to the factory's own verification, permissions, or merge mechanisms.

**Findings format.** Severity P0–P3; confidence 50, 75, or 100; verbatim evidence from diff, tests, or plan; `fix_complexity`; `specific_fix`.
- Drop findings without evidence.
- A Routine finding without a specific fix is raised to Complex.
- Request changes for any P0, or any P1 with confidence ≥75.
- Fix beads are deduplicated, created by the planner, and run through the same gates.

**Reviewer comparison (Experiment).** For the first 20–30 suitable beads or PRs, run the cheap reviewer in shadow against stronger reviewers and triage manually. Record real findings, noise, duplicates, unique catches, severity and tier, escaped defects, and incremental cost and time. Use this to decide whether a frontier or adversarial reviewer is reserved for high-risk diffs. Don't promote one on benchmark score alone.

**PRs.** Initial default: group a plan's beads into one PR, with bead-level gates run locally first. Experiment: split by risk tier when a plan has high-risk work needing a distinct human gate. Keep PR size within the review tool's limits and preserve bead-to-commit traceability so one bead can be reverted.

**CodeRabbit.** Don't pay for it. The free tier is an optional shadow arm.
- Verify limits, rate-limit behavior, trigger commands, auto-review settings, and CLI/IDE options first.
- A green check is not a completed review. Inspect the actual comments, and distinguish rate-limited or skipped reviews.
- If automated, a deterministic runner triggers and polls. An LLM does not manage rate limits or decide whether a review ran.
- A cheap LLM may triage and deduplicate retrieved findings and propose fix beads. The planner creates them.
- Don't build a retry loop around unverified behavior.

**Integration queue (deterministic).** Collect passing bead commits, rebase or integrate on a branch, run integration gates, reject failing batches, and create or update the PR with test, review, and provenance results. It never merges.

## 11. Experimentation and measurement

### 11.1 Principles

**Decision.** Comparison is a core requirement, kept lightweight. Phase 1 has no bespoke dashboard, A/B service, or analytics pipeline.
- Design backward from the first comparisons the owner actually intends (e.g. CE vs. Superpowers review on Composer; effort level), and build only what they need.
- Before each run, record the experiment's intent and the decision it informs.

### 11.2 Substrate (five primitives)

1. **Versioned profile + hash** (§4.2).
2. **Run manifest** (§11.3).
3. **Stage contract + lineage** (§5).
4. **Replay.** A change at stage N reruns stages N onward and reuses stored upstream artifacts. Comparing workers or reviewers replays the same plan and tests. Only upstream changes need full reruns. *Verify what Gas City supports for starting from stored artifacts.*
5. **Compare script.** A paired per-task table across two profiles on the same task set.

Reuse Gas City's bead and run metadata wherever it captures a field reliably. Use an append-only JSONL/SQLite log only for gaps. Every arm gets a fresh worktree reset to the same base revision and cannot inherit another arm's code, artifacts, context, or state.

### 11.3 Run manifest (single field list)

- **Identity/config:** run, plan, and bead IDs; profile name and hash; Gas City, harness, and provider versions; method-pack and skill versions; effort and runtime parameters.
- **Inputs:** base commit; spec/task version; test/oracle version.
- **Per stage/call:** role; requested model; model reported by the CLI (mark "partially attributed" if unobservable, "model unknown" for Auto); attempt; timestamps; outcome; token usage from CLI usage metadata. Take a daily account-level pool snapshot as a sanity check only, since it is too coarse to attribute to runs.
- **Results:** gate outcomes and failure category; changed files and scope result; tier and reason; findings and triage; final outcome (passed, blocked, rejected, or merged later by a human); the human PR decision and why; reverts and follow-up bugs traced to the originating bead and the stage that could have caught them.

### 11.4 Scorecard

Track correctness (gates, oracle results, seeded faults detected, escaped defects); reliability (first-pass success, attempts, blocked outcomes, re-planning); efficiency (wall time, usage, concurrency); review value (severity-weighted unique real catches per unit of incremental cost or time, with no double counting); and change hygiene (scope adherence, test immutability, provenance). Compare quality and efficiency separately. A cheap or fast run is not better if it fails correctness or safety.

### 11.5 Evaluation layers

- **Primary:** downstream and end-to-end outcomes. Hold everything except the changed stage constant and compare accepted-software results against the independent oracle.
  - **Planner comparison:** fix the test author, worker, gates, and reviewer.
  - **Test-author comparison:** fix the plan and workers, and score both the generated tests and the final implementation against the oracle.
- **Diagnostic:** artifact scoring. Automate it for tests (they pass on a reference implementation and detect seeded faults or mutations). Use human rubrics for plans only when downstream results are ambiguous.
- A larger test suite or more impressive plan is not better unless downstream results improve.

### 11.6 Task set and oracle

**Experiment.** A frozen set of roughly 20 beads where the repo supports it (about 10 Routine, 6 Complex, 4 unclear bugs), adjusted to the actual repo, with apply-ready specs. Split it into a **dev set** (used while building and debugging the factory) and a **held-out set** (used only for comparisons), or the factory gets tuned to the oracle.

**Oracle.** Hidden holdout tests written by a human, or by a model outside the factory that is not also a comparison arm. They live outside worker mounts. The setup assistant sees pass/fail only while debugging. The factory's own test author never writes the oracle. Seed known bugs where practical.

### 11.7 Statistics and discipline

- Change one major variable at a time by default: compare models with the workflow fixed, and architectures with models fixed. Test interactions only when single-variable results suggest one.
- Run an **A/A** first (baseline against itself) to measure the noise floor. It doubles as the substrate's acceptance test.
- Roughly 60 runs per arm (20 tasks × 3 reps) gives a standard error on a pass-rate difference of about 5–9 points. Report paired per-task wins, losses, and ties. Run arms contemporaneously with a baseline control so provider-side drift doesn't confound them.
- Pin model IDs and effort. No Auto or floating aliases in controlled comparisons.
- Set decision thresholds from the A/A noise floor and write them down before the experiment. Starting hypothesis to adapt: accept a cheaper arm if it is not worse on the held-out set beyond the noise floor, median fix rounds are ≤2, and there are no critical escapes. Act on material effects (repeated correctness failures, near-zero unique findings, large cost or time differences), not tiny ones.
- Architecture comparisons measure the defined variant only. State exactly which stages and capabilities differ.

### 11.8 Budget

Measure usage per full bead in the pilot, then size the task set, repetitions, and arms to fit beside real work. The owner sets the experiment's share of quota. Prefer comparisons that stay on Composer (effort level if honored, attempt cap, review on/off, CE or not) before ones that draw on the third-party pool. Mark approximate attribution as approximate.

### 11.9 Observational path (free)

A weekly digest (a read-only script or fresh-session agent) summarizes outcomes by tier, stage, and profile from manifests and logs. It costs no quota. Reserve controlled experiments for questions the logs can't settle because task difficulty confounds them. Re-run comparisons after material model, provider, or workflow changes.

## 12. Migration from the existing workflow

Move responsibilities into a Gas City pipeline. Do not nest the existing end-to-end CE orchestrator inside workers.
- **Planning:** a planner step produces beads, dependencies, file scopes, and context packs (Superpowers-first).
- **Classification:** deterministic flags (§7).
- **Implementation:** isolated workers using the existing brief, minus test writing.
- **Review:** a simple read-only reviewer after the thin loop is stable (§10). Evaluate CE review selectively later.
- **End-to-end command:** replace with a Gas City pipeline whose transitions, retries, and gates live in configuration and scripts.

Preserve the worker brief (minus test authoring), blocker format, findings schema, specificity guard, and verdict rules. Main changes: separate test author with mechanical red check; per-bead worktrees and commits; scope enforcement; full suite per bead; retries by failure class; deterministic status records; PR prep without merging. A comparative run of the existing workflow may be a reference point but must not become a dependency of the launch path.

## 13. Phases and acceptance

**Phase 0 — Discovery: done** (see §2). Remaining unknowns are tracked in §14.

**Phase 1a — Single-bead loop (mostly done).** Test-author → worker → gates → reviewable diff, with a manifest and provider-error stopping.
- Done, offline rehearsal:
  - a worker edit to a test is rejected;
  - an out-of-scope change is rejected;
  - the successor starts with clean worktrees and inherits no failed commit or dirty/untracked files; the failed worktrees and their diagnostic residue are retained;
  - the first live pilot passed.
- Open:
  - a quota or model error causes no tier-up or provider switch (the §2 blocker);
  - the requested model is recorded per call and matches the CLI-reported model for every role, with any unattributable role listed for owner decision;
  - every run has an inspectable status, profile identity, and links to artifacts;
  - the same task can be rerun from the same base commit under the same profile.

**Phase 1b — Planner, batch, PR queue.**
- **Build only:** planner with deterministic risk flags; separate test author; 1–2 workers; fresh worktrees; context packs and scope enforcement; per-bead gates; failure handling; integration queue and PR; versioned baseline profile; manifest. Do not add a second provider, paid service, reviewer swarm, dashboard or A/B platform, or auto-merge.
- **Acceptance:**
  - a pilot batch of around 10 beads, with tests authored before implementation and all gates enforced mechanically;
  - the factory stops at a PR and does not merge;
  - an A/A baseline run is recorded with a noise floor, sized to quota;
  - the second profile (§4.4) is written on paper and checked against the schema.

**Phase 2 — Reviewer and first controlled comparisons.** Add one cheap read-only reviewer. Run alternative models as shadow arms, one role at a time, on a frozen set with an independent oracle. Optionally evaluate CodeRabbit's free tier after verifying its limits. Start the weekly digest.
- **Acceptance:** a comparison report separating artifact assessment from downstream outcomes (correctness, first-pass success, attempts, scope, wall time, usage, findings), and an owner-reviewed decision on what to keep. Nothing becomes a default merely because it was tested.

**Phase 3 — Architecture comparisons and operating profiles.** Compare Superpowers with one defined CE variant, holding Composer 2.5, tasks, base commits, and gates constant. Add named operating profiles.
- **Acceptance:** a documented comparison and a decision on which CE capabilities to keep; at least one alternate profile selectable without changing core orchestration code. Added spend or providers still need owner approval.

**Phase 4 — Hardening and measured autonomy.** Circuit breaker, daily cap, daily digest, scorecards only if needed, bounded recovery. Review whether low-risk auto-merge is justified; it stays off unless the owner approves a documented policy.
- **Acceptance:** the factory pauses safely, explains blocked work, reports throughput and resource use, and produces evidence-based recommendations on autonomy.

## 14. Open verification checklist

- [ ] Confirm the supported Cursor CLI and harness from official docs and the installed environment. A direct probe works. Treat earlier-note claims about renames or replacement CLIs as unverified.
- [ ] Does Gas City's Cursor provider invoke a local CLI, Cursor Cloud Agents, or something else?
- [ ] Is Composer 2.5 available in Gas City-dispatched roles for every intended role? What is the correct model-listing command?
- [ ] Does headless execution load the pinned Superpowers skills for every role? (They were used in the pilot.)
- [ ] What happens to explicit slugs after pools reach 100%? Which route does Auto use, and can it be identified?
- [ ] Which models do review sub-agents use in headless mode?
- [ ] Per-call usage and actual model: the CLI reports both in the direct probe. Confirm in Gas City-dispatched runs.
- [ ] What does Gas City's bead store already record?
- [ ] Can Gas City start a run from stored artifacts (replay)?
- [ ] Which limits are platform/plan limits versus profile settings?
- [ ] Provider-error stopping (blocker, §2).
- [ ] CodeRabbit free-tier limits, rate-limit signals, trigger commands, local-review options.
- [ ] Does a `pi` preset exist? Only matters if a non-Cursor provider is considered.
- [ ] What setup effort does the current Gas City version actually require?
- [ ] Which task type is next for the multi-bead batch? (The Go catalog-whitespace pilot is the first.)

## 15. Rules for the setup assistant

Invariants are in §4.1. These are process rules.
- Don't add Pi, OpenAI, another provider, or API keys unless the owner asks. Don't add subscriptions or incur unapproved spend.
- Start with Superpowers only. Don't install or activate CE as a launch dependency, and don't run `/lfg` inside workers.
- Composer 2.5 is the baseline for all LLM roles where supported. Report unsupported roles rather than substituting. No floating or fast aliases.
- Keep model routing, method pack, review depth, and concurrency in versioned profiles. Don't hard-code the launch profile into prompts, and don't build an experiment platform.
- Don't create backlog automatically. Workers and reviewers propose, and the planner decides.
- Inspect first, and discuss the recommended architecture before consequential implementation. Report verification results and unresolved assumptions before building on them.
- Keep this charter and FACTORY_SETUP.md synchronized. Distinguish decisions from proposals and record meaningful deviations.
- If a requirement can't be met with verified capabilities, explain and propose the smallest safe alternative. Don't invent configuration keys.
- Don't read oracle contents; pass/fail only.

## 16. References

- Gas City guides: `https://docs.gascity.com/guides` (harness recipes, configuring an agent)
- Superpowers: *(owner to add link; baseline method pack)*
- Compound Engineering plugin: `https://github.com/EveryInc/compound-engineering-plugin` (selected future capabilities only)
- Cursor usage limits: `https://cursor.com/help/models-and-usage/usage-limits` (verify current plan behavior)
- The owner's Notion "Software factories" research pages (treat untested claims as unverified)

## Suggested opening message for Astra

> Read this entire charter before acting. It states goals, constraints, decisions, and hypotheses; it is not a verified spec. Start with §2 (current state) and FACTORY_SETUP.md, then give me a concise report of what is verified and what is not, and a recommendation for the next slice, beginning with the provider-error blocker. Propose before consequential implementation, ask only for decisions that genuinely need me, and show actual configs, artifacts, commands, and test results as we go. Keep measurement lightweight: profiles, a run manifest, a stage contract, replay, and a compare script. Update the charter when reality changes a proposed mechanism. Don't add paid services, providers, keys, or change merge or safety behavior without my approval.