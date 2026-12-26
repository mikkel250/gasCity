# Held-out Catalog suite, generated December 26, 2026

The host generated the real held-out suite for the Catalog batch with the tooling merged in [PR #74](https://github.com/mikkel250/gasCity/pull/74), following the [oracle guide](../../infra/oracle/README.md#held-out-suite). Nobody has read the suite, and it is not in the repository.

| Fact | Value |
|---|---|
| Command | `python3 -I infra/oracle/catalog_suite.py generate` at `main` `4af3098` |
| Cases | 24 |
| SHA-256 | `894b71b2e3da4cfb51acbb8cb29f0c29fc89fc85769f3923d2ed8b6d47b3e809` |
| Location (machine-local, mode `0600`) | `~/.local/state/gascity/oracle/catalog-heldout-20261226.json` |

## Qualification

`python3 -I infra/oracle/catalog_suite.py qualify --suite-sha256 <digest> <suite>` exited 0 with reason `qualified`:

- the known-good fixture implementation passes;
- the unchanged seed gives a wrong answer;
- all 25 faulty fixture implementations fail with a wrong answer, none uncaught.

The report is kept at `~/.local/state/gascity/host-notes/w8/qualify.json` (machine-local). It holds counts and fixture names, no case.

## What is left

- Copy the digest into the approved plan record when the live planner call produces an accepted plan (W4's live call, then W10). `--suite-sha256` takes its value from that record, not from hashing the file.
- The suite cannot be rebuilt: there is no seed. If the file is lost, generate and qualify a new one and record the new digest.
- A qualified suite is evidence against the fixture faults, not proof of the spec. See the limits in the oracle guide.
