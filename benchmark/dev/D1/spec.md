# D1: `balance --nonzero`

`README.md` in the repository is the contract for current behavior. This task adds one flag to `balance`.

- **R1.** `balance --nonzero` leaves out every position whose `ON_HAND` is 0. Every other position is printed as
  today and in the same order, including a position whose `AVAILABLE` is 0 because all of its stock is held.
- **R2.** `--nonzero` takes no value. It can be combined with `--sku` and `--wh` in any order, and a position is
  printed only if it passes every filter given.
- **R3.** `--nonzero` given more than once is a command line error: standard error gets
  `stockroom: duplicate flag "--nonzero"` and then the usage line, standard output is empty and the exit status is 2.
- **R4.** The flag changes only which rows are printed. Diagnostics and the exit status are the same as for `balance`
  without it, even when no row is printed.
- **R5.** `balance` without `--nonzero` behaves as before, and no other command accepts `--nonzero`: each reports it
  with the message it gives today for an argument it does not take.
