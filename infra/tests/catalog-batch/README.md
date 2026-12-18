# Offline Catalog queue rehearsal

From the checkout root, run `infra/tests/catalog-batch/run`. It uses the local `gascity-pilot-rehearsal-city:latest` image built by `infra/tests/rehearse-pilot.sh catalog`. No pulls, host credentials, factory volumes, or live dispatch are needed. Each case gets a fresh container with networking disabled and read-only fixture mounts.

The launcher turns the planner's context packs into a native formula, cooks it, and checks the exact claim and accepted-commit order. Each worker's post-close hook must acknowledge drain without claiming another bead. Each bead's test runs first and must fail with the expected assertion. The implementer gets a separate worktree and may change only that bead's implementation files. The next bead starts from the accepted green commit. The fixture tests those mechanics with source markers; it does not implement or verify the Catalog feature.

| Case | Expected workflow result | Claims | Accepted stages |
| --- | --- | ---: | ---: |
| `good` | Pass | 12 | 12 |
| `red` | Stop at C2 red: test passes too early | 3 | 2 |
| `green` | Stop at C2 green: implementer changes the test | 4 | 3 |
| `timeout` | Stop at C2 red: fake edit exits 124 | 3 | 2 |

Pass a case name to run just that case. The timeout test bounds the fake edit after claim, not Cursor startup, retries, or session lifetime. The 360-second host wait is separate. The formula uses a city-relative check path: Gas City 1.5.1 can compile an out-of-root path but refuse it at execution time (see [Option C evidence](../../../docs/evidence/2026-12-08-option-c/README.md)).

Verified all four cases on 2026-12-18 with disposable workflow roots `ff-gvq`, `ff-8zn`, `ff-832`, and `ff-a62`, respectively. These results do not qualify the live gate contracts or the external oracle.
