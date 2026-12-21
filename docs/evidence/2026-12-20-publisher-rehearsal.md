# Phase 1b disposable publisher rehearsal

On December 20, 2026, the host-side publisher opened [rehearsal PR #2](https://github.com/mikkel250/gascity-bootstrap-rehearsal-20261220212555-477a79/pull/2) using the dedicated `mikkel250-alt` account. It ran against synthetic snapshots and the disposable README seed `4fd72401957fad4bdd7677ab994d378e644ce267`. No live factory state or Catalog target was used.

| Exported fixture | Exact tip | Publisher result |
| --- | --- | --- |
| Fake token in an empty commit message | `c32fc2b1312bf6da676744af5a1cc0b20c904dfe` | `secret_found`, `not_published`; upstream and fork refs unchanged |
| Fake token in a file added and then removed | `2f052f8ef63c027543ce3119346a6a6664fdc654` | `secret_found`, `not_published`; upstream and fork refs unchanged |
| Clean synthetic Go fixture | `c061efd975366d3e6b7dba3144bd10cefe36f782` | Nine scanner inputs checked; Go tests and one synthetic oracle case passed; `open_pr` |

All bundles came from the snapshot exporter. The synthetic oracle passed separately on all three tips before the publisher run. Each negative check explicitly requested publication and was refused. The clean fork branch and the PR head both resolved to the exact checked SHA. Independent `git ls-remote` and GitHub API readback confirmed both `main` refs stayed at the seed and the PR was open and unmerged, with auto-merge and maintainer edits off. Existing identity rehearsal PR #1 was not reused.

`CATALOG_PUBLISHER_DOCKER=1 python3 -B -m unittest discover -s infra/tests -p 'test_catalog_publisher.py' -v` passed all 19 tests, including isolated scanner, integration and oracle canaries. Astra provided the pre-implementation consult after the assigned reviewer hit its quota (`783e2703-3140-40f8-8b7e-6458df69ba43`); it also authored the implementation and cannot provide the independent final review. The disposable GitHub run and the 19-test result apply to `96c0b37`. The later transport rewrite in `b4a0f40` replaced the HTTP client with a `urllib` opener that disables proxies and redirects. Rehearsal PR #2 is not evidence for that transport or for live Catalog publication.
