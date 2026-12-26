# D8: blocks that apply together or not at all

`README.md` in the repository is the contract for current behavior. This task adds three marker lines to the log,
`BEGIN`, `COMMIT` and `ABORT`, which group lines into a block that is applied as a whole or not at all.

- **R1.** A marker line has exactly two fields: a timestamp and `BEGIN`, `COMMIT` or `ABORT`, in upper case. Any line
  whose second field is one of these three words is a marker line. Its syntax checks are, in order: `unterminated
  quote` as today, `bad timestamp Q` as today, and `NAME takes no fields` when it has more than two fields, where
  `NAME` is the marker. The timestamp of a marker is not compared with any other timestamp and does not count as the
  timestamp of an applied event.
- **R2.** `BEGIN` opens a block and `COMMIT` or `ABORT` closes it. Blocks do not nest: a `BEGIN` inside a block gets
  the diagnostic `block already open (line B)`, where B is the line of the open block's `BEGIN`, and opens nothing.
  `COMMIT` or `ABORT` outside a block gets `no open block`. If the log ends inside a block, the block is rolled back
  and the diagnostic `block never closed` is reported for line B.
- **R3.** Inside a block, lines are read as today, each seeing the effect of the applied events before it. At
  `COMMIT`, if no line of the block had a diagnostic, the block's events stay applied.
- **R4.** If any line after the `BEGIN` and before the closing marker had a diagnostic of either group, the block has
  failed. `COMMIT` then rolls the block back and gets the diagnostic `block from line B rolled back`.
- **R5.** `ABORT` rolls the block back, failed or not, and gets no diagnostic of its own.
- **R6.** After a rollback, everything is as if the lines of the block had not been in the log, except for their
  diagnostics and for line numbers: positions, including ones the block was the first to touch, holds and their ids,
  the timestamp and line of the latest applied event, and the output of `check`, `balance`, `history`, `find` and
  `report`.
- **R7.** Diagnostics from inside a block are reported whether or not it is rolled back, with the text they had when
  the line was read. The diagnostics of R2 and R4 belong to the ledger group. Both groups stay in line order, so
  `block never closed` comes at line B's place. Every diagnostic counts for `check` and for the exit status.
- **R8.** Markers are not events: `check` does not count them, `find` does not print them, and `BEGIN`, `COMMIT` and
  `ABORT` are not kinds in a `find` query. A log without marker lines behaves as before.
