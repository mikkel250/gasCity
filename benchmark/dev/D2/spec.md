# D2: pack quantities

`README.md` in the repository is the contract for current behavior. This task lets a quantity be written as a number
of packs.

- **R1.** The quantity field of an event can be written `PxS`: P packs of S units, joined by a lower-case `x`. P and S
  each follow today's rules for a quantity: a decimal integer from 1 to 9223372036854775807 with no sign and no
  leading zero. The quantity of the event is P times S units. For `ADJUST` the one sign comes first, as in `+3x12` and
  `-3x12`; no other kind may have a sign.
- **R2.** When P and S are both valid and P times S is more than 9223372036854775807, the line is rejected with the
  diagnostic `quantity overflow Q`, where Q is the field quoted as in `bad quantity`. The arithmetic is exact: a
  product that does not fit is always reported and never wraps around.
- **R3.** `check`, `balance`, `history` and `report`, and every ledger diagnostic, work in units and print units.
- **R4.** `find` prints a quantity as it was written: an event written with packs shows `PxS` in its canonical form,
  with the sign first for `ADJUST`, and an event written in units shows units. `1x5` stays `1x5`.
- **R5.** The value of a `qty` term in a `find` query can be `PxS` with an optional `+` or `-` before it. It is compared
  in units. A product that does not fit gives the query error `stockroom: query: quantity overflow "VALUE"`,
  reported like every other query error.
- **R6.** Any other malformed pack quantity is rejected as today: `bad quantity Q` in a log and
  `stockroom: query: bad number "VALUE"` in a query. That includes an upper-case `X`, a missing part, more than one
  `x`, and a part that is 0, has a leading zero or a sign of its own, or is more than 9223372036854775807.
- **R7.** Logs and queries without pack quantities behave as before.
