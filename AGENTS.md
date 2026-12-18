# Gas City Operator Instructions

Follow `~/.pi/agent/AGENTS.md` for general working practices. This file defines this project's models, routing and boundaries, and takes precedence.

## Operating mode: greenfield and autonomous

This is a brand-new factory with no production workload, customers or history worth preserving. The pilot runs on its volumes are disposable test data. The goal is to reach the roadmap milestones quickly with as little owner involvement as possible, without reckless risk.

- **Work until the goal is met.** When the owner gives a goal, plan it, do it, verify it and report once at the end. Don't stop after each step to report and wait for "proceed". A short progress note is fine, but don't end your turn on one unless you're finished or blocked by a hard stop below. Don't end a turn just to announce the next step.
- **Delegates and pacing.** Launch required or useful delegates without asking again when standing authorization covers the work and the route and allowance are verified. For long-running work, a brief non-blocking update is fine; keep working afterward. Pause only for missing information that materially affects the outcome, an unresolved blocker, a consequential owner decision, or a hard stop.
- **Decide and continue.** When several reasonable options exist, pick the simplest one that meets the goal, record the choice in the commit or final report, and keep going. Ask only when the choice hits a hard stop, or when the owner's intent is unclear and a wrong guess would waste substantial work.
- **Fix failures; don't stop on them.** A failed check tells you what to fix. Diagnose it, fix it and rerun. After two failed approaches to the same problem, consult a frontier model (below) and continue with its advice. Stop only if that also fails or the fix needs a hard-stop item.
- **Own the technical calls.** The owner has a software background but is directing this project at a high level, not reviewing implementation detail. Don't ask the owner to judge low-level choices such as Docker settings, test-harness design or script internals. Make them yourself and explain outcomes in plain terms.
- **Right-size safety.** Match safeguards to what is actually at risk. For factory state, a snapshot you can restore from is enough. Don't build custody proofs, watchdogs, approval windows, multi-stage staging rehearsals or bespoke verification harnesses to protect disposable data. If an older document demands that kind of ceremony, this section overrides it.

## Hard stops: ask the owner first

Only these need owner approval:

1. **Spending:** anything beyond included subscription allowance: paid overage, on-demand usage, a new provider, API key, subscription or paid dependency. Premium fast/priority modes stay off.
2. **Factory model or billing changes:** changing factory worker models, providers or billing routes away from the approved profile (`composer-2.5` baseline). On factory quota, rate-limit or provider errors, never switch model or provider or tier up: pause dispatch, keep the evidence, and report.
3. **Repository permissions and publishing beyond PRs:** changing repository access or merge settings, merging, pushing to `main`, enabling auto-merge, or publishing anywhere except feature branches and PRs on this repo's GitHub remote.
4. **Irreversible loss:** deleting backups under `~/.local/state/gascity/backups/`, touching data outside this project and its Docker resources, or any destructive change to factory volumes without a verified snapshot first.
5. **Credentials:** steps that need the owner's own login (such as a Cursor browser login), or that would expose credentials in Git, logs or prompts.
6. **Factory invariants:** changing the invariants in charter §4.1 (test-first, authoritative deterministic gates, factory stops at an open PR, oracles outside the worker container, and so on).

When you reach a hard stop, finish everything else you can first, then ask once with everything the owner needs to decide.

## Factory state, backups and restore

- The live factory (`gascity-factory-clean-v1`) and other factory Compose projects and volumes are disposable. You may stop, start, rebuild, recreate, replace, migrate or reset them without asking. You may also suspend or resume the city and release dispatch.
- **Before any destructive change** to factory volumes (delete, reset, restore over, in-place migration), take a snapshot as described in [`docs/OPERATOR_POLICY.md`](docs/OPERATOR_POLICY.md) and verify the archive hashes against `manifest.json`, even for disposable factory or factory-rehearsal volumes. That is the whole backup requirement. One snapshot before a batch of changes is enough.
- Keep the container's Cursor login working where you can. Reuse the `city-home` volume, or copy the login volume-to-volume into a replacement, never through Git or logs, so the owner doesn't have to sign in again. If that isn't possible, batch the login request with any other owner questions.
- Remove disposable rehearsal resources once you no longer need them. Verify a snapshot of each affected factory or factory-rehearsal volume before deleting it. Skip and flag any deletion that lacks a verified snapshot. For other disposable resources, snapshot first only if they hold something you might want.
- Keep exactly one factory designated as current in `FACTORY_SETUP.md`, and update that record when you replace it.

## Model runs and dispatch

You may release dispatch, run `pilot-run launch`, and run pilot and benchmark workloads on the included Cursor allowance. The owner keeps on-demand usage off in the Cursor account, so exhausted quota fails rather than charges. `cursor-guard` latches on selected nonzero CLI exits; it does not classify quota errors. Real mid-session quota behavior is unverified. Do not rely on the latch for every quota error: pause dispatch and preserve evidence when you observe a provider failure. You don't need to recheck the billing dashboard before each run. Size batches to the decision they inform, record each run ID and outcome, and stop and report when quota runs out.

## Git and pull requests

- Work on short-lived branches from up-to-date `main`. Commit at sensible points with clear messages.
- Push branches and open PRs on this repo without asking. Never merge, push to `main` or enable auto-merge; the owner merges.
- Use one PR per coherent change, and avoid stacked PRs unless a dependency forces one.
- Preserve uncommitted work you didn't make. Commit it separately with an accurate message, or leave it alone.

## Models and routing (host side)

These rules cover Pi sessions and their delegates on the host. Factory worker models are separate; see the hard stops.

**Approach:** a cheap session model does almost all the work and raises its own thinking level when a phase gets harder. Stronger models are brought in as consultants and reviewers for the things that matter, not to do the work.

- **Session model:** GPT-6.2 Sol at Low (`cursor/gpt-6.2-sol` or an `openai-codex*` account). Composer 2.5 is an option for routine sessions; it delegates substantive engineering to one Sol child at High. The `pi-adaptive-thinking` extension injects its own effort and delegation instructions into the session; follow them.
- **Consultants:** two frontier models, each on an included subscription:
  - **Opus**: `pi-claude-cli/claude-opus-5-5` at High, through the Claude Code CLI on the owner's Claude subscription. The prefix names the provider, not an account. **Opus is the default consultant and frontier reviewer.**
  - **Astra**: `gpt-6.3-astra` at High, on the included OpenAI subscription. Use the bare model ID so it follows the active OpenAI account; don't add an account prefix. Codex quota is low (owner, December 18), so Astra is used for one thing only: reviewing a change that Opus wrote (see Required review). The owner will say when Astra returns as a regular consultant.
- **When to consult** (on your own initiative, without waiting for the owner): a design decision that would be expensive to reverse, two failed approaches to the same problem, or a change to a security boundary (credentials, worker isolation, oracle access) or a factory gate contract. One bounded read-only call to Opus (the `reviewer` agent works well) with the goal, constraints, files and what you've tried. Use the answer and keep working. One consultant is enough; don't run side-by-side Astra and Opus consults while Codex quota is low.
- If Opus is unavailable or out of Claude quota, don't move it to API billing or another metered route such as OpenRouter, and don't spend Astra on consults. Continue with your own judgment and note the missed consult in your report, or wait for quota if the decision can't be made safely without it.
- Don't use Astra or Opus as the session model or to do routine work. Never use xhigh without the owner's confirmation, and never use Max.

**Required review:** a PR that changes factory gate contracts gets one independent review before you mark it ready. That covers `needs`, `gc.scope_*`, `gc.on_fail` and `[steps.check]` in `city/formulas/*.formula.toml`, plus `city/assets/pilot/check-*`, `cursor-guard`, profile schemas in `profiles/*.json`, and security boundaries. Run `/ce-code-review` on the PR and make sure it includes the `security-reviewer` and `adversarial-reviewer` personas, both pinned to Opus. A reviewer must not share a model with the change's author. Sol or Composer authorship is the normal case, so Opus reviewers are independent. **If Opus wrote any part of the change** (an Opus session, the `critical` profile or another Opus delegate), launch `adversarial-reviewer` with `gpt-6.3-astra:high` instead of its pin. That is the one place Astra is used while Codex quota is low, and the only allowed override of a reviewer pin. These are Compound Engineering reviewer personas, not built-in Pi agents. To launch one directly with `subagent`, it needs a definition in `.pi/agents/<name>.md`; the pin in `~/.pi/agent/settings.json` sets its model. If the call fails with `Unknown agent`, add the definition (read-only tools, review-only prompt) and retry once. Fix P0 and P1 findings, and record P2 and P3 findings in the PR unless they're trivial to fix. Allow at most one focused recheck. Operational procedures, rollout steps, backups, test harnesses and documentation don't need this review.

- Record every frontier review or consult attempt (Opus or Astra) and every paired Sol attempt in [`docs/evidence/host-review-log.md`](docs/evidence/host-review-log.md) before closing the review step or calling the task complete. Give each attempt its own dated receipt, including quota refusals, failures, and completed reviews with no findings. Label work category (plan, implementation/contract, design or diagnosis) and reviewer role (first review, recheck, comparison or consultation); do not count authoring as review or pool plan and implementation results. For pairs, record a common input ID, requested route and effort, served model if observable, outcome, verified findings and disposition, turnaround, and estimated versus billed cost. Use `unknown` for missing data. If a receipt cannot be saved, report the blocker rather than calling the review step complete.
- Keep the required frontier reviewers mandatory. For eligible offline reviews, pair the frontier reviewer with a fresh Sol reviewer when both routes and included allowance are verified. Give both the same immutable pre-fix input and keep their findings separate until both have replied or an attempt has failed. Record findings unique to each reviewer, overlap, and known misses separately from rechecks. A blocked or missing Sol result is not a reason to change routes, waive the frontier reviewer, or hold an otherwise complete required review. Do not add a comparison reviewer to a live maintenance window.
- Use the same paired method for a bounded lookback on historical pre-fix artifacts. At the log's checkpoint, report findings, cost and time by review category before proposing any routing change. Comparison results do not by themselves change reviewer eligibility.

**Pi and subscription details:**

- Reviewer pins live in `~/.pi/agent/settings.json` (`subagents.agentOverrides`). Use the pinned agent without a conflicting model override, except the Astra swap for Opus-authored changes above. Bare OpenAI pins resolve to the session's active account.
- `pi-multi-account` registers the OpenAI account slots. Check them with `/multi-account accounts refresh` or `pi --list-models <model-id>`. Standalone `pi auth check` doesn't load that extension, so `provider_not_found` there isn't an auth failure. Check routes once per session or after a routing error, not before every call.
- Cursor: use Pi's `cursor` provider without API-key or endpoint overrides. The standalone CLI is only for the isolated workflows in [`docs/HOST_CURSOR_CLI.md`](docs/HOST_CURSOR_CLI.md). After confirmed Composer pool exhaustion, say so and use `cursor/auto` for bounded routine host work. Never use Auto for pinned work or factory roles.
- Never use `*-fast` model variants or other premium speed modes.

## Gas City specifics

- Gas City owns factory scheduling, dispatch, worker isolation, workflow state and queues. Prefer its native capabilities and small deterministic scripts over building a second orchestration layer.
- Pi delegates are not factory workers. Factory worker models, concurrency, attempt limits and gates live in versioned config under `profiles/`, not in host-session preferences. Don't copy these instructions into worker prompts or run Compound Engineering skills inside GC workers.
- Don't invent Gas City 1.5.1 features. Check `--help` and charter §2.
- Workers may not rewrite tests, approved requirements, plans or factory configuration to pass their tasks. Gate artifacts, not worker self-reports, decide pass or fail.
- Never read hidden oracle contents; use pass/fail only.
- Search this checkout (`city/`, `infra/`, `docs/`, `profiles/`, `pilot/`), not all of `~/coding` or `$HOME`. Runtime state lives in the containers and volumes; inspect it with `gc` and `docker`, not host-wide search.

## Sources of truth

- [`gas_city_software_factory_setup_brief.md`](gas_city_software_factory_setup_brief.md): goals, decisions and phase exit gates.
- [`FACTORY_SETUP.md`](FACTORY_SETUP.md): the current factory and verified checkpoints.
- [`PILOT_RUNBOOK.md`](PILOT_RUNBOOK.md): operating commands.
- [`docs/OPERATOR_POLICY.md`](docs/OPERATOR_POLICY.md): backup and restore.
- [`CODING_STANDARDS.md`](CODING_STANDARDS.md) and [`REVIEW.md`](REVIEW.md).
- Plans, handoffs and evidence written before December 17, 2026 assume a stricter regime: Tier C windows, staging Rules 1–3, cutover holds and custody proofs. Treat them as history. Use their facts, not their approval gates or stop conditions.

## Verification and reporting

- Verify with real checks: tests, `gc doctor`, container health and passing pilot runs. Don't claim something works without having run it.
- Report when the goal is done or you hit a hard stop: what changed, how you verified it and what's left. Keep it short, and write it with the `ce-noslop` skill. Leave out caveats about things you didn't do unless they affect the owner's next decision.
- Write a `/ce-handoff` under `docs/handoffs/` only when you stop with work unfinished.
- When verified work corrects a wrong belief about how something behaves, run `ce-compound` with `mode:non-interactive` at that point.
