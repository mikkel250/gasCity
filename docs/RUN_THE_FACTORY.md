# Run the factory: the short guide

You write a small spec. The factory plans it, builds it, reviews it, fixes what the review finds, opens a PR and merges it if every check passed. If you don't like the result, one revert undoes it.

You don't need an AI session open. The command runs by itself and stops when it's finished or stuck. The full detail is in [`PILOT_RUNBOOK.md`](../PILOT_RUNBOOK.md#from-a-stockroom-spec-to-an-open-pr).

**Today it can only change the practice program, stockroom.** TOML and other projects need groundwork first.

## Before you start

- Docker Desktop is running, and the Mac is plugged in.
- No other factory run is going. A second one pauses until the first is done.
- There's quota on the model you pick:

| Model | Add to the command | Check quota | Stops itself when |
|---|---|---|---|
| Claude Haiku | `--profile haiku-pilot-v1` | `claude -p '/usage'` | Claude refuses a call, or paid overage is on |
| Cursor Auto | nothing, it's the default | Cursor dashboard | pay-as-you-go is on, or Cursor refuses a call |
| GPT-6 Luna on ChatGPT Plus | `--profile codex-pilot-v1 --account 2` | `infra/operator/codex-login 2 --check` | Codex refuses a call, or the account has credits or isn't on Plus |

Successful Haiku runs so far took 16 to 33 minutes.

### Sign in to ChatGPT Plus (once per account)

Only needed for GPT-6 Luna. There's room for two accounts, 1 and 2.

1. In ChatGPT, signed in to that account, check that it's on Plus, has no credits, and that automatic top-up is off.
2. Open your own Terminal, not an AI session. Paste the `cd`, `export` and `unset` lines from step 2 below, then run:

   ```sh
   python3 infra/operator/codex-login 2
   ```
3. Open the address it prints in a browser signed in to the **same** account, and enter the code. If ChatGPT says device codes are off, turn them on in its settings.
4. The last line should look like `account 2: plus, week 57% (resets …), 5-hour 12% (resets …), no credits`.

Run it again to replace a login. It refuses an account that isn't on Plus, one with credits, and an account you already use under the other number. An earlier login then stays as it was. If you press Ctrl-C while it replaces a login, it finishes that first and tells you which login is saved. It also waits its turn: it stops if a factory step is running.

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
unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDE_CODE_OAUTH_TOKEN DOCKER_HOST OPENAI_API_KEY CODEX_API_KEY OPENAI_BASE_URL
git -C ~/coding/stockroom-pilot pull -q

caffeinate -ims python3 infra/operator/factory-run new \
  --spec "$SPEC" \
  --repo ~/coding/stockroom-pilot \
  --base "$(git -C ~/coding/stockroom-pilot rev-parse main)" \
  --merge
```

This picks Cursor Auto. Only if you want Haiku, add `--profile haiku-pilot-v1` after `new`. For GPT-6 Luna, add `--profile codex-pilot-v1 --account 2` (or `1`). To look at the PR before it's merged, use `--publish` instead of `--merge`. Always do that for logins, secrets, security, database changes, big dependency upgrades or deployment. To stop before opening a PR, delete that line and the backslash on the line above it.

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
| `paused` | Waiting for `until` (UTC), for GitHub checks (`checks_pending`) or for another factory to stop | Run `python3 infra/operator/factory-run tick`, or let the job below do it |
| `no_result` | Something was interrupted: network, Docker, the provider, sleep | Fix the cause, then `resume $ID` as above. You get one retry. For a merge, only requests to merge count |
| `fail` | A real refusal, such as a bad plan or a failed build | Don't resume. Read `reason`, improve the spec, and start a new run |
| `fail` with `merged_unverified` | The PR was merged, but not on top of the code that was checked | Don't start another run. Revert that PR on GitHub, then ask a strong model to look at the run ID |
| `needs_person` | It ran out of retries, or GitHub checks took over an hour (`checks_pending`) | For `checks_pending`, look at the PR's checks, then `resume $ID`. Otherwise ask a strong model to look at the run ID |

A new Terminal window needs the `cd`, `export` and `unset` lines again before `resume`.

## 4. After a merge

Each run builds on the `main` it started from. Once `main` moves, a run that started earlier can't be merged by the factory and stops with `base_drift`. So finish and merge one run before you start the next.

`--merge` also brings the bot fork up to date. If you merge or revert a PR yourself on GitHub, do that by hand before the next run: open [the fork](https://github.com/mikkel250-alt/gascity-stockroom-pilot) signed in as `mikkel250-alt` and press **Sync fork**.

## Pauses and limits

A pause saves the run and exits with code 75. It costs no try. The factory never changes your model or account. It checks billing before each step that uses the model. Waiting for a batch, collecting it, publishing and merging use no quota, so they finish even if quota or billing has changed. Keep paid overage off in the account: the Claude check itself makes a small call.

- Claude can pause automatically during planning, review or a quota check. The failed call must name a rejected window and a valid reset time. A later quota reading can't explain a failure.
- Cursor can keep working at 100%. Its errors haven't included a structured refusal. A failed call counts as a fault. It won't restart at the reset.
- A held Claude or Cursor worker needs a person today. The guard doesn't report structured refusals. Worker logs are for diagnosis only. The factory checks every minute. Only a complete, matching hold with its own rejection can pause the batch. After a pause it repeats the batch, not the plan.
- **ChatGPT Plus** pauses when Codex itself refuses a call, in planning, in review or in a worker. A worker's refusal is seen within about three minutes. The run wakes when the spent window resets. If both are spent, it waits for the later one. If the reset can't be read, it tries again after 15 minutes. Pressing Ctrl-C at that moment still gives a pause. A window at 100% never stops anything by itself.
- **ChatGPT Plus stops for good** if the account has credits, isn't on Plus or is a different account than earlier in the run, if Codex reports another model, if the workers' copy of the login was removed, damaged or changed, or if the login no longer works. For the last one, run `codex-login` again and start a new run. Codex spends credits without asking, so keep them at zero.
- If credits turn up right after a step, that step's result is kept, the command prints `STOP` and the run makes no further Codex call.
- A Codex run uses the account you chose. It doesn't switch to the other one.
- At the end, a Codex run prints the week and 5-hour points it used under `cost`. Anything else you do on that account counts too. `unavailable` means a window reset during the run or a reading is missing.
- A container from planning or review can hold the login. It is removed before the run settles. If that fails, the command says so and the next `tick` or `resume` tries again.
- Two refusals with no new step passed between them need a person. Relaunching the same batch isn't progress. Scheduled waits and reserve pauses don't count.

**Optional stop percentages.** There is no reserve by default. To leave room for other sessions, create `~/.local/state/gascity/factory-runs/stop-percent.json`. For example:

```json
{"claude": 85, "cursor": 90}
```

Use whole percentages from 1 to 100. Claude uses its week. Cursor uses its reported allowance period. `codex-1` and `codex-2` use their week, never the 5-hour window. Bad settings stop the command. Remove a setting or the file to run until refused. `tick` checks again and can wake a reserve pause early, never a real refusal.

## Queue a few specs

Use the Terminal setup in step 2. Add the specs in order. Only the first gets `--base`.

```sh
factory=infra/operator/factory-run
repo=~/coding/stockroom-pilot
python3 "$factory" queue add --repo "$repo" --spec ~/coding/factory-specs/first.md --base "$(git -C "$repo" rev-parse main)" --merge
python3 "$factory" queue add --repo "$repo" --spec ~/coding/factory-specs/second.md --merge
python3 "$factory" queue show
python3 "$factory" tick
```

Each add copies and hashes the spec and saves its options and run ID. Repeating the same add returns the same ID. You can add and show specs while a run is active. Pick Haiku, or GPT-6 Luna and its account, explicitly on each item that needs it. Without `--merge`, the queue stops for your decision. Use `resume ID --merge` when ready. Each new item fetches the previous merge into a private Git repository. It checks the commit, both parents and the file tree before building. It doesn't change your checkout. The first item that needs help stops the queue.

The queue also waits while a run you started with `new` or `resume` is unfinished. `tick` says which one. Finish that run first: let `tick` wake a paused one, and use `resume ID` for an interrupted one.

Only one run can be unfinished at a time. `new` and `resume` refuse while another one is. To free the factory before a paused or interrupted run is done, use `park ID`. It stops that run's factory and keeps its finished steps. It refuses if a batch may have finished or a PR may have merged: use `resume ID` first. `tick` leaves a parked run alone until you use `resume ID`. If a parked run belongs to the queue, the queue stops there.

**Start the queue again.** Once every item has merged, just add the next spec with a new `--base`. If an item failed or needs a person, clear the queue first:

```sh
python3 "$factory" queue clear
```

It prints what it dropped, moves `queue.json` to a dated file beside it and keeps every run folder. It refuses while a run is active or a queued run is unfinished. Then add your specs again, the first with `--base`.

One `tick` resumes due work or starts one queued spec. It does nothing if busy or idle. Runs started before this feature need a manual `resume ID` first. If Docker is down, it tries to open Docker Desktop and waits about a minute. It spends no try and sends one notification after three failed ticks. It also notifies you once when a run needs help, waits for another factory, or `tick` itself fails. The log has the reason. A notice that couldn't be delivered is tried again on the next tick, and a badly timed crash can repeat one. Check `queue show` and `run.json`. A queued interrupted step gets one retry. Check a failed merge by hand with `resume ID`.

## Run tick every five minutes

Optional, on this Mac. Use a dedicated `~/coding/gasCity-run` checkout at a reviewed, merged commit, not a branch under development. The example uses the Python paths in step 2. Check those and the Docker and Cursor paths before installing. It starts at login, including after a reboot. The job keeps an idle Mac awake while `tick` works, but not with the lid closed. The Mac must be awake and logged in for it to start. Keychain access from launchd hasn't been verified.

```sh
cd ~/coding/gasCity-run
job=~/Library/LaunchAgents/local.gascity.factory-run.plist
mkdir -p ~/Library/LaunchAgents ~/Library/Logs
sed "s|/ABSOLUTE/HOME|$HOME|g" infra/operator/factory-run.plist.example > "$job"
plutil -lint "$job" && launchctl bootstrap "gui/$(id -u)" "$job"
```

See `~/Library/Logs/gascity-factory-run.log`. To uninstall, wait for the command to finish, then run:

```sh
job=~/Library/LaunchAgents/local.gascity.factory-run.plist
launchctl bootout "gui/$(id -u)" "$job" && rm "$job"
```

## Let a small model run it

Open a session on a small model in `~/coding/gasCity-run` and paste this:

```text
You operate the software factory. Follow docs/RUN_THE_FACTORY.md exactly.
Run the spec at: PATH
Model profile: auto-pilot-v1
Start the run in the background with its output in a log file. Wait for the process to end; don't poll more than every 5 minutes.
When it ends, read .summary in run.json and report: outcome, reason, run ID, PR link, minutes taken. For paused, report until and leave it to tick.
You may resume once after no_result, and only if the cause is clear and fixed.
Never edit code, specs, plans, gates or anything in the factory-runs folder. Never start a second run, switch models, change billing settings, delete Docker volumes, or merge or revert a PR by hand.
For fail, needs_person or anything this guide doesn't cover: stop and report.
```

A Haiku operator uses the same Claude allowance as a Haiku factory. A Luna session on Codex keeps them separate.
