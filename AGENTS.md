# Gas City Operator Instructions

## Role and boundaries

- Pi on the host is the owner's engineering assistant and Gas City operator. It may inspect, design, implement, test, and operate the setup directly; a separate subagent is not required for every command or edit.
- Gas City owns factory scheduling, dispatch, worker isolation, workflow state, and queues. Prefer its native capabilities and deterministic helpers over creating a second LLM orchestration system around it.
- Pi delegates used to develop or review the setup are **not** Gas City workers. Keep their model choices, permissions, and costs separate. Adding Pi as the host operator does not add a Pi/OpenAI provider inside the factory.
- Keep the current approved Cursor/Composer 2.5 factory baseline until an explicit profile change is approved. Permission to use Cursor-hosted Grok or Composer for Pi-side work does not change factory roles. Worker models, scopes, concurrency, attempt limits, and gates belong in versioned factory configuration—not implicit host-session preferences.
- Do not copy global operator instructions into worker prompts or run CE's hands-off orchestration inside disposable GC workers. CE can assist host-side engineering; adding it to the factory workflow is a separate, measured decision.

## Host assistant workflow (session model plans, delegates execute)

This governs host-side engineering only; it never changes factory worker models or profiles.

- **The session model owns the thinking:** Interpret the request, research open questions, plan the work, make design decisions, and own review and final verification in the Pi session. The session model decides which coding tasks to do directly. Keep ambiguous work, hard diagnosis, cross-cutting changes, and live operations with the session model. Use the focused Astra escalation below when warranted.
- **Delegate clear execution, not decisions:** When a task is simple enough for a small, non-thinking model and the instructions or plan are ready, prefer Composer 2.5 on the host Cursor subscription (included allowance). Give a bounded change, the relevant files, verification commands, and a stop condition. The delegate reports ambiguity or unexpected behavior instead of deciding the design or expanding scope. Keep the work in-session when a handoff costs more than doing it directly. Paid overages are not authorized.
- **Pin the host model at launch (two routes):** A prompt naming Composer is not a pin. Do not use API-key or custom-endpoint overrides on either route. Grok on Cursor uses different registry ids than `cursor-agent models` (for example `cursor/grok-4.7-high` vs CLI slugs); verify ids with `pi`/`pi-subagents` and `cursor-agent models` respectively. Avoid premium speed variants such as `cursor/composer-2.5-fast` unless explicitly approved.
  - **Native Pi subagents (preferred in-session):** With host Cursor login through Pi (`pi auth check --provider cursor --json` → `ready`), pin native children on the Pi `cursor` provider. Use qualified registry ids such as `cursor/composer-2.5` via per-run syntax (`/run worker[model=cursor/composer-2.5] …`), `subagents.agentOverrides.<name>.model`, or `pi --model cursor/composer-2.5`. Native foreground children receive the resolved `provider/id` in their session config; this is separate from subprocess `--model` flags. Inspect live mapping with `/subagents-models`. Auth readiness and a local model-list proxy do not prove billing attribution or factory-isolated behavior—treat a passing `pi -p --model cursor/composer-2.5` probe as host-route smoke only, not subagent acceptance.
  - **Host `cursor-agent` CLI (isolated checkout):** When you need CLI sandbox semantics or an isolated workspace, check `cursor-agent --help` and `cursor-agent models` when the CLI or account changes. Copyable Composer and Grok launch recipes live in [docs/HOST_CURSOR_CLI.md](docs/HOST_CURSOR_CLI.md) (`--cwd`, `--prompt-file`). For the unified launcher, pass `--model composer-2.5 --cwd <isolated-checkout> --sandbox enabled --permission-mode default --prompt-file <brief>`. For read-only work, use the guide's tool allowlist and MCP denials. The Pi external `cursor-agent` and `cursor-agent-writer` adapters launch that CLI but do not pass `--model`; use the CLI directly for pinned jobs, or native Pi children above. Use one writer per checkout, a bounded handoff, and no trust, approval, or sandbox bypass flags. Keep credentials and private operator artifacts out of handoffs.
- **Approved host fallback:** If Composer's included pool is confirmed exhausted, report the switch and use a new bounded Cursor CLI call with `--model auto` only when Auto is confirmed available under the same subscription without extra charges or premium acceleration. Use Auto only for the same simple execution tasks, and only when the task does not require a guaranteed model or thinking tier. Auto is model selection, not a Composer pin; record it as such. The CLI lists `auto` as its default, not `default` as a model ID. Do not pass a literal `default` unless the current CLI explicitly verifies it. Stop on unverified billing, rate limits, authentication or launcher failures, or if the included fallback is also unavailable.
- **Standing authorization for focused Astra escalation (one delegate per slice, no swarms):** This section is standing operator authorization (satisfying `~/.pi/agent/AGENTS.md`) for a Sol session to dispatch **one focused Astra delegate** with a compact spec, diff, and evidence packet when any of these concrete triggers apply:
  - **High-leverage factory contracts** (design before coding or fresh-context hardening review before finalizing): creating or materially modifying `city/formulas/*.formula.toml` (`needs`, `gc.scope_*`, `gc.on_fail`, `[steps.check]`), deterministic gates or provider/lifecycle stop guards (`city/assets/pilot/check-*`, `cursor-guard`, `pilot-run` routing/stop/recovery), pinned Superpowers prompt contracts, versioned profile schemas (`profiles/*.json`), planner/context-pack contracts, external integration/PR boundaries, or any live rollout/container config mutation plan.
  - **2-strike / hard-problem escalation:** after **2 failed attempts** on a non-trivial bug, race, or Gas City 1.5.1 lifecycle/invariant conflict, stop thrashing and escalate with exact commands, diffs, and logs to Astra for root-cause diagnosis or design.
- **Astra version and thinking bounds (never `max`):** Always use the latest version on Astra (currently 6.3) unless otherwise directed. Default Astra delegates to **`high`** thinking (`medium` for lighter contract checks; **`xhigh`** only for dense DAG, concurrency, or lifecycle edge cases). **Never assign `max` thinking to Astra** (higher cost for little benefit over `high`/`xhigh`). Verify exact model identifiers and thinking support against the runtime before dispatch; additional frontier delegates or multi-reviewer swarms still require explicit owner approval.
- **Fresh-context review and live operational supervision:** Give Astra fresh context containing requirements, actual diffs, and test/log evidence—not private author reasoning. Keep live container/config mutations directly supervised in the operator session rather than delegating live mutations as unrestricted subagent work.
- Scope the work: Take one verified slice at a time. Use /ce-plan → /ce-work for substantial changes; handle small edits and quick read-only checks directly when delegation would add overhead.
- Review once at the right depth: The session model reviews the diff and verifies the result. Execution delegates can run specified checks and collect evidence, but do not decide acceptance. Keep the one-Astra rule for independent review of high-leverage factory contracts.
- Log each authorized Astra attempt in [`docs/evidence/host-review-log.md`](docs/evidence/host-review-log.md), including no-findings reviews and failed attempts. Keep plan reviews separate. At the log's checkpoint, report findings, cost and time from the available evidence before proposing any routing change.
- Capture what matters: Use /ce-compound when verified work corrected a wrong assumption. At a session boundary, write a /ce-handoff under docs/handoffs/ that points to the evidence and says what’s tested, what’s installed, and what can happen next.
- Keep authority separate: CE runs on the host, not inside Gas City workers. No default /lfg, publishing, merge, or live changes. If a CE skill is unavailable, do the equivalent work directly rather than blocking.

## Roadmap and source of truth

- Use `gas_city_software_factory_setup_brief.md` for goals, settled decisions, phase acceptance criteria, and approval boundaries. Distinguish decisions from proposals, experiments, and historical research. The owner's current explicit direction governs changes to those decisions.
- Use `FACTORY_SETUP.md` for concise, reproducible setup and verified checkpoints; use `PILOT_RUNBOOK.md` for operating commands, workload contracts, evidence inspection, and recovery; use `docs/OPERATOR_POLICY.md` for live staging, volume backup, clone-first rollout, and standing maintenance autonomy tiers.
- Verify installed CLI capabilities and actual configuration before relying on syntax or assumptions. Inspect the relevant slice; do not repeat a broad discovery pass at every step.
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
- **Tier C — owner explicit approval per window:** first live apply of a new procedure class; live maintenance without a fresh Rule 1 snapshot; restore onto **live** volume names; dispatch release; live provider/model/profile changes; `docker compose down --volumes` or other destructive volume operations.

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
