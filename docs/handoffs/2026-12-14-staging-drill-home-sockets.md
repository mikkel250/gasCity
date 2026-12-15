---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-14T10:33:51Z"
title: "Home socket omissions verified offline; Rule 1 backup and staging drill pending"
summary: "The stopped live snapshot rejected two Cursor worker sockets. A narrow opt-in fix passed disposable archive, clone and restore tests. No live retry ran."
keywords: ["gascity", "rule-1", "snapshot", "staging", "restore-drill", "cursor-worker-sockets"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Confirm a new stopped window, verify both live backup archives, then drill the isolated staging clone."
repository: "gasCity"
repo_root_sha: "fa01f28bd755a86020cd1d41b15c49acd936defa688bdb835fe6ca6a1455f0cd"
branch: "fix/rule1-volume-snapshot"
head: "bb5be25fb727fedde5d963c03f7ab9664b77277df8cf8499467617175734ba6b"
---

## Status and authority

The owner approved a stopped backup and staging-drill attempt. Read-only preflight matched the stopped controller, suspension, protected files, volumes, and journal baseline on `desktop-linux`. The archive job passed the controller-label recheck but GNU tar reported two ignored Cursor worker sockets in `city-home`. The helper rejected stderr and published no manifest. No clone or drill ran. The live controller was last verified stopped with no active users of either volume. The owner's next approval covered only diagnosis, the narrow repair and a disposable rehearsal. A fresh operational attempt needs confirmation.

The repair and the preceding snapshot fixes are uncommitted in this working tree. A clean checkout of the branch will not contain them. Preserve `infra/operator/volume-snapshot.sh`, the untracked `infra/tests/rehearse-volume-snapshot.sh`, `docs/OPERATOR_POLICY.md`, `infra/operator/compose-staging.yaml`, and the existing handoffs. Nothing was committed, pushed, or installed.

## What changed and what passed

- [`volume-snapshot.sh`](../../infra/operator/volume-snapshot.sh) accepts `--omit-home-worker-socket .cursor/projects/PROJECT/worker.sock` once per verified home socket. The same isolated tar job checks the leaf and parents for symlinks and requires the leaf to be a Unix socket before applying a literal exclusion. The helper records the paths under `omitted_home_worker_sockets`. Defaults and data copying stay strict. Any tar stderr still aborts publication. [Rule 1 and Rule 2](../OPERATOR_POLICY.md) explain when to verify and compare omissions.
- [`rehearse-volume-snapshot.sh`](../../infra/tests/rehearse-volume-snapshot.sh) reproduced the two warnings on disposable volumes. The final rehearsal verified both archives and clones, restored tarballs, and compared contents and metadata. It checked that unlisted sockets still fail, invalid omission paths are refused, and a synthetic listener can bind at the restored paths. It did not run Cursor or verify Cursor login or worker startup.
- A focused Astra review found three issues in the first green diff: Bash `nounset` compatibility for the empty array, a newline-bearing symlink target that defeated a `realpath` comparison, and ambiguous policy after a data-only backup. The parent addressed all three. The corrected Docker rehearsal passed, the macOS Bash 3.2 expansion was checked with empty and nonempty arrays, all 32 stopped-preflight tests passed, and `git diff --check` passed. Disposable fixture resources were removed.

## Evidence and next window

- Machine-local: `~/.local/state/gascity/operator/rule1-restore-drill.NpnXu9k2/` contains `result.json`, preflight comparisons, and the failed attempt's `backup-path`. The referenced `~/.local/state/gascity/backups/20261214T102328Z/` is incomplete, with no manifest. Do not reuse it. The private `window.sh` and digests there predate the final fix; it does not implement a staging start. Treat it as evidence, not a runnable procedure.
- Machine-local: `~/.local/state/gascity/operator/home-socket-rehearsal.6ETPI2zF/` contains `red.log`, `newline-red.log`, `reverified-green.log`, `unit.log`, `bash32-array-red.log` and `final-source.sha256`. The final rehearsal log points to OS-managed temporary evidence. Keep actual socket paths, raw logs and archives out of Git.
- After confirmation, repeat the stopped preflight and re-inspect helper IDs. In a read-only home job, verify the exact two socket paths afresh rather than using the failed job's paths as authority. Use the pinned guarded image, a new backup directory and `--archive-home`; proceed only after the manifest contains the correct identities and omissions and both hashes match. Repeat the same verified socket paths for the clone and compare manifests. Then run the isolated [Rule 3 drill](../OPERATOR_POLICY.md#rule-3--restore-drill), including the staged store preflight, four `gc doctor` checks, a closed passing run matched to its root, event audit, stop and final exclusivity. The [previous handoff](2026-12-14-staging-drill-snapshot-fix.md) points to the pinned image and historical baseline. No profile migration, pairing backup, live cutover, or dispatch release is in scope for this drill.
