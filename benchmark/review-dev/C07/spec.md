# A range of dates for `history`

`README.md` in the repository is the contract for current behavior. This task adds the flags `--from DATE` and
`--to DATE` to `history`.

- **R1.** With `--from`, `history` prints only the lines of events from the start of that UTC date on.
- **R2.** With `--to`, it prints only the lines of events up to the end of that UTC date. With both flags, a line must
  be inside both limits.
- **R3.** A DATE is `YYYY-MM-DD` and a real date. Anything else is the command line error `bad date Q`, a missing value
  is `--from needs a date`, and a repeat is `duplicate flag "--from"`; the same goes for `--to`. A first date later than
  the last one is `--from is after --to`.
- **R4.** The flags follow the SKU, in either order. Any other argument there is the error that two SKUs give today. A
  first argument that is not a SKU is `bad sku Q`, whatever follows it.
- **R5.** The flags only leave lines out. `ON_HAND` and `HELD` still count every earlier event, and both lines of a
  `MOVE` stay together.
- **R6.** If the SKU has applied events but none in the range, nothing is printed and there is no `no events` line. That
  line and its exit status stay for a SKU without any applied event.
