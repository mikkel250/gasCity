# Auto factory install, December 29, 2026

The host installed `gascity-factory-auto-v1` on the `desktop-linux` context and verified the facts below. This record was written afterwards from the host's notes and artifacts.

## Facts

| Item | Value |
| --- | --- |
| Image | `sha256:f159efd8cd9a6fe94a0c96ba9f083ddbc3d8cf10ba3d2b341850840cab925510` (local tag `gascity-factory-batch:auto-pilot-v1`) |
| Source | Commit `314238c`, same tree as `main` at `117ee32`; built offline on the pinned Option C image |
| Volumes | Fresh. Only Cursor's `auth.json` was copied from `gascity-factory-clean-v1_city-home`, volume to volume |
| Login | `cursor-agent status`: logged in |
| Profile | `auto-pilot-v1`, `profile_sha256` `7f75604c7ea8cb612aa1c9562a2e384ed581d17677491c7c3787cd934f43394f`, equal to the checkout |
| Checks | Guard clear; the four `gc doctor` checks pass |
| Canaries | On this image ID: 203 cases, 184 closed, 19 open, 0 failed. Receipt `~/.local/state/gascity/gate-canaries/f159efd8cd9a-20261229T105654Z.json` on the host |
| Rehearsals | `installed-single`, `installed-replay` and `installed-full` (fake CLI) passed on an Auto image built from `76f8a62`: the same tree, a different image ID |

The 58 files under `/opt/factory` hashed in the running container match this image and their sources at `117ee32`. Sources are the files `build-image.sh --auto` stages, plus, for files inherited from the Option C image: `city-template/pack.toml` is `city/pack.toml` with the `pack.toml` hunk of `infra/option-c/layout.patch`; `superpowers-revision` is the revision `infra/pilot-workflow/install-skills` pins; and `LICENSE` and the three skill files are unchanged from the pinned Option C image.

## Live pilot

`run-GUXQrJkQ` (task `help`, workflow `ff-bly`) launched at 11:24 UTC and had passed `wait` and `review` by 11:27.

- Red: `1024182aafddc9ffe13d3d82e85433a41e94860f`
- Green, and the verified commit: `20885b2f21a84f8890033507eb021e4c8e9c0b90`
- Launch snapshot: base `2aff2b21b6a5fb9d9b192013db169ab83738b9b6`, `config_sha256` `6538839b07e0c4b672238589faccdae3c77fa0240f100f014f499d260c0c00dd`, requested model `auto`

It was the first live run of the batch image and of Auto. The host keeps the run directory and launch snapshot in `~/.local/state/gascity/host-notes/live1/`.

## What this does not prove

- **No batch has run live.** One single-bead pilot says nothing about multi-bead order, retries, holds, replay or `verify`.
- **No model is identified.** The run records that `auto` was requested. It says nothing about which model did the work.
- **Quota use is unknown.** Quota was not recorded before the run. The last earlier reading (Cursor 99.5% used) didn't show whether Auto draws on that figure.
- The planner's `--print` call with `--model auto` has not been made, and behavior at exhausted quota is unobserved.
- The fake-CLI rehearsals ran on another image ID.
- A passing single-bead gate is a smoke test of the installation, not evidence about quality ([open canaries](2026-12-23-gate-canaries.md)).

The previous factory, `gascity-factory-clean-v1`, is stopped and kept with its volumes until the first batch is accepted.
