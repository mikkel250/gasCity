# Reviewer runner

Host-side tools for the Phase 2 reviewer ([design, section 4](../../docs/plans/frontier/phase-2-design.md#4-reviewer-contract)). A candidate and its spec go in; a validated findings file with a computed verdict comes out. The model reports; a script decides. A failure is never reported as a clean review.

Review is not enabled in any profile, and nothing here is a factory gate. No live review has been run with these tools.

| File | Purpose |
|---|---|
| `packet.py` | Builds review packets from the spec, the plan, and clean exports of the base and candidate |
| `review.py` | Runs one packet through a pinned model in a disposable container, then computes the verdict |
| `findings.py` | Validates the model's answer and applies the section 4.4 steps |
| `fix_round.py` | Applies the offline P8 rules to reviews, planner answers and repro results |
| `repro.py` | The interface to the oracle sandbox for `repro` |
| `prompt-v1.txt` | The section 4.2 prompt, byte for byte. A changed prompt is a new file and a new arm |
| `findings-schema-v1.txt` | The section 4.3 schema that fills `{SCHEMA}` |

Use Python 3.11 or newer. Only the standard library is needed.

## Build a packet

```sh
python3 -I infra/reviewer/packet.py --spec "$task/spec.md" --plan "$task/plan.json" \
  --base "$base_export" --candidate "$candidate_export" --output "$private/packets"
```

`--base` and `--candidate` are clean exports of the two commits: directories of regular files, with no `.git`, links or special files. The caller must verify that each export is the commit it claims. `--output` must not exist yet and must be outside this checkout; it is created with mode `0700`.

The command prints one JSON line. Exit 0 is `built`, 2 is `cannot_review` (a human must look), 3 is `refused`. Nothing is written unless it exits 0.

A packet holds `spec.md`; each bead's ID, title, criteria, `files` and `test_files` from the plan; one numbered diff per changed file; the full text of every changed file at the candidate; the plan's test files; and the unchanged files the plan lists under `reads`. A change to a file's executable bit is a change, shown as mode lines in its diff. A `reads` path that neither tree has is refused (`missing_read_file`). It holds nothing else from the plan: no `traps`, `keep` or `red`.

- **Size.** The text sent to the model is at most 96 KiB. A larger change is split into one packet per bead (`packet-<bead>.json`). If one bead is still too large, or a changed file belongs to no bead, or a bead changed none of its files, the result is `cannot_review`. Nothing is ever cut. A file with very many repeated lines gets a diff that is complete but may not be the shortest.
- **Forbidden inputs.** Gate files, oracle files, transcripts and other reviews are refused by name or by recognizable JSON shape, including nested objects and JSON lines. Both sides of a change are checked. The public plan view is the only allowed JSON document; unrecognized or malformed JSON-shaped content is refused as `unclassified_content`, even under a neutral filename. This guard does not identify protected facts retyped as source or prose; the operator must keep such material out of all packet inputs. An unchanged file that the plan does not name is neither refused nor included.
- **Same inputs, same bytes.** A packet is canonical JSON. `review.py` refuses one that is not in that form, such as a reformatted one. It does not detect an edit that keeps the form; compare `packet_sha256` with the hash `packet.py` printed.

## Review a packet

Documented, not yet run against a real CLI:

```sh
python3 -I infra/reviewer/review.py \
  --image "$image_id" --login-volume "$compose_project"_city-home \
  --model composer-2.5 --reported-model "$model_name_the_cli_reports" \
  --repro-command "$sandbox_argv_json" --output "$private/review-1" "$private/packets/packet.json"
```

Take `--image` from the factory record as `sha256:<id>` or `name@sha256:<digest>`; a tag is refused. `--output` must be a new directory outside this checkout, because the raw stream repeats the packet. `--timeout` defaults to 300 seconds per model call. Use `--no-repro` instead of `--repro-command` to record each `repro` as not run.

Each call starts one `docker run --rm --read-only` container, following [the isolated pattern](../../FACTORY_SETUP.md#optional-review-a-completed-pilot-without-rerunning-it). It mounts the prompt file and the CLI login file, both read-only, and nothing else: no `city-data`, no home volume, no Docker socket. Empty read-only mounts cover `/opt/factory` and `/usr/local/bin`. The call is `cursor-agent --print --mode ask --model <slug> --output-format stream-json --trust`, with no resumed session. The container is removed by name afterwards, including after a timeout or an interrupt.

The command prints one JSON line and writes `findings.json`, `version-stderr.txt` for the CLI version probe, and `stream-<n>.jsonl` and `stderr-<n>.txt` for each call to the output directory.

| Exit | Status | Meaning |
|---:|---|---|
| 0 | `reviewed` | Verdict `no_changes_requested` |
| 1 | `reviewed` | Verdict `request_changes`: a P0, or a P1 with confidence of at least 75, survived |
| 2 | `cannot_review` | The packet is too large, the reviewer declined, or `unresolved_requirement`: nothing requests changes and either every requirement is `not_shown` or a `not_met` requirement has no standing finding. Flag for a human |
| 3 | `review_failed` | No usable answer. `reason` says why |
| 4 | `review_failed`, `stop: true` | Stop the whole run and keep the evidence: do not rerun or try another model |

A failed review has `verdict: null` and no `findings` or `coverage`. A failed or interrupted write leaves no `findings.json`. An `unresolved_requirement` result also has `verdict: null`, but keeps both, with `unresolved_requirements`, for the person who looks.

| Reason | Exit | Cause |
|---|---:|---|
| `timeout`, `cli_exit`, `cli_error` | 3 | The call timed out, exited nonzero, or reported an error result |
| `model_missing` | 3 | The stream names no other model, but does not report the expected one exactly once |
| `tool_used` | 3 | The stream reports tool activity. No tools are allowed; this detects usage, not prevention |
| `invalid_output`, `incomplete_coverage` | 3 | Two answers in a row were not valid, or did not cover every requirement exactly once |
| `repro_failed` | 3 | The sandbox gave no answer for a `repro`; `detail` explains why without copying sandbox output |
| `internal_error` | 3 | The runner itself crashed or could not write `findings.json`; a call may already have been made |
| `cli_version_unavailable`, `invalid_packet`, `gate_file`, `oracle_file`, `transcript`, `unclassified_content`, `invalid_arguments` | 3 | Nothing was sent to the model |
| `infra_error` | 3 | A host file or process error; a call may already have been made (see `attempts`) |
| `provider_error` | 4 | Quota, rate limit, billing or model unavailable |
| `model_mismatch` | 4 | Any `system`/`init` event reports a model other than `--reported-model` |
| `cleanup_failed` | 4 | A container may still be running; `detail` names it |
| `interrupted` | 4 | The runner received a stop signal; any failed container cleanup is reported as `cleanup_failed` instead |

`provider_error` and `model_mismatch` are judged before `timeout` and `cli_exit`. The quota and model wording is searched in stderr, in stdout lines that are not events, in every event except `system`/`init` and those that can quote the packet (`user`, `assistant`, `thinking`, and tool events), and in a result text that does not read as a review.

Only invalid output earns a rerun, once, with the same prompt. Both calls' tokens are counted. `tokens` is `null` when any call reported none, so a total never leaves a call out.

`findings.json` records the packet hash, prompt hash, slug, CLI version, expected and reported model, tokens, duration, timeout, and one entry per call with its raw stream path. For a completed review it adds the reviewer's `coverage`, the `verdict`, `counts`, and every finding with:

- `quote_found`: whether the quote is an exact substring of the named packet file. If not, the finding is dropped: `disposition` is `declined` with reason `quote_not_in_packet`.
- `repro_result`: `reproduced`, `not_reproduced`, `not_run`, or `null` when there is no `repro` or the finding was dropped. A `not_reproduced` finding becomes `advisory`.
- `fix_complexity`: `Routine` is raised to `Complex` when `specific_fix` is empty. `fix_complexity_reported` keeps the original.
- `disposition`: P2 and P3 are `advisory`. A surviving P0 or P1 is `pending` until the fix round (P8) records its final state. A P1 below 75 confidence ends as `advisory`.

Reproduction shows what the code does. Whether the stated expectation follows from the spec still needs triage.

## The `repro` sandbox

`--repro-command` is a JSON array: a command already bound to one candidate. It reads `{"schema": 1, "cases": [...]}` on stdin, where each case is in the oracle's case format plus an `id`, and prints `{"schema": 1, "results": {"<id>": "match" | "differ"}}`. `match` means the candidate produced exactly the stated exit status and output, so the claimed failure did not happen. Any other output, a missing case or a nonzero exit fails the review.

`infra/oracle/bench.py repro` implements this interface. Tests use `infra/tests/reviewer/fake-sandbox`.

## One fix round (P8, R1)

[`fix_round.py`](fix_round.py) implements the [decision rules](../../docs/plans/frontier/review-fix-round.md#3-who-decides-and-by-what-rule). It makes no calls, starts no runs and stores no state. The runner and operator wiring are separate units.

1. `collect_review` takes one validated runner record per packet. `first/B2/F1` and `first/B3/F1` are different findings; `whole` names an unsplit packet. A request becomes fixable only with a differing repro, a requirement from that packet and encoded `given` and `expect` fields of at most 600 characters each. `repro_results` distinguishes a build failure from an unanswered command.
2. `check_answer` checks the planner's JSON, including quoted declines, and returns a `FixPlan`. For each assigned criterion it replaces the planner's example and requirement list with those of the findings. Other criteria keep their examples. The script follows references in each criterion’s requirements until it finds no new IDs. `cut_spec` copies just those requirement blocks and all surrounding text. The caller still runs both preflights on the new seed.
3. `repro_gaps` needs an answer for each assigned finding on the original candidate and every green commit of the graft. Only an empty list permits a recheck. `defects_text` is the limited view of the first review for that single packet.
4. `decide` returns the outcome, counting candidate, gaps and final dispositions. `carried` uses candidate commit IDs: a differing command is `confirmed`, an absent check or build failure is `not_checked`, and a match is omitted. Only `fixed` counts the graft.

`has_result` distinguishes a finished step from a missing result. A packet write failure is not a refused model answer. On `NoResult`, stop for a person without closing the round. A bad planner answer instead raises `ValueError` with the reason for the one retry.

## Tests

```sh
python3 -B -m unittest discover -s infra/tests -p 'test_reviewer*.py' -v
python3 -B -m unittest infra.tests.test_fix_round -v
```

They use synthetic trees, a fake `docker` that plays the CLI (`infra/tests/reviewer/docker`), and the fake sandbox. They start no container, call no model and read no login.

## Not built or not verified

- **Dev review corpus.** `benchmark/review-dev/` (8 faulty, 4 clean) and the script that proves the section 2.5 properties and scores findings by section 4.6 wait for P1 and P2, as a second PR.
- **Real CLI stream.** The runner expects a `system`/`init` event with `model`, and a final `result` event with `result`, `is_error` and `usage`. These names, the model name the CLI reports for a slug, and the wording of a real quota error are unverified. Check them on the first live call; an unexpected stream fails the review, it does not pass it.
- **Real Docker.** The `docker run` arguments have not been run against a daemon.
- **Profile.** The 300-second timeout is the runner's default and is recorded in each findings file, not yet in a profile.
- **Context packs.** Unchanged files come from the plan's `reads`. Packs with excerpts (P4) are not read.
- **Reported model.** `--reported-model` must match exactly, so a CLI update that renames the model fails every review until the operator updates it.
