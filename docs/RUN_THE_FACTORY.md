# Run the factory: the short guide

You write a small spec. The factory plans it, builds it, reviews it, fixes what the review finds, opens a PR and merges it if every check passed. If you don't like the result, one revert undoes it.

You don't need an AI session open. The command runs by itself and stops when it's finished or stuck. The full detail is in [`PILOT_RUNBOOK.md`](../PILOT_RUNBOOK.md#from-a-stockroom-spec-to-an-open-pr).

**Today it can only change the practice program, stockroom.** TOML and other projects need groundwork first.

## Before you start

- Docker Desktop is running, and the Mac is plugged in.
- No other factory run is going. The command refuses to start a second one.
- There's quota on the model you pick:

| Model | Add to the command | Check quota | Stops itself when |
|---|---|---|---|
| Claude Haiku | `--profile haiku-pilot-v1` | `claude -p '/usage'` | the Claude week reaches 85%, or paid overage is on |
| Cursor Auto | nothing, it's the default | Cursor dashboard | pay-as-you-go is on, or Cursor refuses a call |

Successful Haiku runs so far took 16 to 33 minutes.

## 1. Write the spec

Save it in `~/coding/factory-specs/`, for example `held.md`. This one is only an example and hasn't been run:

```md
# `balance --held`

`README.md` in the repository is the contract for current behavior. This task adds one flag to `balance`.

- **R1.** `balance --held` leaves out every position whose `HELD` is 0. Other positions print as today, in the same order.
- **R2.** `--held` takes no value and can be combined with `--sku` and `--wh` in any order.
- **R3.** `--held` given more than once is a command line error: standard error gets `stockroom: duplicate flag "--held"` and then the usage line, standard output is empty and the exit status is 2.
- **R4.** `balance` without `--held` behaves as before, and no other command accepts `--held`.
```

What makes a spec work:
- Number the requirements: R1, R2 and so on.
- Say exactly what gets printed, and put exact text in backticks.
- Say what must not change.
- Say what happens with bad input.
- Keep it small. The practice specs were 180 to 600 words.

## 2. Start it

Paste this into Terminal and change only the `SPEC` line:

```sh
SPEC=~/coding/factory-specs/held.md

cd ~/coding/gasCity-run
export DOCKER_CONTEXT=desktop-linux
export PATH=~/.local/state/gascity/host-notes/w2/venv/bin:$PATH
export PYTHONPATH=~/.local/state/gascity/host-notes/slice3/deps
unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDE_CODE_OAUTH_TOKEN DOCKER_HOST
git -C ~/coding/stockroom-pilot pull -q

caffeinate -ims python3 infra/operator/factory-run new \
  --profile haiku-pilot-v1 \
  --spec "$SPEC" \
  --repo ~/coding/stockroom-pilot \
  --base "$(git -C ~/coding/stockroom-pilot rev-parse main)" \
  --merge
```

For Cursor Auto, delete the `--profile` line. To look at the PR before it's merged, use `--publish` instead of `--merge`. Always do that for logins, secrets, security, database changes, big dependency upgrades or deployment. To stop before opening a PR, delete that line and the backslash on the line above it.

It prints `Run` and a 16-character ID. **Keep the ID.** Leave the window open and the Mac awake.

## 3. Read the result

```sh
ID=paste-the-id-here
jq .summary ~/.local/state/gascity/factory-runs/$ID/run.json
```

| `outcome` | What it means | What to do |
|---|---|---|
| `merged` | Done and merged. The link is in `url` | Nothing. To undo it, press **Revert** on the PR and merge the revert |
| `open_pr` | Done, waiting for you. The link is in `url` | Read the PR. Then `python3 infra/operator/factory-run resume $ID --merge`, or close it |
| `ready to publish` | Done, no PR yet | `python3 infra/operator/factory-run resume $ID --merge` |
| `paused` | Claude reached 85% of the week, or GitHub checks are still running (`checks_pending`) | After the reset or when checks finish: `python3 infra/operator/factory-run resume $ID` |
| `no_result` | Something was interrupted: network, Docker, the provider, sleep | Fix the cause, then `resume $ID` as above. You get one retry. For a merge, only requests to merge count |
| `fail` | A real refusal, such as a bad plan or a failed build | Don't resume. Read `reason`, improve the spec, and start a new run |
| `fail` with `merged_unverified` | The PR was merged, but not on top of the code that was checked | Don't start another run. Revert that PR on GitHub, then ask a strong model to look at the run ID |
| `needs_person` | It ran out of retries | Ask a strong model to look at the run ID |

A new Terminal window needs the `cd`, `export` and `unset` lines again before `resume`.

## 4. After a merge

Each run builds on the `main` it started from. Once `main` moves, a run that started earlier can't be merged by the factory and stops with `base_drift`. So finish and merge one run before you start the next.

`--merge` also brings the bot fork up to date. If you merge or revert a PR yourself on GitHub, do that by hand before the next run: open [the fork](https://github.com/mikkel250-alt/gascity-stockroom-pilot) signed in as `mikkel250-alt` and press **Sync fork**.

## Let a small model run it

Open a session on a small model in `~/coding/gasCity-run` and paste this:

```text
You operate the software factory. Follow docs/RUN_THE_FACTORY.md exactly.
Run the spec at: PATH
Model profile: haiku-pilot-v1
Start the run in the background with its output in a log file. Wait for the process to end; don't poll more than every 5 minutes.
When it ends, read .summary in run.json and report: outcome, reason, run ID, PR link, minutes taken.
You may resume once after no_result, and only if the cause is clear and fixed.
Never edit code, specs, plans, gates or anything in the factory-runs folder. Never start a second run, switch models, change billing settings, delete Docker volumes, or merge or revert a PR by hand.
For fail, needs_person or anything this guide doesn't cover: stop and report.
```

A Haiku operator uses the same Claude allowance as a Haiku factory. A Luna session on Codex keeps them separate.
