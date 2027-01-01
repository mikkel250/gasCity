---
artifact_contract: "ce-handoff/v1"
created_at: "2027-01-01T22:30:00Z"
title: "Finish the factory: review #163, open a real PR, prove more specs"
summary: "One command now goes from a spec to 'ready to publish' live on Auto. Left: the review and merge of #163, the owner's yes to a public practice repository, a first real PR, and the results of a live queue."
keywords: ["factory-run", "stockroom", "publisher", "auto", "pr-163", "deadline-jan-3"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Merge #163, open the first real stockroom PR, and show more specs working before 4pm PT January 3"
repository: "mikkel250/gasCity"
repo_root_sha: "fa01f28bd755a86020cd1d41b15c49acd936defa688bdb835fe6ca6a1455f0cd"
branch: "docs/handoff-jan1-night"
---

# Finish the factory

**Goal (owner):** a working factory by 4pm PT on January 3 (January 4, 00:00 in Lisbon). "Working" means one command takes a spec, plans it, builds it, reviews it, fixes what the review finds and opens a PR. That last definition is mine; the owner didn't object to it.

`N` is `~/.local/state/gascity/host-notes` and `RUNS` is `~/.local/state/gascity/factory-runs`, both machine-local. The end of `N/host-progress.md` is the running log and is newer than this file where they differ.

## What the owner decided on January 1

His words and answers are in `N/build/owner-direction.md`.

- **Build first, test models later.** He wants speed over covering every edge case.
- **Lighter rules until the deadline:** one review per PR. Fix only what could leak credentials, spend money, lose data or let bad code through, and log the rest. The session may merge factory-building PRs that are normally his. It may never merge a PR the factory produced.
- **A private GitHub repository for the practice PRs:** yes. It can't work, see below. **He has not approved a public one.**
- **First real project:** undecided. He is thinking of a PDF reader that grows into the parts of Acrobat he needs, and will plan it with a session later.

## Where things stand

**Merged:** #153, #154, #157, #159, #160 and #162 (planner fix).

**Open: [#163](https://github.com/mikkel250/gasCity/pull/163)**, branch `feat/factory-join`, head `ab905f7`, worktree `~/coding/gasCity-join`. It holds the command (`infra/operator/factory-run`), the review steps, and the stockroom publisher. It contains current `main`, GitHub's checks passed on the previous head, and its five main test suites pass on `406af52`. The head adds only a review-log row. **It has not been reviewed.**

- **Its review starts by itself at 00:13 Lisbon**, after Claude's reset: `N/build/review-163.sh`, log `N/build/review-163.log`. Output goes to `~/.local/state/pi-reviews/gasCity-join-pr163-*`. Astra wrote most of the code and Claude made small edits, so `--author-family` is left out and Astra also runs its adversarial pass.
- Merging anything else into `main` first makes #163 stale.

**Live results, all on Cursor Auto**

| Run | Result | Evidence |
|---|---|---|
| D1 from its spec, killed during the build and resumed | Ready to publish, 11 min, nothing launched twice | `RUNS/39edd9eaba754718` |
| D1 candidate with a planted bug | Found, fixed, rechecked, ready to publish, 14 min | `RUNS/88f032130a9a442a` |
| D9 from its spec, two beads | Ready to publish, 24 min, clean review. An earlier try was refused at planning; #162 fixed that | `RUNS/f9e12195276a4678` |
| Publisher, `--check-only` | Passed with the real secret scan | `N/build/live/D-check.json` |

**Running now:** D4, D2, D3 and D8 from their specs, one at a time. Script `N/build/spec-queue.sh`, results `N/build/live/queue/status`. It runs from `~/coding/gasCity-l4` (`68be7cd`), so don't switch that checkout or start another `factory-run` until the status says `queue done`. Nothing wakes a session when it ends.

These runs are operational evidence only. Apart from the planted bug, no review has had a real defect to find.

## Blocked on the owner: the practice repository

GitHub's docs say a private repository on a personal account can give collaborators only write access. The bot account (`mikkel250-alt`) would then be able to push to the main repository, and the publisher refuses to run when that is true (`infra/publisher/catalog.py`, the `permissions` check in `publish`). Nothing has been created.

**The question for him:** may the repository be public? The practice code is already public in this repo. If yes, the steps are in `infra/publisher/README.md` on #163's branch, "Owner setup":

1. Create `mikkel250/gascity-stockroom-pilot` with `main` at `d7b47a5d79910278d00c9fbb4055224a335f8d79`. `N/build/live/D7/repo.git` has that commit.
2. Fork it as `mikkel250-alt` and add the ruleset on the fork. Both accounts are logged in to `gh`.
3. Put the name and the two repository IDs in `infra/publisher/stockroom.py`. Until then `--publish` refuses.
4. Run `factory-run resume ID --publish` on a run that is ready. This is the first live use of the publish step.

## Known gaps, logged and not fixed

- A plan that adds a `.json` file is accepted, then refused by the review packet builder (CodeRabbit on #162). It stops the run; nothing unreviewed gets through.
- The charter names `composer-2.5` as reviewer. I took the owner's direction as covering Auto for now, but no charter line records it (`N/build/plan.md` §7, item 4).
- Stockroom PRs say that no held-out tests were run. The owner hasn't been asked to confirm that lineage, review and his own merge are enough (§7, item 3).
- `auto-v5`, the factory `FACTORY_SETUP.md` calls current, has been stopped since 20:40. `factory-run` starts its own fresh factory each time, so nothing needs it. Old `gascity-frun-*` containers and volumes pile up; deleting them needs a verified snapshot first.

## Parked until the factory works

Leave these branches alone: #155, #158 (E0 runner, with open P1s and a plan to simplify it in `N/e0/decision-simplify.md`) and #161 (exams for each role, with five owner decisions on hold). His thinking on choosing models is in `N/roles/owner-direction.md`. #152 is a routine scanner update that can merge after #163. Catalog PR #1 was made by the factory, so it is his to merge.

## After the milestone

`N/build/plan.md` §5 lists what a first real project needs. The factory takes only two small Go programs today. A PDF reader would probably not be in Go, and another language needs its own code checker, the largest piece. Auto is approved for test and development runs only, so real software also needs a model decision from him.

## Traps already hit

- This Mac creates SHA-256 Git repositories by default, and the factory's are SHA-1: use `git init --object-format=sha1`.
- Result directories must be `0700`; set `umask 077` when calling the steps outside `factory-run`.
- `N/s3/env.sh` changes directory and overwrites `N`.
- The Cursor CLI inside the image has no `usage` command; `factory-run` checks billing with the host's CLI.
- Rerun the suites after the last edit. Skipping that broke a test on `main` in #157.
- Cursor shows 100% used on both pools, but Auto still works. It could stop at any time.

## Likely order from here

Read the queue results and #163's review, fix only what the lighter rules require, and merge. Once the owner answers, create the repository and open the first PR. Then fix whatever the other specs turn up.
