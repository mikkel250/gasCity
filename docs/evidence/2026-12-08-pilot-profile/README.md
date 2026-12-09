# Composer baseline profile: verified offline, not installed

This derivative applies a separate patch to the [Option C candidate](../2026-12-08-option-c/README.md). It starts from the same exact local worker-guard image and verifies the Option C launcher and verifier preimages before patching them. The original Option C and [exact rollout](../2026-12-08-worker-guard-package/exact-rollout.md) source checksums still pass.

The [profile](../../../profiles/composer-pilot-v1.json) is a protected image input, not a selectable worker override. The verifier uses `gc config show`, resolved provider provenance, and the protected pilot formulas to check both fresh Cursor roles, the guard route, the workspace cap, one attempt per step, and the red/green gates. Existing guard and launcher controls still enforce one model seat and one open pilot workflow. The two-minute gate timeout is not a worker wall-time cap. PR grouping and the objective describe policy, not new automation.

`manifest.json` and `dispatch.json.pre_launch` carry the profile name, schema version, SHA-256 of the exact JSON bytes, requested provider/model, and skill revision. The aggregate `config_sha256` additionally includes the validator and wider Option C inputs. `launch` verifies profile identity before writing a dispatch record. Terminal `wait` and `review` reject missing or changed identity without altering GC state or gate artifacts. `status` remains observational. This is endpoint verification for a trusted pilot, not protection against transient changes restored between checks or deliberate record tampering by an operator.

## Reproduce

Check [sources.sha256](sources.sha256), then run `bash infra/tests/rehearse-pilot-profile.sh` from the repository root. The harness accepts no target arguments. It checks the local base image ID, builds without pulls or network, and checks image ancestry. It verifies `network=none`, two Docker-assigned fresh volumes, and the two read-only fake Cursor mounts before start. It removes the test container and volumes on exit. Raw local logs are not included here.

| Check | Observed |
|---|---|
| Rehearsed derivative | `sha256:ed57dcbbdb38f584dbbe8a4439dbd80c3ff0f2fd63b28315edcbfa977d9e4501` |
| Baseline | HTTP 200. `run-mLYbGgtM` / `ff-egb` passed both native gates, `wait` and `review`. Exactly two fake Cursor worker starts, one per role, requesting `composer-2.5`. |
| Role/config mismatch | An implementer model override blocked both prepare and launch. No new run directory or dispatch marker was produced by the rejected commands. |
| Profile drift | A whitespace-only change blocked launch and terminal `wait` and `review`. Restoring exact bytes restored acceptance. |
| Missing or edited identity | A modified manifest model label blocked launch. Missing snapshot digest or manifest schema version blocked terminal acceptance. |
| Option C regressions | Moving `main` and independently changing `pack.toml` blocked acceptance. GC's closed pass and gate bytes stayed intact. Stock wait suite: 82 passed. |

One fresh native Pi `openai-codex/gpt-6.2-astra` review at High covered the profile contract. The rehearsal exercises the accepted recommendations; no second review route ran. Requested model is not proof of a served model or billing attribution.

The live city was inspected read-only: original container `737a974dabec…`, unchanged start time, installed image `da1706de4ce5…`, healthy, persisted native suspension `true`. Option C and this profile derivative are **not installed**. No live mutation or factory model call occurred.
