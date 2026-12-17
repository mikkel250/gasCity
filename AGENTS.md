# Gas City Operator Instructions

Follow `~/.pi/agent/AGENTS.md` for model routing, spending safeguards and reviewer pins. The rules below take precedence for this project.

## Operating mode: greenfield and autonomous

This is a brand-new factory with no production workload, customers or history worth preserving. The pilot runs on its volumes are disposable test data. The goal is to reach the roadmap milestones quickly with as little owner involvement as possible, without reckless risk.

- **Work until the goal is met.** When the owner gives a goal, plan it, do it, verify it and report once at the end. Don't stop after each step to report and wait for "proceed". A short progress note is fine, but don't end your turn on one unless you're finished or blocked by a hard stop below.
- **Decide and continue.** When several reasonable options exist, pick the simplest one that meets the goal, record the choice in the commit or final report, and keep going. Ask only when the choice hits a hard stop, or when the owner's intent is unclear and a wrong guess would waste substantial work.
- **Fix failures; don't stop on them.** A failed check tells you what to fix. Diagnose it, fix it and rerun. After two failed approaches to the same problem, consult Astra (below) and continue with its advice. Stop only if that also fails or the fix needs a hard-stop item.
- **Own the technical calls.** The owner has a software background but is directing this project at a high level, not reviewing implementation detail. Don't ask the owner to judge low-level choices such as Docker settings, test-harness design or script internals. Make them yourself and explain outcomes in plain terms.
- **Right-size safety.** Match safeguards to what is actually at risk. For factory state, a snapshot you can restore from is enough. Don't build custody proofs, watchdogs, approval windows, multi-stage staging rehearsals or bespoke verification harnesses to protect disposable data. If an older document demands that kind of ceremony, this section overrides it.

## Hard stops: ask the owner first

Only these need owner approval:

1. **Spending:** anything beyond included subscription allowance: paid overage, on-demand usage, a new provider, API key, subscription or paid dependency. Premium fast/priority modes stay off.
2. **Factory model or billing changes:** changing factory worker models, providers or billing routes away from the approved profile (`composer-2.5` baseline). On quota, rate-limit or provider errors, never switch model or provider or tier up: pause dispatch, keep the evidence, and report.
3. **Publishing beyond PRs:** merging, pushing to `main`, enabling auto-merge, or publishing anywhere except feature branches and PRs on this repo's GitHub remote.
4. **Irreversible loss:** deleting backups under `~/.local/state/gascity/backups/`, touching data outside this project and its Docker resources, or any destructive change to factory volumes without a verified snapshot first.
5. **Credentials:** steps that need the owner's own login (such as a Cursor browser login), or that would expose credentials in Git, logs or prompts.
6. **Factory invariants:** changing the invariants in charter §4.1 (test-first, authoritative deterministic gates, factory stops at an open PR, oracles outside the worker container, and so on).

When you reach a hard stop, finish everything else you can first, then ask once with everything the owner needs to decide.

## Factory state, backups and restore

- The live factory (`gascity-factory`) and every other `gascity-factory-*` Compose project and volume are disposable. You may stop, start, rebuild, recreate, replace, migrate or reset them without asking. You may also suspend or resume the city and release dispatch.
- **Before any destructive change** to factory volumes (delete, reset, restore over, in-place migration), take a snapshot as described in [`docs/OPERATOR_POLICY.md`](docs/OPERATOR_POLICY.md) and confirm `manifest.json` and the archive hashes exist. That is the whole backup requirement. One snapshot before a batch of changes is enough.
- Keep the container's Cursor login working where you can. Reuse the `city-home` volume, or copy the login volume-to-volume into a replacement, never through Git or logs, so the owner doesn't have to sign in again. If that isn't possible, batch the login request with any other owner questions.
- Remove disposable rehearsal containers and volumes once you no longer need them. Snapshot first if they hold something you might want.
- Keep exactly one factory designated as current in `FACTORY_SETUP.md`, and update that record when you replace it.

## Model runs and dispatch

You may release dispatch, run `pilot-run launch`, and run pilot and benchmark workloads on the included Cursor allowance. The owner keeps on-demand usage off in the Cursor account, so exhausted quota fails rather than charges, and `cursor-guard` latches on quota errors. You don't need to recheck the billing dashboard before each run. Size batches to the decision they inform, record each run ID and outcome, and stop and report when quota runs out.

## Git and pull requests

- Work on short-lived branches from up-to-date `main`. Commit at sensible points with clear messages.
- Push branches and open PRs on this repo without asking. Never merge, push to `main` or enable auto-merge; the owner merges.
- Use one PR per coherent change, and avoid stacked PRs unless a dependency forces one.
- Preserve uncommitted work you didn't make. Commit it separately with an accurate message, or leave it alone.

## Host routing and Astra

- The session model does the work directly by default, including complex and cross-cutting work.
- **Consult Astra on your own initiative**, without waiting for the owner to suggest it, when a design decision would be expensive to reverse, when two approaches to the same problem have failed, or before changing a security boundary (credentials, worker isolation, oracle access) or a factory gate contract. Give it the goal, constraints, relevant files and what you've tried. A consultation is one bounded call. Use the answer and keep working.
- **Required review:** a PR that changes factory gate contracts gets one independent review before you mark it ready. That covers `needs`, `gc.scope_*`, `gc.on_fail` and `[steps.check]` in `city/formulas/*.formula.toml`, plus `city/assets/pilot/check-*`, `cursor-guard`, profile schemas in `profiles/*.json`, and security boundaries. Run `/ce-code-review` on the PR; its security and adversarial reviewers are pinned to Astra in `~/.pi/agent/settings.json`. Fix P0 and P1 findings, and record P2 and P3 findings in the PR unless they're trivial to fix. Allow at most one focused recheck after fixes. If the recheck still finds gaps in the same contract, rethink the design instead of patching it again.
- Operational procedures, rollout steps, backups, test harnesses and documentation don't need Astra review.
- Add one line per required review to [`docs/evidence/host-review-log.md`](docs/evidence/host-review-log.md).
- Cursor on the host: use Pi's subscription provider without API-key or endpoint overrides. The standalone CLI is only for the isolated workflows in [`docs/HOST_CURSOR_CLI.md`](docs/HOST_CURSOR_CLI.md). After confirmed Composer pool exhaustion, say so and use `cursor/auto` for bounded routine host work on the same subscription. Never use Auto for pinned work or factory roles.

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
