# The largest positions first

`README.md` in the repository is the contract for current behavior. This task adds the flag `--top N` to `balance`.

- **R1.** `balance --top N` prints at most N positions: those with the most `AVAILABLE` stock, the most first. Each line
  has the form it has today.
- **R2.** Positions with the same `AVAILABLE` stock are in the order `balance` gives them without the flag, by SKU and
  then warehouse. The same order decides which of them are printed when there is no room for all.
- **R3.** `--sku` and `--wh` can come before or after `--top`. They apply first, and N counts what they leave.
- **R4.** N is a decimal integer from 1 to 1000 with no sign and no leading zero. Anything else is the command line error
  `bad count Q`, a missing value is `--top needs a count`, and a repeat is `duplicate flag "--top"`.
- **R5.** Diagnostics and the exit status do not depend on the flag. `balance` without it is unchanged, and no other
  command accepts it.
