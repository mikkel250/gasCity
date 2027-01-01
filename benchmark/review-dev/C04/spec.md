# Finding events by day

`README.md` in the repository is the contract for current behavior. This task adds the field `day` to the queries of
`find`.

- **R1.** A term `day`, an operator and a date compares the UTC date of the event's timestamp with that date. The
  operators are `=`, `<`, `<=`, `>` and `>=`, and dates compare in time order. An event at `00:00:00Z` belongs to the
  date that starts then.
- **R2.** The date is written `YYYY-MM-DD` and must be a real date. Any other value is the query error `bad date Q`,
  where Q is the value quoted as in `bad number`.
- **R3.** The operator `~` gives the query error `operator "~" not allowed for day`.
- **R4.** A `day` term combines with other terms, other `day` terms included, like every term: all must match.
  `--count` works as today, and the events are printed in log order and in the form they have today.
- **R5.** Every other query, and every other error, is unchanged.
