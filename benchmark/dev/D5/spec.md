# D5: `history` and `balance` disagree

`README.md` in the repository is the contract for current behavior.

**Report.** With the log below, `balance` shows 26 on hand for `AB-123` at `W1`, and the last line of `history AB-123`
shows 6. `balance` is right. It has only been seen with logs in which several events carry the same timestamp.

```text
2026-03-01T10:00:00Z RECV AB-123 10 W1
2026-03-01T10:05:00Z SHIP AB-123 4 W1
2026-03-01T10:05:00Z RECV AB-123 20 W1
```

- **R1.** For every log and every position, the last `history` line for that warehouse shows the `ON_HAND` and
  `HELD` that `balance` shows for the position.
- **R2.** `history` prints its lines in the order `README.md` gives, whatever the timestamps are: log order, and for a
  `MOVE` the source and then the destination.
- **R3.** The standard output of `balance`, `check`, `find` and `report`, every diagnostic and every exit status
  stay as they are.
