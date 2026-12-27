# D10: `low` command

`README.md` in the repository is the contract for current behavior. This task adds a command that lists positions
that are running low.

- **R1.** `low --below N` reads the log as every other command does and prints one line per listed position, in the
  format and order of `balance`: `SKU WAREHOUSE ON_HAND HELD AVAILABLE`.
- **R2.** A position is listed if and only if its `AVAILABLE` is less than N.
- **R3.** `N` is a decimal integer from 1 to 9223372036854775807 with no sign and no leading zero. `--below` is
  required and may appear once. A missing flag gives `stockroom: low needs --below N`, a missing or bad value gives
  `stockroom: --below needs a positive integer`, and a repeat gives `stockroom: duplicate flag "--below"`. Each is
  followed by the usage line, with exit status 2.
- **R4.** `low` accepts `--sku SKU` and `--wh WAREHOUSE` with the meaning and the error messages they have for
  `balance`. Flags may come in any order.
- **R5.** A position whose `ON_HAND` is 0 is never listed.
- **R6.** Diagnostics and the exit status follow the rules in `README.md`: 1 if the log has a diagnostic, otherwise 0,
  whether or not any position is listed.
- **R7.** `help` lists `low` after `report`: `commands: check balance history find report low help`.
