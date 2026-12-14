---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-13T22:46:32Z"
title: "Stopped preflight inconclusive: reproduce the rig diagnostic offline"
summary: "The first live stopped preflight stopped on an overly strict rig-list stderr allowlist. Reproduction classified the tmux-cache line; the repo probe and a follow-on live run passed with RW store locks and a read-only postcheck."
keywords: ["gascity", "stopped-preflight", "rig-list", "disposable", "event-gate", "tmux-cache", "beads-lock"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Step 1 read-only live preflight passed on 2026-12-13. Use infra/operator/live-stopped-preflight-run.sh for repeats. Maintenance and dispatch still need separate approval."
repository: "gasCity"
branch: "fix/suspended-event-validation"
head: "b04802ba5b77572b9b03330332b813d069d9e7fd3ebc2d9955a863af08d071b8"
---

The owner approved investigating the rig diagnostic on a disposable fixture in a fresh session, then rerunning live stopped preflight with the fixed probe. That work completed on December 13; see **Resolution** below. Maintenance, install, dispatch, commit, and publishing remain out of scope unless separately approved.

## Verified offline

- [The suspended rollout evidence](../evidence/suspended-profile-rollout/README.md#event-gate-recheck-december-13-2026) records the pinned image IDs and the latest exit `0` at `event-audit`. The final host helper re-read all 19 retained ranges and reproduced the index byte for byte. The event suite passed 46 cases on the host and in both images; the five seed-drain and 31 pairing cases passed on the host. The changes and their evidence are **uncommitted**. This checkout, not a clean checkout at `HEAD`, contains the fixes.
- The guarded fixture from that replay retained `gc-sprofile-dzlmqcxs-paused-data` and `gc-sprofile-dzlmqcxs-paused-home` after the exact guarded rollback. The fixture controller was removed and neither volume had a running user. Verify labels, identity and quiescence again before choosing it. Use only the disposable **data** volume with the exact guarded image. The separate `-fake-` fixture ended migrated; it is not the guarded comparison. Private replay evidence is machine-local at `${TMPDIR%/}/gc-profile-cutover.DzlMqcxS` and may expire.

## Where live preflight stopped

Machine-local evidence: `~/.local/state/gascity/operator/stopped-preflight-20261213.chkTUO6z/`. Read `result.json` for the stop boundary, and `run.sh` and `probe.py` for the exact inspected one-shot command and diagnostic handling. The job used a read-only root and data mount, network `none`, no home-volume mount, and an ephemeral `HOME=/tmp/gc-home`. It was removed afterward.

- Exact Docker target, pinned images, volume identities, protected writable-layer check, 11 guarded files, bootstrap, persisted suspension, no guard latches or history, and both pilot refs passed. The prior journal prefix matched and the corrected stopped gate verified `12011` through `12013`.
- `gc --city /factory/city rig list --json` exited `0` but emitted nonempty stderr outside the probe's allowed diagnostic set. The probe stopped **before validating the returned rig JSON** and did not preserve the underlying stderr or stdout from that command. The only retained message is `rig list: unexpected diagnostic; completeness not established`. Neither a rig failure nor a benign warning is established. Run inventory, resolved routing, and authoritative session, workflow and queue state were not checked in this attempt.
- The live controller `737a974dabec…` remained exited with its previous stop time (`2026-12-13T21:08:57.190849585Z`). Both live volumes had zero running users after cleanup. Three older exited fixture containers reuse the Compose project/service labels but have disposable mounts; the verified name, full ID, image, and exact volume identities distinguish the live target. Do not touch the old fixtures or rely on labels alone for targeting.

## Next verification (historical)

Superseded by **Resolution** below. Original ask: reproduce only the bounded `gc rig list --json` call in an inspected, network-disabled one-shot with a read-only root, ephemeral home, no controller entrypoint, and the guarded disposable data volume mounted read-only. Keep stdout, stderr, and exit status separately in private evidence. Validate exactly one `pilot` entry at `/factory/pilot` independently of stderr. Compare the stderr with the command's result and, if needed, the exact GC CLI behavior. The disposable rig count need not match the live baseline. If no diagnostic reproduces, report that limit; it does not explain the live observation. Do not suppress diagnostics broadly or restart the live controller to get a cleaner result.

The [operations plan](../plans/2026-12-13-suspended-profile-live-operations-plan.md) separates a read-only preflight from maintenance and dispatch. A later live preflight retry needs a separate decision, and must still stop if authoritative workflow, session or queue state cannot be established without writes or a controller start.

## Resolution, December 13, 2026

Machine-local evidence: `~/.local/state/gascity/operator/stopped-preflight-20261213.1a862221/` (`result.json`, `observations.jsonl`, `postcheck.json`). Earlier inconclusive run remains at `…chkTUO6z/`; disposable rig reproduction at `…rig-list-disposable-20261213.testrun/`.

- **Rig list:** `gc rig list --json` exits `0` with valid JSON on both the disposable paused fixture and live data. stderr is a single benign line when no tmux server runs: `tmux state cache: refresh failed … no tmux server running`. That is not a rig failure. The old probe allowed only `gc bd: answering from the city store` and rejected the tmux line before validating stdout.
- **Repo probe:** [infra/operator/live-stopped-preflight-probe.py](../../infra/operator/live-stopped-preflight-probe.py) allows that tmux-cache pattern and `gc bd` proxy stderr. On failure the raised error retains stderr diagnostics (unexpected lines quoted verbatim; `_redact_cli_output` adds a truncated stderr slice, stdout byte count, and a stdout SHA-256 prefix only—probe errors do not preserve or recover stdout bodies, including rig JSON). Successful `rig list` still treats exit `0` and stdout JSON as authoritative per the [runbook stopped-preflight notes](../../PILOT_RUNBOOK.md#command-references-for-an-approved-window). Run via [infra/operator/live-stopped-preflight-run.sh](../../infra/operator/live-stopped-preflight-run.sh) (copy into a fresh `0700` operator evidence directory; the script writes `result.json` on exit).
- **Session and bead store while stopped:** `gc session list` and `gc bd list` need beads lock files under `/factory/city/.beads`; a read-only data mount fails with `read-only file system` even for queries. The passed live run used a **writable** data mount for the one-shot only so locks can open; guarded file hashes, `city.toml`, bootstrap, and suspension were rechecked in a follow-on **read-only** job ([live-stopped-preflight-postcheck.py](../../infra/operator/live-stopped-preflight-postcheck.py)). Lock-file touch is expected; the postcheck showed no preimage drift (`postcheck.json`: `"ok": true`, `"drift": []`).
- **Passed checks:** guarded files; journal `12011–12013`; pilot refs and rig; three sling runs on disk; guarded routing; session store (0 non-closed); workflow/bead store (3 roots, 34 beads, all closed, outcomes match prior census). Live controller stayed exited; no home-volume mount.

Do not describe this slice as a fully read-only data mount when store reconciliation is included. The [runbook stopped-preflight notes](../../PILOT_RUNBOOK.md#command-references-for-an-approved-window) record the rig stderr and RW-store/postcheck pattern.
