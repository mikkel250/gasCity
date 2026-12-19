# Offline Catalog C1 replay

From the checkout root, use the local image built by `infra/tests/rehearse-pilot.sh catalog`. The seed and manifest both come from the image, so use one built for the intended checkout:

```sh
docker run --rm --pull never --network none --cap-drop ALL \
  --security-opt no-new-privileges:true \
  --mount "type=bind,source=$PWD/infra/tests/catalog-c1,target=/rehearsal,readonly" \
  --entrypoint /usr/bin/timeout gascity-pilot-rehearsal-city:latest -k 2 180 \
  python3 /rehearsal/replay.py /opt/factory/pilot /opt/factory/pilot-workflow/catalog-v1.json
```

The replay reconstructs the frozen Git seed and checks its SHA. It commits a test for `validCatalogCode(string) bool` in the test-author worktree. Red must report only that the validator is undefined. In a disposable export, `TestCatalogC1` must fail against both constant validators and pass against a reference validator. The controls cover unrelated compiler failures, empty assertions, skipped tests, and wrong expectations.

The implementation worktree starts from the red commit. The replay verifies the parent chain and changed paths, then runs the Go suite and compares CLI exit status and exact output bytes against the seed. It substitutes constant validators in a scratch export and checks that the CLI responds to both, rather than accepting a helper that only the tests use.

These are public, hand-written reference changes, not worker output or a held-out oracle. The standalone replay starts no Gas City supervisor. To run the same behavioral checks with native claims and gates, use [`infra/tests/catalog-batch/run c1`](../catalog-batch/README.md). Neither path uses factory volumes or credentials.
