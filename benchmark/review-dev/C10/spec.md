# Lots

`README.md` in the repository is the contract for current behavior. This task lets events name the lot their stock
comes from, and refuses lots that were never received.

- **R1.** `RECV`, `SHIP` and `MOVE` accept the attribute `lot`. On every other kind it gets the existing diagnostic
  `attribute Q not allowed for KIND`.
- **R2.** A lot is one to twelve upper-case letters or digits. Any other value is the syntax diagnostic `bad lot Q`,
  checked for each `lot` attribute after the duplicate check.
- **R3.** A `SHIP` with a lot is applied only if an applied `RECV` on an earlier line had that lot for the same SKU.
  Otherwise it gets the ledger diagnostic `unknown lot Q for SKU`, which comes before its stock check.
- **R4.** The same holds for a `MOVE` with a lot, with the same diagnostic in the same place.
- **R5.** `find` takes the field `lot` with the operators `=` and `~`. An event without the attribute does not match.
- **R6.** A lot changes nothing else: positions, `history` and `report` do not tell lots apart, and events without a lot
  are treated as before.
