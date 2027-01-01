# Positions that run short

`README.md` in the repository is the contract for current behavior. This task adds the flag `--short N` to `balance` and
`check`.

- **R1.** A position is short of N if its `AVAILABLE` stock is less than N. A position that is back at zero counts like
  any other.
- **R2.** `balance --short N` prints only the positions that are short of N, in today's order and form. It combines with
  `--sku` and `--wh` in any order, and a position must pass every filter given.
- **R3.** `check --short N` puts ` short=K` at the end of its line, where K is the number of positions that are short of N.
- **R4.** N follows the rules for the quantity of a `RECV`. Anything else is the command line error `bad quantity Q`, a
  missing value is `--short needs a quantity`, and a repeat is `duplicate flag "--short"`. Any other argument of `check`
  is the error it is today.
- **R5.** Diagnostics and the exit status do not depend on the flag. Both commands are unchanged without it, and no other
  command accepts it.
