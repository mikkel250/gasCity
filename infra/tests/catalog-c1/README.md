# Offline Catalog C1 replay

From the checkout root, use the local image built by `infra/tests/rehearse-pilot.sh catalog`. The seed and manifest both come from the image, so use one built for the intended checkout:

```sh
docker run --rm --pull never --network none --cap-drop ALL \
  --security-opt no-new-privileges:true \
  --mount "type=bind,source=$PWD/infra/tests/catalog-c1,target=/rehearsal,readonly" \
  --entrypoint /usr/bin/timeout gascity-pilot-rehearsal-city:latest -k 2 180 \
  python3 /rehearsal/replay.py /opt/factory/pilot /opt/factory/pilot-workflow/catalog-v1.json
```

The replay reconstructs the frozen Git seed and checks its SHA. It commits a test for `validCatalogCode(string) bool` in the test-author worktree. Red must report only that the validator is undefined, even if it reports that more than once. The replay checks that an unrelated undefined name fails on its own and alongside the missing validator.

The implementation worktree starts from the red commit. The replay verifies the parent chain and changed paths, then checks a fresh checkout of the green SHA. It checks that `main.go` calls the validator in `code.go` and that the Go suite passes. It compares exit status and exact stdout and stderr bytes against the seed. CLI probes cover valid codes outside the Go test table, malformed codes, whitespace, and bad argument counts.

These are public, hand-written reference changes, not worker output or a held-out oracle. The replay starts no Gas City supervisor and mounts no factory volumes or credentials. PR #19's separate queue rehearsal still covers native dispatch. A native Catalog gate must combine those mechanics with behavioral checks before a live batch.
