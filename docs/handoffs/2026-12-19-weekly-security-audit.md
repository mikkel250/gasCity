---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-19T23:00:38Z"
title: "Build a weekly AI security audit with Cloudflare's security-audit skill"
summary: "Owner approved building a scheduled, subscription-only security audit of this repo using cloudflare/security-audit-skill; nothing built yet."
keywords: ["security-audit", "cloudflare", "weekly", "launchd", "threat-model", "opus", "astra", "quota"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Build the weekly security audit: threat model, container launcher, schedule, first full audit"
repository: "github.com/mikkel250/gasCity"
repo_root_sha: "fa01f28bd755a86020cd1d41b15c49acd936defa688bdb835fe6ca6a1455f0cd"
branch: "main"
head: "3bd805288d4d015b103f85add09667cf9eeeb1978350737d136bc15737f08df0"
---

# Handoff: build a weekly security audit

> **Status, December 19, 2026 (later):** built in PR #31 (owner-merge). Left: the owner merges #31, runs `claude setup-token` and stores it in the Keychain (`infra/security-audit/README.md`, Credentials), then the host session runs `infra/security-audit/run-audit --full` for the baseline and `infra/security-audit/install-schedule`. The OpenAI-family alternation and egress restriction stay open (README). The sections below are the original brief.

Written December 19, 2026. PRs #25–#29 are merged, so the seven `security` CI scans (PR #26) are live on `main`. This is new work. Nothing for it exists yet.

## What the owner asked for

- **Owner's words:** add [cloudflare/security-audit-skill](https://github.com/cloudflare/security-audit-skill) "once a week if we have quota left on the weekly account meter, maybe, using either Astra or Opus or some other model (if I have Cursor credits and you think another one might work better like a Gemini model)."
- **Owner's choice:** "Build it now", picked from a menu that also offered writing a plan or a brief entry first.
- **Agreed earlier in the session:** it is not a CI merge check. Running it in GitHub Actions would need a metered API key (hard stop 1 in `AGENTS.md`), and its results vary from run to run. The README says two runs find different defects and about half of medium and low findings are noise. Its findings feed into triage as leads.

Everything under "Proposed design" is the previous session's recommendation. The owner didn't object to it but didn't confirm each point either.

## The skill: what matters

Upstream HEAD when checked: `ff8913ca900023b4b50b7d0db54fb9c321d7d29f` (2026-12-17), MIT. Pin that commit or a later reviewed one, and copy the skill directory rather than linking it: `plan-units.cjs` warns about a symlink or uncommitted changes.

- `README.md`, sections "Which setup to use" and "Reading the report": the cost and time figures, and the full-then-incremental pattern.
- `skills/security-audit/UNIT-REVIEW.md` ~L338–353: the incremental audit (`plan-units.cjs --baseline … --stale-only`, then the merge with `--baseline`). Exit 10 means every unit is current; run the merge anyway. A file whose finding sits in another unit is only re-read by a non-incremental run, which is why a periodic full run is still needed. L65: `OUT` must be outside the checkout or git-ignored, or the next audit reviews its own report.
- `skills/security-audit/DELEGATION.md` L97–104: `run-agents.cjs --harness` options. **Only `opencode` and `claude` are tested and work in their container kit.** `codex` doesn't work in the container (Docker blocks its sandbox). L62–81: "Native OMP reviewers" are for Oh My Pi, a different harness from this host's Pi (`@earendil-works/pi-coding-agent`). Treat them as unverified here.
- `skills/security-audit/THREAT-MODEL.md`: format and procedure for the repo's threat-model file, which every mode reads.
- `skills/security-audit/advise.cjs --repo <dir>`: prints the steps, agent count and estimate, and the questions to ask before starting.
- `containers/README.md`, `run.sh`, `Dockerfile`: no host home and no Docker socket mounted. L35: it passes **`ANTHROPIC_API_KEY` / `OPENAI_API_KEY` by default, which are metered API keys and must not be used here.** L45: the network is open by default; restricting it is left to us.

## Proposed design (previous session's call)

1. **A threat-model file** at the repo root, drafted with `THREAT-MODEL.md`. The attackers are a model-written worker and untrusted task content. The properties that must hold are worker isolation, oracle secrecy, gate integrity and keeping credentials out of Git and logs. It is useful to `review-pr` reviewers even without the audit.
2. **A launcher script and container definition** under `infra/`: a thin layer over the upstream `containers/` kit, with the repo mounted read-only and output under `~/.local/state/security-audit/<date>-<model>/`, never in Git. Reports list unfixed defects.
3. **A launchd job** (`~/Library/LaunchAgents/`) running weekly at a quiet time: the incremental audit, plus a full audit monthly or before a milestone if quota allows.
4. **Alternate model families each week:** Opus one week, Astra the next. Separate runs find different defects, and `final-report.cjs --also` merges runs. Roles and current models come from `~/.pi/agent/bin/frontier` (machine-local). At writing it printed reviewer = `claude-opus-5-5:high` (Claude subscription) and other = `gpt-6.3-astra:high` (two OpenAI subscriptions shared with the owner's daily work).
5. **Stop on any quota, rate-limit or provider error.** Keep partial output, write a note, and never fall back to another model or route (`AGENTS.md`, Cost).
6. **First full audit** once the pieces work, to create the baseline.

Rejected: **Gemini or anything through Cursor.** There is no Cursor harness in the skill, so it would need a custom adapter. Cursor allowance is the factory workers' pool. Gemini through Google's own tools is a new provider, which is hard stop 1.

## Open problems found while writing this

These are unresolved, and they may change the design:

- **Subscription auth inside the container.** The upstream kit assumes API keys. For Opus, Claude Code supports a subscription token (`claude setup-token` → `CLAUDE_CODE_OAUTH_TOKEN`). That probably needs the owner's own login (hard stop 5), and the token must reach the container by env name only, never through Git, logs or the command line. Not tested. `claude` is installed on the host at `~/.local/bin/claude`; `opencode` and `codex` are not.
- **Astra has no tested path.** `codex` fails in the container kit, and the OMP route is for a different Pi. The options are OpenCode with an OpenAI subscription login (unverified), the codex harness in a VM instead of Docker, or Opus-only for now. This needs a decision before alternation is possible. If it needs a new tool or login, batch the question to the owner.
- **Quota meter.** No reliable way to read either weekly meter ahead of time was found. Without one, the job runs on schedule and relies on stop-on-error.
- **Network egress.** Open by default upstream. Restricting it to the provider means an egress proxy or firewall network (`SECURITY_AUDIT_NETWORK`). The previous session wanted this; it isn't required by `AGENTS.md`. Decide by risk: the container holds a model token but no repo write access.
- **Cost reality check.** Upstream measured $17–51 per full audit on API pricing for medium to large repos. This repo is small. On subscription that turns into allowance use, so run `advise.cjs` first and size from its estimate.

## Constraints from `AGENTS.md` that apply

- Scripts and config go through a normal PR and `review-pr`. Use `--full` if it touches a security boundary; credential handling in the launcher counts. Review rules and the review log are in `AGENTS.md`, "Reviews".
- A launchd job and an audit run on the owner's subscriptions are new host automation. They are within standing authority only while they stay on included allowance with no new provider or key.
- Don't put Compound Engineering skills or this audit inside GC workers. It is a host-side tool.
- Findings: verify each against the source before acting, like any review input.

## Machine-local state

- The main checkout `/Users/mikkel250/coding/gasCity` is on `docs/session-merges` from another session. Leave it alone; use a new worktree from `origin/main`.
- Stale worktrees from merged PRs can be removed when not in use by another session: `../gasCity-sec`, `../gasCity-handoff`, `../gasCity-host-lessons`, and `../gasCity-audit-handoff` (this doc's branch).
