# Quota split between Claude and Codex, December 27, 2026

Why the quota split in [`AGENTS.md`](../../AGENTS.md) is what it is. Readings were taken at about 06:25 UTC.

| | Five-hour window | Week |
|---|---|---|
| Claude, all models | 57% after 2 h 6 min | 50%, resets December 30 01:00 |
| Claude, Fable only | no separate limit shown | 70%, resets December 30 01:00 |
| Codex, each of two accounts | 100% by about 2 h 20 min | 16%, resets January 3 03:40 |

Token use comes from Pi's session, worker and review-helper transcripts, priced at API list prices to compare models. Nothing was billed at those prices. `review-pr` runs its top-level reviewer with `--no-session`, so that part is missing on both sides.

## Size of each quota

| | Recorded use | Implied full window | Implied full week |
|---|---|---|---|
| Claude | $62 = 57% | about $108 | about $1,280 ($640 since December 23 = 50%) |
| Fable | $479 since December 23 = 70% | | about $685 |
| Codex, both accounts | $16 = 100% | about $16 | about $100 |

One full window is about 8% of Claude's week and 16% of Codex's.

## Where the Codex window went

| Work | Share |
|---|---|
| One full Astra review (#84), including $3.5 of Sol personas | 55% |
| Sol workers: H2, #81 and its fixes, #83 fixes | 31% |
| One single-reviewer Astra review (#69) | 8% |
| Sol personas inside Claude-led reviews (#81) | 6% |

The full review cost $8.9 and the single-reviewer one $1.3. A Sol-written PR cost Codex about $1.4 to $2.9 in total.

## What follows

- Moving Sol's coding and personas to Claude frees about 60% of the Codex window.
- Claude-written code then needs an Astra review. That uses the freed quota again if every review is `--full`, and about breaks even if most are single-reviewer. Estimated use at the point where Codex ran out: Codex 65%, Claude 60%. With one more full review, Codex would be at about 90%.
- Fable's own weekly limit is left out of the split. The owner has resets, and Opus takes the work if Fable runs out.
- By weekly use alone, each side has five to six full windows left. After Claude resets on December 30, Codex becomes the tighter one until January 3.

These are estimates from one unusually review-heavy session. Repeat the measurement after a week on the new split.

## Update, same day: Codex runs only the adversarial pass

The owner narrowed Codex to the adversarial review, so the estimates above, which assume Astra leads whole reviews, no longer apply. A single-reviewer Astra pass cost about $1.3 here, against $8.9 for a full Astra-led review, so expect a full review to use very roughly a seventh as much Codex quota. The lead and its personas move to Claude, so Claude will probably run out first. The balance check in `AGENTS.md` then hands ordinary coding back to Sol.

`review-pr` runs the pass itself, because the skill's built-in one needs the `codex` CLI, which isn't installed on this host, and defaults to a different OpenAI model.
