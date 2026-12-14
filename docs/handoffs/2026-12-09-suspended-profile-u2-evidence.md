---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-09T04:51:45Z"
title: "Suspended profile rollout: disposable proof with repaired gate paths"
summary: "The final candidate passed the suspended cutover and exact rollback on the same disposable volumes, plus a separate migrated fake workflow. The proofs span resumed fixtures; a clean one-command replay is still open."
keywords: ["gascity", "option-c", "composer-pilot-v1", "suspended-rollout", "u2", "gate-paths"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Verify the final harness in a clean disposable replay, then compile U3 evidence and the operator procedure. No live installation or dispatch release."
repository: "gasCity"
repo_root_sha: "fa01f28bd755a86020cd1d41b15c49acd936defa688bdb835fe6ca6a1455f0cd"
branch: "docs/suspended-profile-rollout"
head: "d172e211f4d3dc8a569d727f858628864497291a3e7ce298e4b9447c1ee42bd3"
---

## Decision and exact pair

- [Rollout plan](../plans/2026-12-08-1853-feat-suspended-profile-rollout-plan.md): the owner chose to fix the candidate image rather than remove the legacy wrappers from the volume. No live work was authorized. The original `ed57dcbb…` image booted while suspended and reported the protected pack as the formula source, yet compiled `catalog-cli` against `/factory/city/assets/pilot/check-*`. A formulas-only derivative also failed: the baked validator still required relative paths.
- [Candidate Dockerfile](../../infra/pilot-profile/Dockerfile.gate-paths) and [builder](../../infra/pilot-profile/build-gate-paths.sh): verified child `sha256:fa60fe64f773243d44c02f219bf87d6c025f07d780c441a621a1e84c6e5d38e9` changes the four gate paths and the baked validator's exact path assertion, not the profile JSON. It is a single layer on the original profile image, with the Docker config unchanged. Guarded rollback remains `sha256:da1706de4ce53edc8fc113b5e0f37d1f6b1551d4055bdcdda08d929cac31acfc`, not the stock seed.

## Verification and remaining work

- [Rehearsal harness](../../infra/tests/rehearse-suspended-profile-rollout.sh): `bash -n` passes. The disposable tests covered the stopped read-only rig and Git probe, interruption recovery, the same-volume suspended cutover/rollback, compiled paths both ways, and the incident-drift veto. The separate migrated fake run `run-wm1QJMtZ` / `ff-wsd` passed red, green, native `wait` and `review`, with exactly two fake `composer-2.5` starts in role order. The paused-cycle fixture did not resume after the baseline suspension. Both successful disposable volume pairs were removed.
- The final evidence joins executions resumed from stopped disposable fixtures during diagnosis. Do not claim the final script passed as one uninterrupted fresh invocation. A fresh replay before maintenance approval is the next verification task. The stop/restart barriers after the two fake seed legs address a GC lifecycle detail: closed session records can precede exit of a nudge process or the resolution of an async start. The harness checks process state and durable event ranges; it does not waive activity during a migration.
- All 26 U1 tests and the exact guarded, Option C, and profile source checksum sets passed. The historical `package-sources.sha256` still has its three pre-existing mismatches; all three inputs equal `HEAD`. No historical pins were changed.
- Evidence (local, OS-managed): `/var/folders/h0/367ktq212bzddjxnr386b2_h0000gn/T/gc-profile-cutover.Yht3XY0A/` holds `paused/base.*`, `paused/candidate.last.*`, `paused/rollback.last.*`, `paused/rollback.after-stop.pair`, `fake/candidate.{snapshot,wait,review,fake-starts}`, `fake/drift.not-restored`, and `result.txt`. Build and stopped-volume compiler/validator proof are in `/var/folders/h0/367ktq212bzddjxnr386b2_h0000gn/T/gc-profile-gate-build.mP84dzGz/`. The final paused and fake fixtures were removed; earlier failed disposable fixtures were retained.
- Nothing was installed, staged, committed, or pushed. The new files and revised plan are untracked in this checkout. `.coderabbit.yaml` and `AGENTS.md` have unrelated changes; keep them out of the rollout. U3 and any separately approved live maintenance remain open.
