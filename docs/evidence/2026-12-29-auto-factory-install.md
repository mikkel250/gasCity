# Auto factory install, December 29, 2026

The host installed `gascity-factory-auto-v1` on the `desktop-linux` context and verified the facts below. This record was written afterwards from the host's notes and artifacts.

## Facts

The factory was first installed on image `sha256:f159efd8cd9a6fe94a0c96ba9f083ddbc3d8cf10ba3d2b341850840cab925510`, built from commit `314238c` (same tree as `main` at `117ee32`). Later the same day, after [PR #104](https://github.com/mikkel250/gasCity/pull/104), its container was recreated on a rebuilt image with the same volumes and profile, with no open run and no sessions. Unless a row says otherwise, this table describes the current image.

| Item | Value |
| --- | --- |
| Image | `sha256:aaeb18730c8aa2a1b5e950177ccee495780c0b0ff784a34b6f6259c0068416b0` (local tag on the host: `gascity-factory-batch:auto-pilot-v1`) |
| Source | Commit `b5bb17c`, same tree as `main` at `8e70333`; built offline on the pinned Option C image |
| Volumes | Created fresh for the first install and reused. Only Cursor's `auth.json` was copied from `gascity-factory-clean-v1_city-home`, volume to volume |
| Login | `cursor-agent status`: logged in |
| Profile | `auto-pilot-v1`, `profile_sha256` `7f75604c7ea8cb612aa1c9562a2e384ed581d17677491c7c3787cd934f43394f`, equal to the checkout |
| Checks | Guard clear; the four `gc doctor` checks pass |
| Canaries | On this image ID, with PR #104's stricter canaries: 203 cases, 184 closed, 19 open, 0 failed. Receipt `~/.local/state/gascity/host-notes/xfix-a/logs/receipt-b5bb17c-1798550334.json` on the host |
| Rehearsals | On this image ID: the `wait`, config-hash and `start-city` tests, and `installed-single` and `installed-full` (fake CLI), passed. `installed-replay` was not rerun on it; it passed on an Auto image built from `76f8a62` |

The 58 files under `/opt/factory` hashed in the running container match this image and their sources at `8e70333`. Sources are the files `build-image.sh --auto` stages, plus, for files inherited from the Option C image: `city-template/pack.toml` is `city/pack.toml` with the `pack.toml` hunk of `infra/option-c/layout.patch`; `superpowers-revision` is the revision `infra/pilot-workflow/install-skills` pins; and `LICENSE` and the three skill files are unchanged from the pinned Option C image. Between the first and current images, only `cursor-guard`, `batch-stage`, `planner/runner.py` and `planner/README.md` differ there, so the city configuration seeded on the volumes is the current image's too.

## Live pilots

Both ran the `help` task with requested model `auto` from base `2aff2b21b6a5fb9d9b192013db169ab83738b9b6`.

| | Current image | First image |
| --- | --- | --- |
| Run, workflow | `run-ZzAUEQb4`, `ff-cd7` | `run-GUXQrJkQ`, `ff-bly` |
| Launched; `wait` and `review` passed by (UTC) | 14:46; 14:48 | 11:24; 11:27 |
| Red | `0bcd680da52f59c0b7f085e0d3c9c5cdf1b09cb9` | `1024182aafddc9ffe13d3d82e85433a41e94860f` |
| Green, and the verified commit | `09cfad6a58c6ea063d7fd8c9ed6f125ee653b8f4` | `20885b2f21a84f8890033507eb021e4c8e9c0b90` |
| `config_sha256` | `9e0bbc1fc85d72d2dbb1a373963cf07701774997d7a9b934e17200ad125baf32` | `6538839b07e0c4b672238589faccdae3c77fa0240f100f014f499d260c0c00dd` |
| Host evidence, under `~/.local/state/gascity/host-notes/` | `live2/` | `live1/` |

`run-GUXQrJkQ` was the first live run of the batch image and of Auto.

## What this does not prove

- **No batch has run live.** Single-bead pilots say nothing about multi-bead order, retries, holds, replay or `verify`.
- **No model is identified.** The run records that `auto` was requested. It says nothing about which model did the work.
- **Quota use is unmeasured, not zero.** Host-side Cursor figures read before and after `run-ZzAUEQb4` were identical (99.60%, 84.51% and 11.09% used), but their provider fetch times are 14:45:57 and 14:46:36 UTC, and the second is before the green gate passed. Quota was not recorded before `run-GUXQrJkQ`; the last earlier reading (99.5% used) didn't show whether Auto draws on that figure.
- The planner's `--print` call with `--model auto` has not been made, and behavior at exhausted quota is unobserved.
- `installed-replay` has not run on the current image.
- A passing single-bead gate is a smoke test of the installation, not evidence about quality ([open canaries](2026-12-23-gate-canaries.md)).

The previous factory, `gascity-factory-clean-v1`, is stopped and kept with its volumes until the first batch is accepted.
