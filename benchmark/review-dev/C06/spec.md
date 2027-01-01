# Moving held stock

`README.md` in the repository is the contract for current behavior. Today stock that is on hold can't be moved. This
task lets a `MOVE` name a hold and take its stock along.

- **R1.** `MOVE` accepts the attribute `id`. With it, the event moves the stock of the open hold with that `id`: at the
  source, on-hand and held stock go down by the quantity, and at the destination both go up by it.
- **R2.** The hold stays open under its `id` and is then at the destination. A later `RELEASE` or `MOVE` has to name that
  warehouse, and `hold Q already open (line M)` still names the line of the `HOLD`.
- **R3.** Such a `MOVE` is checked in this order: `unknown hold Q`; `hold Q is for SKU at WAREHOUSE`, if its SKU or source
  differs from the hold's; `hold Q has L left, not N`, if its quantity N is not all that the hold has left, L; then the
  overflow check of the destination, as today.
- **R4.** A `MOVE` that fails a check is not applied, and every position and hold stays as it was.
- **R5.** `history` shows the two lines of the `MOVE` as today, with the values after the event. `report` counts it as
  moved, and `find` matches its `id`.
- **R6.** A `MOVE` without `id` is unchanged: it moves available stock only.
