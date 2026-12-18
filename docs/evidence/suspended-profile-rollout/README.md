# Suspended Option C and Composer profile rollout

**Historical offline replay.** The [suspended in-place procedure](https://github.com/mikkel250/gasCity/blob/053a3441c6ecf30890adc3b4e55674159cef1de8a7a1d68da4a87f54aaf28fc9/PILOT_RUNBOOK.md#suspended-option-c-and-composer-profile-migration) is retired. The final image below was later used on fresh volumes; see the [current runbook](../../../PILOT_RUNBOOK.md#option-c-and-composer-profile-fresh-volumes) for activation.

## Exact local images (Linux arm64)

| Role | Image ID |
| --- | --- |
| Guarded baseline and rollback (`guarded`) | `sha256:da1706de4ce53edc8fc113b5e0f37d1f6b1551d4055bdcdda08d929cac31acfc` |
| Existing-volume candidate (`candidate`) | `sha256:fa60fe64f773243d44c02f219bf87d6c025f07d780c441a621a1e84c6e5d38e9` |
| Candidate's direct parent; rejected for this migration | `sha256:ed57dcbbdb38f584dbbe8a4439dbd80c3ff0f2fd63b28315edcbfa977d9e4501` |
| Stock seed; disposable setup only | `sha256:a8deb1e8034fb505bc1137a8bd46a09582e2ab571d8bd45f42086dd1965e88cf` |

The parent booted with the protected formula source but compiled its relative checks against the city-local wrappers. The [one-layer derivative](../../../infra/pilot-profile/Dockerfile.gate-paths) pins the four protected check paths and updates the validator to require them. It preserves the parent image config and the profile JSON. The [builder](../../../infra/pilot-profile/build-gate-paths.sh) uses the exact local parent without live mounts or pulls; a different output ID needs a new verification and rehearsal.

The [volume pairing helper](../../../infra/option-c/config-pair.py) adds the protected pack import, replaces the two prompts, and retires the two city-local catalog formulas. It restores the actual guarded bytes, metadata and presence on rollback. The migration leaves `city.toml`, role settings and the old gate wrappers in place; the new formulas no longer resolve checks through those wrappers. Both controller images retain the guard and the `composer-2.5` provider setting.

## Reproduce offline

Run these commands from a separate checkout at [`94060bc`](https://github.com/mikkel250/gasCity/tree/94060bcba3dd00cafada429967f2f4bd2240654f0f0923b8ac74e21cdbd2ba6b), where all three historical source manifests still match. Later changes to Compose and rehearsal cleanup are not part of this replay. Use the Docker Desktop Linux ARM64 context with the pinned images already present.

```bash
python3 -B -m unittest discover -s infra/tests -p test_option_c_config_pair.py -v
shasum -a 256 -c docs/evidence/2026-12-08-worker-guard-package/exact-sources.sha256
shasum -a 256 -c docs/evidence/2026-12-08-option-c/sources.sha256
shasum -a 256 -c docs/evidence/2026-12-08-pilot-profile/sources.sha256
bash infra/tests/rehearse-suspended-profile-rollout.sh
```

The [harness](../../../infra/tests/rehearse-suspended-profile-rollout.sh) takes no target arguments. It uses `compose.yaml` plus the pinned-image and guarded-health overrides, unique labeled volumes, no host ports, `network_mode: none`, and read-only fake Cursor bind mounts. The one-shot jobs have a read-only root filesystem, no network or home-volume mount, and only the inspected disposable data volume. Successful fixtures leave both disposable volumes stopped and labeled, and report their names. A failing fixture is stopped and retained for diagnosis. The harness prints the private local evidence directory. Do not publish its raw logs, process arguments, or backups.

## Replay results

**Passed in one uninterrupted invocation**, December 9, 2026, 07:58:05–08:09:21 UTC (Docker Compose v5.8.1). The harness exited `0`; both disposable volume pairs were removed. The replay used no live mounts, login state, network, or real Cursor process.

| Check | Observed result |
| --- | --- |
| Stopped preflight and refusal controls | Read-only Git and rig checks passed on the stopped volume. Wrong image or mounts, unreadable pilot `HEAD`, missing rig, an in-use volume, malformed dispatch, inconsistent sling identity, stray prepared-run artifacts, and an unmatched root refused. |
| Interrupted install | An injected interruption after the first prompt write left a migration intent. `verify-migrated` refused the partial layout. `recover` with the original backup restored the guarded layout and `verify-guarded` passed. |
| Suspended upgrade and exact rollback | The same data/home volumes stayed paired in both directions. Candidate and rollback were healthy with HTTP 200 and four passing doctor checks. The candidate used protected formula sources and compiled both red/green checks under `/opt/factory/pilot-gates/assets/pilot`; rollback restored the original source hashes and compiled checks under `/factory/city/assets/pilot`. The deliberate wrong compiled path was refused even though the formula still resolved to the protected pack. |
| Historical run preservation | The sling run `run-jJ9JUHie` / `ff-sld`, native-cook run `run-GBH8Ppek` / `ff-44g`, and prepared-only `run-6oihO1FK` stayed unchanged, along with suspension, pilot refs, authoritative session and bead snapshots, guard history, and the disposable home marker. Each endpoint was observed over a 35-second reconcile interval. The paused pair was never resumed after its guarded baseline was established. |
| Separate migrated fake workflow | Native cook `run-m3Qr2YFi` / `ff-ckx` passed red, green, `wait`, and `review`. The manifest and pre-launch snapshot agreed on the exact profile and config identity. Exactly two fake starts requested `composer-2.5`, test author first and implementer second. Injected guard-history drift then forced a stop and vetoed restoration; the layout still verified as migrated. |

The [historical event allowlist](https://github.com/mikkel250/gasCity/blob/053a3441c6ecf30890adc3b4e55674159cef1de8a7a1d68da4a87f54aaf28fc9/PILOT_RUNBOOK.md#check-the-suspended-event-range) was checked independently against all 18 archived ranges from the paused cycle. Only `controller.started` and `storage.binding.not_configured` appeared in those ranges. A contiguous range with an unknown type, a gap, and a reversed range all failed the runbook check. An empty interval and the two allowed event types passed. The December 9 harness used a denylist; this audit does not extend its allowlist proof to unanalyzed runs.

The pairing suite passed all **26** tests. Both shell scripts passed `bash -n`, and the exact guard, Option C and profile checksum sets passed. The older `package-sources.sha256` still reports its three historical mismatches (`.dockerignore`, `infra/worker-guard.sha256`, and `infra/tests/rehearse-worker-guard-package.sh`). Those inputs match `HEAD`; the historical pins were not updated.

### Verification digests

| Input or redacted comparison | SHA-256 |
| --- | --- |
| `infra/tests/rehearse-suspended-profile-rollout.sh` | `dfd62a9d0e2f88582d60e2c11a73cdce4306986a9e3d1592bf59b214eb00800e` |
| `infra/option-c/config-pair.py` | `24a28f4554e848966ac71678364e2b55f656cd8676443a0d6458f65498ea1601` |
| `profiles/composer-pilot-v1.json` | `28c69bebbf9992ae9251998d70244a2ed59d418170b85549741a11362a8c8859` |
| `candidate.image-sha`: protected-file manifest from the candidate image, matched at both candidate starts | `be6cff1cdecffaece4ec00e24e181accf17172669d0e4134c89ef99b96a4adff` |
| `paused/base.runs`: inventory including file hashes and mtimes, matched after upgrade and rollback | `db19a66c354c5032b856d03b403fc8721291dc3f007e303de86779096c781ef7` |
| `paused/guarded.hashes.json`: backup manifest with file contents removed | `4fe30dd830f6e14657283c2ba3b813946e006afc81bc9f6ba9608604d8015770` |

Raw evidence is machine-local in `${TMPDIR}/gc-profile-cutover.0lBJa4bk/` and may expire. The paused fixtures used two successful historical dispatches; they did not exercise the live rule for preserving a closed non-pass with missing later gates. The maintenance preflight, live installation, and live worker verification were not run. This replay does not establish served-model or billing identity.

### Event-gate recheck, December 13, 2026

The exact pinned images passed a fresh disposable rehearsal with strict journal projection and an audit that requires every expected observation. It exited `0` in `event-audit` with nine running and ten stopped observations. The rehearsal had already loaded its audit helper when the final replay check was tightened. The final helper separately re-read all 19 retained files, reproduced the index byte for byte, and passed the audit. It refused a copy of an index missing a complete row.

All 46 event tests passed on the host and in both pinned images. The five seed-drain tests and 31 pairing tests passed on the host. The two disposable volume pairs were retained. The live controller and volumes were untouched. No live preflight or factory model invocation occurred. The December 9 digests above still describe that earlier replay.
