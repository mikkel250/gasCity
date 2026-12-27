# H2: pinned Claude Code, offline startup

December 27, 2026. The `factory-claude` target installs the native Linux CLI as `/opt/claude/claude` and sets `DISABLE_AUTOUPDATER=1`. The default image and Compose services are still Cursor-only. No Claude profile was enabled.

## Build and credential checks

The pins come from [Anthropic's 2.1.351 release manifest](https://downloads.claude.ai/claude-code-releases/2.1.351/manifest.json), under `platforms.<platform>.checksum`:

| Docker architecture | Release platform | SHA-256 | Verification |
| --- | --- | --- | --- |
| `arm64` | `linux-arm64` | `32892dd1415644a5d5ddf9ff3ff0a362ae8f33d93f35a6bbd01abbe520e3b8d9` | Downloaded and verified during the Mac's `linux/arm64` opt-in image build; CLI ran in that image |
| `amd64` | `linux-x64` | `cfd667c3c11e5d8678bc2230a69553bd3941332fb163b201dca7187584440850` | Downloaded separately and checked with `shasum -a 256 -c`; not executed |

`bash infra/tests/install-tools-claude.sh` checked that a mismatched download cannot reach `install` on either architecture. `bash infra/tests/claude-offline.sh` checked the Docker arguments for name-only forwarding, refusal of empty or nonempty forbidden settings before Docker is contacted, and refusal of a non-local Docker endpoint. At runtime, an offline shell saw the marker variable when passed and saw no token variable when it was unset. Neither image has the token in its image environment. The implicit stock image had no `/opt/claude/claude` and still ran `cursor-agent --version` (`2026.11.11-043ef28`). Only a synthetic marker was used for the launcher checks; neither CLI ran with it.

## Real terminal probe

For each run, Docker used `--rm --pull never --network none --log-driver none --init --cap-drop ALL --security-opt no-new-privileges:true` with no mounts, the image's `factory` user, and an empty disposable home. The host environment passed to Docker contained only `HOME` and `PATH`; no variable was forwarded into the container. `claude --version` printed `2.1.351 (Claude Code)`. From `/factory`, a tmux pane ran `/opt/claude/claude --dangerously-skip-permissions --effort low --model claude-haiku-5-5 --session-id 7e5df28e-4936-4d6f-a677-a3fd12f3bd38`. No prompt argument or chat input was supplied.

| Home and mode | First-run screens | Prompt and transcript |
| --- | --- | --- |
| Fresh home, normal startup | The welcome screen reported `Failed to connect to api.anthropic.com: EAI_AGAIN`, then exited 1. No theme, sign-in or folder-trust dialog was reached. | No interactive input prompt and no `~/.claude/projects` directory. |
| New fresh home, [documented `IS_DEMO=1`](https://code.claude.com/docs/en/env-vars.md) control | Demo mode skips onboarding. The first screen was the folder-trust dialog, with “No, exit” selected. After selecting “Yes, I trust this folder” for the empty `/factory`, the CLI showed “Not logged in · run /login”. The process name while waiting was `claude`. | The input line in `tmux capture-pane` was U+276F followed by U+00A0 (`❯` and a nonbreaking space), not the literal `❯ ` with the ASCII space [H1 recorded](2026-12-25-haiku-h1-provider-probe.md#a-built-in-claude-provider-yes). After Ctrl-C, there was still no `~/.claude/projects` directory. |

**H4 follow-up:** Do not rely on the no-network run to answer onboarding or use the H1 readiness string unchanged without testing it. The unmodified CLI exited with `EAI_AGAIN` before any first-run dialog, and the demo prompt used U+276F followed by U+00A0, not H1's ASCII space. Real subscription auth, Gas City's prompt recognition and hook settings, transcript creation after input, resume, and usage reporting all remain unproven. Demo mode is a probe only, not a factory setting. No model call was made and the live factory was not used.
