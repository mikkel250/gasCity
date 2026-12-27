# D6: some CSV reports do not load

`README.md` in the repository is the contract for current behavior.

**Report.** A spreadsheet import rejects the output of `report --format csv` for the log below, and a CSV library
reports a parse error on the second line. Other reports with unusual text in them have had the same trouble.

```text
2026-03-01T10:00:00Z RECV AB-123 12 W1 note="5\" bolts, zinc"
```

- **R1.** For every log, an RFC 4180 CSV reader reads the output of `report --format csv` as the header and one
  record of eight fields per report row, and every field it reads equals the value `README.md` defines for that
  column.
- **R2.** The bytes of a CSV report are exactly those `README.md` defines for the CSV format.
- **R3.** The text format of `report`, every other command, every diagnostic and every exit status stay as they are.
