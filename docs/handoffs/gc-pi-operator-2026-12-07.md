# Gas City / Pi operator continuation

> Later checkpoint: [Phase 1 safety and experimental guard](gc-pi-operator-2026-12-07-phase1-safety.md). Read that continuation for current work and the unresolved recovery issue. This earlier handoff retains the wait-helper deployment and policy history.

## Resume here

Continue the existing factory in `/Users/mikkel250/coding/gasCity`; do not recreate it. The previous session finished an operator completion-monitoring slice and an instruction-policy cleanup. No subagents or pilot tasks were left running by that work. Factory buildout was paused for the policy discussion; the owner's new-session request should establish when to resume.

Read the current global `~/.pi/agent/AGENTS.md` and project `AGENTS.md`. Use `gas_city_software_factory_setup_brief.md` as the roadmap, especially its decision hierarchy and Phase 1 acceptance criteria. `FACTORY_SETUP.md` is the concise setup record; `PILOT_RUNBOOK.md` is the operational reference. Do not treat this handoff as authority to change models, spending, permissions, or merge policy.

## Owner preferences settled in this session

- The selected session model may inspect, reason, write code, and test directly. Delegation is optional and should earn its cost through bounded research, parallelism, or independent review. Avoid a large CE/subagent workflow for a small task.
- Native Pi mid-tier delegates: Sol, thinking High. Frontier: Astra, thinking High; additional frontier delegates need justification and approval unless already covered by an approved scope/budget. The selected session itself can work directly.
- Grok and Composer ARE allowed, but ONLY through Cursor CLI, using the substantially subsidized subscription allowance. Do not route them through OpenRouter or another separately metered API. Subscription usage is not unlimited.
- Never use premium fast/priority/accelerated modes or higher-priced speed variants, including through Cursor. The owner clarified that inexpensive Flash/Mini model families are NOT prohibited.
- These host Pi preferences do not change GC's approved Cursor/Composer 2.5 worker baseline.
- Within approved work, continue unattended; stop for genuine blockers, missing context, consequential decisions, destructive actions, or additional unapproved spend. Keep updates concise.
- Global and project AGENTS files were rewritten accordingly. Their current contents supersede old routing rules in earlier transcripts. The project CE-generated tool-map block was preserved.

## Verified checkpoint

Implemented and installed `pilot-run wait RUN_ID --timeout DURATION`:

- Bounded event-driven observation with exact workflow/run matching and authoritative root/gate verification.
- Future launch path captures a cursor before dispatch; legacy waits recheck state after capturing their cursor to avoid missing completion.
- Pass/non-pass, timeout, malformed state and cancellation are distinguished. Exits: 0 pass, 1 workflow non-pass, 2 timeout, 3 operator/state error.
- Watcher cancellation forwards signals, reaps the child and cleans temporary files.
- Independent Sol review found five issues; all five were fixed and confirmed resolved.
- Expanded regression suite: **82 passed, 0 failed on both macOS Bash 3.2 and Linux container Bash**. Both shell syntax checks passed. ShellCheck was unavailable.
- Installed-command smoke passed against both historical completed runs. City health returned HTTP 200. No new model pilot, provider change, worker configuration change, container rebuild/restart, commit, push or merge was performed.

Source changes for this slice:

- `infra/pilot-workflow/pilot-run`
- `infra/tests/wait-pilot-unit.sh`
- `PILOT_RUNBOOK.md`
- `FACTORY_SETUP.md`

The separate policy changes are global `~/.pi/agent/AGENTS.md` and project `AGENTS.md`. This handoff is an additional documentation file. At last verification the host repo was on unborn `main`, with files untracked and no remote; preserve all existing work. Normal Git-base diffs are not available there. Prior review used before/after snapshots, not an empty Git diff.

## Existing city and evidence

Use the same Compose workspace and `city-data` / `city-home` volumes. They contain the pilot Git repo, run artifacts and Cursor login. Never reset volumes or initialize another city to reproduce the checkpoint.

Known passed runs (accepted implementations remain unmerged):

- `run-oF5PgGek`: help, root `ff-7xb`, implementation `07771c79e63ddc09b165092a4ca6450743182f11`.
- `run-F0EVhmfk`: quiet, root `ff-w2y`, implementation `0f1c280a23d10ced67ce42fc78163b26d48f3719`.
- Historical whitespace run `run-Sf0oHzTS` used an earlier base/gate version; do not treat it as an identical comparison.

Small read-only orientation, if needed:

```sh
docker compose ps city
docker compose exec -T -w /factory/city city gc session list
docker compose exec -T -w /factory/city city pilot-run wait run-F0EVhmfk --timeout 10s
```

These do not dispatch new work. `pilot-run launch` does consume model allowance; do not launch simply to orient. Do not infer worker activity solely from Compose services or session-lock counts.

Installed `/usr/local/bin/pilot-run` is a symlink to `/opt/factory/pilot-workflow/pilot-run`. The reviewed helper was replaced without rebuilding or restarting. Host source matches the installed helper. Recreating from the old image loses that writable-layer update; rebuilding from current source includes it. Follow the runbook's rollout safeguards rather than blindly rebuilding.

Actual pre-install backups:

- `/factory/operator-backups/pilot-run.20261207T082707Z.bak`: volume-backed, factory-owned; original helper bytes.
- `/root/operator-backups/pilot-run.20261207T082653Z.bak`: root-owned, container writable layer, not durable across recreation.

Rollback/reinstall cycling was not exercised. Consult `PILOT_RUNBOOK.md` for scoped restoration checks and permission handling.

## What is NOT established

- Fresh event arrival and numeric cursor continuity across event-store rotation/restart. Existing-event replay and completed-run smoke do not prove these.
- Automatic Pi model-turn notification. Shell output alone does not wake the model.
- Cancellation of arbitrary uncooperative descendants or hangs in initial/final synchronous API reads.
- New independent coverage of launch ordering/ambiguous-launch recovery in this fix pass.
- Full Phase 1 completion: broader batch acceptance, planner/context-pack integration, PR/integration queue, quota-error behavior, and per-role served-model attribution remain to be assessed against the charter. Do not describe absence of a remote as successful PR delivery.

## Next work selection

Use the charter's Phase 1 criteria to identify the next small unmet prerequisite, distinguishing existing implementation from missing evidence. Prefer deterministic, isolated no-model verification when it can close a gap. Do not repeat the completed wait implementation or its entire review cycle. Discuss genuine planner/queue architecture choices before committing to a design; do not add a second provider, reviewer swarm, comparison platform or publishing path by default.

Preserve the separate test-author/implementer roles, worktree isolation, scope checks and deterministic gates. GC owns factory orchestration; Pi operates and develops it. The factory does not merge to main.

## Harness lessons worth retaining

Use exact current registry IDs. In this runtime Sol resolved as `openrouter/~openai/gpt-sol-latest:high`; omitting the literal `~` failed. Verify again rather than following old alias-stripping advice.

Previous workflow interruptions were mainly report-contract issues, not factory failures. If delegating, use a single explicit structured handoff contract. Keep defects separate from limitations and use an empty array for no defects. Do not rerun completed work solely to recover a formatted report, and do not let a large orchestration pipeline become the task.

Detailed transient evidence is in the prior session scratchpad (retention is limited):
`/private/var/folders/h0/367ktq212bzddjxnr386b2_h0000gn/T/pi-kanban-501/-Users-mikkel250-coding-gasCity/01a24f72-257a-7386-b1b9-92755a3d45a8/scratchpad`

Useful artifacts there: `sol-review.json`, `sol-fix.json`, `sol-confirm.json`, `final-verification.json`, `operator-install.json`, `setup-closure.json`, and `sol-evidence/`. Read only when needed; current source, durable docs and live read-only checks remain the practical starting point.
