# Cursor stop and recovery: offline evidence, not an installation

GC 1.5.1, Beads 1.3.2. All workflow IDs here belong to **removed disposable containers**, never the live city. `docker run --network none`, fake CLI mounted over the real executable, no login or city volumes. Production launcher, Dockerfile, city config and gates were not patched. The [earlier failures](../2026-12-07-cursor-guard/) are retained as observed.

## Why the wrong bead was claimed

`pilot-run launch` used `gc sling pilot-test-author <formula> --formula`; GC describes this as routing the **root** to the target. The formula already routes the test and implementation leaves, and the checks to the deterministic dispatcher.

| Control | Evidence and outcome |
|---|---|
| Fresh, original sling | `fresh-builtin/` and `fresh-command/`: both pass; both exhibit ~45s worker startups. Not specific to the guard. |
| Quota, pause/ack/resume, no restart | `sling-pause/`: root stays `in_progress`; both roles claim leaves, drain and pass. |
| Same, with restart and a guard named `cursor-agent` | `sling-restart/`: root `ff-390` is open by acknowledgement. In `probe/claims.ff-wisp-ms1.4680.jsonl`, the test author first claims its leaf. **Its post-close claim/drain call claims the root.** The later invocation receives that existing assignment. Red passes; green is missing, second incident, wait times out. |
| Stop immediately after restart, before ack or resume | `sling-inspect/`: `ff-abf` goes from unassigned `in_progress` to unassigned `open`; the test-author route remains. Compare `suspended/beads.json` and `restarted/beads.json` with `root-history.json` (`controller` status change). One injected CLI failure. This narrows the transition, not the controller's internal code path. |
| Native cook | `cook-pre-review/`: same formula instantiated with `gc formula cook` has **no worker route on the root**, but explicit leaf and gate routes. Original workflow passes across restart. This is a change to construction of **new** workflows, not a repair to an existing slung root. No bead surgery, skip, manual gate, replacement dispatch or concurrency change. |

## Fail-closed review and final tests

[Initial review](review-initial.md) identified an admission bug: an existing writable lock inside an unwritable state directory permits the CLI to start before creation of the failure marker fails (`unit-red.log`). The revised guard reserves `inflight/` under the single-seat lock **before** entering Cursor. An abandoned reservation or incomplete hold denies further starts. It records the child result independently of notifications about the wrapper's terminal; a missing result is never treated as a clean exit.

`reservation-stall/` and `hup-only-stall/` show why gate pass alone isn't enough: after the correct leaf and `drain`, the wrapper could disappear, leave `inflight/`, and block the implementer. A disposable instrumented copy (`diagnostic-guard.txt`, `diagnostic-signals.txt`) observed pane hangup while the child returned 0. The candidate catches HUP/TERM/INT while waiting in the foreground, leaves the child's signal dispositions alone, and releases only on the returned exempt status. The final `guard/last-cli` records in two cases show both TERM and HUP followed by return 0. The bounded test now waits for the **final** reservation to disappear. This is not proof of every signal interleaving or real interactive CLI behavior.

| Final native cook + guarded entrypoint | Root | Underlying CLI starts | Result |
|---|---|---:|---|
| `final-quota/` | `ff-9kk` | 1 failure + 2 roles | pass |
| `final-rate-limit/` | `ff-33b` | 1 failure + 2 roles | pass |
| `final-unavailable/` | `ff-rx5` | 1 failure + 2 roles | pass |
| `final-fresh/` | `ff-4i8` | 2 roles | pass |

Each recovery run checks the same incident and native suspension after restart, denies resume-style CLI arguments and both duplicate and new launch while held, requires explicit acknowledgement **and** separate native resume, then checks the original run, exact role/leaf and drain traces, red/green artifacts, reviewability, unchanged clean `main`, no residual hold/reservation and no native suspension. Each underlying call requested `composer-2.5`; no model was actually served. `unit-final.log`: 27 exit assertions plus state/argv/TTY/locking checks. `cook-unit.log`: valid, partial, multiple, wrong-root and ambiguous nonzero cook responses; no second dispatch. `candidate.sha256` identifies source and rendered diagnostic launcher; per-run manifest, dispatch, snapshots, calls, claims and artifacts are in the named directories. Temp paths in command logs are historical.

## Reproduce (offline; never point the fixture at Compose's city)

```sh
bash infra/tests/cursor-guard-unit.sh
bash infra/tests/native-cook-unit.sh
for mode in quota rate-limit model-unavailable fresh; do
  bash infra/tests/rehearse-cursor-guard.sh "$mode" entrypoint restart cook || break
done
# Separate diagnostic controls (no cook patch):
bash infra/tests/rehearse-cursor-guard.sh fresh builtin
bash infra/tests/rehearse-cursor-guard.sh fresh command
bash infra/tests/rehearse-cursor-guard.sh quota entrypoint pause-only
bash infra/tests/rehearse-cursor-guard.sh quota entrypoint inspect-restart
# quota entrypoint restart sling is an expected failure, not acceptance.
```

Test builds use a separate Compose project and `docker run` by immutable image ID; `entrypoint` shadows the builtin name using a read-only mount in `/usr/local/sbin`. `cook` applies `infra/experimental/pilot-run-native-cook.patch` **only** to an evidence-directory copy mounted in that container. Initial patch-format and executable-mode preparation errors did not dispatch work. No change to production inputs is required for reproduction.

## Deployment boundary

The [follow-up by the same independent reviewer](review-final.md) withdrew the marker-allocation P1 and verified the four final outcomes. Verdict: **keep the opt-in experiment; block production installation**. The tested global executable shadow collides with Cursor account operations. Native stop and descendant lifetime need bounded verification; a child actually killed by SIGHUP (129, currently held) differs from the tested wrapper HUP with a child returning 0/1. Do not expand exit exemptions based on these traces. Any future worker-only layout must keep account inspection separate while held and prove mixed arguments and native resume cannot bypass the guard. Live checks at this checkpoint: unchanged container ID/start/mounts, unwrapped CLI and helper hash, asleep `ff-wisp-bvk8`, zero open beads, HTTP 200, four `gc doctor` checks passed.

Do not install the wrapper alone over sling. Do not globally shadow the operator's `cursor-agent`: the diagnostic wrapper has its own `status`/`clear`, while operators need the real account/login commands. The passing tests use the whitespace formula, fresh role starts and a direct denied resume-style invocation; they are not an actual native conversation reattach, catalog-wide acceptance, served-model attribution, billing evidence, or a packaging/rollback rehearsal. A nonzero CLI exit is not an error-string classifier; a hung CLI, zero-exit semantic errors and signal-style exits have different coverage. A signal sent **only to the wrapper** can be deferred until the CLI exits. A damaged or abandoned marker must not be auto-cleared: keep the city suspended, verify no guarded CLI is running and preserve the installed state and incident before any operator-authorized repair. A complete incident uses exact-ID acknowledgement and separate resume, never a re-sling.

A future rollout needs a decision on native cook for new pilot runs and a GC-only worker entrypoint. Test that layout with native fresh/wake and operator account commands first. While the city is idle, identify and back up the *installed* config, helper, symlinks, modes/owners and any guard state; record container ID, mounts, sessions, open work and health. Rehearse rollback on a disposable clone. Do not replace the guard with an unguarded executable over queued work or an active hold: leave native suspension in force, retain the incident and resolve the work explicitly. Never roll back by resetting volumes, discarding the login, or relaunching a workflow. The existing helper-only backup is not a provider/config rollback.
