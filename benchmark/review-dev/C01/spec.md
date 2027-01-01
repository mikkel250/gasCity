# Listing open holds

`README.md` in the repository is the contract for current behavior. This task adds the flag `--holds` to `balance`.

- **R1.** `balance --holds` prints the open holds instead of the positions, one line for each:
  `ID SKU WAREHOUSE LEFT LINE`. `LEFT` is the quantity the hold still has at the end of the log and `LINE` is the line
  number of the `HOLD` event that opened it. `ID` is quoted as `find` quotes an attribute value.
- **R2.** The lines are in the order of `LINE`.
- **R3.** A hold with nothing left is not listed. If its `id` was used again, the line shows the later `HOLD`.
- **R4.** `--sku` and `--wh` keep only the holds that match, and can come before or after `--holds`.
- **R5.** `--holds` takes no value. Given twice, it is the command line error `duplicate flag "--holds"`. No other
  command accepts it, and each reports it with the message it gives today for an argument it does not take.
- **R6.** Diagnostics and the exit status are those of `balance` without the flag, also when no hold is open. `balance`
  without `--holds` is unchanged.
