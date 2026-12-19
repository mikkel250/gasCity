# Host Cursor CLI commands

**Scope:** Optional **isolated** host workflows only—separate checkout, `--prompt-file`, CLI sandbox flags. **Normal host work** uses Pi's built-in Cursor provider: interactive `/login` and `/models`, headless `pi auth` and `pi --list-models [search]`, and native subagents. Use `pi update --models` to refresh the catalog, not to list it. See [Host assistant workflow](../AGENTS.md#host-assistant-workflow) for adaptive routing and billing restrictions. Cursor is not a required provider for host delegates. You do not need `cursor-agent` for routine session pins, Sol delegates, or Composer/Grok prompts through `pi`.

Use the commands below on the host, not in the Gas City container. They apply to the unified `cursor-agent` launcher, which identifies itself as `grok 2.0.21 (public 1.0.112) [unified]`. On December 14, 2026, the signed-in `cursor.com` account listed `grok-4.7` and `composer-2.5`, and `usage --json` reported Cursor Pro with pay-as-you-go disabled. Grok High here is `--model grok-4.7 --reasoning-effort high`, not Pi's `cursor/grok-4.7:high` registry form. Leave effort unset for Composer 2.5.

## Setup

Set `WORKSPACE` to a dedicated checkout and `BRIEF` to the file containing the bounded task or review packet. Keep credentials, private operator artifacts, and unrelated files out of the checkout and packet. Use a checkout without hooks or plugins that would act outside the task. `RESULT_DIR` is private and outside the checkout. These examples use the existing signed-in subscription and clear inherited environment overrides. Do not add API keys, custom endpoints, fast service modes, or trust and approval bypass flags.

The wrapper sends TERM after 180 seconds and forces termination 5 seconds later if needed. On macOS it uses `/usr/bin/timeout` when present; on older macOS, install GNU coreutils (`brew install coreutils`) and put `gtimeout` on `PATH`. On Linux, use GNU `timeout`.

```bash
WORKSPACE=/absolute/path/to/isolated-checkout
BRIEF="$WORKSPACE/brief.md"
umask 077
RESULT_DIR=$(mktemp -d "${TMPDIR:-/tmp}/cursor-host.XXXXXXXX")

cursor_sub() {
  local timeout_bin=timeout
  if [[ $(uname -s) == Darwin ]]; then
    timeout_bin=/usr/bin/timeout
    [[ -x $timeout_bin ]] || timeout_bin=gtimeout
  fi
  command -v "$timeout_bin" >/dev/null || {
    printf 'Missing %s; install GNU coreutils.\n' "$timeout_bin" >&2
    return 127
  }
  env -i HOME="$HOME" PATH="$PATH" USER="$(id -un)" TMPDIR="${TMPDIR:-/tmp}" \
    "$timeout_bin" -k 5s 180s cursor-agent "$@"
}
```

Use the pinned commands below on the verified launcher and account. Recheck with `cursor_sub --help`, `cursor_sub --version`, `cursor_sub models`, and `cursor_sub usage --json` if the launcher or account changes, or if a run reports a model, authentication, or allowance problem. Stop if the route, model, or included allowance cannot be verified. Do not fall back to `default` or another model to complete a pinned job.

## Read-only reviews

Use the same redacted brief for either model. Each command starts a fresh session and exposes only file reading, search, and directory listing as built-in tools. It also removes and denies MCP calls, disables web search and subagents, and keeps the sandbox enabled. Run only the command for the authorized model.

**Grok 4.7 High**

```bash
cursor_sub --cwd "$WORKSPACE" --sandbox enabled --permission-mode default \
  --no-memory --no-subagents --disable-web-search --max-turns 8 \
  --tools read_file,grep,list_dir \
  --disallowed-tools CallMcpTool,GetMcpTools,FetchMcpResource,ListMcpResources --deny MCPTool \
  --model grok-4.7 --reasoning-effort high --output-format streaming-messages-json \
  --prompt-file "$BRIEF" > "$RESULT_DIR/grok-4.7-high.jsonl"
```

**Composer 2.5**

```bash
cursor_sub --cwd "$WORKSPACE" --sandbox enabled --permission-mode default \
  --no-memory --no-subagents --disable-web-search --max-turns 8 \
  --tools read_file,grep,list_dir \
  --disallowed-tools CallMcpTool,GetMcpTools,FetchMcpResource,ListMcpResources --deny MCPTool \
  --model composer-2.5 --output-format streaming-messages-json \
  --prompt-file "$BRIEF" > "$RESULT_DIR/composer-2.5-review.jsonl"
```

## Automated PR review

`~/.pi/agent/bin/review-pr` runs the owner's `/ce-code-review-tiered` Cursor command headless as one of its three reviewers (see `AGENTS.md`). It is a deliberate exception to the read-only command set above: the tiered review needs shell commands and subagents, so it runs with a clean environment (`env` limited to `HOME`, `PATH`, `USER`, `TMPDIR`), `--sandbox enabled`, `--always-approve`, `--no-memory` and `--disable-web-search`, in a disposable detached worktree at the PR head, with a 35-minute limit. Headless runs can't answer approval prompts, so without `--always-approve` the review stops at its first shell command. A small PR used about 2.2 million tokens (mostly cache reads) on the included Cursor allowance; skip it with `--skip grok` while a factory pilot run needs the pool.

## Composer 2.5 implementation

For an authorized bounded edit, use the writer's isolated checkout and a brief that names the files, checks, and stop condition. This command keeps normal approvals; it does not auto-approve edits or shell commands. If the CLI refuses a tool call because headless mode cannot ask for permission, stop rather than bypassing the safeguard.

```bash
cursor_sub --cwd "$WORKSPACE" --sandbox enabled --permission-mode default \
  --no-memory --no-subagents --disable-web-search --max-turns 12 \
  --disallowed-tools CallMcpTool,GetMcpTools,FetchMcpResource,ListMcpResources --deny MCPTool \
  --model composer-2.5 --output-format streaming-messages-json \
  --prompt-file "$BRIEF" > "$RESULT_DIR/composer-2.5-work.jsonl"
```

Check the terminal result and reported model before accepting any findings. A zero exit alone does not establish completion: inspect the writer's diff and run the stated checks. Keep raw output private. Model IDs, syntax and subscription status were checked without sending a model prompt. The Grok effort flag requests High; these checks do not establish the served effort or billing for a run.
