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
3. **Repository permissions, owner-merge PRs and publishing:** changing repository access, branch protection or merge settings; pushing directly to `main`; enabling auto-merge; merging an owner-merge PR (see Git and pull requests); or publishing anywhere except branches and PRs on this repo's GitHub remote.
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
- Push branches and open PRs on this repo without asking.
- **Merge your own PRs** once they're ready, then update `main` and carry on with the next step of the goal. A merge is not a reason to end the turn or report. A PR is ready when:
  - its review is done per Reviews below (docs-only PRs skip review): every finding fixed or declined with a recorded reason, and the recheck passed if one was needed;
  - the checks it affects pass on the final head, and the GitHub checks on the PR are green. The `main` ruleset requires the `security` workflow's scan jobs and an up-to-date branch; never bypass it, merge with `--admin`, or change the ruleset (hard stop 3);
  - it merges cleanly onto current `main`. If `main` moved, rebase or merge it in and rerun the affected checks; rerun the review only if resolving the conflict changed behavior.

  Before merging, confirm the strict up-to-date rule is active on `main` and has no bypass actors. If you can't confirm it, leave the PR open. Run `git fetch origin`, confirm the reviewed head contains the current `origin/main` (`git merge-base --is-ancestor origin/main <reviewed head SHA>`), then run `gh pr merge <N> --merge --match-head-commit <reviewed head SHA>`. The head pin guards against changes to the PR; GitHub's strict rule rejects the merge if `main` has advanced beyond that head. If the ancestry check fails or GitHub reports a stale branch, update the branch and rerun the affected checks before retrying. Don't delete branches another session may have checked out. If a merged PR breaks `main`, open a revert PR and merge it the same way.
- **Owner-merge PRs.** Open these, mark them ready, say so in the PR and the final report, and keep working on anything that doesn't depend on them. Don't merge them:
  - factory gate contracts and the other `--full` paths except live volumes and Compose project names: `needs`, `gc.scope_*`, `gc.on_fail` and `[steps.check]` in `city/formulas/*.formula.toml`, `city/assets/pilot/check-*`, `cursor-guard`, profile schemas in `profiles/*.json`, and security boundaries (credentials, worker isolation, oracle access);
  - factory worker models, providers or billing, and the charter §4.1 invariants;
  - the agents' own operating rules: this file, `REVIEW.md` and `docs/OPERATOR_POLICY.md`;
  - loosening the security scans: removing a scanner or check, raising a severity threshold, or adding an exception in `.gitleaks.toml`, `.trivyignore.yaml`, `.semgrepignore` or the exclusions in `infra/tests/security-scan.sh`; also any change to `infra/tests/compose-policy.py` or the Compose snapshot `infra/tests/compose-rendered.json`, since a snapshot change is a container isolation change. Adding scanners, rules or self-test cases, and Dependabot version bumps, are ordinary PRs;
  - any other change to the factory's own verification, permissions or merge mechanisms (charter §4.1 item 8), such as the oracle runner, the publisher or integration queue, or worker credentials;
  - PRs the factory itself produced. Those are the pilot's output, and the owner's merge decision is part of what the pilot measures.

  If a PR mixes owner-merge and ordinary changes, split it when that's cheap so the ordinary part can merge.
- Charter §4.1 item 7 (the factory stops at an open PR) governs the factory's own output. Item 8 requires human review before merge for the charter's §10 never-low list and any change to the factory's own verification, permissions or merge mechanisms, regardless of who authored the PR. If the PR is not owner-merge, the host session can merge it after a human reviewer approves the final head and the other readiness checks pass.
- Use one PR per coherent change, and avoid stacked PRs unless a dependency forces one.
- Preserve uncommitted work you didn't make. Commit it separately with an accurate message, or leave it alone.

## Models and routing (host side)

These rules cover Pi sessions and their delegates on the host. Factory worker models are separate; see the hard stops.

**Approach:** a cheap session model runs the session and raises its own thinking level when a phase gets harder. Substantive code is written by the **author** role and checked by an independent **reviewer** from a different model family.

- **Session model:** GPT-6.2 Sol at Low (`cursor/gpt-6.2-sol` or an `openai-codex*` account). Composer 2.5 is an option for routine sessions; it delegates substantive engineering to one Sol child at High. The `pi-adaptive-thinking` extension injects its own effort and delegation instructions into the session; follow them.
- **Frontier roles:** two frontier models from different families, each on an included subscription. `~/.pi/agent/frontier.json` sets the roles and names the current model and billing for each family. Read it once per session (`~/.pi/agent/bin/frontier` prints it; `frontier get reviewer|other|author` prints one model). Refer to roles, not model names, in briefs, docs and plans. The owner switches roles with the same script, which also repoints the reviewer pins and the extension's `critical` profile.
  - **Reviewer:** the family that reviews PRs and answers consults. Use it freely wherever it adds value (below); don't ration it.
  - **Author:** who writes substantive code. `session` means the session model writes it. A family name means the session hands each substantive implementation (a feature, a fix beyond a few lines, a new script) to one worker on that family's model, with a bounded brief, and keeps glue edits, checks and the PR itself. The author is never the reviewer's family. With `session`, the session writes substantive code itself, at High effort when needed, and hands an implementation to the extension's `critical` profile (the other family's model) only when a subtle bug would be costly and hard for tests to catch (concurrency, state or data migration, security boundaries, gate contracts), when its first approach to a coding problem has failed, or when a consult finds the task riskier or harder than it looked. Consults judge the task, not the models: the session decides the route from these criteria.
  - **Frontier implementation briefs:** State the outcome, acceptance criteria, scope, hard stops, and any evidence that changed the diagnosis. Point to relevant files, skills, and checks as needed instead of repeating their instructions or prescribing an itinerary. Give the worker room to choose the approach. Say what done means: finish the scoped change, run the relevant local checks and fix and rerun failures caused by the change, and return the result or a concrete blocker. Scoped edits and disposable local checks need no step-by-step approval; the parent owns acceptance and publishing. Based on [OpenAI's Astra prompting guidance](https://developers.openai.com/blog/rethinking-skills-and-prompts-for-gpt-6-astra).
  - **Other:** the family that isn't the reviewer. It reviews a change whenever the reviewer's family wrote any of it, and the extension's `critical` profile points to it so critical work stays independently reviewable.
- **When to consult the reviewer** (on your own initiative, without waiting for the owner): before carrying out a multi-step plan or a design that would be expensive to reverse; when a diagnosis or plan rests on uncertain or conflicting evidence, before acting on it; after one failed approach to a code or logic problem (environment failures such as a daemon down, network errors or rate limits don't count); and for any change to a security boundary (credentials, worker isolation, oracle access) or a factory gate contract. Make one bounded read-only call (the `reviewer` agent works well) with the goal, constraints, files and what you've tried. Use the answer and keep working.
- **Side by side:** when `sideBySide` is true, send the highest-stakes calls (a security boundary, a gate contract design, or an architecture choice that's hard to undo) to both families independently, then reconcile. Where they disagree, decide and record why.
- **Frontier fallback:** If the assigned frontier model is unavailable (for example, quota exhaustion, rate limits or a provider outage), use the configured alternative frontier model on its included subscription. This applies to reviews, consults and delegated implementation. A final review must still use a different family from every substantive author; if no eligible reviewer is available, leave the PR open and report the blocked review. If neither frontier model is available for a consult, note the missed consult and proceed only if it is safe to decide without one. Record any fallback and its reason. Never switch to a metered route or override a harness restriction. This rule does not apply to factory workers.
- Don't use a frontier model as the session model. Never use xhigh without the owner's confirmation, and never use Max.

**Reviews:**

- **CodeRabbit on the PR:** right after opening a PR that changes code, scripts or configuration, comment `@coderabbitai review`. The GitHub app skips automatic reviews on this repo (fewer than 10 stars) but runs a full review on request, under a higher plan than the CLI. Its findings arrive as a PR review within a few minutes; triage them with the others, and comment `@coderabbitai review` again after fixes as the CodeRabbit recheck. Because it covers CodeRabbit, pass `--skip coderabbit` to `review-pr` when the app review is posted. The app's free OSS allowance runs out after a few reviews (it replies "Review limit reached"); then let `review-pr` run the CLI CodeRabbit instead.
- **How:** run `~/.pi/agent/bin/review-pr <PR> --background` from the checkout once the PR is open, and keep working. It runs three independent reviewers in parallel, each in its own detached worktree at the PR head: (1) the **frontier reviewer**, a separate headless Pi session on the reviewer model running `/ce-code-review mode:agent`; as a top-level session it can dispatch its own reviewers on a full review; (2) **CodeRabbit** (`coderabbit review --agent`, free plan, 3 reviews per repo per hour, never paid credits); (3) **Grok 4.7** running the owner's `/ce-code-review-tiered` Cursor command headless, sandboxed, on the included Cursor allowance. Results land in `~/.local/state/pi-reviews/<repo>-pr<N>-<time>/`; `summary.json` lists each reviewer's status and findings once `meta.json` appears. Pass `--author-family <family>` when that family wrote any of the change (an author-family worker, the `critical` profile or another frontier delegate); the frontier review then uses the other family. This includes the session itself: when the session runs on a frontier model, whether the owner switched it or provider failover moved it to Claude after both Codex accounts ran out, it writes as that model's family. Pass `--skip grok` while a factory pilot run needs the Cursor pool, and `--skip coderabbit` when its hourly limit is spent.
- **Which PRs:** every PR that changes code, scripts or configuration. Add `--full` when it touches factory gate contracts (`needs`, `gc.scope_*`, `gc.on_fail` and `[steps.check]` in `city/formulas/*.formula.toml`, `city/assets/pilot/check-*`), `cursor-guard`, profile schemas in `profiles/*.json`, security boundaries, or anything that can act on live factory volumes or Compose project names. Documentation-only PRs skip review.
- **Testing-review trial (next three eligible PRs after this rule lands):** on the first review of a host-authored PR with changed test behavior or a runtime change that warrants a testing reviewer, run one supplemental batch alongside `review-pr`. Skip PRs already reviewed, rechecks, and any run where the included Cursor pools are needed for pilots or any trial route is unavailable. A skip does not count toward the three. Do not launch the batch on a later head merely to make up a skip.
  - Give four fresh, read-only reviewers the same `ce-code-review` testing persona and brief (requirements, exact base/head diff, and relevant tests). Do not show them other reviews. Use explicit subscription routes at High: `openai-codex-account-2/gpt-6.2-sol`, `openai-codex-account-2/gpt-6-luna`, `cursor/composer-2.5`, and `cursor/gemini-helium`. Do not change the normal persona pins, use metered routes, or retry failed trial reviews. Do not send secrets or hidden oracle contents.
  - Triage valid trial findings with the normal reviews, without waiting on a stalled trial reviewer or changing the required review or merge checks. Log the PR and head, each model's confirmed gaps, false alarms, overlap and unique fixes in `docs/evidence/host-review-log.md`. Note whether each proposed test would catch the stated regression, and record elapsed time and quota snapshots when available. Stop after three batches and use the results to recommend whether to change the testing pin.
- **Triage:** treat the three reports as independent inputs. Verify each finding against the source before acting; CodeRabbit severities map critical→P0, major→P1, minor→P2, trivial/info→P3. Fix every finding that holds up, whatever its severity. Decline one only for a concrete reason (a false positive, out of the PR's scope, or it contradicts the requirements, plan or coding standards) and record the reason in the PR. The session applies fixes itself, or hands substantive ones to the author role when that's a family; reviewers never edit the PR. A recheck is needed only after fixes to P0 or P1 findings. A reviewer that failed or was skipped is noted, not retried in a loop; the frontier review is the one that must complete. Allow at most one focused recheck (`review-pr` again after the fixes). If the recheck finds new gaps in the same contract, rethink the design instead of patching again. Don't review procedure documents or rollout plans unless they change a gate.
- If `review-pr` fails to run, fall back to one `adversarial-reviewer` subagent call on the diff with the same model rule, and note the fallback in the log. Reviewer personas are Compound Engineering prompts, not built-in Pi agents; a direct `subagent` launch needs a definition in `.pi/agents/<name>.md` (read-only tools, review-only prompt), and the pin in `~/.pi/agent/settings.json` sets its model.
- **Review log:** add one row per `review-pr` run to [`docs/evidence/host-review-log.md`](docs/evidence/host-review-log.md), including failed runs and runs with no findings: date, PR, author, frontier model, depth, findings by severity for each reviewer, how many were fixed, run time from `meta.json`, and the output directory. When a bug that a review should have caught turns up later, fill in that PR's "Missed" column and name which reviewers saw it. Consults and side-by-side calls get one line in the PR or final report.

**Pi and subscription details:**

- Reviewer pins live in `~/.pi/agent/settings.json` (`subagents.agentOverrides`). Use the pinned agent unless the author-conflict or frontier fallback rule above requires the other configured family. Bare OpenAI pins resolve to the session's active account.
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
