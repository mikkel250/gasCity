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
- **Frontier roles:** two frontier models from different families, each on an included subscription. `~/.pi/agent/frontier.json` names the current model for each family, which family is **primary**, how freely the **secondary** may be used (`secondaryUse`), and how each is billed. Read it once per session (`~/.pi/agent/bin/frontier` prints it). Refer to the roles, not model names, in briefs, docs and plans. The owner switches roles with `frontier primary <family>` or `frontier secondary <use>`, which also repoints the reviewer pins and the extension's `critical` profile.
  - **Primary:** the default consultant and frontier reviewer. Use it freely wherever it adds value (below); don't ration it.
  - **Secondary:** always used for author-conflict reviews (below). With `secondaryUse: normal`, also used for side-by-side consults. With `author-conflict-only`, nothing else.
- **When to consult the primary** (on your own initiative, without waiting for the owner): before carrying out a multi-step plan or a design that would be expensive to reverse; after one failed approach to a code or logic problem (environment failures such as a daemon down, network errors or rate limits don't count); and for any change to a security boundary (credentials, worker isolation, oracle access) or a factory gate contract. Make one bounded read-only call (the `reviewer` agent works well) with the goal, constraints, files and what you've tried. Use the answer and keep working.
- **Side by side:** when `secondaryUse` is `normal`, send the highest-stakes calls (a security boundary, a gate contract design, or an architecture choice that's hard to undo) to both roles independently, then reconcile. Where they disagree, decide and record why.
- **Out of quota:** if the primary is out of quota, use the secondary for required reviews whatever `secondaryUse` says. For consults, continue with your own judgment and note the missed consult in your report, or wait if the decision can't be made safely without one. Never move a frontier model to API billing or another metered route such as OpenRouter.
- Don't use a frontier model as the session model or for routine work. Never use xhigh without the owner's confirmation, and never use Max.

**Reviews:**

- **Required review:** a PR that changes factory gate contracts or security boundaries gets an independent review before you mark it ready. That covers `needs`, `gc.scope_*`, `gc.on_fail` and `[steps.check]` in `city/formulas/*.formula.toml`, plus `city/assets/pilot/check-*`, `cursor-guard`, profile schemas in `profiles/*.json`, and security boundaries. Run `/ce-code-review` on the PR and make sure it includes the `security-reviewer` and `adversarial-reviewer` personas, which are pinned to the primary. These are Compound Engineering reviewer personas, not built-in Pi agents. To launch one directly with `subagent`, it needs a definition in `.pi/agents/<name>.md`; the pin in `~/.pi/agent/settings.json` sets its model. If the call fails with `Unknown agent`, add the definition (read-only tools, review-only prompt) and retry once.
- **Other code PRs:** a PR that changes code, scripts or configuration gets one primary review of the diff (`adversarial-reviewer` or the `reviewer` agent) before you mark it ready. Documentation-only PRs skip it.
- **Author conflict:** a reviewer must not be the model that wrote the change. If the primary model wrote any part of it (a primary-model session, the `critical` profile or another primary delegate), launch `adversarial-reviewer` with the secondary model and thinking level from `frontier.json` instead of its pin. This is the only allowed override of a reviewer pin.
- Fix P0 and P1 findings, and record P2 and P3 findings in the PR unless they're trivial to fix. Allow at most one focused recheck. Operational procedures, rollout steps, backups and test harnesses don't need a required review.
- **Review log:** record required reviews, author-conflict reviews and side-by-side consults in [`docs/evidence/host-review-log.md`](docs/evidence/host-review-log.md), one dated entry each, including quota refusals, failures and reviews with no findings. Give the work category (plan, implementation/contract, design or diagnosis), the reviewer role and served model, the outcome, verified findings and their disposition, and turnaround. Use `unknown` for missing data. Ordinary consults and other code-PR reviews only need a line in the PR or final report.

**Pi and subscription details:**

- Reviewer pins live in `~/.pi/agent/settings.json` (`subagents.agentOverrides`). Use the pinned agent without a conflicting model override, except the author-conflict swap above. Bare OpenAI pins resolve to the session's active account.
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
