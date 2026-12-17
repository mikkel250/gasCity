---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-17T00:00:00Z"
title: "Operating policy reset: greenfield and autonomous"
summary: "The owner replaced the Tier C, staging and cutover-hold regime with autonomous work plus snapshot-before-destructive-change. The next step is to put Option C and composer-pilot-v1 into service on fresh volumes and run pilots."
keywords: ["gascity", "policy", "autonomy", "greenfield", "option-c", "composer-pilot-v1"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Do charter §2.6 end to end without waiting for approval: fresh-volume factory, carry over the Cursor login, release dispatch, pass a pilot run, then start Phase 1b."
---

**Historical handoff; no longer a resume point.** See [Phase 1a acceptance in FACTORY_SETUP.md](../../FACTORY_SETUP.md#phase-1a-acceptance) for the verified replacement pilot and removal of the original volumes. The login copy below already happened; do not try to copy it from the retired source volume.

## What changed

Over December 15–16 the host sessions spent many runs on Tier C windows, staging clones, socket inspectors, Docker field contracts and cutover custody proofs. That work was meant to upgrade a factory whose only data is three toy pilot runs, and the upgrade never happened. The owner reset the policy:

- The factory is greenfield and disposable. Agents may rebuild, replace, reset and release dispatch without asking. The only safeguard is a snapshot before destructive volume changes ([`docs/OPERATOR_POLICY.md`](../OPERATOR_POLICY.md)).
- Agents work until the goal is met and report once at the end. The short hard-stop list is in [`AGENTS.md`](../../AGENTS.md#hard-stops-ask-the-owner-first): spending, factory model or billing changes, merging, deleting backups, owner credentials and charter invariants.
- Agents push branches and open PRs; the owner merges.
- Agents consult a frontier model on their own initiative: Astra by default, plus Opus via `pi-claude-cli` side by side for the highest-stakes calls (Opus bills prepaid API credits for now) at design forks or after two failed approaches. Required independent review covers only gate, security and profile-schema contracts, once per PR, with at most one recheck.

## Where things are

- **Original factory** `gascity-factory`: guarded image `sha256:da1706de…`, stopped, suspended. Full backup with data and home archives at `~/.local/state/gascity/backups/20261214T203329Z`. Its `city-home` holds the working container Cursor login.
- **Clean instance** `gascity-factory-clean-v1`: Option C + `composer-pilot-v1` on fresh volumes, stopped and suspended, with two healthy suspended boots on December 16. It has no Cursor login, its network is disabled for qualification, and no pilot has run on it yet.
- Several disposable rehearsal and staging projects and volumes remain (`gascity-factory-rehearsal-v1`, `gascity-factory-staging-*` and `gc-disposable-*` containers). Remove them once they're no longer useful.

## Original cutover plan (historical)

These were the steps before the cutover, not current instructions. The current next step is in [charter §2.6](../../gas_city_software_factory_setup_brief.md#26-next-action).

1. Bring up the Option C + profile factory on fresh volumes, using `gascity-factory-clean-v1` or a rebuild from source, with normal networking.
2. Copy the Cursor login from the original `city-home` volume-to-volume.
3. Make it the current factory in `FACTORY_SETUP.md` and the compose/runbook defaults.
4. Release dispatch and pass a pilot run, then remove the old volumes.
5. Start Phase 1b.
