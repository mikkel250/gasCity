# A limit on printed diagnostics

`README.md` in the repository is the contract for current behavior. Logs from a misconfigured exporter can have millions of
rejected lines. This task adds the flag `--limit N` to `check`.

- **R1.** `check --limit N` prints at most the first N diagnostics, in the order `README.md` gives them.
- **R2.** If it leaves any out, the line `stockroom: K more diagnostics` follows them on standard error, where K is how
  many it left out.
- **R3.** The line on standard output and the exit status do not depend on the flag: `diagnostics=D` counts them all.
- **R4.** N is a decimal integer from 0 to 1000 with no sign and no leading zero. Anything else is the command line error
  `bad limit Q`, a missing value is `--limit needs a number`, and a repeat is `duplicate flag "--limit"`. Any other
  argument of `check` is the error it is today, and no other command accepts `--limit`.
- **R5.** With `--limit N`, the program never holds more than N syntax diagnostics and N ledger diagnostics, so the
  memory they take does not grow with the number of rejected lines.
- **R6.** `check` without `--limit` and every other command are unchanged.
