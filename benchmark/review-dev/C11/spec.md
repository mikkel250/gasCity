# Scrapped stock

`README.md` in the repository is the contract for current behavior. This task adds the event kind `SCRAP` for stock that
is thrown away.

- **R1.** `SCRAP` takes its quantity from on-hand stock. Like a `SHIP`, it needs that much available stock and otherwise
  gets the same diagnostic and changes nothing. Held stock can't be scrapped.
- **R2.** A `SCRAP` line has the form of a `SHIP` line and must have a `note`. Without one it gets the existing diagnostic
  `missing attribute Q`. `ref` is allowed.
- **R3.** `history` shows it as one line with a negative `CHANGE`, and `check` counts it as an applied event.
- **R4.** `report` takes the quantity off `adjusted` in the group of its day, SKU and `ref`, and lists its note like any
  other. The columns stay as they are.
- **R5.** `find` takes `kind=SCRAP`. `qty` compares the quantity as it is written, without a sign.
- **R6.** Every other kind behaves as before.
