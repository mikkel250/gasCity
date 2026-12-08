# Gas City Software Factory
## Interactive setup charter for Sol

**Version:** 0.4  
**Date:** December 6, 2026  
**Purpose:** A working charter for collaboratively discovering, designing, and setting up a configurable, measurable Gas City software factory. Composer 2.5 is the initial baseline, not a permanent architectural commitment. This document captures the owner's goals, constraints, current decisions, and hypotheses; it is not a claim that the implementation details are already known or fully specified.

> **Working approach:** Inspect the actual Gas City installation, harnesses, repository, and available skills before committing to an architecture. Use this brief to guide an interactive design conversation with the owner. Be willing to revise implementation proposals when the real tooling suggests a simpler or more reliable approach. The desired outcomes and safety constraints matter more than preserving a speculative mechanism in this document.

---

## 1. How to use this brief

Read the whole brief before acting. It replaces earlier working drafts where they conflict, but it is a **living design document**, not a finished technical specification.

Use these labels:

- **Decision** — the owner's current settled direction. Do not change it silently; raise a concern and discuss it if implementation reality makes it problematic.
- **Initial default** — the intended starting configuration. Verify that it is available and sensible in the installed environment.
- **Proposed approach** — a candidate implementation or experiment design. Evaluate it against the real tooling and recommend a simpler alternative when appropriate.
- **Experiment** — a candidate to test, not a default to enable.
- **Verify** — an assumption or implementation detail that must be checked against current software, documentation, or a real test.
- **Future** — intentionally out of scope for the first working version.

### How to work with the owner

The owner and assistant are developing the design while still learning the practical details of the current Gas City implementation. Do not treat every technical detail in this brief as an immutable requirement. The goal is to translate the owner's intent into the smallest reliable implementation that the actual tools support.

Work interactively at meaningful decision points:

1. **Discover first.** Inspect the installed Gas City version, CLI help, current provider/harness options, relevant documentation, available method/skill packs, the pilot repository, and existing project conventions. Do not begin by writing a large configuration based only on this document or old research notes.
2. **Report what is real.** Separate verified capabilities, unverified assumptions, unsupported features, and features that would require custom scripting or workarounds. Cite the relevant local docs/help output or show the exact command/test used where possible.
3. **Propose before committing to architecture.** Present a concise recommended design for the first thin vertical slice, explain meaningful alternatives and trade-offs, and identify which choices genuinely need the owner's input. Prefer the simplest working option over speculative generality.
4. **Ask focused questions.** Ask the owner when a decision depends on their priorities, a material trade-off, budget approval, or an irreversible action. Inspect first rather than asking the owner to answer questions that the environment can resolve. Do not turn every open checklist item into a question.
5. **Implement in small slices.** After agreement on the relevant design choices, implement one coherent piece, run it, inspect the actual artifacts and logs, and report what worked, what failed, and what remains uncertain before expanding the system.
6. **Keep this brief current.** When implementation reveals that a proposed mechanism is wrong, update the document: preserve the underlying goal, record the verified implementation choice, and note important deviations or unresolved questions. Do not let the document drift away from the working system.

At a meaningful checkpoint, report: (a) what was inspected and verified, (b) the recommended next step, (c) the alternatives and trade-offs that matter, (d) any owner decision or approval needed, and (e) the evidence that will show the step is complete.

### Technical implementation guidance

- Do not invent Gas City syntax. Check current documentation and the installed version's `--help` output before writing configuration.
- Treat prior research notes and model names/prices in this brief as historical context until independently verified.
- Prefer native Gas City capabilities when they fit. Use deterministic scripts for mechanical gaps. Avoid building custom infrastructure to imitate a feature the platform already provides.
- If a requested outcome is unsupported, explain the limitation and offer the smallest safe alternative. Do not pretend a requirement is implemented when it is only approximated.
- Ask before adding a provider, API key, subscription, or paid dependency; changing billing; spending outside the approved/included allowance; or changing repository permissions, merge behavior, or other consequential safeguards.
- Work in phases, but adapt phase details to what discovery shows. Do not skip verification or silently substitute a model, harness, skill pack, or provider.

### Decision hierarchy

When details conflict, use this order:

1. The owner's explicit, current instruction in the conversation.
2. The **Decision** and **Initial default** statements in this brief, interpreted in light of the owner's goals and constraints.
3. Verified capabilities and limitations of the installed Gas City environment.
4. **Proposed approach**, **Experiment**, and prior research notes, which are not binding.

If a verified technical limitation conflicts with a desired outcome, explain the conflict and discuss options rather than silently weakening the outcome or forcing an unsuitable implementation.

## 2. Goal, constraints, and launch scope

### Goal

**Decision.** Build a software factory in Gas City that is as autonomous (“dark”) as is practical while preserving reliable verification and owner control.

Humans provide or approve the product/specification. The factory decomposes approved work, writes tests, implements bounded tasks, verifies results, and prepares changes for review. The initial system must not merge to `main`. High-risk changes remain subject to human review and approval until measured results justify a carefully scoped change in policy.

The point of Gas City is not merely parallel execution. It is to make the workflow reproducible and measurable so that each stage can be kept, changed, or removed based on demonstrated value. The factory should also be reconfigurable for different operating conditions: a cost-constrained solo project and a paying client who values speed and has a large budget may need very different model, review, and concurrency settings without requiring a redesign of the factory.

### Budget and model-use constraints

**Decision.** Use the legacy $20/month Cursor Pro plan as the budget reference. The $20 figure is a soft target, not a hard ceiling on the value of the system: another subscription may be worthwhile if evidence shows that it materially improves results. Do not add one without asking first.

**Decision.** Make productive use of the included monthly Cursor quota rather than artificially conserving it. This does not authorize unapproved paid overages, subscriptions, API keys, or spend outside the included allowance.

**Initial default.** Use Composer 2.5 for every LLM-driven role in the initial baseline, wherever the selected harness supports it. Treat any third-party or otherwise scarce model allowance as a constrained resource until current pool limits and routing are verified. Do not build the factory around a particular pool name, dollar value, or exhaustion behavior before testing it.

**Verify.** The earlier draft described two legacy Cursor usage pools (“Cursor Models” and “Other Models”) and reported that Auto continued working after other pools reached 100%. Pool definitions, model-to-pool mapping, actual limits, and behavior at 100% may have changed. Confirm them in the current account and CLI. Treat the previous observations as historical notes, not guarantees.

### Launch scope

The first version should be deliberately thin:

- one pilot repository;
- one bounded, machine-verifiable type of work;
- a planner that decomposes an approved task into beads;
- a separate test-author step;
- disposable workers, each operating on one bead in its own worktree;
- deterministic gates and an integration/PR queue;
- basic event logging and usage measurement.

Do not begin by building a large multi-provider orchestration system, a complex reviewer swarm, or automatic merge behavior. Add complexity only when the thin loop works and measurements show a reason.

## 3. Architectural decisions

1. **Gas City owns orchestration.** Gas City should handle scheduling, dispatch, isolation, state transitions, and queue coordination. Scripts or deterministic runners should handle mechanical work wherever possible.
2. **Keep mechanical orchestration out of LLM prompts.** Queueing, dispatch, status writes, lint/typecheck/test execution, scope checks, blocker logging, event recording, and issue/fix-bead bookkeeping should be deterministic.
3. **Workers are disposable and isolated.** Each worker receives one bead, starts in a fresh session and worktree, and does not depend on conversational history.
4. **The bead is the worker's world.** The planner supplies a context pack for each bead: relevant files, interfaces, test locations, constraints, dependencies, expected behavior, and any important implementation notes.
5. **Tests are a separate artifact.** A separate test-author step writes the tests before implementation. Workers may read tests but must not edit them.
6. **Verification loops are mandatory.** Do not remove deterministic gates to make the system appear more autonomous or faster.
7. **Start with Superpowers only.** The initial method pack/workflow should use Superpowers. Do not run CE's hands-off `/lfg` pipeline inside a worker; it would put a second orchestrator inside a disposable Gas City session.
8. **Add CE selectively later.** Compound Engineering may be introduced in a later phase for specific capabilities that demonstrate value, such as its review process or compounding/learning step. Do not make CE a launch dependency. Reusing an existing worker brief, findings schema, or other useful artifact does not mean the CE workflow itself is active.
9. **Use Composer 2.5 as the initial baseline.** Configure all LLM-driven roles to use Composer 2.5 wherever technically supported and verified. Other models are comparison candidates, not silent fallbacks or launch defaults.
10. **Make the factory configurable by profile.** Model routing, method/workflow pack, review depth, concurrency, retry/attempt limits, and other meaningful operating choices should be expressed as versioned configuration wherever practical, not hard-coded into prompts or orchestration logic. This allows different profiles for different budgets, speed requirements, and quality requirements.
11. **Make measurement, artifact preservation, and comparison first-class capabilities, but keep them lightweight.** Each run should identify the configuration and environment that produced it, and preserve or reference the important intermediate artifacts: approved spec, plan/beads, context packs, tests, worker changes, gate results, review findings, and final human decision. Support repeatable comparisons of models, role assignments, and workflow architectures (for example, Superpowers versus selected CE capabilities) without building a bespoke experimentation platform.
12. **Measure both stage quality and downstream impact.** Review plans and tests as artifacts, but also test whether they help the fixed downstream pipeline produce better accepted software. An upstream model change can affect every later stage; do not infer its value from the upstream artifact alone.
13. **Change one important variable at a time by default.** Compare models while keeping the workflow fixed; compare workflow architectures while keeping models and tasks fixed. Test interactions between variables only when initial results justify the added complexity. The default should be to set up the mechanical parts and the workflow first; comparing models can come at a later time once the factory is running correctly using the baseline model.
14. **Escalation is exceptional, not automatic.** Do not automatically move a task to a more expensive model because it is difficult, has failed, or has received a high risk classification. Alternative routes must be configured as explicit profiles or approved experiments, bounded, measured, and within an owner-approved budget.
15. **Retries depend on error class.** A code/quality failure, quota/rate-limit failure, unavailable model, and infrastructure failure require different handling.
16. **Only the planner creates beads.** Workers and reviewers may propose follow-up work. The planner decides whether to create it, avoiding uncontrolled backlog growth.

## 4. Roles and initial model policy

The roles below describe responsibilities. They do not imply that every role needs a separate agent or a distinct model in the first version.

| Role | Responsibility | Launch policy |
|---|---|---|
| Planner | Converts an approved spec into ordered beads with context packs and file scopes | Composer 2.5, subject to Phase 0 verification. |
| Classifier | Assigns Routine, Complex, or Difficult | Deterministic pre-pass first; Composer 2.5 handles only residual ambiguity. |
| Test author | Writes failing tests before implementation and commits them separately | Composer 2.5. Test quality is evaluated independently; tests are immutable to workers. |
| Worker | Implements one bead in its own worktree | Composer 2.5 for all tiers in the baseline. Risk tier changes verification/review requirements, not model routing. |
| Reviewer | Independently inspects a completed change and reports evidence-based findings | When introduced, Composer 2.5 in a fresh, read-only session for the baseline. Alternative reviewers are comparison arms. |
| Adversarial reviewer | Looks for ways a change or verification mechanism could pass while still being wrong | Experiment only. Other model families/frontier models may be tested on selected diffs, but are not a launch dependency. |
| Fixer | Implements validated review findings as bounded fix beads | Composer 2.5 in the baseline; alternative routes require an explicit profile or experiment. |
| Curator | Produces reusable learnings from completed work | Future/optional. Introduce with a selected CE capability only if it proves useful; any repository changes still pass the normal gates. |
| Integration queue | Runs integration checks and prepares or updates PRs | Deterministic. It does not merge to `main` in the initial policy. |

### Candidate models

Composer 2.5 is the **initial baseline model for every LLM-driven role**. The earlier design also discussed Haiku and Grok 4.7 as inexpensive alternatives, and Sonnet, Sol, and other frontier-class models as possible higher-capability alternatives. These are **experiment candidates from prior research, not a guaranteed current roster or launch routing**.

**Verify before configuring:**
- which model IDs/slugs are currently exposed by the installed CLI/provider;
- whether the chosen Gas City harness can invoke them;
- which usage pool each model consumes;
- whether reasoning/effort settings are supported and actually honored;
- how usage and model served can be observed.

Do not use `*-fast` slugs or `sonnet-latest`, and do not use floating aliases as silent substitutes for pinned models. If a requested slug is unavailable, record that fact and stop that route until the owner approves an alternative. The exact model-listing command must be discovered from the currently installed CLI; do not assume the earlier `cursor-agent --list-models` command is still valid.

### Model routing principles

- **Initial default:** Composer 2.5 for every LLM-driven role, including planning, residual classification, test writing, implementation, and the first reviewer once that stage is enabled, provided Phase 0 verifies the route.
- The model-to-role mapping is deliberately simple at launch. Alternative role assignments are introduced as named experiment profiles, not by editing worker prompts or silently changing defaults.
- Keep model selection, effort, bead size, attempt limits, review enablement, and concurrency in configuration, not buried in prompt text.
- Treat Auto as an overflow/fallback candidate only after verifying what it serves, how it behaves at quota limits, and whether the served model can be identified. Auto is not part of a controlled model comparison; log runs as “model unknown” whenever the actual model cannot be established.
- A difficult bead may require better decomposition, a smaller bead, a clearer spec, a human decision, or a different verification approach. A more expensive model is not the automatic answer.
- If later experiments show that another model materially improves a particular stage, compare it against the Composer 2.5 baseline on the same tasks and measure its incremental benefit and cost. Ask before adding a subscription or enabling paid use.

## 5. Experimentation and configuration profiles

**Decision.** Treat the ability to compare configurations as a core factory requirement from the beginning. Models and workflow requirements change quickly, and different projects or clients can have different optimization goals. The factory should be adaptable without rewriting its orchestration architecture.

### What should be configurable

Where Gas City supports it, keep these choices in versioned configuration rather than hard-coded prompts or scripts:

- model per role, including model ID and supported reasoning/effort settings;
- workflow or method pack (initially Superpowers; selected CE capabilities can be tested later);
- review stages, reviewer count/personas, and review depth;
- worker concurrency and WIP limits;
- retry/attempt and time limits;
- optional verification stages such as mutation testing;
- operating objective/profile, such as cost-conscious, balanced, or speed/quality-first.

Keep deterministic safety gates and repository protections independent of the selected profile. A speed-first profile may spend more, use more parallelism, and run deeper reviews, but it must not silently bypass correctness gates, scope controls, or human approval requirements.

### Baseline and experiment profiles

- **Baseline profile (launch):** Composer 2.5 for every LLM-driven role; Superpowers workflow; conservative concurrency; required deterministic gates; no automatic merge.
- **Model comparison profiles:** change one model or role assignment while keeping the same workflow, tasks, base revision, and gates.
- **Architecture comparison profiles:** compare Superpowers-only with a defined CE-enabled variant while keeping models, tasks, base revision, and gates as constant as practical. Be explicit about which CE capabilities are enabled; “CE” must not be an undefined bundle.
- **Operating profiles:** after the baseline is reliable, create configurations for materially different goals—for example, cost-minimizing versus speed/quality-first for a well-funded client. These are intentional profiles, not ad hoc edits to prompts.

Do not build all these profiles up front. Implement the ability to define and identify them; start with the Composer 2.5 baseline and add alternatives only when there is a concrete comparison to run.

### Minimum viable experiment support

The initial factory should provide:

1. **Versioned configuration:** each run references a profile name and immutable config revision/hash.
2. **Run manifest:** record the profile/config version, Gas City and harness versions, provider, method pack and skill versions, task/spec ID, repository base commit, test/oracle version, requested model per role, actual model served where observable, effort settings, timestamps, and relevant resource measurements.
3. **Repeatable task set:** allow the same bounded tasks to be run under different profiles from the same base revision. Keep hidden holdout tests/oracles outside worker reach.
4. **Comparable results:** record correctness/gate outcomes, first-pass success, attempts, wall time, model/pool usage or cost where observable, review findings, and escaped defects.
5. **Artifact lineage and run isolation:** link each stage output to its parent input, run ID, and configuration revision. Ensure one experiment arm cannot inherit another arm's code, artifacts, context, or state. Use fresh worktrees and reset to the same base revision. Preserve artifacts or stable references/hashes so results can be inspected and, where feasible, replayed.

Reuse Gas City's existing run/bead metadata where possible. If it already captures a field reliably, do not create a duplicate store. A JSONL/SQLite event log is a fallback only for missing data.

**Keep the overhead proportionate.** Do not build a bespoke experiment dashboard, generalized A/B testing service, or elaborate analytics pipeline in Phase 1. A versioned profile, a run manifest, a basic append-only event record, and a script/report that compares runs are sufficient. The same machinery should be useful for both an ordinary project and a later client-specific configuration.

### Evaluate artifacts and downstream outcomes

A change to an upstream role can alter the entire downstream pipeline. For example, a different planner may change bead boundaries, files, dependencies, and context; a different test author may change what workers optimize against. Therefore, evaluation must have more than one layer.

1. **Stage-artifact quality.** Inspect the output of the changed stage independently. For a plan, assess completeness, decomposition, dependency accuracy, file scope, clarity, and whether beads are appropriately sized and actionable. For tests, assess whether they pass on a correct implementation and detect seeded faults or meaningful mutations. Use a consistent rubric and, where practical, independent human adjudication.
2. **Downstream effectiveness.** Feed each candidate artifact through the same downstream configuration. For a planner comparison, keep the test-author, worker model, gates, and reviewer configuration fixed while allowing each planner's plan to flow through the normal pipeline. Compare whether the resulting work passes independent acceptance checks, how many attempts/fixes it needs, and whether it stays in scope. For a test-author comparison, keep the plan and workers fixed, substitute only the test-author output, and score both the generated tests and the final implementation against an independent oracle.
3. **End-to-end pipeline outcome.** Compare complete configurations using the same task, base revision, independent acceptance criteria, and resource boundaries. This measures the practical effect of the whole configuration, including interactions between stages.

Keep these results distinct. A more impressive-looking plan or a larger test suite is not automatically better if it does not improve downstream correctness, reliability, or efficiency. Conversely, a stage may be valuable because it reduces rework even when its artifact is not obviously superior in isolation.

For the first experiments, use the simplest paired comparison that answers the question: change one upstream role, hold downstream roles constant, and compare final outcomes. Preserve the intermediate artifacts and their lineage so they can be inspected or replayed later. Do not build a full factorial experiment system at launch. Test combinations of planner/test-author/worker changes only when single-variable results suggest an interaction worth investigating.

### Comparison discipline

- Change one major variable at a time by default. For example, compare Composer and another model using the same workflow; then compare Superpowers and a defined CE variant using the same model.
- Use the same task set, starting commit, tests, oracle, gates, and resource limits when the goal is to isolate one variable.
- Repeat runs where practical because agent outputs vary. Three repetitions per arm is a starting target for benchmark comparisons, not a mandatory cost for every small experiment.
- Separate quality from efficiency. A faster or cheaper run is not better if it fails correctness or safety gates.
- Track actual served model, not just requested model. If the provider cannot expose it, mark the result as partially attributed rather than pretending the model identity is known.
- Record experiment intent and the decision it is meant to inform before running it. Avoid collecting metrics that have no plausible decision attached.

**Important:** Comparing different architectures may require more than changing a model slug. When comparing Superpowers with CE, define the exact workflow difference (steps, review passes, compounding, etc.) and acknowledge that the result measures that defined configuration, not every possible form of CE.

## 6. Classification

Keep the existing three-tier criteria:

| Tier | Criteria |
|---|---|
| **Routine** | All must be true: one file or isolated module; clear specification; no API, auth, billing, or data-model change; failure is obvious and cheap to detect. |
| **Complex** | Any one is enough: coordinated multi-file change; new abstraction or pattern; touches a public interface, shared state, or data model. |
| **Difficult** | Any one is enough: architecture decision with long-term implications; auth, billing, or security; cross-cutting concern; plan flags material uncertainty. |

If a bead sits between two tiers, classify it at the higher tier.

**Decision.** Make classification partly deterministic:
- derive file count from the plan's `Files` field;
- use path/glob rules for auth, billing, migrations, security-sensitive areas, and CI/infra;
- identify files shared across multiple plan units;
- let an LLM classify only what the deterministic pre-pass cannot settle.

**Decision.** Add bead history (attempts and outcomes by area) when enough reliable history exists. Do not invent historical evidence before it exists.

**Experiment.** Log tier against outcome and tune the thresholds from actual results. Defaulting everything to Difficult is not the safe answer if that tier consumes scarce resources; the initial policy is to classify from evidence, use the higher tier when genuinely uncertain, and retain human review for risky work.

**Important distinction:** classification affects decomposition, verification, and review requirements. It does not by itself authorize a model tier-up.

## 7. Test-first workflow

**Decision.** The test-author step produces and commits failing tests before any worker starts implementing the bead.

**Initial default.** Enforce the test-first contract mechanically rather than relying on worker self-report. At minimum, the runner should verify:

1. the tests exist before implementation begins;
2. the tests fail against the bead's base revision for the expected reason;
3. the tests pass after the implementation, unless the bead is correctly rejected;
4. the worker did not modify test files (use a path or content-hash check);
5. the worker did not add new `skip`, `xfail`, or `only` markers;
6. changed files remain within the plan's declared `Files` scope.

Mutation testing on changed lines is a useful **experiment**. It may catch tests that execute code without meaningfully constraining behavior, but it should be added after the basic loop is reliable.

Workers follow the existing worker brief where applicable: red/green discipline, establish type signatures first, predict pass/fail per test, lint, run an internal critic, record coupling tags, and perform one self-fix pass before stopping. Remove the test-writing responsibility from that brief. Preserve the blocker format, findings format, specificity guard, and verdict rules where they remain compatible with the Superpowers-first workflow.

## 8. Per-bead execution and gates

The deterministic runner/Gas City workflow should perform the following sequence:

1. Create a fresh worktree from the agreed base revision.
2. Apply the test-author's separate test commit.
3. Verify the tests are present and fail on the base implementation for the expected reason.
4. Start the worker with only the bead and its context pack.
5. Run lint, typecheck, and the bead's tests.
6. Run the full test suite. Attribute any newly introduced failure to the bead being evaluated.
7. Check that changed files are a subset of the plan's declared `Files`.
8. Check that test files and protected plan/config files were not modified by the worker.
9. Run mutation checks if that experiment has been enabled.
10. If every required gate passes, commit the worker's implementation in its worktree and send it to the integration queue.
11. If a required gate fails after the allowed attempts, discard the worktree and mark the bead blocked. Never allow a later bead to inherit changes from a failed bead.

A bead must not be considered complete because the worker says it is complete. The runner's recorded gate results are authoritative.

## 9. Failure handling, retries, and resource limits

Handle failures by category.

### Capability or quality failure

If implementation or verification fails:
- retry only within a configured attempt limit;
- use the gate output and error class to guide the next attempt;
- do not let repeated retries mutate the tests or silently expand scope;
- after the limit, park the bead as blocked and report what decision or information is needed.

A starting cap of **three attempts per bead** was proposed, along with a wall-time cap. Treat these as provisional settings for the pilot and confirm them before enabling unattended runs.

### Quota, rate-limit, or unavailable-model failure

- Never move up to a more expensive tier because of a quota, rate-limit, or unavailable-slug error.
- Auto may be used as a fallback only after its behavior has been verified. If Auto is unavailable, unsafe, or cannot be invoked reliably, back off and queue the work rather than silently changing providers or spending more.
- Test the behavior of explicit model slugs after pool exhaustion. Do not assume that a model continues working because Auto did.
- Treat 429s, repeated latency spikes, and provider errors as backoff signals and log them.

### Factory-wide controls

**Experiments / proposed pilot controls:**
- a concurrency/WIP limit (Phase 1 should be one or two active worker sessions);
- a wall-time limit per bead;
- a circuit breaker that pauses new work when the failure rate over the last N beads crosses a configured threshold;
- a kill switch that stops dispatch cleanly;
- a daily cap on any scarce model allowance, if such a route is later approved.

The planner is the only component that creates beads. Reviewers and workers can submit proposals; the planner deduplicates and decides whether to create a fix bead. Cap the number of fix beads per review cycle.

## 10. Review policy

Do not build the initial factory around a large multi-agent review swarm. First prove the planner → tests → worker → deterministic gates loop.

When the review layer is introduced:

- Start with a Composer 2.5 reviewer in a fresh, read-only session for the baseline.
- Give the reviewer the relevant plan units, tests, and diff. Do not give it the worker's private reasoning or rely on the worker's self-assessment.
- Use a separate model session from the author. Same-model-family review is acceptable as the cheap baseline, but may share the author's blind spots; measure its results.
- Keep review personas and number of passes configurable.
- Use deterministic risk signals to increase review depth: attempted out-of-scope changes, unusually large diffs, thin coverage on changed lines, and changes spanning several areas. These signals supplement, rather than replace, the never-low list.
- CE review personas, adversarial frontier review, and CodeRabbit are optional comparison arms, not mandatory launch components.

### Changes that always require human attention

Keep these on the never-low/high-risk list for human review before merge:

- authentication or sessions;
- security-sensitive behavior, including headers;
- rate limiting;
- secrets or environment configuration;
- database schema changes or migrations;
- major dependency upgrades;
- deployment changes;
- CI or infrastructure configuration;
- large changes spanning several areas;
- any change to the factory's own verification, permissions, or merge mechanisms.

This list is a minimum, not an exhaustive definition of risky work.

### Findings format and routing

Preserve the existing findings format:

- severity: P0–P3;
- confidence: 50, 75, or 100;
- verbatim evidence from the diff/tests/plan;
- `fix_complexity`;
- `specific_fix`.

Drop findings without evidence. A Routine finding without a specific fix should be raised to Complex. Request changes for any P0, or any P1 with confidence of 75 or higher.

The initial fixer path should use Composer 2.5 workers in the baseline profile. A fix bead must be deduplicated against existing work, created by the planner, and run through the same test and gate requirements as any other bead.

### Reviewer comparison experiment

For the first 20–30 suitable beads or PRs, consider running the cheap reviewer in shadow mode against one or more stronger reviewers and manually triaging the findings. Record:
- real findings, noise, and duplicates;
- findings unique to each reviewer;
- findings by severity and risk tier;
- escaped defects later traced to merged work;
- incremental model cost or pool use and time added.

Use evidence from this comparison to decide whether a frontier/adversarial reviewer is worth reserving for selected high-risk diffs. Do not promote it to the default path solely because it has a higher general benchmark score.

## 11. Pull requests and CodeRabbit

**Decision.** Optimize for cost and reliable throughput, not minimum elapsed time. Parallel workers and non-blocking stages should provide throughput; paying for a more expensive model simply to go faster is not the default strategy.

**Initial default.** Group completed beads from a plan into a PR, rather than opening a PR for every bead. Bead-level gates still run locally before integration.

**Experiment.** Split PRs by risk tier when a plan contains high-risk work that needs a distinct human gate. Keep PR size within the current review tool's limits. Preserve bead-to-commit traceability so a problematic bead can be reverted without discarding unrelated work.

### CodeRabbit

- Do not pay for CodeRabbit in the initial setup.
- Its free tier may be used as an optional shadow-review arm, subject to verifying current limits and behavior.
- Do not assume a green status check means a review was completed. Inspect the actual review result/comments and distinguish a completed review from a rate-limited or skipped review.
- Verify the current free-plan limits, rate-limit behavior, trigger command, auto-review settings, and availability of local CLI/IDE review before implementing automation.
- If automated later, use a deterministic runner to trigger and poll for the review. Do not use an LLM worker to manage the service's rate limits or decide whether a review ran.
- A cheap LLM may triage retrieved findings, deduplicate them against other review findings, and propose fix beads. The planner remains responsible for creating those beads.

A possible future review sequence is: local gates → inexpensive/CE review → open or update PR → one CodeRabbit review if allowance is available → batch actionable fixes → re-check diff. The exact order and loop limit should be decided only after the free-tier behavior is verified. Do not build a retry loop around unverified commands or assumptions.

## 12. Integration and merge policy

**Decision.** Initially, the factory stops at an open PR. It must not merge to `main`, push directly to `main`, or enable auto-merge.

The deterministic integration queue may:
- collect passing bead commits;
- rebase or integrate them on a branch;
- run required integration gates;
- reject a batch that fails;
- create or update the PR;
- attach test, review, and provenance results.

It may not merge the PR in the initial version.

**Future.** Low-risk auto-merge may be considered only after the factory has accumulated meaningful evidence, the owner has reviewed the policy, and the owner explicitly approves enabling it. High-risk changes remain human-reviewed until the data supports a different decision. Any eventual auto-merge policy must be based on explicit path/risk rules and measured escape/revert rates, not on a model's confidence alone.

## 13. Migration from the existing workflow

The goal is to move responsibilities into a Gas City pipeline, not to nest the existing end-to-end CE orchestrator inside each worker.

| Existing capability/artifact | Initial Gas City treatment |
|---|---|
| Task/spec planning | A planner step produces beads, dependencies, file scopes, and context packs. Use the Superpowers-first workflow. |
| Classification | Deterministic pre-pass plus Composer 2.5 for residual cases in the baseline profile. |
| Implementation | Gas City dispatches isolated workers using the existing worker brief, with test writing removed. |
| Code review | Add a simple, read-only reviewer after the thin loop is stable; evaluate CE review selectively later. |
| End-to-end run command | Replace with a Gas City pipeline whose transitions, retries, and gates live in configuration/scripts. |

Preserve useful existing artifacts where compatible: the worker brief (minus test authoring), blocker format, findings schema, specificity guard, and verdict rules. Do not invoke `/lfg` inside workers.

The main workflow changes are:
- separate test-author step and mechanical red-test verification;
- per-bead worktrees and commits rather than one shared uncommitted tree;
- scope enforcement against the plan's file list;
- full test suite after each bead;
- retries based on failure class;
- deterministic status and verification records;
- PR preparation without merging.

## 14. Measurement and benchmark plan

Measurement is a core reason for using Gas City. The initial Composer 2.5 configuration is the control/baseline against which later model, role-routing, and workflow-architecture changes can be compared. Do not rely on LLM self-report as the source of truth for execution status or usage.

### Event log and run manifest

Reuse Gas City's bead/run store when it already captures the required information. For missing events, have the deterministic runner emit an append-only record (JSONL or SQLite is sufficient for the initial version).

Each run should record, where available:
- run, plan, and bead identifiers;
- experiment/profile name and immutable config revision/hash;
- pipeline stage and role;
- requested model and actual model served;
- provider and harness, including version;
- method pack/workflow and skill/plugin versions;
- effort/reasoning settings and relevant runtime parameters;
- repository base commit, spec/task version, and test/oracle version;
- attempt number, start/end timestamps, and outcome;
- gate failures, changed files, and scope result;
- reviewer findings and triage status;
- model/pool usage, cost, or before/after snapshots where observable.

Capture the human PR decision (accepted, accepted with changes, or rejected, and why). Track escaped defects such as reverts and follow-up bug beads, and trace them to the original bead and the stage that might have caught them.

### Per-stage scorecard

Track:
- correctness: required gates passed, hidden holdout/oracle results, seeded faults detected, and escaped defects;
- reliability: first-pass success, attempts, blocked outcomes, and re-planning frequency;
- efficiency: wall time, active time if available, model/pool usage or cost, and concurrency;
- review value: real-finding rate, unique real catches, severity, noise, duplicates, and time added;
- change hygiene: scope adherence, test immutability, and provenance of commits/PRs.

A useful review metric is severity-weighted unique real catches per unit of incremental cost/time. Do not count the same defect multiple times because several stages reported it. Compare quality and efficiency separately; do not let a low cost or short runtime compensate for a critical correctness failure.

### Model comparisons

Start with the Composer 2.5 baseline across all LLM-driven roles. For each model experiment:
1. State the question (for example, does a stronger planner reduce downstream worker attempts enough to justify its cost?).
2. Change one role or one model variable while keeping workflow, task set, base revision, gates, and resource limits constant.
3. Pin model IDs and effort settings; do not use a floating or hidden Auto route for a controlled model comparison.
4. Repeat each arm where practical (three runs per arm is a starting target for benchmark tasks).
5. Compare correctness first, then attempts, wall time, and cost/usage.

Test alternative role assignments only when there is a reason to believe the role is a bottleneck. Do not assume that a model's general benchmark score predicts its value as planner, test author, worker, or reviewer.

For test-author candidates:
- run generated tests against deliberately wrong implementations/seeded faults;
- mutation-test the tests against a reference implementation;
- confirm they pass on the reference and detect the seeded faults.

For planner candidates, use the same workers and compare:
- first-pass success;
- attempts and re-planning frequency;
- whether changed files stay within the planned `Files`;
- downstream gate failures.

### Workflow-architecture comparisons

Treat the factory architecture/method pack as another experimental variable, not as a permanent assumption. After the Superpowers-first baseline is stable, compare a clearly defined CE-enabled variant against it.

For a fair first comparison:
- keep Composer 2.5 assigned to the same roles in both arms;
- use the same frozen tasks, repository base commits, tests/oracles, and deterministic gates;
- document exactly which CE capabilities are added (for example, reviewer personas, review passes, or compounding), rather than comparing against an undefined “CE” bundle;
- record additional steps, model calls, elapsed time, cost/usage, findings, and downstream correctness;
- avoid changing model routing and method pack simultaneously in the first experiment.

This tests whether the selected CE capabilities improve outcomes enough to justify their complexity and resource use. It does not prove that every CE configuration is better or worse.

### Frozen task set and oracle

**Experiment.** Create a frozen task set of roughly 20 beads when the pilot repository supports it: about 10 Routine, 6 multi-file/Complex, and 4 unclear bugs, each with apply-ready specs. Adjust the mix to the actual repository rather than manufacturing unsuitable tasks.

Use an independent oracle: hidden holdout tests written by a human or a frontier model outside the factory and never shown to workers. The factory's own test-author must not write the oracle; otherwise the system is grading itself. Seed known bugs into some tasks when practical to measure detection rates without waiting for production defects.

Keep experiment arms isolated: same base revision, fresh worktrees, no sharing of implementation artifacts or conversational context between arms. Logs show what happened; controlled replay is needed to estimate what would have happened under another model or workflow.

**Keep the experiment system small.** In the first version, a script or concise report comparing run manifests is enough. A dashboard, statistical experimentation service, random holdout scheduler, and complex analytics pipeline are future possibilities only if run volume justifies them.

### Decision rules and maintenance

Before each experiment, write down the decision threshold where practical. A prior proposed starting rule was to accept the cheaper split if it is within five percentage points of the stronger arm on the holdout, median fix rounds are two or fewer, and there are no critical escapes. Treat this as a hypothesis to adapt to the project, not a universal threshold.

Change one thing at a time and tag every run with the factory config version. Re-run comparisons after material model, provider, or workflow changes, or periodically when the data volume justifies it. Avoid tuning against tiny differences when volume is low; act on material effects such as repeated correctness failures, near-zero unique findings, or large cost/time differences.

## 15. Setup phases and acceptance criteria

### Phase 0 — Discovery and architecture proposal (interactive, read-only first)

Begin with inspection rather than implementation. The purpose is to discover what the installed Gas City environment can actually do and to agree on the smallest design that meets the owner's goals.

- Inspect the current Gas City version, documentation, CLI help, harness/provider options, and available method/skill packs.
- Resolve the Cursor/Grok Build CLI and provider question before committing to a provider-specific design.
- Confirm whether the chosen provider uses a local CLI, a cloud-agent service, or another execution path.
- Check whether Composer 2.5 can be requested and identified for the intended roles; do not assume every role can use a separate model route until tested.
- Confirm how Superpowers skills/method packs are made available to headless workers.
- Inspect what Gas City already stores for bead state, intermediate artifacts, run metadata, events, and usage/costs. Reuse it where practical.
- Inspect the pilot repository and identify one bounded, machine-verifiable work type. Avoid UI work unless suitable browser/visual checks already exist or can be added proportionately.
- Map each important requirement in this brief to: native Gas City support, a small deterministic script, a proposed workaround, or unsupported/not yet verified.
- Propose the first thin vertical slice, its configuration boundary, the minimum experiment/run metadata, and how its result will be independently evaluated.

Do not write a large configuration, install new providers/packs, add dependencies, or make repository changes during the initial discovery pass. Read-only inspection and small, disposable capability probes are fine. Before consequential implementation, discuss the proposed architecture and any genuine owner decisions. Where a specific answer can be obtained by inspecting documentation or running a safe command, do that rather than asking the owner to speculate.

A comparative run of the existing workflow may be useful as a reference point, but it must not become a dependency of the new Superpowers-only launch path. If a baseline is run, record pass rate, attempts, wall time, review findings, and usage before and after. Treat pool names, limits, and exhaustion behavior as current facts only after verification.

**Acceptance:** a concise discovery report that distinguishes verified facts from assumptions, a requirement-to-capability map, a recommended minimal design with trade-offs, a chosen pilot, a clear list of any owner decisions/approvals needed, and agreement on the first implementation slice. No unverified provider or model assumptions are embedded in the configuration.

**Bootstrap checkpoint (December 6, 2026).** `first-factory` runs in Docker Compose on Linux ARM64 with Gas City 1.5.1, Beads 1.3.2, and Dolt 2.6.0. The dependency-free Go pilot is a local-only rig. The [runbook](../../README.md) records how to start it and sign in to Cursor inside the container. The direct read-only Cursor CLI probe requested `composer-2.5`, reported login authentication and `Composer 2.5` in its initialization event, and returned `FACTORY_SMOKE_OK` with usage metadata and no tool calls. This verifies the container CLI route, not a Gas City-dispatched role or an independent server-side model identifier. No factory work is dispatched and no publishing is configured. The next slice will stage pinned Superpowers skills and implement separate test-author and worker roles; the upstream pack’s shared implementer continuation does not meet that separation as shipped.

**Billing checkpoint (December 6, 2026).** The owner confirmed on-demand usage is off and reported 0% first-party and 7% third-party usage before the smoke test. These are account-level observations, not per-run billing measurements.

### Phase 1 — Thin Superpowers-first loop and minimum experiment substrate

Build only:
- planner and classifier;
- separate test-author step;
- one or two worker sessions;
- a fresh worktree per bead;
- context packs and file-scope enforcement;
- deterministic per-bead gates;
- basic failure handling and integration/PR queue;
- versioned baseline profile (Composer 2.5 for every LLM role);
- run manifest and basic event/usage logging sufficient to identify and compare runs.

Do not add a second provider, paid service, reviewer swarm, experiment dashboard, generalized A/B platform, or automatic merge. Do not hard-code the model into prompts where role routing can be configured. Keep the configuration surface small and documented.

**Pilot checkpoint (December 6, 2026).** The [catalog-whitespace pilot](../../PILOT_RUNBOOK.md) passed its first live run, `run-Sf0oHzTS` / `ff-s9y`; see the [setup record](../../FACTORY_SETUP.md#what-we-learned-and-verified) for commit and artifact references. One Formula v2 scope routes separate test-author and implementer roles configured for Composer 2.5, with pinned Superpowers skills. The controller checks the test-only commit before handing it to the separate implementation worktree, then verifies a production-only commit against the test suite and an independent CLI oracle. The offline rehearsal exercised the successful handoff and confirmed that a test that passed too early, a worker edit to the tests, and an implementation that fooled the supplied tests were rejected. The workspace cap is two because the deterministic dispatcher consumes a session; the launcher admits one pilot workflow at a time. This fixed, local task stops at a reviewable diff; it does not yet satisfy the broader Phase 1 batch, role-model verification, planner, or PR-queue criteria below.

**Scope/isolation checkpoint (December 7, 2026).** The isolated no-model `isolation` rehearsal now separately rejects an unauthorized test edit and a committed non-test out-of-scope file. A subsequent run starts clean in both worktrees at the same base/profile/config and passes without inheriting either failed commit or retained dirty/untracked residue; `main` is unchanged. Production gates and live configuration were not changed. This verifies those bounded pilot safeguards, not planner/classifier integration, a broader live batch, quota/model-error handling, per-role served-model identity, or PR delivery. See [setup record](../../FACTORY_SETUP.md#what-we-learned-and-verified) and [rehearsal commands](../../PILOT_RUNBOOK.md#reproduce-the-setup).

**Provider-error checkpoint (December 7, 2026 — unresolved).** An isolated synthetic quota-startup-error probe observed two automatic Cursor CLI starts from one workflow launch, both requesting `composer-2.5`, with the workflow still pending. No model fallback occurred in the captured calls, but quota-specific stopping/backoff is not established; the probe ended after the second start, not after proving an unbounded loop. No real model request, provider change or live mutation occurred. The owner subsequently approved a deterministic guard using native GC controls with unchanged routing and safeguards. The original slung-root experiment failed after red. The revised offline candidate using native formula cook (worker routes on leaves, not the root) passed synthetic quota, rate-limit and unavailable-model restart recovery plus normal dispatch. This does not repair slung runs or establish real account behavior. It is **not installed**; production inputs remain unchanged. See the [setup checkpoint](../../FACTORY_SETUP.md#current-phase-1-blocker-provider-error-stopping) before changing the launcher or broadening unattended dispatch.

**Acceptance:**
- A small pilot batch (target around 10 beads where the repository and task volume make that practical) with tests authored before implementation completes with all required gates enforced mechanically;
- Composer 2.5 is confirmed as the served model for each LLM-driven role, or any unsupported role is explicitly surfaced for owner decision;
- a deliberate worker attempt to edit a test is rejected;
- a deliberate out-of-scope file change is rejected;
- a failed bead leaves no residue for later beads;
- a quota/model error does not cause a tier-up or unapproved provider switch;
- every bead/run has an inspectable status, config/profile identity, and links to its important intermediate artifacts;
- the same task can be rerun from the same base commit under the same profile;
- the factory stops at a PR and does not merge.

### Phase 2 — First controlled model comparisons and review layer

Add one inexpensive read-only reviewer in a fresh session, using Composer 2.5 for the baseline. Run selected alternative models as shadow/comparison arms, changing one role at a time. Use a small frozen task set and an independent oracle. Optionally evaluate CodeRabbit's free tier after verifying its current behavior and limits.

**Acceptance:** a comparison report that separates stage-artifact assessment from downstream pipeline outcomes, including independent correctness, first-pass success, attempts/fix rounds, scope adherence, wall time, usage/cost where available, and review findings; an owner-reviewed decision about which model/role changes are worth keeping. No alternative model becomes a default merely because it was included in the experiment.

### Phase 3 — Workflow-architecture comparisons and operating profiles

Once the baseline is stable, compare the Superpowers-first architecture with one clearly defined CE-enabled variant, keeping Composer 2.5, task set, base commits, and deterministic gates constant as practical. If useful, introduce named operating profiles for different priorities—for example, cost-conscious versus speed/quality-first—by changing configuration rather than rewriting the factory.

**Acceptance:** a documented comparison of the tested architecture variants and a decision on whether any CE capabilities should be retained. At least one alternate operating profile can be selected without changing core orchestration code. Any added spend or provider still requires owner approval.

### Phase 4 — Operational hardening and measured autonomy

Add circuit breakers, a kill switch, a daily digest, improved scorecards/dashboards only if needed, and bounded recovery. Review whether low-risk auto-merge is justified, but leave it disabled unless the owner explicitly approves a documented policy. Keep high-risk work under a human merge gate.

**Acceptance:** the factory can pause safely, explain blocked work, report its own throughput and resource consumption, and produce evidence-based recommendations for any proposed increase in autonomy.

## 16. Open verification checklist

These questions must be resolved before the affected functionality is configured. They are not invitations to guess.

- [ ] What is the current supported CLI and harness for the Cursor/Grok Build environment? The earlier research notes claimed Cursor was renamed Grok Build and that a unified `grok` CLI replaced `cursor-agent`; this is unverified. Confirm from current official documentation and the installed environment.
- [ ] Does Gas City's Cursor provider invoke a local CLI, Cursor Cloud Agents, or something else? Do not assume the old CE Task-tool behavior maps directly to Gas City agents.
- [ ] Is Composer 2.5 currently available through the selected harness for every intended LLM-driven role, and what is the correct command to list/verify model IDs?
- [ ] Does headless execution load Superpowers skills/method packs? If not, what is the supported way to vendor or expose the required skills? Pin the version so a plugin update cannot silently change behavior.
- [ ] What happens to explicit model slugs after the relevant pools reach 100%? Which Auto model/route is used, and can it be identified?
- [ ] Which model do any review sub-agents use in headless mode? Ensure a multi-persona review cannot silently spend frontier allowance on every persona.
- [ ] Can the CLI/provider expose per-run usage and actual model served? If not, use before/after usage snapshots and mark attribution as approximate.
- [ ] What does Gas City's bead store already record? Avoid creating a duplicate event store without a reason.
- [ ] What are CodeRabbit's current free-tier limits, rate-limit signals, trigger commands, and local-review options?
- [ ] Does a `pi` preset or harness exist? This matters only if a non-Cursor provider is considered later.
- [ ] What are the practical setup requirements and effort for the current Gas City version? A prior report estimated a full day for experienced engineers; verify rather than treating that estimate as fact.
- [ ] Which pilot repository and task type provide reliable automated verification?

## 17. Rules for the setup assistant

- Do not add Pi, OpenAI, another provider, or API keys unless the owner asks.
- Do not add subscriptions or incur unapproved paid spend.
- Do not let workers edit tests, the approved spec, the plan file, or factory configuration.
- Do not run `/lfg` inside workers.
- Start with Superpowers only; do not install or activate CE workflow components as launch dependencies.
- Use Composer 2.5 as the initial baseline for all LLM-driven roles where supported; report unsupported roles rather than silently substituting.
- Do not silently substitute unavailable models or use floating/fast aliases as replacements.
- Keep model routing, workflow/method pack, review depth, and concurrency configurable by versioned profiles where practical; do not hard-code the launch profile into prompts.
- Record the profile/config revision and run manifest for each run. Do not build a bespoke experiment platform in the initial version.
- Do not move up a model tier on quota or rate-limit errors.
- Do not create backlog automatically; workers and reviewers propose, the planner decides.
- Do not run workers in a shared working tree.
- Do not merge to or push to `main`; do not enable auto-merge.
- Do not trust a worker's self-report in place of deterministic gate results.
- Inspect first, then discuss the recommended architecture before consequential implementation. Ask focused questions only where owner intent, trade-offs, or approval are genuinely needed.
- Report verification results and unresolved assumptions before building on them.
- Keep the brief synchronized with verified implementation choices; distinguish decisions from proposed mechanisms and record meaningful deviations.
- If a requirement cannot be implemented with the verified Gas City capabilities, explain the limitation and propose the smallest safe alternative. Do not invent configuration keys or pretend an unsupported feature exists.

## 18. Metrics to record per bead

At minimum, record:

- plan and bead ID;
- tier and reason for classification;
- requested model and actual model served, where observable;
- profile name and immutable config revision/hash;
- provider/harness version, workflow/method-pack and skill versions;
- factory config/version;
- attempt count and wall time;
- gate outcomes and failure categories;
- changed files and scope result;
- review findings, triage result (real/noise/duplicate), and whether each was fixed;
- final outcome (passed, blocked, rejected, or merged later by a human);
- any revert or follow-up bug traceable to the bead;
- daily model-pool usage snapshot.

## 19. Prior research notes — unverified reference only

The following points came from prior research/chat notes and were not validated in a live Gas City environment. They are context for Phase 0 verification, not instructions to configure the system.

- The notes referred to Gas City v1.5.1 and a set of built-in harnesses including `cursor`, `codex`, and `pi`. Confirm the installed version and current harness list.
- The notes listed method packs such as `build-basic`, `bmad-build`, `compound-build`, `superpowers-build`, and `gstack-build`, with shared variables such as `review_mode` and `max_iterations`. Confirm current names and supported configuration before use.
- The notes suggested method-pack skills might not be linked into Cursor workers and may need to be vendored into the repository (for example, under `.cursor/skills` or in `AGENTS.md`). Verify the supported current mechanism; do not assume these paths are correct.
- The notes claimed `gc costs` meters only selected providers and may not expose Cursor-provider spend. Verify current cost accounting. If per-run usage is unavailable, use dashboard snapshots and mark stage-level attribution as approximate.
- The notes suggested there may be no native escalate-on-failure behavior and included an untested escalation formula. Do not depend on that formula; implement bounded error handling only with verified Gas City primitives or deterministic scripts.
- The notes discussed GitHub native merge-queue limitations for personal/private repositories and suggested Gas City's refinery or Mergify as alternatives. Verify current repository eligibility and whether the chosen integration path works with the selected workers. This is not a reason to enable merging.
- Prior benchmark notes reported Terminal-Bench 4.1 scores of approximately: Grok 4.7 38.8, Haiku 40.0, Sonnet 5.5 63.9, Sol 6.2 61.5, Astra 6.2 62.1, and Opus 5.5 about 65.8. This is a terminal-agent benchmark and weak evidence for planning, test writing, or code review.
- Prior vendor-run MacroscopeBench notes reported reviewer recall/precision/cost estimates: Sol 6.2 High 73.8% / 91.6% / about $0.69 per review; Astra 6.2 High 77.4% / 90.0% / about $2.17; Opus 5.5 Max 83.8% / 84.0% / about $11.58; Sonnet 5.5 High recall 59.0%. These results are vendor-reported and should not determine routing without local comparison.
- Prior token price notes (input, cache read, output per million tokens) were: Composer 2.5 $0.50 / $0.20 / $2.50; Grok 4.7 $2 / $0.50 / $6; Opus 5.5 $4 / $0.20 / $20; Sol 6.2 $2 / $0.10 / $10; Astra 6.2 $8 / $0.40 / $40. Verify current prices and whether these prices apply to the actual route/account.
- Some earlier notes used older model names, including Opus 4.6 and Composer 2. Always verify current IDs and pricing.

## 20. Suggested opening instruction for Sol

The owner can use the following as the first message when starting an interactive setup session:

> Read this entire setup charter before acting. Treat it as the statement of goals, constraints, current decisions, and hypotheses—not as a fully verified technical specification. I want to work through the setup interactively because neither of us should assume we know how every part of the current Gas City implementation behaves.
>
> Start with a read-only discovery pass. Inspect the installed Gas City version, CLI help, current harness/provider options, relevant docs, available method/skill packs, and the pilot repository. Check what the system already provides for orchestration, bead state, artifact storage, run metadata, model selection, and usage reporting. Do not start by writing a large config or installing anything.
>
> Then give me a concise report of what is verified, what is unsupported or uncertain, and what that means for the design. Map the key requirements in this brief to native features, small deterministic scripts, workarounds, or gaps. Recommend the smallest working architecture that starts with Composer 2.5 and Superpowers, preserves stage artifacts, and supports basic controlled comparisons from the beginning.
>
> In particular, design the measurement approach to assess both (1) the quality of intermediate outputs such as plans and tests and (2) whether those outputs improve downstream results when the same downstream configuration is used. We also need independent acceptance checks so the factory is not grading itself. Keep this lightweight; do not build a separate benchmarking platform.
>
> Before consequential implementation, walk me through the important design choices and trade-offs and ask only for decisions that genuinely require my input. After we agree, build and verify one small vertical slice at a time. Show me actual configs, artifacts, commands, and test results. Update this charter when implementation reality changes a proposed mechanism, while preserving the underlying goals. Do not add paid services, providers, API keys, or change merge/safety behavior without my approval.

## 21. References to check during setup

- Gas City guides: `https://docs.gascity.com/guides` (especially harness recipes and configuring an agent).
- Compound Engineering plugin: `https://github.com/EveryInc/compound-engineering-plugin` (for selected future capabilities only).
- Cursor usage limits: `https://cursor.com/help/models-and-usage/usage-limits` (verify current plan behavior).
- The owner's Notion “Software factories” research pages (treat all untested configurations and claims as unverified).
