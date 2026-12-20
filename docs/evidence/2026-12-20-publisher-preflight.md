# Phase 1b publisher preflight

No remote publication was attempted. The Catalog pilot is initialized independently by [`infra/start-city.sh`](../../infra/start-city.sh). [`FACTORY_SETUP.md`](../../FACTORY_SETUP.md) records that the pilot has no Git remote. Its frozen seed, `2aff2b21b6a5fb9d9b192013db169ab83738b9b6`, is not in the Gas City setup checkout. No approved Catalog publication target was identified. The target's actual base will determine which history becomes newly reachable on a push; the first bead's base alone cannot establish that.

The publisher consult (`00d536b9-259b-405d-b179-a962966afb86`) recommended a private host-side integration repo, exact tested commit IDs, and a local-only test remote. Linear candidates can be chained without generating new commits. Diverging candidates need a separately checked integration result; they cannot inherit the earlier verdicts. The ordinary single-bead `pilot-run prepare` accepts an explicit base ref; that does not qualify a native multi-bead dispatcher.

## What the pinned scanner verified

Synthetic local Git histories were scanned with Gitleaks 8.30.1 using the digest already pinned in [`infra/tests/scanners.Dockerfile`](../../infra/tests/scanners.Dockerfile). The container was networkless, with a read-only filesystem and read-only fixture mount. No real credentials or live factory files were involved.

| Fixture | Observed result |
| --- | --- |
| One clean change | Exit 0, empty JSON array, `1 commits scanned` |
| Same change followed by an empty commit | Exit 0, still `1 commits scanned` for a two-commit range |
| Fake token in a commit message but not its file diff | Exit 0, empty JSON array |
| Fake token added to a file and removed in the next commit | Exit 1, one finding |

Gitleaks' `git` summary counts scanned patches, not all commits that a push exposes. A count match alone also says nothing about commit messages. A publish-time gate must account for the exact outgoing commit set independently, cover commit messages as well as file changes, and refuse inputs it cannot scan. The current setup-repo scanner is not evidence that a Catalog candidate satisfies this contract. The charter still requires integration checks and a fail-closed scan before any push, and the factory must stop at an open PR.
