# Review comparison

## PR #17: Option C + Composer factory cutover

All three reviews evaluated the original cutover (`7d629b5`). Findings below are grouped by verified issue, not counted once per reviewer. This is one PR, not a benchmark of reviewer quality.

| Review | Useful signal | Disposition |
| --- | --- | --- |
| CodeRabbit | Clean-host image missing; mutable image selection; fallback backup path, archive failure and restore metadata; snapshot policy inconsistency; obsolete handoff | Fixed the image transfer instructions and exact local image ID, verified manual backup/restore guidance, mandatory snapshot wording and rehearsal cleanup, and marked the pre-cutover handoff historical. |
| CodeRabbit | Stock rehearsals might launch the live image after building their project image | Not reproduced: all seven consumers build via the override and run the resulting project tag or its inspected image ID directly. No base-only Compose launch to change. |
| Cursor `ce-code-review-tiered` (Grok 4.7 testing and adversarial lenses) | Bootstrap override inherited the live project; upgrade docs assumed a Compose build; no pin or regression check; stale project and trust-model descriptions | Fixed the shared default, upgrade docs, image pin, config regression test, and current project references outside charter §4.1. Kept `pull_policy: never`; the documented stock Compose launch uses explicit `--build`, and test scripts build before running. |
| Pi focused read + independent Opus 5.5 High | Independently confirmed stock override could select live volumes; identified local-image distribution, tag drift, stale docs and snapshot defaults | Fixed as above, including snapshot default and clone-target checks. First launch failed because a model override did not register the reviewer; a local agent definition restored the route and Pi confirmed completion on the Opus pin. |

### Scope and validation

- Charter §4.1 was not edited: the owner gates changes there. Current runtime facts are in charter §2 and `FACTORY_SETUP.md`; no invariant or factory gate contract changed.
- Three older rehearsals (`rehearse-option-c.sh`, `rehearse-pilot-profile.sh`, `rehearse-worker-guard-exact.sh`) previously deleted their named factory volumes without snapshots. Their cleanup now reports and retains those volumes; delete them only after verifying a snapshot.
- `infra/tests/compose-defaults.sh` passed on Docker Compose 5.8.1. It checks the exact live image ID, explicit override, stock project/image/volume separation with and without `-p`, and `pull_policy: never`.
- The stock red-contract rehearsal passed. The qualified image survived an actual `docker save`/`docker load` round trip with the expected ID on the factory daemon; a second fresh Docker host was not used. The running factory stayed healthy and the existing `run-w91FG31z` still passed `pilot-run wait`. All four `gc doctor` checks passed.
- The manual snapshot and retained-volume backup blocks were exercised with mocked Docker and real tar, hash, and manifest checks. Failed container lookups, active users, and archive failures did not produce a completion manifest. The documented restore recovered both fixture archives and refused a bad hash, an unavailable volume listing, and an existing destination. Compose rendering confirmed the restored project targets both matching volumes. No live volume was backed up or restored during these checks.
