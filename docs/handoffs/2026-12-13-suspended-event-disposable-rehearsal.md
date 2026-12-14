---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-13T21:32:59Z"
title: "Corrected suspended event gate: full disposable rehearsal pending"
summary: "The corrected event checks passed on the host and in both pinned images. The owner wants the full disposable rehearsal in a fresh session, with the live city left stopped."
keywords: ["gascity", "suspended-rollout", "event-gate", "disposable-rehearsal", "jq"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Run and verify one full disposable suspended-profile rehearsal against the local event-gate fix; do not start the live controller."
repository: "gasCity"
branch: "fix/suspended-event-validation"
head: "b04802ba5b77572b9b03330332b813d069d9e7fd3ebc2d9955a863af08d071b8"
---

The owner approved the full disposable rehearsal and asked to run it in a new session. It has not started. The approval covers the isolated rehearsal only, not a live restart, install, dispatch, commit, or publishing. The event-gate fix is uncommitted in this checkout. Preserve the other untracked handoffs and operations plan; a clean checkout at the listed commit will not contain the fix.

## What is ready

- [Projector](../../infra/option-c/suspended-event-project.py) parses one JSON value per journal line, checks sequence order before dropping old records, and emits only `seq` and `type`. [Range validator](../../infra/option-c/suspended-event-range.jq) bounds a running check by the API head; a stopped check requires the start record and checks through the durable tail. [Retained audit](../../infra/option-c/suspended-event-audit.sh) preserves mode and bounds, compares the replayed end, and refuses on an index write failure.
- The [rehearsal](../../infra/tests/rehearse-suspended-profile-rollout.sh) and [runbook](../../PILOT_RUNBOOK.md#check-the-suspended-event-range) use the shared filters. Independent review found four defects in the first implementation: a rewound tail could be dropped, multiple values on one line could pass, a retained stopped range was audited as running, and a failed index append could be masked. All four have regressions. The parent verified the fixes; there was no second independent review.
- `bash infra/tests/suspended-event-unit.sh` passed 35 cases on host jq 1.8.2 and in both pinned Linux arm64 images on jq 1.6. Image unit jobs used no network, volume, or controller entrypoint. `bash -n` passed on the changed shell files, all 31 pairing tests passed, and `git diff --check` passed. The older event projector gave `floor` the record instead of its `seq`. jq 1.6 also rejects `$end` and could mask a per-record projector failure after a later valid record. Keep the raw-slurp, whole-journal validation and the compatible binding names.

## Next verification

From the repository root, verify the branch, diff, and pinned local images. Check the isolation described in [offline evidence](../evidence/suspended-profile-rollout/README.md): unique labeled disposable volumes, no live mounts or published ports, network disabled, and read-only fake Cursor mounts. Then run `bash infra/tests/rehearse-suspended-profile-rollout.sh` as a single invocation with no arguments. The earlier full replay took about 11 minutes. Capture its actual exit status, final phase/result, private evidence path, and retained disposable volume names. The audit index now records mode, start, observed head, verified end, and file. Historical checksum pins describe the older replay; do not rewrite them to match this uncommitted change. On failure preserve the fixture and evidence; do not retry against the live city.

## Live state and boundary

The existing guarded controller (`737a974dabec…`) was last stopped at `2026-12-13T21:08:57Z` after the old operator probe failed its journal check. Post-stop read-only evidence verified suspension, no guard latches, and only the two expected startup events after sequence `12011`; no authoritative live workflow/session/queue check completed. The local fix was never used for a live restart. Keep the controller and both live volumes untouched during the rehearsal. The [earlier handoff](2026-12-13-suspended-profile-live-preflight.md) records PR #8 and the separate failed-run fixture; the [operations plan](../plans/2026-12-13-suspended-profile-live-operations-plan.md) records the later maintenance and dispatch approval boundaries. Neither makes this rehearsal a live preflight.

Machine-local corroboration, not required to run the rehearsal: `~/.local/state/gascity/operator/stopped-preflight-20261213.WvFZbUQx/snapshot.json` and `~/.local/state/gascity/operator/guarded-live-preflight-20261213.elvXqR9K/stopped-event-recheck.json`. Keep private evidence local; do not publish raw logs or backups.
