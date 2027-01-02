---
artifact_contract: "ce-handoff/v1"
created_at: "2027-01-02T06:52:45Z"
title: "Codex in the factory, then TOML and Markdown as the first projects"
summary: "The factory took all six practice specs to open PRs. Next: a Codex route (planned, not built), a TOML parser and then a Markdown converter as test projects, and a build-in-public post."
keywords: ["codex", "luna", "haiku", "toml", "commonmark", "factory-run", "build-in-public", "baseline"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Add the Codex route, make the factory able to build a TOML parser, and draft a build-in-public post alongside the first runs"
repository: "mikkel250/gasCity"
repo_root_sha: "fa01f28bd755a86020cd1d41b15c49acd936defa688bdb835fe6ca6a1455f0cd"
branch: "docs/handoff-jan2"
worktree_path: "/Users/mikkel250/coding/gasCity-handoff-jan2"
---

# Codex in the factory, then the first projects

`N` is `~/.local/state/gascity/host-notes` and `RUNS` is `~/.local/state/gascity/factory-runs`, both machine-local. `N/host-progress.md` is the running log. Nothing was running when this was written.

## What the owner decided on January 2

His words are in `N/build/owner-direction.md`, items 6 to 9.

- **Add his Codex accounts to the factory,** and see whether a run completes on the lowest paid plan. GPT-6 Luna is approved for it.
- **The next run's model is open.** Adding Codex doesn't mean the next run uses it. He also wants Haiku tested on a complete run. He will choose Haiku, Codex or both when the run is ready.
- **Projects:** a TOML parser first, then a Markdown to HTML converter.
- **Solo baselines wait.** Opus and Astra building the same spec alone can be done at any time, even afterwards, and may not be needed in this phase. This week's quota is for the factory.
- **Write a build-in-public post** (blog, LinkedIn, Twitter) about the project, what it does and why, alongside the first runs. His purpose for it is in item 7. Publishing it is his step.
- **He wants to run the factory himself,** or have a small model do it to save quota. [`docs/RUN_THE_FACTORY.md`](../RUN_THE_FACTORY.md) is the guide, with a prompt for a small model. Its commands use the checkout `~/coding/gasCity-run`, which has to be moved to new `main` commits by hand. The setup, login and image checks passed from there; no full run has been started from the guide.
- **He asked about a mayor and about configuration.** Both are open discussions. See "Autonomy and a mayor".

Still in force until January 4, 00:00 UTC (4pm PT January 3): the lighter rules. One review per PR; fix only what could leak credentials, spend money, lose data or let bad code through, and log the rest. The session may merge factory-building PRs that are normally his, but never a PR the factory produced. After that, the normal rules in `AGENTS.md` return.

## Where things stand

**Done**
- #163 and #164 are merged (`main` at `93ffd8a`). `factory-run` works on Auto and on Haiku. The Haiku image `fe4dce0b6003` passed its gate canaries and is pinned in `infra/operator/haiku.py`.
- All six practice specs are open PRs on [gascity-stockroom-pilot](https://github.com/mikkel250/gascity-stockroom-pilot/pulls): #1 D1, #2 D9, #3 D4, #4 D8, #5 D2, #6 D3. The owner merges them. #1 conflicts with #2, and #3 with #5. A merge moves that repository's `main`, so sync the bot fork's `main` before publishing a new run.
- Scored afterwards with their own suites in `benchmark/dev`, which the factory never saw: 216 of 216 cases pass. Results are in `N/build/live/dev-scores/`.

**Planned, not started: Codex.** `N/build/codex-plan.md` is the plan (two PRs, offline probes, then live probes). Read its last section first, because it corrects the rest. `N/build/codex-web-answers.md` has the sources, and `N/build/codex-probe/` has the offline probe files. Branch `feat/factory-codex` (worktree `~/coding/gasCity-codex`) has no commits yet. Nobody has reviewed the plan.

**Not started: TOML, Markdown, the post.**

**Not proven live**
- Opening a PR in one command: `new --spec ... --publish`. All six were published with a later `resume ID --publish`.
- The fix round on Haiku. It has only run on Auto, with a planted bug.

## TOML project

- **Groundwork (my estimate, from `N/build/plan.md` section 5):** the factory is tied to the stockroom program. That section lists the hard-coded places. A second small Go program without dependencies is about two PRs and one image rebuild with canaries.
- **Scoring:** [toml-test](https://github.com/toml-lang/toml-test) is public. Its README shows a run of 205 valid and 460 invalid cases. It compares a decoder's tagged JSON output, so the program needs that output mode. It has separate lists for TOML 1.0 and 1.1, and no version is chosen yet.
- **My suggestions, not his decisions:** keep the suite out of everything the workers, planner and reviewer can see; split the parser into several specs that build on each other, since a job one model can do in one go won't show what the factory adds.
- CommonMark's spec has about 650 examples that can score the Markdown project the same way. That count is from memory.

The Codex work and the TOML groundwork both change files baked into the factory image (`infra/planner/`, for example). Building them in parallel risks conflicts; landing both before one rebuild would save a canary run, which took 27 minutes last time.

## Autonomy and a mayor

One run needs nobody between the spec and the PR. What still needs a person or a session is everything around it: writing specs, starting the next run, rewriting a spec after a bad plan, and merging.

- Gas City has a mayor: the `gc` binary refers to one as an agent that takes mail, escalations and work. The charter doesn't mention it, and nobody has tried it here. Each run also uses a fresh, disposable factory, so a mayor would have to sit above `factory-run`, not inside it.
- **The bigger limit is the merge.** If TOML is split into specs that build on each other, each one needs the previous PR merged first. Charter section 4.1 item 7 stops the factory at an open PR, so the owner would be needed between stages. Changing that is his decision.
- **My suggestion, not his decision:** first a plain queue script that runs specs in order, stops on trouble and notifies him. It costs no model quota, and `N/build/haiku-queue.sh` is a throwaway version. Add a mayor when there is work that needs judgment, such as splitting a project into specs or rewriting one after a refused plan. TOML is a good test of whether that is needed.
- Configuration that can be discussed now: a model for each role, the order of models when quota runs out, attempt limits, how many runs at once, and who merges. Measured model comparisons are still parked.

## Questions only the owner can answer

1. **Codex login.** OpenAI's docs recommend API keys for automation, and their guide to ChatGPT login in CI says not to use it for public repositories. The factory runs on his Mac rather than in CI, but it works on public repositories. No explicit rule was found for unattended use on Plus, or for one person using two accounts. He should see this before logging in (plan, last section, item 8).
2. **The login itself,** once per account, after the login tool exists (plan, section 2).
3. **Worker access:** workers could read a short-lived copy of the Codex login, as they can with the Cursor and Claude logins today.
4. **Which model runs TOML first.**
5. **Who merges between the stages of a project,** and whether he wants a mayor.

`AGENTS.md` and the charter still say there is no Codex profile. Changing them is an owner-merge docs PR.

## Quota, January 2, 06:52 UTC

| Account | Week used | Resets (UTC) |
|---|---|---|
| Claude | 69% (Haiku pauses at 85%) | January 6, 01:00 |
| Codex 1 | 67% | January 8, 01:09 |
| Codex 2 | 57% | January 8, 01:09 |
| Cursor, both pools | 100% | January 6, about 20:20 |

## Material for the post

- One command takes a written spec through planning, building, review and fixes to an open PR, and a person decides on the merge. The charter, `gas_city_software_factory_setup_brief.md`, has the goals and the reasons for the gates.
- Six specs, six open PRs, 216 of 216 cases in tests the factory hadn't seen.
- What went wrong is the better story. Three of the six needed new runs because the plan was wrong, not the code. Workers reported a contradiction in the plan instead of forcing a pass. Leftover Docker networks stopped new factories from starting.
- **Limits to state:** the specs are small Go changes to a practice program. The comparison with one model working alone hasn't been done, so the post can't claim the factory is better or cheaper.

## Traps

- `~/coding/gasCity-hrun` has an uncommitted one-line fix. #164 contains the proper version, so that checkout can be reset.
- Model testing (#155, #158, #161) is parked by the owner. #152 is a Dependabot update.
- `benchmark/dev/D10` contradicts itself on purpose. The right result is a refused plan, so it's no good as a first run.
- The `researcher` agent has web tools only when launched with `async: true`.
- `N/s3/env.sh` changes directory and overwrites `N`, so source it in a subshell.

## Skills that fit

`ce-noslop` for the post and `ce-plan` for the TOML groundwork. Both are optional.
