# D9: weekly reports and time zone offsets

`README.md` in the repository is the contract for current behavior. This task adds two flags to `report`.

- **R1.** `report --by day` and `report --by week` choose the period. Without `--by` the period is the day. A missing
  value or any other value is a command line error with the message `stockroom: --by needs day or week`.
- **R2.** `report --offset VALUE` takes `+HH:MM` or `-HH:MM`: a sign, two digits of hours, a colon and two digits of
  minutes, with minutes at most 59 and the whole offset at most 14:00 in either direction. Without `--offset` the
  offset is `+00:00`. A missing value or any other value is a command line error with the message
  `stockroom: --offset needs +HH:MM or -HH:MM`.
- **R3.** An event's local time is its timestamp plus the offset. The period of an event comes from its local time.
  With `--by day` it is the local date, `YYYY-MM-DD`.
- **R4.** With `--by week` the period is the ISO 8601 week of the local date, written `YYYY-Www`: weeks start on
  Monday, week 01 is the week that contains January 4, `YYYY` is the year that week belongs to, which can differ
  from the calendar year of the date, and `ww` always has two digits.
- **R5.** Rows are grouped by period, SKU and ref, and sorted by period in time order, then SKU, then ref, as today.
  The text and CSV formats print the period where they print the date today. The CSV header does not change.
- **R6.** `--format`, `--by` and `--offset` can come in any order. Each may appear once; a repeat gives the
  duplicate-flag error `report` gives today. Command line errors exit with status 2 and the usage line, as today.
  Without `--by` and `--offset`, `report` is unchanged, and diagnostics and the exit status never depend on them.
