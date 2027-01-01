# Stocktakes

`README.md` in the repository is the contract for current behavior. This task adds the event kind `COUNT`, which records
what a stocktake found on the shelf.

- **R1.** `COUNT` sets the on-hand stock of its position to its quantity. Held stock does not change. Its line has the
  form of a `RECV` line, with `ref` and `note` as its only attributes.
- **R2.** The quantity of a `COUNT` is a decimal integer from 0 to 9223372036854775807, with no sign and no leading zero.
  For every other kind, 0 stays a bad quantity.
- **R3.** A `COUNT` can't take away held stock. If its quantity is less than the held stock, it is not applied and gets
  the diagnostic `insufficient stock` of `README.md`, where the quantity needed is the difference between the on-hand
  stock and the count.
- **R4.** `history` shows a `COUNT` as one line whose `CHANGE` is the difference it made, which can be `0`.
- **R5.** `find` takes `kind=COUNT` and matches and prints the event like any other. `report` leaves it out, as it
  does `HOLD`.
