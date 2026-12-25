# H1: Gas City 1.5.1 Claude provider probe

Step H1 of the [Haiku contingency](../plans/2026-12-25-haiku-contingency.md), run on December 25, 2026.

**Result:** Gas City 1.5.1 can launch an interactive Claude worker through a wrapper, pinned to `claude-haiku-5-5`. Offline, with a fake CLI, that worker claimed, closed and drained a bead. Real Claude Code behavior is unproven until a live run. Two things need handling in H2 and H3: a drained worker sometimes stays up for about two more minutes, and API-key variables reach the worker.

## Method

```sh
python3 -I infra/tests/claude-provider-probe --evidence <dir> [CASE...]
python3 infra/tests/test_claude_provider_probe.py
```

- Image `gascity-pilot-rehearsal-city:latest`, run by ID `sha256:e36e0d8618d736b6f6777f5a81d8b63e1af7b9889cd482cc9b3ab47be0136195` (arm64, gc 1.5.1, uid 10001).
- One disposable container per case: no network, all capabilities dropped, no volumes, read-only fixture mounts, removed by owner label.
- `claude-provider-fixture` stands in for `claude`; `claude-provider-wrapper` stands in for the guard and keeps the CLI as a child, like `cursor-guard`. The fixture submits the bead itself, so no formula gate ran.
- The container's copy of the city is edited: `[providers.claude]` and the `pilot-test-author` agent. No committed config changes.

## Runs

| Case | Run ID | Verdict |
| --- | --- | --- |
| `resolve` | `claude-probe-resolve-b514a534` | pass |
| `worker` | `claude-probe-worker-ab5ced7f`, `-13a671c0` (4s stop), `-a2057011` (135s), `-fe895d77` (138s) | pass |
| `config-dir` | `claude-probe-config-dir-dd1fc0a6` | pass; `gc session logs` found no transcript |
| `idle-recognized` | `claude-probe-idle-recognized-b698ffa4` | pass |
| `idle-unrecognized` | `claude-probe-idle-unrecognized-f317d50d` | pass: with an unrecognized CLI process name, gc started a second concurrent worker |

The two idle runs predate later edits to the worker path of the probe; their code path did not change. Earlier worker runs `claude-probe-worker-7d6fc264` and `-55e15308` were inconclusive: the bead had closed and drained, but the process was still running at the probe's 150s limit. The limit is now 420s. Raw JSONL stayed on the host and is not committed.

## A. Built-in Claude provider: yes

`gc config explain` only explains custom entries, so the probe reads `[providers.claude] base = "builtin:claude"`.

| Field | Value |
| --- | --- |
| Command | `claude`; `args` empty |
| Defaults | `permission_mode = unrestricted` (`--dangerously-skip-permissions`), **`effort = max`** |
| Prompt delivery | `prompt_mode = arg`: the last argument (about 2,300 characters, including a skills appendix) |
| Readiness | prompt prefix `❯ `, delay 10,000 ms, process names `node`, `claude` |
| Session | `--session-id <uuid>`; resume flag `--resume` |
| Other | `supports_hooks`, `emits_permission_warning`, `title_model = haiku`, four `permission_modes` |

Observed launch, after the wrapper path:

```text
--dangerously-skip-permissions --effort low --model claude-haiku-5-5
--settings /factory/city/.gc/settings.json --session-id <generated> <prompt>
```

`.gc/settings.json` is written by gc. It sets `skipDangerousModePermissionPrompt`, `enableAllProjectMcpServers` and these hooks:

- `SessionStart` (startup): `gc prime --hook --hook-format codex`
- `UserPromptSubmit`: `gc ... nudge drain --inject` and `gc ... mail check --inject`
- `PreCompact`: `gc handoff --auto "context cycle"`

The fixture ran the first two events; all three commands exited 0 in the worker's environment. `PreCompact` was not run. gc also links its `core.gc-*` skills into `<work_dir>/.claude/skills/`.

**Unproven:** whether Claude Code accepts the `codex` hook format; whether gc gets past real first-run dialogs (onboarding, folder trust, API-key approval); whether the real TUI matches `❯ `; whether gc ever calls the provider command with `-p` to title a session. No such call happened in these runs.

## B. Wrapper, pinned model, claim and drain: yes (with a fake CLI)

- `command = <wrapper>` with `option_defaults.model = "claude-haiku-5-5"` keeps `builtin_ancestor = claude`, and `--model claude-haiku-5-5` reaches the argv. `effort = "low"` overrides `max`.
- One launch. The bead closed with `gc.outcome=pass`, the drain was acknowledged, the session bead closed (`session drained: pool slot retired by reconciler`), and nothing relaunched in the next 75s.
- **Slow stop:** in 4 of 17 timed lifecycle runs the process survived the drain acknowledgement (135s, 138s, and twice past the old 150s limit). The other 13 stopped within 5s. In both measured slow runs the supervisor logged `Draining session ...: idle` near the end, which matches the agent's `sleep_after_idle = "2m"`. Why the acknowledgement was not acted on is unknown, as is whether Cursor workers do the same.
- **Process name matters:** with the CLI file named something other than `claude` or `node`, gc started a second worker within 75s while the first was still running. One launch and an `active` session with the name `claude`. H3 must keep the real CLI visible under one of those names, or set `process_names`.

## C. Per-session token records

**Proven offline**

- The session tie: work bead `gc.session_id` → session bead `session_key` → the `--session-id` argument. The worker also gets `GC_SESSION_ID` (the session bead ID). The key changed once while the session started, so use the final value, which matched the launch. The closed session bead's metadata was read from `.gc/events.jsonl`; `gc session list` no longer showed it.
- `gc session logs <session> --json` returned the fixture's synthetic transcript from `~/.claude/projects/-factory-pilot-seats-test-author/<session_key>.jsonl`, with `message.usage` intact.
- With `CLAUDE_CONFIG_DIR` set, the same command failed: `no exact transcript found`. `[daemon] observe_paths` might fix this; untested.
- `.gc/usage.jsonl` was never written in the lifecycle runs, so `gc costs` cannot be relied on.

**From the pinned CLI (2.1.351) and its documentation**

- The Linux package in the security-audit image is a native binary. `claude --help` lists `--session-id`, `--settings`, `--model`, `--effort` (low, medium, high, xhigh, max), `--dangerously-skip-permissions` and `--no-session-persistence`.
- [Sessions](https://code.claude.com/docs/en/sessions): interactive transcripts are JSONL at `~/.claude/projects/<cwd with non-alphanumerics as ->/<session-id>.jsonl`, kept 30 days by default (`cleanupPeriodDays`), moved by `CLAUDE_CONFIG_DIR`. The format is internal and changes between versions.
- [Hooks](https://code.claude.com/docs/en/hooks) receive `session_id` and `transcript_path`.
- `CLAUDE_CODE_SKIP_PROMPT_HISTORY` turns transcripts off, as can an inherited child-session marker.

**Record shape on this Mac** (names and types only): 4 transcripts, all headless (`entrypoint = sdk-cli`), one usage row each. Useful fields: top level `sessionId` (matched the file name in all of them), `timestamp`, `version`, `entrypoint`, `requestId`, `apiBlockIndex`, `isSidechain`; `message.id`, `message.model`; `message.usage.{input_tokens, output_tokens, cache_creation_input_tokens, cache_read_input_tokens, cache_creation, output_tokens_details}`.

**Unproven until a live run:** that the real interactive CLI writes this file and these fields in the container; that rows sharing a `message.id` don't double-count (none were seen in 4 rows; deduplicate by `message.id`); where subagent usage lands; what is flushed when gc kills the session; and token cost, which these records don't carry.

## What H2 to H5 must change

### H2: image and credential

- [`install-tools.sh:7-54`](../../infra/install-tools.sh): only Cursor is pinned. Add Claude Code by version and checksum, and set `DISABLE_AUTOUPDATER=1`.
- `ANTHROPIC_API_KEY` and `CLAUDE_CODE_OAUTH_TOKEN` set on the container both reached the worker (marker values; names recorded). The API key [outranks the subscription token](https://code.claude.com/docs/en/authentication) and prompts in interactive mode, so unset it before the CLI starts.
- Leave `CLAUDE_CONFIG_DIR` and `CLAUDE_CODE_SKIP_PROMPT_HISTORY` unset. `~/.claude` is on the `city-home` volume.
- Verify first-run dialogs in the real image before any live pilot.

### H3: guard

Line numbers refer to the Python guard from PR #60.

- [`cursor-guard:17-22`](../../infra/experimental/cursor-guard): city, state, profile and CLI paths; `:47-49`: message prefix.
- `cursor-guard:476-477`: the `--version`/`--help` passthrough needs the same check for Claude.
- `cursor-guard:23` (`RELEASE`, used at `:303` and `:469`): exit codes treated as clean (`0`, `130`, `137`, `143`). Claude's codes on stop and on quota errors are unproven; an interactive CLI may show a quota error and not exit.
- `cursor-guard:349`: `provider: "cursor"`.
- Keep for both CLIs: the time budget (`:52-67`), store warm-up (`:306-321`) and the batch-stage prepare step (`:376-396`).
- The slow stop keeps `inflight` held and the seat busy for over two minutes; size the worker time limit for it.
- [`infra/Dockerfile:33-47`](../../infra/Dockerfile) and [`start-worker-guard-city.sh:5-11`](../../infra/start-worker-guard-city.sh): install and require the guard for `[providers.cursor]` only.
- [`worker-guard.sha256:2`](../../infra/worker-guard.sha256), [`worker-guard-exact/config-pair.py:21-22`](../../infra/worker-guard-exact/config-pair.py) and `:68`: Cursor-only hash and config pair.
- [`pilot-run-native-cook.patch:8`](../../infra/experimental/pilot-run-native-cook.patch): guard state path.

#### After H3: what the guard now expects from H2 and H4

H3 made `cursor-guard` run either CLI. It reads `provider.name` and `provider.command` from the root-owned active profile (`/opt/factory/profiles/active.json`), the file it already reads `worker_wall_time` from. The seat lock, hold and state directory are shared, so a hold from either CLI stops both.

- **H2:** install the pinned Claude Code so that `/opt/claude/claude` runs it. The file name must stay `claude`; a link to a versioned file is fine. The guard removes `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` from the Claude worker's environment and leaves `CLAUDE_CODE_OAUTH_TOKEN`. Other routes to metered billing (a base URL, Bedrock or Vertex switches) are not filtered: keep them out of the container.
- **H4:** the active profile must name `cursor` or `claude` in `provider.name` and give the guard path Gas City launches in `provider.command`. The guard refuses any other name, and refuses when that path is not the one it was started through. Give the Claude provider its own command path (the suites use `/opt/factory/pilot-workflow/claude-guard`, the same file under a second name), so a session of the provider the profile does not name is refused. Pin `effort` in the provider: the guard passes arguments through unchanged and does not check them. Size `worker_wall_time` to include the two-minute slow stop.
- **H4, found by the guard rehearsal:** for a Claude worker, Gas City writes its skills under `.claude/` in the rig (`/factory/pilot`) and in each seat directory. The rig's `.gitignore` covers `.cursor/` but not `.claude/`, so the rig's work tree shows untracked files after a run. Add `.claude/` to the rig's ignore rules; the rehearsal excludes it locally in its disposable city.
- **Found by the lifecycle rehearsal:** on wake, Gas City passed `--resume <key>` to a Claude worker only when the CLI had left a transcript for that key under `~/.claude/projects/`. Without one it started a new session with a new `--session-id`. The fake CLI now writes a one-line transcript; section C lists what is unproven about the real one.
- **Slow native stop, both CLIs:** after `gc session suspend`, Gas City took 3 to 56 seconds to stop the worker's pane, and passed the rehearsal's 60-second limit twice (once per CLI). Both overruns happened while other containers were loading the host. The guard got no stop signal in that time and kept the seat, as designed. The cause inside Gas City is unknown.
- **Unproven until a live run:** the real Claude CLI's exit code on a pane hangup or a quota error. Codes other than 0, 130, 137 and 143 hold, as for Cursor.

### H4: profile, validator and health check

- [`validate-profile.py:14`](../../infra/pilot-profile/validate-profile.py): one fixed profile path.
- `validate-profile.py:80-90`: Cursor provider, ancestry and guard path.
- `validate-profile.py:85`: rejects any `permission_modes`. The Claude built-in has four, so **the current rule rejects every Claude profile**.
- `validate-profile.py:87-90`: the profile must record `args: null` and resolved `option_defaults` of `model`, `permission_mode` and `effort`. Pin `effort`; the default is `max`.
- `validate-profile.py:104` and `:113-115`: `cursor-smoke`, model-only agent options and `provider = "cursor"`.
- [`Dockerfile.append:3`](../../infra/pilot-profile/Dockerfile.append) and [`profile.patch:71`](../../infra/pilot-profile/profile.patch): copy and hash one profile.
- [`pilot-run:90-94`](../../infra/pilot-workflow/pilot-run): manifest hardcodes `composer-pilot-v1`, `cursor`, `composer-2.5` and `cursor-agent --version`. The pilot-profile patch takes identity from the validator but keeps `cursor_cli` (`profile.patch:25-32`).
- [`pilot-workflow/check:43`](../../infra/pilot-workflow/check): excludes `.cursor/hooks.json` from untracked files. Claude Code may create `.claude/` files in a worktree; unproven.
- [`option-c/verification.sh:10`](../../infra/option-c/verification.sh): hashes `cursor-guard` by name.
- Health check: [`compose-guarded-health.yaml:9-10`](../../infra/worker-guard-exact/compose-guarded-health.yaml) requires the Cursor provider and guard. [`compose.yaml:17`](../../compose.yaml) is provider-neutral.
- [`city/city.toml:6-8`](../../city/city.toml) and `city/agents/*/agent.toml`: add the Claude provider and its agent wiring.

### H5: telemetry

[PR #66](https://github.com/mikkel250/gasCity/pull/66) added Claude quota snapshots, transcript usage and the `claude_code` tool version. Still to do:

- Copy each session's transcript into the run evidence before retention removes it.
- [`model-attribution.py:36`](../../infra/pilot-telemetry/model-attribution.py) accepts only `cursor`.

## Recommended next check

Run the pinned real CLI interactively under gc in a no-network container. It makes no model call and should settle the dialogs, readiness and whether the transcript is written. It is outside H1's fake-CLI limit, so it was not done.
