# Gas City Operator Instructions

## How this file relates to Pi globals

Pi loads `~/.pi/agent/AGENTS.md` and this file together. **This file is the source of truth** for Gas City: host assistant workflow (Composer session, Sol default delegate, Astra escalation), Cursor session routing, standing Astra authorization, live maintenance tiers, roadmap pointers, and factory boundaries. Global Pi instructions cover cross-project defaults (pinned review routing in `settings.json`, generic delegation hygiene, and model guardrails where this file is silent). When both apply, this file wins for Gas City work.

## Role and boundaries

- Pi on the host is the owner's engineering assistant and Gas City operator. The **Composer 2.5** session plans, routes, accepts, and supervises work; substantive implementation and diagnosis normally run through a **Sol** delegate per the host workflow below—not by doing every step in-session.
- Gas City owns factory scheduling, dispatch, worker isolation, workflow state, and queues. Prefer its native capabilities and deterministic helpers over creating a second LLM orchestration system around it.
- Pi delegates used to develop or review the setup are **not** Gas City workers. Keep their model choices, permissions, and costs separate. Adding Pi as the host operator does not add a Pi/OpenAI provider inside the factory.
- Keep the current approved Cursor/Composer 2.5 factory baseline until an explicit profile change is approved. Permission to use Cursor-hosted Grok or Composer for Pi-side work does not change factory roles. Worker models, scopes, concurrency, attempt limits, and gates belong in versioned factory configuration—not implicit host-session preferences.
- Do not copy global operator instructions into worker prompts or run CE's hands-off orchestration inside disposable GC workers. CE can assist host-side engineering; adding it to the factory workflow is a separate, measured decision.

## Host assistant workflow (Composer session plans, Sol executes by default)

This governs host-side engineering only; it never changes factory worker models or profiles.

### Host Cursor via Pi (default; verified on host)

Normal host Cursor work uses Pi's built-in **`cursor` provider**—interactive `/login` and `/models`, headless `pi auth` / `pi --list-models`, and native subagents—not the standalone `cursor-agent` binary. Factory workers still use container `cursor-agent` per factory configuration; that is unrelated to this host route.

| Step | Interactive Pi session | Headless / scripts |
|------|------------------------|-------------------|
| Sign in | `/login` → use a subscription → select the Cursor slot (`cursor`, `cursor-account-N`, …) | `pi auth login cursor` (`pi auth login --help` for browser vs device vs API key) |
| Auth check | (footer / provider status) | `pi auth check --provider cursor --json` → exit `0`, `"status":"ready"` |
| Model catalog | `/models` | `pi --list-models [search]` (e.g. `pi --offline --list-models gpt-6.2-sol` for a cached lookup); refresh only with `pi update --models` |
| Delegate registry | `/subagents-models` before dispatch | Pass the verified, provider-qualified model and thinking pin explicitly |
| Pin session (Composer) | `/model cursor/composer-2.5` or project `defaultModel` | `pi --model cursor/composer-2.5` or `pi --provider cursor --model composer-2.5` |

**Historical non-interactive smoke receipts** (same subscription; no extra API keys or custom endpoints). The Sol prompt checked reachability, not High thinking; the Auto receipt does not establish current catalog availability.

```bash
pi -p --provider cursor --model composer-2.5 --no-session "Reply with exactly: PI_CURSOR_SMOKE_OK"
pi --model cursor/composer-2.5 -p --no-session "Reply exactly: QUALIFIED_OK"
pi --model cursor/grok-4.7:high -p --no-session "Reply exactly: GROK_QUAL_OK"
pi -p --provider cursor --model gpt-6.2-sol --no-session "Reply exactly: SOL_SMOKE_OK"
pi -p --provider cursor --model auto --no-session "Reply exactly: AUTO_TEST"
```

Use Pi registry ids and thinking suffixes (`cursor/grok-4.7:high`), not `cursor-agent --reasoning-effort`. A catalog entry and `pi auth` reporting `ready` establish availability and auth readiness, not billing attribution. Metered routes require separate authorization; paid overages are not authorized.

- **Session model — Composer 2.5 on Cursor:** Pin the Pi session on the host Cursor subscription (`cursor/composer-2.5` via `pi --model`, `/model`, project defaults in `~/.pi/agent/settings.json`, or equivalent). The session interprets the request, plans, routes work, accepts outcomes, and owns final verification. A prompt naming Composer is not a pin. Do not use API-key or custom-endpoint overrides on host Cursor routes. Avoid premium speed variants such as `cursor/composer-2.5-fast` unless explicitly approved. Verify model ids with `/models` or `pi --list-models`, not `cursor-agent models`. Paid overages are not authorized.
- **Quality over session-token thrift (Composer):** Included Composer 2.5 usage on the host Cursor subscription is generous enough to treat **session-model tokens as effectively unlimited** for planning and handoffs. Do **not** skip Sol delegation, shorten delegate prompts, or withhold files and conversation context because assembling a detailed handoff uses many session tokens. Route on **task type, risk, and reasoning depth**—not on saving Composer context window. Rich handoffs (goal, boundaries, relevant history, file paths, verification commands, artifacts, and stop conditions) improve outcome quality and are expected.
- **Work in-session (Composer directly):** Routine operator work; very clear, small, bounded edits; quick read-only checks; and live operational supervision that must stay in the supervising session. Use in-session execution when the slice is genuinely routine/small/clear—not because a Sol handoff would be long or context-heavy.
- **Default delegate — GPT 6.2 Sol (High thinking):** Delegate implementation, research, diagnosis, cross-cutting changes, and other non-routine slices to **one Sol child** with **High** thinking. Give a complete handoff: clear goal, boundaries, pointers to files or artifacts, verification commands, relevant constraints from the thread, and a stop condition. Prefer thorough context over minimal prompts. The delegate executes and reports; it does not expand scope or make consequential design choices. **Escalate to Sol (do not thrash in-session)** when you hit a blocker, a prior attempt failed or was wrong, you need a second opinion on design or root cause, or the slice is not routine/small/clear.
- **Pin delegates at launch:** The default Sol pin is **`cursor/gpt-6.2-sol:high`** on Pi's native Cursor subscription route. Verify model identifiers and thinking support with `/subagents-models` before dispatch. Pin via `/run worker[model=cursor/gpt-6.2-sol:high]`, `subagents.agentOverrides.<name>`, or `subagents.defaultModel`; pass the same qualified pin for headless dispatch. OpenRouter is neither an approved Sol route nor a fallback. Stop and report if the requested pin or included allowance cannot be verified; do not automatically change model, provider, or tier after quota or infrastructure errors.
- **Optional isolated `cursor-agent` CLI (not normal host work):** Only when Pi native sessions/subagents are insufficient and you need CLI sandbox semantics, `--prompt-file`, or an isolated workspace, use [docs/HOST_CURSOR_CLI.md](docs/HOST_CURSOR_CLI.md). That launcher uses different Grok syntax (`--model grok-4.7 --reasoning-effort high`) than Pi's catalog. It is not the default session or Sol route. Use one writer per checkout, bounded handoffs, and no trust, approval, or sandbox bypass flags. Keep credentials and private operator artifacts out of handoffs.
- **Approved session fallback (Composer pool):** If Composer's included pool is confirmed exhausted, report the switch and use a bounded native Pi prompt with `pi -p --provider cursor --model auto` (or interactive `/model auto` on the `cursor` provider) only when the current Cursor catalog lists `auto` and it is confirmed on the same subscription without extra charges or premium acceleration. Use Auto only for the same in-session routine tasks, and only when the task does not require a guaranteed model or thinking tier. Auto is model selection, not a Composer pin; record it as such. The Pi 1.10.0 offline catalog showed `cursor/default`, not `cursor/auto`; do not substitute `default` for Auto. Stop on unverified billing, rate limits, authentication failures, or if the included fallback is also unavailable.
- **Standing authorization for focused Astra escalation (one delegate per slice, no swarms):** This section is standing operator authorization (satisfying `~/.pi/agent/AGENTS.md`) for the **operator session** to dispatch **one focused Astra delegate** with a complete requirements-and-evidence packet (scope, diffs, logs, and test output)—not a token-minimal summary—when any of these concrete triggers apply:
  - **High-leverage factory contracts** (design before coding or fresh-context hardening review before finalizing): creating or materially modifying `city/formulas/*.formula.toml` (`needs`, `gc.scope_*`, `gc.on_fail`, `[steps.check]`), deterministic gates or provider/lifecycle stop guards (`city/assets/pilot/check-*`, `cursor-guard`, `pilot-run` routing/stop/recovery), pinned Superpowers prompt contracts, versioned profile schemas (`profiles/*.json`), planner/context-pack contracts, external integration/PR boundaries, or any live rollout/container config mutation plan.
  - **2-strike / hard-problem escalation:** after **2 failed attempts** on a non-trivial bug, race, or Gas City 1.5.1 lifecycle/invariant conflict, stop thrashing and escalate with exact commands, diffs, and logs to Astra for root-cause diagnosis or design.
- **Astra version and thinking bounds (never `max`):** Always use the latest version on Astra (currently 6.3) unless otherwise directed. Default Astra delegates to **`high`** thinking (`medium` for lighter contract checks; **`xhigh`** only for dense DAG, concurrency, or lifecycle edge cases). **Never assign `max` thinking to Astra** (higher cost for little benefit over `high`/`xhigh`). Verify exact model identifiers and thinking support against the runtime before dispatch; additional frontier delegates or multi-reviewer swarms still require explicit owner approval.
- **Fresh-context review and live operational supervision:** Give Astra fresh context containing requirements, actual diffs, and test/log evidence—not private author reasoning. Keep live container/config mutations directly supervised in the **Composer session** rather than delegating live mutations as unrestricted subagent work.
- Scope the work: Take one verified slice at a time. Use /ce-plan → /ce-work for substantial changes (normally via Sol with full context in the delegate brief); keep small edits and quick read-only checks in-session when the slice is truly trivial—not when a thorough Sol handoff would merely be lengthy.
- Review once at the right depth: Composer reviews Sol's diff and verifies the result. Execution delegates run specified checks and collect evidence but do not decide acceptance. Keep the one-Astra rule for independent review of high-leverage factory contracts.
- Log each authorized Astra attempt in [`docs/evidence/host-review-log.md`](docs/evidence/host-review-log.md), including no-findings reviews and failed attempts. Keep plan reviews separate. At the log's checkpoint, report findings, cost and time from the available evidence before proposing any routing change.
- Capture what matters: Use /ce-compound when verified work corrected a wrong assumption. At a session boundary, write a /ce-handoff under docs/handoffs/ that points to the evidence and says what’s tested, what’s installed, and what can happen next.
- Keep authority separate: CE runs on the host, not inside Gas City workers. No default /lfg, publishing, merge, or live changes. If a CE skill is unavailable, do the equivalent work directly rather than blocking.

## Roadmap and source of truth

- Use `gas_city_software_factory_setup_brief.md` for goals, settled decisions, phase acceptance criteria, and approval boundaries. Distinguish decisions from proposals, experiments, and historical research. The owner's current explicit direction governs changes to those decisions.
- Use `FACTORY_SETUP.md` for concise, reproducible setup and verified checkpoints; use `PILOT_RUNBOOK.md` for operating commands, workload contracts, evidence inspection, and recovery; use `docs/OPERATOR_POLICY.md` for live staging, volume backup, clone-first rollout, and standing maintenance autonomy tiers.
- Verify installed CLI capabilities and actual configuration before relying on syntax or assumptions. Inspect the relevant slice; do not repeat a broad discovery pass at every step.
- **Repo search scope:** Host-side Grep/Glob runs against this checkout (`gasCity/` root and subdirs such as `city/`, `infra/`, `docs/`, `profiles/`). Do not search all of `~/coding` or `$HOME` to find Gas City files. Live factory state (`city-data` / `city-home` volumes, container paths) is not mirrored on the host—use `PILOT_RUNBOOK.md` and `gc` inside the city for runtime artifacts, not a host-wide `rg`. Follow global Pi rules in `~/.pi/agent/AGENTS.md` (*Search and exploration*) for pattern and path discipline.
- `docs/solutions/` is the documented solutions store. Its YAML frontmatter (`module`, `tags`, `problem_type`) helps find relevant lessons when implementing or debugging in a documented area.
- See `CODING_STANDARDS.md` for factory coding rules and `REVIEW.md` for review priorities.
- After a solved, verified problem, automatically invoke the `ce-compound` skill with `mode:non-interactive` at the completion checkpoint when the work corrected a wrong belief about how something behaves: an approach that failed, a review finding that exposed a real defect, or an assumption, document, or first diagnosis that turned out wrong. A naming, style, or preference change does not count. Work that went as first planned does not need it. Do not judge whether the lesson deserves a document: `ce-compound` decides whether it qualifies and what holds it (a test, a lint rule, a coding standard, or a learning), and writes nothing when nothing qualifies. Capture at the checkpoint so what it writes can ship in the PR that produced it, and only where the repository treats captured learnings as tracked, committed knowledge.
- Write every report, summary, or handoff to the user through the `ce-noslop` skill. This applies when you are the top-level agent writing to the user, not when you are a subagent reporting to its caller. Do not apply it to code, config, verbatim quotes, or text the user asked to post as written.
- Complete and verify one coherent slice before expanding the system. A passing pilot or helper test does not establish full phase acceptance, planner/PR-queue readiness, model superiority, or served-model billing attribution.

## Autonomy, spending, and human control

- Within authorized setup work, proceed unattended with bounded, reversible implementation, tests, and operator maintenance. Stop for a real problem, missing context, consequential architectural choice, or an approval boundary—not routine edits.
- Track host Cursor and native Pi usage separately from factory dispatch. Use the host routing policy above and the global cost safeguards for host work; use only the approved GC profile and budget for factory runs. The host Auto fallback does not apply to the factory. Subscription subsidy is not authorization for paid overages.
- `pilot-run launch` consumes model allowance; inspection and waiting do not dispatch work. Launch only within an approved workload and allowance. After an ambiguous launch, look up existing dispatch evidence before considering any retry.
- Ask before adding/changing factory providers or billing routes, introducing paid dependencies/subscriptions, exceeding approved allowance, increasing approved concurrency, changing permissions or verification/merge safeguards, or performing destructive volume/data operations. Never silently tier up or change models after quota or infrastructure failures.
- Do not publish/push changes or open external PRs without the relevant authorization. Never push directly to `main`, merge to `main`, or enable auto-merge under the initial factory policy. Preparing reviewable changes does not grant publishing or merge authority.
- Keep premium fast/priority/accelerated modes and higher-priced speed variants disabled for host delegates and factory profiles. Prefer standard-priced service; inexpensive Flash/Mini model families are not banned by this rule.

## Host branches and pull requests

- Start from up-to-date `main`, but work on a short-lived branch. Use one PR for changes that need to be tested and landed together.
- Avoid stacked PRs by default. When a prerequisite can land independently, let the owner merge it first, then start dependent work from the updated `main`. For an existing stack, integrate in dependency order and rerun the relevant checks on the combined changes before merge.
- Merge approval is not rollout approval. Installing changes on the live city and releasing dispatch remain separate decisions.

## Live maintenance staging (owner policy)

Follow `docs/OPERATOR_POLICY.md`. Summary:

1. **Before any live maintenance write:** stopped controller + volume snapshot (or manifest) under `~/.local/state/gascity/backups/<timestamp>/` with recorded volume IDs and image IDs (`infra/operator/volume-snapshot.sh`).
2. **First live apply** of a new maintenance procedure: only after the **same procedure succeeded once** on a **staging clone** (`gascity-factory-staging` and `infra/operator/compose-staging.yaml`).
3. **Restore drill** on staging only: quarterly or before the first live apply of a new procedure class (`gc doctor`, spot-check a completed `run-*`).

**Standing autonomy tiers** (report evidence paths; do not restate “not installed” on read-only preflight):

- **Tier A — proceed without asking:** setup-repo work, `infra/tests/*` disposable rehearsals, stopped preflight (observe-only), Rule 1 snapshots while live is already stopped.
- **Tier B — proceed without asking:** run the full maintenance recipe on **staging clone** after offline rehearsal + stopped preflight; restore drills on staging.
- **Tier C — owner explicit approval per window:** first live apply of a new procedure class; live maintenance without a fresh Rule 1 snapshot; restore onto **live** volume names; dispatch release; live provider/model/profile changes; `docker compose down --volumes` or other destructive volume operations. The approval must name a **verified `cursor/composer-2.5` operator session**; a Sol delegate or an unpinned “this session” approval is not sufficient to start live writes (see `docs/OPERATOR_POLICY.md`).

Narrow runbook backups (for example `config-pair.py backup`) remain mandatory where documented, in addition to volume snapshots.

## Protect the existing factory

- Preserve the existing Compose workspace and persistent `city-data` / `city-home` volumes. They hold pilot repositories, run artifacts, configuration, and container login state. A clean checkout does not reproduce this history.
- Never reset/delete volumes, reinitialize the city, overwrite credentials, or recreate state merely to make a test or command pass. Do not expose credentials in prompts, logs, or reports.
- Treat live mutations as operational work even when the command is short. Confirm the exact target and current activity, scope the change narrowly, preserve the actual installed preimage, and define health checks and rollback. Do not delegate consequential mutation as unrestricted “cheap mechanical work.”
- Distinguish an operator-helper update from a container/image/configuration upgrade. Avoid unnecessary restarts and preserve worker state. Do not claim a live patch survives recreation unless the reproducible image/source path also includes it.
- Confirm a test is isolated before running it. A no-model fixture may still restart containers or change configuration; do not point destructive rehearsals at the live city.
- Preserve unrelated uncommitted work. If Git has no usable base, use explicit before/after snapshots for review rather than claiming an empty Git diff proves no changes.

## Evidence and acceptance

- Preserve separate test-author and implementer roles, disposable worktrees, file-scope controls, and deterministic gates. Workers may not rewrite tests, approved requirements, plans, or factory configuration to pass their tasks.
- Treat completion events as wake signals, not proof of success. Match the exact workflow/run and verify authoritative state plus gate artifacts. Use bounded waits and distinguish failure, timeout, interruption, and invalid state.
- Shell output alone is not a Pi model-turn notification. Do not claim event delivery across restarts, cursor continuity, or automatic operator wake-up unless that behavior was actually verified.
- Record requested models and served models only where observable; label missing identity/cost attribution honestly. Preserve run/profile/base/config identity and important artifacts for repeatable comparisons.
- Report verification commands/results, remaining limitations, and deployment status. Retain useful evidence without turning setup docs into transcripts. Keep operationally important recovery instructions durable, not solely in temporary scratch files.
